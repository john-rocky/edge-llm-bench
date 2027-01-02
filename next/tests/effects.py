"""One change per run. Usage: python3.9 -B effects.py LAUNCHES LISTS."""
from collections import Counter, defaultdict
from copy import deepcopy
import gc
import gzip
from itertools import cycle
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import choose, selection, scoring, read_lists


def by_cell(view):
    for row in view["rows"]:
        for runtime, c in row["cells"].items():
            for spec in view["views"]:
                v = spec["id"]
                yield (runtime, v), row["id"], c, c.get("show", {}).get(v, {})


def marks(view):
    return {(k, row, m, pick[m]) for k, row, c, pick in by_cell(view) for m in c.get("best", {}).get(k[1], [])}


def changes(base, other):
    return Counter(k for k, row, _, pick in by_cell(other)
                   if base[k, row] != pick)


def day_first(lists):
    """Test the alternative that selects representatives for each day and runtime before grouping them."""
    views = cycle(v["id"] for v in lists["views"].values() if v.get("one_day"))
    table, select = choose.Table(lists, {}, None), selection.shared_day

    def grouped(ns, apart, listed, left=(), behind=None):
        v = next(views)
        cells = defaultdict(list)
        for n in ns:
            cells[n["day"], n["runtime"]].append(n)
        keep = set()
        for numbers in cells.values():
            eligible = [n for n in numbers if n["checked"] is not False] or numbers
            keep.update(n["id"] for n in selection.representatives(eligible, table.held, v))
        return select([n for n in ns if n["id"] in keep], apart, listed, left, behind)
    return grouped


def bridges(ns, held, view):
    """Replay the greedy assignment to its first accepted representative."""
    represented = defaultdict(list)
    for n in sorted(ns, key=lambda x: (not x["complete"], held(x, view))):
        group = represented[n["release"], n["program"], n["file"]["mark"]]
        for rep, members in group:
            if selection.same_variant(rep, n):
                if any(not selection.same_variant(n, other) for other in members):
                    return True
                members.append(n)
                break
        else:
            group.append((n, []))
    return False


def baseline(runs, lists):
    counts = Counter()
    original = selection.Choice.select

    seen = set()

    def trace(choice, spec):
        v, ns = spec["id"], choice.ns
        if (choice, v) not in seen and len(ns) >= 3 and bridges(ns, choice.behind, v):      # a view may ask for the pick of another one
            counts[ns[0]["runtime"], v] += 1
        seen.add((choice, v))
        return original(choice, spec)

    with patch.object(selection.Choice, "select", trace):
        view, pairs, _ = choose.choose(runs, lists)
    return view, pairs, counts


def length_counts(view, pairs, other):
    names = {"context not recorded", "what a longer context costs has not been measured",
             "whether a longer context helps has not been measured", "The list allowances is missing"}
    def signature(p):
        return p["view"], p["measure"], p["a"], p["b"], bool(p.get("strongest"))
    now = {signature(p) for p in other if p["may"]}
    all_blocks, sole, reply = Counter(), Counter(), Counter()
    for p in pairs:
        reasons = p["why"].split("; ")
        for side in ("a", "b"):
            k = view["numbers"][str(p[side])]["runtime"], p["view"]
            reply[k] += "replies of different length" in reasons
            if names.intersection(reasons):
                all_blocks[k] += 1
                sole[k] += signature(p) in now
    return all_blocks, sole, reply


def weak_counts(view, lists):
    weak, shown, checks = Counter(), Counter(), Counter()
    for n in view["numbers"].values():
        mark = n["file"]["mark"]
        if mark.startswith(("rev:", "name:")):
            weak[n["runtime"], mark.split(":")[0]] += 1
            checks[n["runtime"]] += bool(lists.get("answers", {}).get(mark, {}).get("ok"))
    for k, _, _, pick in by_cell(view):
        shown[k] += sum(view["numbers"][str(i)]["file"]["mark"].startswith(("rev:", "name:"))
                        for i in set(pick.values()))
    return weak, shown, checks


def check_weak(runs, lists, view, weak):
    # Remove weak marks at the launch boundary. Renumbering cannot affect counts.
    strong = [x for x in runs if not (x.get("file") or {}).get("mark", "").startswith(("rev:", "name:"))]
    filtered = choose.choose(strong, lists)[0]
    def totals(v):
        return Counter(n["runtime"] for n in v["numbers"].values())
    removed = totals(view) - totals(filtered)
    for item in view["runtimes"]:
        r = item["id"]
        assert removed[r] == weak[r, "rev"] + weak[r, "name"]
    gc.collect()


def experiments(runs, lists, view, pairs):
    base = {(k, row): pick for k, row, _, pick in by_cell(view)}
    revised = deepcopy(lists)
    for spec in revised["views"].values():
        spec["against"] = "shown"
    old, new = marks(choose.choose(runs, revised)[0]), marks(view)
    lost = Counter(k for k, *_ in old - new)
    won = Counter(k for k, *_ in new - old)
    gc.collect()
    with patch.object(selection, "shared_day", day_first(lists)):
        days = changes(base, choose.choose(runs, lists)[0])
    gc.collect()
    with patch.object(scoring, "adjustments", lambda *args: ((1, ()), (1, ()))):
        blocked, sole, reply = length_counts(view, pairs, choose.choose(runs, lists)[1])
    gc.collect()
    original = selection.same_variant

    def exact(a, b):
        return original(a, b) and a["settings"].keys() == b["settings"].keys()
    with patch.object(selection, "same_variant", exact):
        strict = changes(base, choose.choose(runs, lists)[0])
    return lost, won, days, blocked, sole, reply, strict


def main(path, folder):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as stream:
        launches = [json.loads(line) for line in stream if line.strip()]
    lists = read_lists.read(folder)
    lists.setdefault("views", {v["id"]: dict(v) for v in choose.F.VIEWS})
    for spec in lists["views"].values():
        spec["against"] = "row"
    # The public launch tree stays live through every run. Collect explicitly
    # between the independent runs instead of rescanning that tree mid-run.
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    try:
        view, pairs, bridge = baseline(launches, lists)
        weak, shown, checked = weak_counts(view, lists)
        check_weak(launches, lists, view, weak)
        lost, won, day, blocked, sole, reply, strict = experiments(launches, lists, view, pairs)
    finally:
        if enabled:
            gc.enable()
    print("runtime view lost won dayDiff blocked sole reply weakShown bridges exactDiff")
    for runtime in view["runtimes"]:
        r = runtime["id"]
        for spec in view["views"]:
            k = r, spec["id"]
            print(*k, lost[k], won[k], day[k], blocked[k], sole[k], reply[k], shown[k], bridge[k], strict[k])
    print("runtime rev name matching_OK")
    for runtime in view["runtimes"]:
        r = runtime["id"]
        print(r, weak[r, "rev"], weak[r, "name"], checked[r])
    print("totals (pairs counted once)", sum(lost.values()), sum(won.values()), sum(day.values()),
          sum(blocked.values()) // 2, sum(sole.values()) // 2, sum(reply.values()) // 2, sum(shown.values()), sum(bridge.values()),
          sum(strict.values()))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        from tempfile import TemporaryDirectory
        from next.tests.test_choose import LISTS, run
        with TemporaryDirectory() as tmp:
            sample = Path(tmp) / "launches.jsonl"
            runs = [run("a", mark="rev:x"), run("b", "ash"), run("c", hour=4, unit="red")]
            sample.write_text("".join(json.dumps(x) + "\n" for x in runs), encoding="utf-8")
            main(sample, LISTS)
    else:
        main(*map(Path, sys.argv[1:]))

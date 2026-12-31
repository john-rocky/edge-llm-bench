#!/usr/bin/env python3
"""Plant external measurements, run agree.py on the original view, check the answers."""
import argparse
import csv
import gzip
import json
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D, getcontext
from itertools import product
from pathlib import Path

NEXT = Path(__file__).resolve().parents[1]
A, H, L, X = "agree", "ours higher", "ours lower", "not compared"
KINDS = dict.fromkeys(("unchanged", "up 30%", "down 30%", "inside", "outside", "known release",
                       "unknown release", "bits absent with one row", "bits absent with two rows",
                       "first reply", "helper", "unknown name", "incomplete", "estimate"), 20)
KINDS.update({"other bits available": 10, "other bits absent": 10})
DIMENSIONS = ("machine", "processor", "measure", "task")


def overlay(folders, name, keys):
    entries = {}
    for folder in folders:
        path = folder / (name + ".jsonl")
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip():
                item = json.loads(line, parse_float=D)
                key = tuple(item[k] for k in keys)
                if item.get("out"):
                    entries.pop(key, None)
                else:
                    entries[key] = item
    return entries


def limits(widths, machine, row):
    # Independent specificity score, in order of the four dimensions.
    def score(w):
        return tuple(3 if w[k] == row[k] else 1 if w[k] == "*" else
                     2 if k == "machine" and machine.get("kind") and w[k] == "kind:" + machine["kind"]
                     else 0 for k in DIMENSIONS)
    candidates = (w for w in widths.values() if all(score(w)))
    best = max(candidates, key=score, default=None)
    if best:
        return D(best["percent"]), D(best.get("least", 0))


def release(s):
    return re.sub(r"^v(?=[0-9]+([.][0-9]+)*$)", "", str(s or "").casefold())


def facts(n):
    result = {}
    for k, v in (n.get("conditions") or {}).items():
        if k in ("machine", "processor", "model", "task", "runtime", "measure", "source", "unit", "value",
                 "release", "file", "file_mark", "settings", "note", "runs", "day", "system"):
            continue
        if v in (None, "", "not said") or k == "context" and v == "usual":
            continue
        if k == "draft":
            v = "no" if str(v).lower() in ("no", "false", "none", "0") else "yes"
        if k == "bits" and (match := re.search(r"\d+", str(v))):
            v = str(int(match.group()))
        result[k] = str(v).lower() if isinstance(v, bool) else str(v)
    return result


def warning(n, label, beside):
    for word in (n.get("words") or []):
        if re.fullmatch(r"\d+ of \d+ (runs|passes)", word.removeprefix(label + ": ")):
            return word.removeprefix(label + ": ")
    for word in beside:
        if "words" not in n or word.startswith(label + ": "):
            if re.fullmatch(r"\d+ of \d+ (runs|passes)", word.removeprefix(label + ": ")):
                return word.removeprefix(label + ": ")
    return ""


@dataclass
class Sample:
    ref: int
    cell: dict
    n: dict
    row: dict
    facts: dict
    label: str
    value: dict
    warning: str


def groups(view, measures):
    found = defaultdict(list)
    for r in view["rows"]:
        base = {k: r[k] for k in ("machine", "processor", "model", "task")}
        for rt, c in r["cells"].items():
            for m, i in c.get("show", {}).get("newest", {}).items():
                spec = measures[m]
                if not spec.get("unit"):
                    continue
                n = view["numbers"][str(i)]
                v = n.get("values", {}).get(m) or {}
                if not v.get("v") or D(v["v"]) <= 0:
                    continue
                label = spec.get("label", m)
                why = warning(n, label, c.get("beside", {}).get("newest", []))
                row = dict(base, runtime=rt, measure=m, unit=spec["unit"], value=v["v"])
                found[tuple(base.values()) + (rt, m)].append(Sample(i, c, n, row, facts(n), label, v, why))
    return found.values()


def matches(group, named):
    return [s for s in group if all(s.facts.get(k, v) == v for k, v in named.items())]


def alternate(s, numbers):
    seen = {release(s.n.get("release")), ""}
    for i in s.cell.get("history", []) + s.cell["all"]:
        n = numbers[str(i)]
        key = release(n.get("release"))
        if key in seen:
            continue
        seen.add(key)  # A later match cannot replace this one, even when it is incomplete.
        m = s.row["measure"]
        value = (n.get("values", {}).get(m) or {}).get("v")
        beside = s.cell.get("beside", {}).get("newest", []) if s.cell["show"]["newest"].get(m) == i else []
        if value and D(value) > 0 and not warning(n, s.label, beside) and n.get("complete") is not False:
            return i, n["release"], value


def numerical(value, bound):
    percent, least = bound
    v = D(value["v"])
    estimate = value.get("how") == "estimate"
    lo, hi = (value.get("low"), value.get("high")) if estimate else (v, v)
    def edge(x):
        return x + max(x * percent / 100, least)
    if estimate:
        # A point-only comparison would reject this example if the upper end extends past v.
        t = edge(D(hi)) if hi is not None else edge(v) * 2
        yield "estimate", t, A
    else:
        step = v / 10**8
        yield "inside", max(v, edge(v) - step), A
        yield "outside", edge(v) + step, L
    up, down = v * D("1.3"), v * D("0.7")
    yield "up 30%", up, L if hi is not None and up > edge(D(hi)) else A
    yield "down 30%", down, H if lo is not None and edge(down) < D(lo) else A


@dataclass
class Case:
    row: dict
    verdict: str
    ref: object
    reason: str = ""

    def correct(self, r):
        if (r["source"], r["ours"], r["verdict"]) != (self.row["source"], self.ref, self.verdict):
            return False
        if self.reason not in r["why"]:
            return False
        kind = self.row["source"].split(" #")[0]
        if kind == "unknown release":
            return r["sure"] == "differs" and "release" in r["differs"]
        if kind == "bits absent with two rows":
            return r["fits"].startswith("fits:")
        if kind == "bits absent with one row":
            return "bits" in r["not_named"]
        if kind == "unchanged" and self.row["file_mark"]:
            return "file" not in r["not_named"]
        if kind == "known release":
            return "release" not in r["differs"]
        return True


def bit_cases(s, group, plant):
    if "bits" not in s.facts:
        return
    rest = {k: v for k, v in s.facts.items() if k != "bits"}
    options = matches(group, rest)
    if len(options) == 1:
        plant("bits absent with one row", bits="")
    elif len(options) == 2:
        other = next(o for o in options if o.ref != s.ref)
        bits = other.facts.get("bits")
        if bits and bits != s.facts["bits"]:
            plant("bits absent with two rows", X, "", "they do not say which", bits="")
            if not other.warning:
                spelling = "int" + bits if bits.isdigit() else bits
                plant("other bits available", A, other.ref, bits=spelling, value=other.value["v"])
    absent = next(str(i) for i in range(1, len(group) + 2) if all(o.facts.get("bits") != str(i) for o in group))
    if not matches(group, dict(rest, bits=absent)):
        plant("other bits absent", X, "", "bit", bits=absent)


def candidates(s, group, pools, numbers, bound, unknown):
    def plant(kind, verdict=A, ref=s.ref, reason="", **changes):
        row = s.row | s.facts | changes | {"source": kind + " #" + str(s.ref)}
        pools[kind].setdefault(s.ref, Case(row, verdict, ref, reason))
    plant("unknown name", X, "", "we have no model", model=unknown)
    if len(matches(group, s.facts)) != 1:
        return
    if s.warning:
        plant("incomplete", X, s.ref, s.warning)
        return
    if not bound:
        return
    plant("unchanged", file_mark=(s.n.get("file") or {}).get("mark", ""))
    for kind, t, verdict in numerical(s.value, bound):
        plant(kind, verdict, value=t)
    if s.n.get("release"):
        absent = "unseen"
        releases = {release(numbers[str(i)].get("release")) for i in s.cell["all"]}
        while absent in releases:
            absent += "x"
        plant("unknown release", release=absent)
    alt = alternate(s, numbers)
    if alt:
        i, tag, value = alt
        plant("known release", A, i, release=str(tag).swapcase(), value=value)
    bit_cases(s, group, plant)
    if s.facts.get("draft") == "no" and not matches(group, dict(s.facts, draft="yes")):
        plant("helper", X, "", "draft", draft="helper")
    if not matches(group, dict(s.facts, reply="first")):
        plant("first reply", X, "", "reply", reply="first")
    elif "reply" not in s.facts and s.n.get("roles") == ["later"]:
        # Contract 1 has roles, but no reply fact. The original view must remain untouched.
        plant("first reply", A, s.ref, "we do not say our reply", reply="first")


def check_widths(view, widths, machines, measures):
    if not (NEXT / "choose.py").is_file():
        return
    sys.path.insert(0, str(NEXT))
    import agree, choose
    oracle = choose.Table(dict(machines=machines, measures=measures, widths=widths), {}, None)
    for machine, p, m, task in product(machines.values(), view["processors"], measures, view["tasks"]):
        row = dict(machine=machine["id"], processor=p["id"], task=task["id"])
        if agree.width(widths, machine, p["id"], m, task["id"]) != oracle.width(row, m):
            raise AssertionError((row, m, "width differs from choose.py"))


def planted(view, folders):
    widths = overlay(folders, "widths", DIMENSIONS)
    extra = overlay(folders, "measures", ["id"])
    machines = {m["id"]: m for m in view["machines"]}
    measures = {m["id"]: dict(m, unit=extra.get((m["id"],), {}).get("unit", m.get("unit"))) for m in view["measures"]}
    check_widths(view, widths, machines, measures)
    unknown = "unknown"
    while any(re.sub(r"[\s._\u2010-\u2015-]", "", a.get(k, "").casefold()) == unknown
              for a in view["models"] for k in ("id", "label")):
        unknown += "x"
    pools = {kind: {} for kind in KINDS}
    for group in groups(view, measures):
        row = group[0].row
        bound = limits(widths, machines[row["machine"]], row)
        for s in group:
            candidates(s, group, pools, view["numbers"], bound, unknown)
    # Reserve rare examples first. Prefer distinct shown numbers even across kinds.
    used, plan = set(), {}
    for kind in sorted(KINDS, key=lambda k: len(pools[k])):
        pool = pools[kind]
        ids = sorted(pool, key=lambda i: (i in used, kind.endswith("%") and pool[i].verdict == A))[:KINDS[kind]]
        used.update(ids)
        plan[kind] = [pool[i] for i in ids]
    return plan


def execute(args, cases, folder):
    path = folder / "theirs.tsv"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, dict.fromkeys(k for c in cases for k in c.row), delimiter="\t")
        writer.writeheader()
        writer.writerows(c.row for c in cases)
    cmd = [sys.executable, "-IB", NEXT / "agree.py", "--view", args.view, "--theirs", path, "--out", folder]
    for lists in args.lists:
        cmd.extend(["--lists", lists])
    subprocess.run(cmd, check=True)
    return json.loads((folder / "agree.json").read_text(encoding="utf-8"))["lines"]


def main():
    getcontext().prec = 80
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", type=Path, required=True)
    parser.add_argument("--lists", type=Path, action="append", required=True)
    args = parser.parse_args()
    with (gzip.open if args.view.suffix == ".gz" else open)(args.view, "rt", encoding="utf-8-sig") as f:
        view = json.load(f, parse_float=D)
    plan = planted(view, args.lists)
    cases = [c for kind in KINDS for c in plan[kind]]
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        lines = execute(args, cases, Path(tmp)) if cases else []
    actual, total = iter(lines), 0
    for kind in KINDS:
        if not plan[kind]:
            print(f"{kind}: no example in this view")
            continue
        right = 0
        for c in plan[kind]:
            result = next(actual, None)
            if result and c.correct(result):
                right += 1
            else:
                got = (result["verdict"], result["ours"], result["why"]) if result else "missing line"
                print(c.row["source"], "expected", c.verdict, c.ref, c.reason, "got", got, file=sys.stderr)
        total += right
        print(f"{kind}: planted {len(plan[kind])}, right {right}")
    print(f"total: planted {len(cases)}, right {total}")
    return int(total != len(cases) or len(lines) != len(cases))


if __name__ == "__main__": sys.exit(main())

#!/usr/bin/env python3
"""Give the faster of two files the place, once they were measured in turns.

    python3 next/tools/settle.py PAGE [--dry-run]

PAGE is the folder of a built page, or its view.json. A file with `beside_on` was added to a listed model and is measured in turns with the
file that goes first there. Of each such place the latest sitting that timed both is read, row by row, by the time of the whole reply:
  faster    on one row or more it is ahead by at least the width that widths.jsonl gives for that row, on no row behind by as much,
            at least 3 percent faster on average, and its answers are checked: it goes first there, and the other one no longer does
  kept      it is ahead on no row, or less than 3 percent on average: the file that goes first stays
  open      ahead on one row and behind on another, answers not checked, or not measured in turns yet: nothing changes
A row in which the two replies differ in length is not read. With the first two `beside_on` goes out of the line for that place. All machines of a kind have to agree,
and so do the releases that were timed together."""
import argparse
import gzip
import itertools
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "next/tools")]
import engines          # noqa: E402
import read_lists       # noqa: E402
import run              # noqa: E402
from beside_on import PLATFORMS, PROCESSORS     # noqa: E402

LEAST, MEASURE = .03, "total_ms"


def pairs(book, view, new, old, kind, cpu):
    """{(machine, runtime): {(row, program, release, conditions): (old time / new time, answers checked, width)}} for each row from the latest sitting in which both were timed."""
    out = {}
    for row in view["rows"]:
        entry = book["machines"].get(row["machine"])
        if not entry or entry["kind"] != kind or row["processor"] != cpu:
            continue
        for runtime, cell in row["cells"].items():
            by = {}
            for n in (view["numbers"][str(i)] for i in cell["all"]):
                f = book.file_of((n.get("file") or {}).get("mark"))
                if f and f["id"] in (new, old) and (v := n["values"].get(MEASURE, {}).get("v")):
                    # what stands in one comparison: the sitting, the program, its release and the same conditions
                    same = n["day"], n["session"], n.get("program"), n.get("release"), json.dumps(n["conditions"], sort_keys=True)
                    by.setdefault(same, {}).setdefault(f["id"], []).append((v, n.get("reply_tokens"), n.get("checked") is True and not {"answers", "unchecked"} & set(n.get("uncoloured", []))))
            both = [(k, x) for k, x in by.items() if len(x) == 2]
            latest = max((k[:2] for k, _ in both), default=None)
            # Two releases can be timed on one day in turns. Each of them is read, in whatever order the page has them.
            for key, last in both:
                if key[:2] != latest:
                    continue
                best = {k: min(some, key=lambda x: x[0]) for k, some in last.items()}
                tokens = [best[k][1] for k in (old, new)]
                if None not in tokens and max(tokens) >= min(tokens) * (1 + LEAST):
                    continue        # the shorter reply would win
                width = read_lists.width(book.get("widths", {}), {**entry, "id": row["machine"]}, cpu, MEASURE, row["task"]).get("percent", 0) / 100
                out.setdefault((row["machine"], runtime), {})[(row["id"], *key[2:])] = best[old][0] / best[new][0], all(x[2] for x in last[new]), max(width, LEAST)
    return out


def judge(found):
    """-> faster, kept or open, and why"""
    if not found:
        return "open", "not measured in turns yet"
    said = set()
    for (machine, runtime), rows in sorted(found.items()):
        mean = math.exp(sum(math.log(x) for x, _, _ in rows.values()) / len(rows))
        ahead, behind = any(x >= 1 + w for x, _, w in rows.values()), any(1 / x >= 1 + w for x, _, w in rows.values())
        better = ahead and mean >= 1 + LEAST
        if ahead and behind:
            return "open", f"faster on one row and slower on another with {runtime} on {machine}"
        if better and not all(ok for _, ok, _ in rows.values()):
            return "open", f"faster with {runtime} on {machine}, and its answers are not checked"
        said.add((better, f"{runtime} on {machine}: {mean:.3f} times as fast over {len(rows)} rows"))
    if len({better for better, _ in said}) > 1:
        return "open", "the machines or runtimes do not agree: " + "; ".join(why for _, why in sorted(said))
    return "faster" if all(better for better, _ in said) else "kept", "; ".join(why for _, why in sorted(said))


def without(words, kind, cpu, processors, back=False):
    """These words of a line for all places but this one, or with it too (back). Words that name one machine or one runtime stay as they are."""
    every = list(itertools.product(PLATFORMS, processors))
    plain = [w for w in words if "runtime" not in w and w.get("machine", "*") in ("*", *(f"kind:{k}" for k in PLATFORMS))]
    at = {p for p in every if any(read_lists.is_here(w, "", *p) for w in plain)}
    at = at | {(kind, cpu)} if back else at - {(kind, cpu)}
    whole = [c for c in processors if all((k, c) in at for k in PLATFORMS)]
    said = [{"machine": "*"}] if len(whole) == len(processors) else [{"processor": c} for c in whole] + [
        {"machine": f"kind:{k}", "processor": c} for k, c in every if (k, c) in at and c not in whole]
    return [w for w in words if w not in plain] + said


def first(files, sort, runtimes, machine, kind, cpu):
    """{runtime: the ids of the files of this sort that go first at a place, without those that only stand beside them there}"""
    some = [f for f in files.values() if run.sort_of(f) == sort and not f.get("helper")]
    return {r: {i for i in run.first_of_each([f for f in some if isinstance(e, str) or engines.accepts(e, f)], machine, kind, cpu, r)
                if not read_lists.stands_beside(files[i], machine, kind, cpu, r)} for r, e in runtimes.items()}


def held(files, now, sort, runtimes, processors, want):
    """`now` with the words that keep every place as in `want`: a file that lost its last word, or its `beside_on`, could go first elsewhere. None: no words do."""
    now = {k: dict(f) for k, f in now.items()}
    for (machine, kind, cpu), ids in want.items():
        if not machine and first({**files, **now}, sort, runtimes, machine, kind, cpu) != ids:
            for i in sorted(set().union(*ids.values())):
                line = now.setdefault(i, dict(files[i]))
                line["first_on"] = without(line.get("first_on", []), kind, cpu, processors, back=True)
    return now if all(first({**files, **now}, sort, runtimes, *p) == ids for p, ids in want.items()) else None


def lines(book, view):
    """({file id: its new line}, what is said of each place)"""
    files, out, said = {k: dict(f) for k, f in book["files"].items()}, {}, []
    for new in [k for k, f in files.items() if f.get("beside_on")]:
        sort = run.sort_of(files[new])
        for kind, cpu in itertools.product(PLATFORMS, PROCESSORS):
            if not any(read_lists.is_here(w, "", kind, cpu) for w in files[new].get("beside_on", [])):
                continue
            runtimes = {r["id"] if isinstance(r, dict) else r: r for r in book.runtimes_for(files[new])}
            processors = list(book.get("processors", PROCESSORS))      # a run on an NPU or an integrated GPU takes the first file too
            # A listed machine can have words of its own. Here they stay as they are, and elsewhere nothing may change for it either.
            listed = [(m, e["kind"]) for m, e in book["machines"].items() if e.get("kind") in PLATFORMS]
            want = {(*p, c): first(files, sort, runtimes, *p, c) for p in [*(("", k) for k in PLATFORMS), *listed] for c in processors if not p[0] or (p[1], c) != (kind, cpu)}
            here = "", kind, cpu
            ids = set().union(*want[here].values())
            if len(ids) != 1:
                said.append((new, kind, cpu, "open", f"{len(ids)} files go first here"))
                continue
            old, = ids
            word, why = judge(pairs(book, view, new, old, kind, cpu))
            if word != "open":
                now = {new: dict(files[new], beside_on=without(files[new]["beside_on"], kind, cpu, processors))}
                if word == "faster":
                    want[here] = {r: {new} for r in runtimes}
                    now[new]["first_on"] = files[new].get("first_on", []) + [dict(machine=f"kind:{kind}", processor=cpu)]
                    if files[old].get("first_on"):
                        now[old] = dict(files[old], first_on=without(files[old]["first_on"], kind, cpu, processors))
                now = held(files, now, sort, runtimes, processors, want)
                if now is None:
                    word, why = "open", "no words of these lines give this place alone. Write them by hand. " + why
                else:
                    files.update(now)
                    out.update(now)
            said.append((new, kind, cpu, word, f"against {old}: {why}"))
    for line in out.values():
        for field in ("first_on", "beside_on"):
            if not line.get(field, True):
                del line[field]
    return out, said


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("page", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="say what would change and write nothing")
    a = parser.parse_args()
    path = a.page / "view.json" if a.page.is_dir() else a.page
    with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as f:
        view = json.load(f)
    folder = ROOT / "next/lists"
    files = folder / "files.jsonl"
    with read_lists._locked(folder):
        book = read_lists.read(folder)
        changed, said = lines(book, view)
        raw = files.read_bytes().splitlines(keepends=True)
        for key, row in changed.items():
            raw[int(book.where("files", key).rsplit(":", 1)[1]) - 1] = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        data = b"".join(raw)
        read_lists.read(folder, _changes={files: data})
        if changed and not a.dry_run:
            read_lists._replace(files, data)
    for new, kind, cpu, word, why in said:
        print(f"{word}: {new} on {kind}/{cpu}, {why}")
    print(f"{len(changed)} lines changed{'. Nothing written' if a.dry_run else ''}.")


if __name__ == "__main__":
    main()

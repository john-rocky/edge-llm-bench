#!/usr/bin/env python3
"""Measure files that were added to a listed model in turns with the files that go first there.

    python3 next/tools/beside_on.py FILE_ID... [--before FILES.jsonl] [--dry-run]

It writes `beside_on` into lines of next/lists/files.jsonl, for the files of every runtime alike. A file is put beside the others of its
model, kind and width on each kind of machine and processor where it may run. Its name can narrow that: one made for a Mac's GPU
(`_mac_gpu`) stands beside the others there alone, another one made for a GPU (`_gpu`, `-gpu`) on every GPU. One made for a chip, an NPU
or a browser gets no place by its name.
--before gives the list as it was. Where the new file goes first by now, the file that went first before stands beside it, so that both are
measured. A file that is the only one of its kind and width needs no such word. A second start changes nothing."""
import argparse
import itertools
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "next/tools")]
import read_lists       # noqa: E402
import run              # noqa: E402
from find_files import SKIP     # noqa: E402
from first_on import named      # noqa: E402

PLATFORMS = ("Mac", "iPhone", "Android", "Linux", "Windows")
PROCESSORS = ("cpu", "gpu")


def may_run(f, kind, cpu, runtime):
    """Whether this place is one that the file was made for, by its page (`made_for`) or else by its name."""
    if told := f.get("made_for", []) + f.get("first_on", []):
        return any(read_lists.is_here(p, "", kind, cpu, runtime) for p in told)
    name = Path(f["from"].rstrip("/")).name
    says = lambda words: re.search(rf"(?i)(?<![a-z\d])(?:{words})(?![a-z\d])", name)
    if any(says(words) for words in (*SKIP.values(), "web")):
        return False
    if says("mac"):
        return (kind, cpu) == ("Mac", "gpu")
    return not says("cpu" if cpu == "gpu" else "gpu")


def places(new, before, after, runtimes):
    """{file id: {(kind of machine, processor)}} of the files of one model, kind and width that are to stand beside what goes first."""
    out = {}
    before, bare = ([{k: v for k, v in f.items() if k != "beside_on"} for f in some] for some in (before, after))
    for kind, cpu, runtime in itertools.product(PLATFORMS, PROCESSORS, runtimes):
        was, now = (run.first_of_each(some, "", kind, cpu, runtime) for some in (before, bare))
        for f in bare:
            if f["id"] in new and f["id"] not in now and now and may_run(f, kind, cpu, runtime) or f["id"] in was - now and now & new:
                out.setdefault(f["id"], set()).add((kind, cpu))
    return out


def lines_with(files, before, ids, runtimes_for):
    """{file id: its line with its places}, of the lines that change."""
    # What draws a file with a companion is another choice, as in first_on.py.
    sort = lambda f: (f["model"], f["kind"], f.get("facts", {}).get("bits"))
    every, out = set(itertools.product(PLATFORMS, PROCESSORS)), {}
    for group in dict.fromkeys(sort(files[i]) for i in ids if not files[i].get("with")):
        some, old = ([f for f in rows if sort(f) == group and not f.get("with") and not f.get("helper")] for rows in (files.values(), before.values()))
        new = {i for i in ids if sort(files[i]) == group}
        for key, at in places(new, old, some, runtimes_for(some[0])).items():
            had = files[key].get("beside_on", [])
            at = at | {p for p in every if any(read_lists.is_here(w, "", *p) for w in had)}
            words = [w for w in had if "runtime" in w or w.get("machine", "*") not in ("*", *(f"kind:{k}" for k in PLATFORMS))] + named(at, every)
            if words != had:
                out[key] = dict(files[key], beside_on=words)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", metavar="FILE_ID", help="the new files, by the ids of their lines")
    parser.add_argument("--before", type=Path, help="next/lists/files.jsonl as it was before they came (default: today's list without them)")
    parser.add_argument("--dry-run", action="store_true", help="say what would change and write nothing")
    a = parser.parse_args()
    folder = ROOT / "next/lists"
    path = folder / "files.jsonl"
    with read_lists._locked(folder):
        book = read_lists.read(folder)
        files = book["files"]
        if unknown := [i for i in a.files if i not in files]:
            parser.error("no line has the id " + ", ".join(unknown))
        before = ({f["id"]: f for f in map(json.loads, (x for x in a.before.read_text(encoding="utf-8").splitlines() if x.strip() and not x.lstrip().startswith("#")))} if a.before
                  else {k: f for k, f in files.items() if k not in a.files})
        changed = lines_with(files, before, a.files, lambda f: [r["id"] if isinstance(r, dict) else r for r in book.runtimes_for(f)])
        raw = path.read_bytes().splitlines(keepends=True)
        for key, row in changed.items():
            raw[int(book.where("files", key).rsplit(":", 1)[1]) - 1] = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        data = b"".join(raw)
        read_lists.read(folder, _changes={path: data})
        if changed and not a.dry_run:
            read_lists._replace(path, data)
    for key, row in changed.items():
        print(f"beside_on: {key} {json.dumps(row['beside_on'], separators=(',', ':'))}")
    print(f"{len(changed)} lines changed{'. Nothing written' if a.dry_run else ''}.")


if __name__ == "__main__":
    main()

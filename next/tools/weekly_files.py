#!/usr/bin/env python3
"""After building the page, check the weekly choices before editing files.jsonl and nights.jsonl.

    python3 next/tools/weekly_files.py mine/page/view.json [--since 2026-12-01]

Compare the page's fastest checked decode with the newest if it is ours,
otherwise with our best valid speed on the same later-reply row.
"""
import argparse, gzip, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engines, nights, read_lists

SPEED = "decode_tps"


def speed(book, n):
    if n.get("conditions", {}).get("reply", "later") != "later":
        return 0
    if n.get("checked") is False or "answers" in n.get("uncoloured", []):
        return 0
    for text in n.get("asides", []):
        word = read_lists.aside_of(book, text) or {}
        if word.get("spoiled") or word.get("wrong") and SPEED in word.get("measures", [SPEED]):
            return 0
    return n["values"].get(SPEED, {}).get("v", 0)


def choice(book, n, q):
    name = q["runtime"]
    if name in ("mlx", "mlx-swift"):
        name = "mlx-swift" if n.get("program") == "mlx-swift" else "mlx"
    mark = n["file"]["mark"]
    f = book.file_of(mark)
    if not f:
        return name, mark
    # An unpinned name at the same path can also describe the weekly file.
    if f["id"].endswith("-any") and f["from"] == book["files"][q["file"]]["from"]:
        return name, q["file"]
    return name, f["id"]


def weekly(book, machines):
    for machine, entry in book["machines"].items():
        if machine not in machines or entry["kind"] == "Android":
            continue
        system = next(s for s, kind in read_lists.KINDS.items() if kind == entry["kind"])
        host = system + ("-x64" if system in ("windows", "linux") else "-arm64")
        facts = dict(machine=machine, cores=8)
        _, rules = nights.here(book, facts, host)
        tags = {name: {...: None} for name, e in book["runtimes"].items()
                if host in e.get("programs", {}) and not e.get("runner")}
        for key, row in nights.table(book, facts, host, rules, tags, []).items():
            if row.days == 7:
                for _, r in row.cells.values():
                    # A file with its own turn still shares the page's later-reply row.
                    yield row.shared or key, r["asked"]


def changes(book, page, since):
    rows = {r["id"]: r for r in page["rows"]}
    numbers = page["numbers"]
    for key, q in weekly(book, {r["machine"] for r in page["rows"]}):
        if key not in rows:
            continue
        row, name = rows[key], q["runtime"]
        cell = row["cells"].get(engines.runtime_of(book, name), {})
        fast, newest = (numbers.get(str(cell.get("show", {}).get(v, {}).get(SPEED))) for v in ("fastest", "newest"))
        if not fast or fast.get("checked") is not True or fast["day"] < since or not (best := speed(book, fast)):
            continue
        here, better = (name, q["file"]), choice(book, fast, q)
        if better == here:
            continue
        if newest and choice(book, newest, q) == here:
            own = speed(book, newest)
        else:
            ns = (numbers[str(i)] for i in cell["all"])
            own = max((speed(book, n) for n in ns if choice(book, n, q) == here), default=0)
        if own and best > 1.03 * own:
            yield (f'{row["machine"]} {q["processor"]} {q["model"]} {q["conditions"]["bits"]} bit {q["task"]} '
                   f'{name} {q["file"]} ({own:g}) -> {better[0]} {better[1]} ({best:g} on {fast["day"]})')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("page", type=Path)
    parser.add_argument("--since", default="2026-12-01")
    a = parser.parse_args()
    path = a.page / "view.json" if a.page.is_dir() else a.page
    with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as f:
        found = list(changes(read_lists.read(), json.load(f), a.since))
    print(*found, f"{len(found)} places", sep="\n")
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())

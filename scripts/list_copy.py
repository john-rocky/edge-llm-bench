#!/usr/bin/env python3
"""The list of a sitting, as its public record names it.

A record under results/raw/ names the list its sitting ran: "cells" in SESSION.json and the cells line of
session_provenance.txt. A list of this repository (matrices/...) is named by its path. Any other list is a file that no
other checkout has: one the job made for a night (logs/dashboard-job/retake-...), or one somebody passed with --cells.
Its rows are copied beside the records as list.cells, without the comments; a list from outside the checkout is then
named by that copy, results/raw/<campaign>/list.cells, so a record never names a folder of the computer that ran it.
A reader opens the copy when there is one (ran).

A list can say of itself that its numbers are for nothing but the spread by chance, in a line of its own:

  # only for the spread: one version beside itself

A runner lays its list here as it starts, so the words go beside the records before the first one (SPREAD_ONLY.txt), whoever
started the run. Such a session is in no table: build_summary.py and the page leave it out like a comparison's (compare.json), and
the job writes it as not admitted, with these words. Its list has run all the same. count_moves.py alone reads its records.

  python3 scripts/list_copy.py lay <list> results/raw/<campaign>       lays the copy when the list needs one, prints the name
                                                                       (BENCH_LIST_LAID=1: a copy that is there stays as it is)
  python3 scripts/list_copy.py old [results/raw/<campaign> ...]        records from before: what would change (all, or these)
  python3 scripts/list_copy.py old --write [results/raw/<campaign> ...]   and the change; a list that has no row for one of
                                                                       the records was changed since: the record keeps its file name alone
  python3 scripts/list_copy.py old --list FILE results/raw/<campaign>  the rows from FILE, for a list that has moved
  python3 scripts/list_copy.py old --gone results/raw/<campaign> ...   no list any more: its file name alone, and no copy
Exit code of `old`: 1 while one of the records names a folder of a computer.
"""
import argparse
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COPY = "list.cells"
PROVENANCE = ("session_provenance.txt", os.path.join("app-path-android", "session_provenance.txt"))
SPREAD = "SPREAD_ONLY.txt"
SPREAD_LINE = re.compile(r"^#[ \t]*only for the spread:[ \t]*(\S.*?)[ \t]*$", re.M)
CELLS_LINE = re.compile(r"^(cells: |session start .* cells=)(.*?)( cooldown=\S+)?$")


def rows_of(path):
    """The rows of a list, without comments and empty lines."""
    with open(path, encoding="utf-8") as fh:
        return [row for row in (line.split("#", 1)[0].strip() for line in fh) if row]


def public_name(cells, root=ROOT):
    """matrices/... for a list of this repository, also when another checkout's file with the same rows was passed;
    None for any other list."""
    path = os.path.normpath(os.path.join(root, os.path.expanduser(cells)))
    inside = os.path.relpath(path, root)
    if inside.split(os.sep)[0] == "matrices":
        return inside
    other = re.search(r"/(matrices/[^/]+\.cells)$", path)
    if other and os.path.isfile(os.path.join(root, other.group(1))) and rows_of(path) == rows_of(os.path.join(root, other.group(1))):
        return other.group(1)
    return None


def spread_words(cells, root=ROOT):
    """Why the numbers of a list are only for the spread by chance, in its own words; "" for every other list."""
    try:
        with open(os.path.join(root, os.path.expanduser(cells)), encoding="utf-8") as fh:
            found = SPREAD_LINE.search(fh.read())
    except (OSError, UnicodeError):
        return ""
    return found[1] if found else ""


def lay(cells, folder, root=ROOT, more=False):
    """The name a record in `folder` (results/raw/<campaign>) gives the list `cells`, after its copy was laid there when
    it needs one. A copy that is there stays: the file may have changed since the sitting began. `more` (the runner, as it
    starts): rows the copy does not have yet are added, for a second run into the same campaign."""
    path, folder = os.path.normpath(os.path.join(root, os.path.expanduser(cells))), os.path.join(root, folder)
    inside = os.path.relpath(path, root)
    if words := spread_words(path, root):       # no warning for this one: without the file the run would be in the tables
        with open(os.path.join(folder, SPREAD), "w", encoding="utf-8") as fh:
            fh.write(words + "\n")
    try:
        name = public_name(cells, root)
        if name:
            return name
        copy = os.path.join(folder, COPY)
        have = rows_of(copy) if os.path.isfile(copy) else None
        if have is None or more:
            rows = (have or []) + [row for row in rows_of(path) if row not in (have or [])]
            if rows != have:
                with open(copy, "w", encoding="utf-8") as fh:
                    fh.write("".join(row + "\n" for row in rows))
    except (OSError, UnicodeError) as e:
        # the sitting is worth more than its list: it goes on, and the record gives the file's name alone
        print(f"WARN the list of this sitting was not copied beside its records: {type(e).__name__}", file=sys.stderr)
        return inside if not inside.startswith("..") else os.path.basename(path)
    if not inside.startswith(".."):
        return inside
    shown = os.path.relpath(copy, root)
    return shown if not shown.startswith("..") else COPY


def ran(cells, folder, root=ROOT):
    """The list that a record in `folder` ran, for a reader: the copy (its whole path) when there is one, else the name in
    the record."""
    copy = os.path.join(root, folder, COPY)
    return copy if os.path.isfile(copy) else cells


def same(one, other, root=ROOT):
    """Do two records name the same list? By the name; two copies, which are named by their folders, by the rows."""
    if one == other or not (one and other and os.path.basename(one) == os.path.basename(other) == COPY):
        return one == other
    try:
        return rows_of(os.path.join(root, one)) == rows_of(os.path.join(root, other))
    except (OSError, UnicodeError):
        return False


# ---------------------------------------------------------------- records from before

def on_this_computer(cells):
    """The path a record of before stands for: the account's name was replaced in it."""
    return os.path.expanduser(re.sub(r"^(?:/Users|/home)/USER(?=/)", "~", cells))


def renamed(text, cells, name):
    """session_provenance.txt with the new name where it names the list `cells`; None when it names a second list from
    outside the checkout, whose rows the copy would not have."""
    lines = text.split("\n")
    for i, m in enumerate(map(CELLS_LINE.match, lines)):
        if m and m.group(2).startswith(("/", "~")):
            if on_this_computer(m.group(2)) != on_this_computer(cells):
                return None
            lines[i] = f"{m.group(1)}{name}{m.group(3) or ''}"
    return "\n".join(lines)


def rows_expected(path, session):
    """How many rows of a list the device of a record was to run, as the job counts them (cells_expected)."""
    import dashboard_job as dj     # here, for the job imports this file
    return len(dj.cells_wanted(dj.load_cells(path), dj.PLATFORM_TOKEN.get(session.get("platform")), session.get("device_key")))


def without_a_row(path, session, folder, root):
    """The records of a folder (runtime, model, task) that a list has no row for; None when the folder has no records to compare with."""
    import dashboard_job as dj
    rel, plat = os.path.relpath(folder, root), dj.PLATFORM_TOKEN.get(session.get("platform"))
    rows = {(c.get("base_arm") or c["arm"], c["model_id"], c["task"]) for c in dj.load_cells(path) if c["platform"] == plat}
    ran_here = {(r["runtime"], r["model_id"], r["task"]) for r in dj.sitting_rows([rel]) if r["campaign"] == rel}
    return sorted(ran_here - rows) if ran_here else None


def old_record(folder, root, source=None, gone=False):
    """(what would change in a folder: [(file, new text)], one line that says it) or (None, why it stays as it is);
    ([], "") when nothing is to do."""
    with open(os.path.join(folder, "SESSION.json"), encoding="utf-8") as fh:
        text = fh.read()
    session = json.loads(text)
    cells = session.get("cells") if isinstance(session, dict) else None
    if not isinstance(cells, str) or not cells or cells.startswith("matrices/") or os.path.isfile(os.path.join(folder, COPY)):
        return [], ""
    path, outside = os.path.join(root, source or on_this_computer(cells)), cells.startswith(("/", "~"))
    if gone and outside and not os.path.isfile(path):
        name, changes, why = os.path.basename(cells), [], ""
    elif not os.path.isfile(path):
        return None if outside else [], f"its list is not on this computer: {cells}"
    else:
        try:
            mine, expected = rows_expected(path, session), session.get("cells_expected")
        except ValueError as e:
            return None if outside else [], f"its list cannot be read ({e}): {cells}"
        if not source and expected is not None and mine != expected:
            return None if outside else [], f"its list has {mine} rows for this device now and the sitting had {expected}: {cells}"
        other = without_a_row(path, session, folder, root)
        if other is None or other:      # the list was changed since: it is not what ran
            why = "no records to compare the list with" if other is None else f"the list has no row for {len(other)} of its records ({' '.join(other[0])})"
            if source or not outside:
                return None if outside else [], f"{why}: {source or cells}"
            name, changes = os.path.basename(cells), []
        else:
            name, why = public_name(path, root), ""
            changes = [] if name else [(COPY, "".join(row + "\n" for row in rows_of(path)))]
    if outside:
        name = name or os.path.relpath(os.path.join(folder, COPY), root)
        there = re.compile(r'("cells":\s*)' + re.escape(json.dumps(cells, ensure_ascii=False)))
        new, times = there.subn(lambda m: m.group(1) + json.dumps(name), text)
        if times != 1:
            return None, f"SESSION.json names its list {times} times"
        changes.append(("SESSION.json", new))
        for rel in PROVENANCE:
            if os.path.isfile(os.path.join(folder, rel)):
                with open(os.path.join(folder, rel), encoding="utf-8", newline="") as fh:
                    before = fh.read()
                after = renamed(before, cells, name)
                if after is None:
                    return None, f"{rel} names a second list"
                if after != before:
                    changes.append((rel, after))
    return changes, f"{why + ', so no copy of it: ' if why else ''}{cells}{' -> ' + name if outside else ''} ({', '.join(rel for rel, _ in changes)})"


def old(folders, root, write, source, gone):
    """The records of before, one line each. Exit code: 1 when one of them still names a folder of a computer."""
    left = changed = 0
    for folder in folders or sorted(os.path.dirname(f) for f in glob.glob(os.path.join(root, "results", "raw", "*", "SESSION.json"))):
        folder = os.path.join(root, folder)
        changes, words = old_record(folder, root, source, gone)
        if changes is None:
            left += 1
            print(f"LEFT     {os.path.basename(folder)}: {words}")
        elif changes:
            changed += 1
            print(f"{'CHANGED ' if write else 'WOULD BE'} {os.path.basename(folder)}: {words}")
            for rel, text in changes if write else []:
                with open(os.path.join(folder, rel), "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
        elif words:
            print(f"NO COPY  {os.path.basename(folder)}: {words}")
    print(f"{changed} {'changed' if write else 'to change'}, {left} left as they are")
    return 1 if left else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="what", required=True)
    one = sub.add_parser("lay")
    one.add_argument("cells")
    one.add_argument("folder")
    many = sub.add_parser("old")
    many.add_argument("--write", action="store_true")
    many.add_argument("--list", metavar="FILE")
    many.add_argument("--gone", action="store_true")
    many.add_argument("folders", nargs="*")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    if args.what == "lay":
        here = os.path.abspath(args.cells)
        print(lay(here if os.path.isfile(here) else args.cells, os.path.abspath(args.folder), root, more=os.environ.get("BENCH_LIST_LAID") != "1"))
        return 0
    if args.list and len(args.folders) != 1:
        ap.error("--list is the list of one record: name its folder")
    if args.gone and not args.folders:
        ap.error("--gone is for the records you name")
    return old([os.path.abspath(f) for f in args.folders], root, args.write, args.list and os.path.abspath(args.list), args.gone)


if __name__ == "__main__":
    sys.exit(main())

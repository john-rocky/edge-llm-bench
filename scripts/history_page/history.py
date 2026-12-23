#!/usr/bin/env python3
"""One page and one short text from a results folder: the newest numbers, their history, and what changed.

  ./bench page   [--results DIR] [--out FILE] [--include FILE] [--subject NAME]
  ./bench digest [--results DIR] [--out DIR] [--link URL] [--next WHEN] [--subject NAME] [--print]

DIR is a results folder (default: this checkout's results/); only DIR/raw is read. Python 3.9 or newer, no network.

page    writes one HTML file that needs no other file: DIR/page/index.html. --include puts an HTML fragment from
        another tool at its end.
digest  writes DIR/page/digest.txt (at most five lines for a chat, one line when nothing changed) and
        DIR/page/changes.json (the changed cells for a program). Three more things are to be said now, as "said" has them, and
        have "tell": true, as the whole file then has: under "open" a fall that only a second night can decide, under "still" one
        that a second night confirms, under "back" what an earlier run said and this one does not show any more. "recovered" is
        there where a number fell again: the day on which the fall before this one was over. "cell" is the row of the list that made
        the newer number.
--subject NAME, a runtime (for example litert-lm): both are told from its side, how it stands against the others and what
        changed for it. Without it they take no side: which runtime is the fastest, and what changed for each.
For this checkout's own results/ the files go to .dashboard/history/, which git ignores: generated pages
are not committed here.

Exit code: 0 = written (digest: nothing changed), 10 = digest found a changed number, 2 = the folder cannot be read.
Standard output never carries a speed, so both commands may run where the log is public. digest --print shows the text
on a terminal; it is ignored where CI is set.
"""
import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

CHANGED = 10


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    page = sub.add_parser("page", help="one HTML file: the newest numbers, their history, what changed")
    page.add_argument("--out", metavar="FILE", help="default: DIR/page/index.html")
    page.add_argument("--include", metavar="FILE", help="an HTML fragment to show at the end of the page")
    text = sub.add_parser("digest", help="at most five lines for a chat, and changes.json")
    text.add_argument("--out", metavar="DIR", help="default: DIR/page")
    text.add_argument("--link", default="", metavar="URL", help="the address of the page, put into the text")
    text.add_argument("--print", action="store_true", dest="show", help="show the text on this terminal")
    for one in (page, text):
        one.add_argument("--next", metavar="WHEN", type=moment, help="when the next session is, a day or a time with its zone "
                         "(2026-12-30, 2026-12-30T09:05Z): told beside what waits for a second night; without it, none is planned")
        one.add_argument("--results", metavar="DIR", help="a results folder (default: this checkout's results/)")
        one.add_argument("--subject", metavar="NAME", help="tell it from the side of one runtime, for example litert-lm")
    args = parser.parse_args(argv)

    import names
    import news
    import records
    from bench_common import GET_ALL_RECORDS, atomic_write, left_out_records
    own = os.path.join(records.ROOT, "results")
    results = os.path.abspath(args.results or own)
    mine = os.path.realpath(results) == os.path.realpath(own)
    if mine and not os.path.isdir(os.path.join(results, "raw")) and left_out_records(records.ROOT):
        return stop(f"this clone leaves out the records in results/raw, which ./bench {args.command} reads: {GET_ALL_RECORDS}. "
                    "For a results folder of your own, add --results <folder>")
    if not os.path.isdir(results):
        return stop(f"there is no folder {results}")
    if not os.path.isdir(os.path.join(results, "raw")):
        return stop(f"{results} has no raw/ folder. Give the folder that holds raw/, the one a bench run writes")
    if mine and left_out_records(records.ROOT):
        print(f"bench: this clone leaves out records of results/raw; ./bench {args.command} reads only those that are on the disk. "
              f"For all of them: {GET_ALL_RECORDS}.", file=sys.stderr)
    subject = names.runtime_named(args.subject) if args.subject else None
    if args.subject and not subject:
        return stop(f"--subject {args.subject}: give one of {', '.join(name for _, name in names.RUNTIMES)}")
    target = os.path.join(records.ROOT, ".dashboard", "history") if mine else os.path.join(results, "page")
    data = news.compute(records.read(results), subject, args.next or "")
    if args.command == "page":
        return write_page(args, data, target, atomic_write)
    return write_digest(args, data, target, atomic_write)


def moment(text):
    """A day, or a time with its zone, as it was given; anything else ends the command."""
    at = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if "T" in text and at.tzinfo is None:
        raise ValueError(text)
    return text


def stop(reason):
    print(f"bench: {reason}.", file=sys.stderr)
    return 2


def write_page(args, data, target, atomic_write):
    from page import render
    extra = ""
    if args.include:
        try:
            with open(args.include, encoding="utf-8") as fh:
                extra = fh.read()
        except (OSError, UnicodeDecodeError) as error:
            return stop(f"--include {args.include} cannot be read ({error.__class__.__name__})")
    out = os.path.abspath(args.out) if args.out else os.path.join(target, "index.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    write(out, render(data, extra), atomic_write)
    print(f"wrote {out} ({summary(data)})")
    return 0


def write_digest(args, data, target, atomic_write):
    import digest
    out = os.path.abspath(args.out) if args.out else target
    os.makedirs(out, exist_ok=True)
    text, found = digest.text(data, args.link), digest.changes(data)
    for name, content in (("digest.txt", text), ("changes.json", json.dumps(found, indent=1, ensure_ascii=False) + "\n")):
        write(os.path.join(out, name), content, atomic_write)
    count = len(found["cells"])
    print(f"{count or 'no'} changed cell{'' if count == 1 else 's'}; wrote {out}/digest.txt and changes.json ({summary(data)})")
    if args.show:
        print("not shown: this log may be public" if os.environ.get("CI") else "\n" + text, end="" if not os.environ.get("CI") else "\n")
    return CHANGED if found["changed"] else 0


def write(path, content, atomic_write):
    """One whole file, readable by whoever may read a new file here (atomic_write's own is the owner's only)."""
    with atomic_write(path, encoding="utf-8") as fh:
        fh.write(content)
    mask = os.umask(0)
    os.umask(mask)
    os.chmod(path, 0o666 & ~mask)


def summary(data):
    from words import plural
    folder = data["folder"]
    parts = [plural(len(folder.rows), "run"), plural(len({line["device"] for line in data["lines"]}), "device")]
    if folder.unusable:
        parts.append(f"{plural(len(folder.unusable), 'file')} without a usable number left out")
    if folder.broken:
        parts.append(f"{plural(len(folder.broken), 'unreadable file')} left out")
    return ", ".join(parts)


if __name__ == "__main__":
    sys.exit(main())

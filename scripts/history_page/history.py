#!/usr/bin/env python3
"""One page and one short text from a results folder: the newest numbers, their history, and what changed.

  ./bench page   [--results DIR] [--out FILE] [--include FILE] [--subject NAME]
  ./bench digest [--results DIR] [--out DIR] [--link URL] [--changes FILE] [--next WHEN] [--subject NAME] [--falls FILE] [--print]
                 [--run FOLDER ... [--baseline engine:VERSION|campaign:PART [--version VERSION] [--cells FILE]]]

DIR is a results folder (default: this checkout's results/); only DIR/raw is read. Python 3.9 or newer, no network.
A clone that leaves this checkout's results/raw out (the README's) gives its page too: those runs come from
results/summary/device-runs.csv, and the page and the last line say what is missing then.

page    writes one HTML file that needs no other file: DIR/page/index.html. --include puts an HTML fragment from
        another tool at its end. For this checkout's own results/ its first lines on the terminal say how LiteRT-LM (or --subject) stands
        in the rows of the first screen (methodology/first-screen.tsv); first_screen.py counts them.
digest  writes DIR/page/digest.txt (at most five lines for a chat, one line when nothing changed; for this checkout's own results one
        more where the weekly job runs two versions side by side, or has found one of them slower) and
        DIR/page/changes.json (the changed cells for a program). Three more things are to be said now, as "said" has them, and
        have "tell": true, as the whole file then has: under "open" a fall, or a large move of any runtime, that only a second
        session can decide, under "still" a fall that a second one confirms, under "back" what an earlier run said and this one
        does not show any more. "recovered" is there where a number fell again: the day on which it was back after the fall before
        this one. "cell" is the row of the list that made the newer number. "not_counted" has the pairs of the last run, of two
        versions side by side, that say nothing about a change, each with the reason.
        Under a change that is called slower stands the command that searches for the release, library or commit behind it
        (docs/engine-bisect-guide.md), and at the end of the output too. --changes: how it names changes.json, for a reader who has it elsewhere.
--falls FILE  writes the losses that only a session with both versions can settle, of every row, as a list for the program that plans that
        session. An empty list says that there is none; without the file nobody has looked.
--subject NAME, a runtime (for example litert-lm): both are told from its side, how it stands against the others and what
        changed for it. Without it they take no side: which runtime is the fastest, and what changed for each.
--run FOLDER, a folder of DIR/raw: the text is about this run (default: about every folder of the last week); repeat it for more.
        It says what the run said when it was made, however many came after it: the text and the changes that ./bench cloud-week left in
        the folder. Where there are none, or with --link, --next, --next-of or another --subject, they are made from the records up to this run.
--baseline, with --run and --subject: the older version to compare with. ./bench regress gives both after it has measured. Below the
        text stand then the rows in which the new version failed (exit code 1) and the time to the first token of each row, on
        which no rule decides. --version: the version that the run was made for; without a record of it the exit code is 1 too.
        --cells: the list that was measured, so that a row without any record is seen. What was measured later is left out.
A command that takes longer says every few seconds, on standard error, how far it is. The runs of ./bench compare are in neither:
they have a report of their own, ./bench compare --report FOLDER.
For this checkout's own results/ the files go to .dashboard/history/, which git ignores: generated pages
are not committed here.

Exit code: 0 = written (digest: no change is certain), 10 = digest found a changed number, 2 = the folder cannot be read,
or holds only what ./bench compare wrote.
With --baseline, 10 also stands for a fall that an earlier run told already and this one shows again, and 1 = the new version gave no
number in a row, had runs that ended with an error, or failed the text check.
Standard output never carries a speed, so both commands may run where the log is public. digest --print shows the text
on a terminal; it is ignored where CI is set.
"""
import argparse
import datetime
import json
import os
import shlex
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from exit_codes import CHANGED, DONE, NO_ANSWER, TROUBLE as FAILED  # noqa: E402


class Progress:
    """Says on standard error every few seconds how far a command is, so that a long one never looks stuck. A short one says nothing."""
    FIRST, NEXT = 2, 5     # seconds

    def __init__(self):
        self.words, self.began, self.out, self.over = "begun", time.monotonic(), sys.stderr, threading.Event()
        self.thread = threading.Thread(target=self._tell, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.say

    def __exit__(self, *_):
        self.over.set()
        self.thread.join()

    def say(self, words):
        self.words = words

    def _tell(self):
        wait = self.FIRST
        while not self.over.wait(wait):
            print(f"bench: {self.words} ({time.monotonic() - self.began:.0f} s)", file=self.out, flush=True)
            wait = self.NEXT


def main(argv=None, *, helper_rows=None):
    parser = argparse.ArgumentParser(prog="bench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    page = sub.add_parser("page", help="one HTML file: the newest numbers, their history, what changed")
    page.add_argument("--out", metavar="FILE", help="default: DIR/page/index.html; without --results, .dashboard/history/index.html in this checkout")
    page.add_argument("--include", metavar="FILE", help="an HTML fragment to show at the end of the page")
    text = sub.add_parser("digest", help="at most five lines for a chat, and changes.json")
    text.add_argument("--out", metavar="DIR", help="default: DIR/page")
    text.add_argument("--link", default="", metavar="URL", help="the address of the page, put into the text")
    text.add_argument("--changes", default="", metavar="FILE", help="how the text names changes.json in a command, a path or a gs:// address "
                                                                    "(default: the file that this writes)")
    text.add_argument("--run", metavar="FOLDER", action="append", default=[], help="tell of this folder of DIR/raw, not of every one of the last "
                                                                                 "week; repeat it for more folders")
    text.add_argument("--baseline", metavar="SELECTOR", help="with --run and --subject: the older version, engine:<version> or campaign:<part of a "
                                                             "folder name>; default: the version directly before")
    text.add_argument("--version", metavar="VERSION", default="", help="with --baseline: the version that this run was made for")
    text.add_argument("--cells", metavar="FILE", default="", help="with --baseline: the list that this run measured; a row of it without a record is told")
    text.add_argument("--falls", metavar="FILE", help="write the losses that a session with both versions has to settle")
    text.add_argument("--print", action="store_true", dest="show", help="show the text on this terminal")
    for one in (page, text):
        one.add_argument("--next", metavar="WHEN", type=moment, help="when the next session is, a day or a time with its zone "
                         "(YYYY-MM-DD or YYYY-MM-DDThh:mmZ). Shown with pending comparisons. Omit if none is planned")
        one.add_argument("--next-of", metavar="SITTING=WHEN", type=sitting_moment, action="append", default=[], help="the same for the numbers "
                         "of one session, a folder of raw/, where its next session is another one; an empty WHEN: none is planned for it")
        one.add_argument("--results", metavar="DIR", help="a results folder (default: this checkout's results/)")
        one.add_argument("--subject", metavar="NAME", help="tell it from the side of one runtime, for example litert-lm")
    args = parser.parse_args(argv)

    import names
    import records
    from bench_common import GET_ALL_RECORDS, atomic_write, get_records, left_out_records
    own = os.path.join(records.ROOT, "results")
    results = os.path.abspath(args.results or own)
    mine = os.path.realpath(results) == os.path.realpath(own)
    left_out = left_out_records(records.ROOT) if mine else set()
    if not left_out and not os.path.isdir(results):
        return stop(f"there is no folder {results}")
    if compared := records.only_comparisons(results):
        return stop(own_report(compared, results, args.command)
                    + (f". This clone leaves out the stored records: {GET_ALL_RECORDS}" if left_out else ""))
    if not left_out and not os.path.isdir(os.path.join(results, "raw")):
        return stop(f"{results} has no raw/ folder. Give the folder that holds raw/, the one a bench run writes")
    subject = names.runtime_named(args.subject) if args.subject else None
    if args.subject and not subject:
        return stop(f"--subject {args.subject}: give one of {', '.join(name for _, name in names.RUNTIMES)}")
    target = os.path.join(records.ROOT, ".dashboard", "history") if mine else os.path.join(results, "page")
    if args.command == "page":
        args.mine, args.helper_rows = mine, helper_rows
        with Progress() as say:
            return tell(args, results, subject, target, left_out, mine, atomic_write, say)
    for name in args.run:       # the summary does not say which rows of a run failed, so its own records have to be here
        away = [path for path in left_out if path.startswith(f"results/raw/{name}/")]
        if away:
            return stop(f"--run {name}: this clone leaves out its records: {get_records(away)}")
    away = [name for name in args.run if not os.path.isdir(os.path.join(results, "raw", name))]
    if away and (not args.cells or away == args.run):       # with the list, a device that left nothing is told by its rows
        return stop(f"--run {away[0]}: {results}/raw has no folder of that name")
    if args.baseline and not (args.run and subject):
        return stop("--baseline needs --run and --subject")
    try:
        with Progress() as say:
            return tell(args, results, subject, target, left_out, mine, atomic_write, say)
    except Exception:  # noqa: BLE001 - its traceback would end with 1, which says that the new version failed
        if not args.baseline:
            raise
        traceback.print_exc()
        return stop("the comparison itself broke, and says nothing about the new version")


def tell(args, results, subject, target, left_out, mine, atomic_write, say):
    """Reads the folder, and writes its page or its digest. With --baseline: the digest of one run against the version that it names, with
    the records as they stood then."""
    import news
    import records
    from bench_common import GET_ALL_RECORDS
    folder, short = records.read(results, say), ""
    if left_out:
        taken = records.add_from_summary(folder, left_out)
        if taken is None and not folder.rows:
            return stop(f"this clone leaves results/raw out, and no summary here says which sessions count: {GET_ALL_RECORDS}. "
                        "For a results folder of your own, add --results <folder>")
        if taken is None:
            print(f"bench: this clone leaves out records of results/raw; ./bench {args.command} reads only those that are on the disk. "
                  f"For all of them: {GET_ALL_RECORDS}.", file=sys.stderr)
        short = "" if taken is None else (f"{taken:,} of the runs come from results/summary/device-runs.csv, for their records are not in this clone. No run is missing. "
                 "In this clone missing are the commands that were run, the labels of builds, what a run's record alone says of the file it opened, "
                 "without which some counts of right answers are not shown, which rows failed or were skipped in a session and why, and the "
                 "whole replies and the second clock of a run, so no ranking here knows whether a reply went round in circles or whether the "
                 "two clocks agree. "
                 "`git sparse-checkout disable` brings them (about 1 GB).")
        folder.note = " ".join(filter(None, (folder.note, short)))
    gaps = None     # why a place is empty; it reads the summary, which a small clone may leave out too
    if mine and os.path.isfile(os.path.join(results, "summary", "device-runs.csv")):
        from gaps import Gaps
        gaps = Gaps(records.ROOT, datetime.date.today())
        folder.devices = [{"device_identifier": dev["identifier"], "device_display": dev.get("display")} for dev in gaps.lists.devices.values()]
    run = set(args.run) if args.command == "digest" else set()
    if run and args.baseline:
        args.older, why = news.older_version(folder, run, subject, args.baseline)
        if why:
            return stop(why)
        news.as_it_stood(folder, run, subject, args.older, args.cells)
    elif run:
        news.up_to(folder, run)
    said = None if args.command == "page" or args.baseline or args.link or args.next or args.next_of else as_it_said(results, args.run, subject)
    say(f"read {len(folder.rows):,} runs, now each version against the ones before")
    data = {**news.compute(folder, said[1]["subject"] if said else subject, args.next or "", run, dict(args.next_of)), "gaps": gaps}
    if args.command == "page":
        if args.helper_rows is not None:
            # For ./bench helpers even the ordinary --plain runs of the two older questions belong beside the pairs.
            data["helper_rows"] = args.helper_rows
            for key, rows in data["tables"].items():
                data["pairs"].setdefault(key, []).extend(rows)
            data["tables"] = {}
        code = write_page(args, data, target, atomic_write, say)
    else:
        code = write_digest(args, data, target, atomic_write, said, side_by_side(records.ROOT) if mine and not run else "")
    if short and code != 2:
        print(short.replace("`", ""))
    return code


def side_by_side(root):
    """One line about the pairs of versions that the weekly job of this checkout has lined up or has judged, "" when there is none."""
    path = os.path.join(root, "logs", "dashboard-job", "retakes.json")
    if not os.path.exists(path):
        return ""
    import regression_watch as watch
    try:
        pairs = watch.open_pairs(watch.load_state(os.path.dirname(path), watch.RETAKES), root)
    except (watch.Config, KeyError, TypeError, ValueError) as error:
        return f"What runs side by side next is not known: {path} cannot be read ({error.__class__.__name__}).\n"
    if not pairs:
        return ""
    more = f" {len(pairs) - 1} more: ./bench night-report --print-only" if len(pairs) > 1 else ""
    return f"{pairs[0]['words']}." + (f" Next: {pairs[0]['command']} ({pairs[0]['then']})." if pairs[0]["command"] else "") + more + "\n"


def as_it_said(results, run, subject):
    """(the short text, the changes) as a weekly run left them in each of the folders `run` when it had measured them. None where a folder
    has none, where they are of different runs, or where they were told from another side than `subject`."""
    kept = set()
    try:
        for name in run:
            with open(os.path.join(results, "raw", name, "digest.txt"), encoding="utf-8") as text, \
                    open(os.path.join(results, "raw", name, "changes.json"), encoding="utf-8") as found:
                kept.add((text.read(), found.read()))
        (text, found), = kept
        found = json.loads(found)
        fits = (found["schema"] == "bench-changes.v1" and set(run) <= set(found["sittings"]) and subject in (None, found["subject"])
                and text.endswith("\n"))      # else a full disk cut it
    except (OSError, ValueError, TypeError, LookupError):
        return None
    return (text, found) if fits else None


def own_report(folders, results, command):
    """Where the runs of ./bench compare are told, for somebody who gave their folder to a command that takes none of them."""
    from build_summary import iter_device_records
    from words import listing, plural
    count = sum(1 for _ in iter_device_records(raw_dirs=folders))
    if not count:
        return f"{results} is from ./bench compare and holds no record. ./bench {command} takes only the runs of a list"
    where = [results] if len(folders) == 1 else folders
    return (f"{results} holds {plural(count, 'record')} of ./bench compare. What they say: "
            f"{listing(f'`./bench compare --report {shlex.quote(folder)}`' for folder in where)}. ./bench {command} takes only the runs of a list")


def moment(text):
    """A day, or a time with its zone, as it was given; anything else ends the command."""
    at = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if "T" in text and at.tzinfo is None:
        raise ValueError(text)
    return text


def sitting_moment(text):
    """'SITTING=WHEN' -> (the sitting, the moment or "")."""
    sitting, given, at = text.partition("=")
    if not (sitting and given):
        raise ValueError(text)
    return sitting, at and moment(at)


def stop(reason):
    print(f"bench: {reason}.", file=sys.stderr)
    return NO_ANSWER


def write_page(args, data, target, atomic_write, say):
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
    if args.mine:
        import first_screen
        print("\n".join(first_screen.lines(data)), flush=True)      # nobody has to wait for the page to read them
    say("writing the page")
    write(out, render(data, extra), atomic_write)
    if "helper_rows" not in data:
        print(f"wrote {out} ({summary(data)})")
    return DONE


def exit_code(found):
    """What digest ends with, from its changes.json."""
    return FAILED if found.get("failed") else CHANGED if found["changed"] else DONE


def counted(found):
    """The start of digest's own line: how many cells changed."""
    n = len(found["cells"])
    return f"{n or 'no'} changed cell{'' if n == 1 else 's'}"


def write_digest(args, data, target, atomic_write, said=None, last=""):
    """said: the text and the changes that are there already (as_it_said); None = they are made from `data`."""
    import digest
    from engine_bisect_lib.digest_falls import typed
    out = os.path.abspath(args.out) if args.out else target
    os.makedirs(out, exist_ok=True)
    at = args.changes or typed(os.path.join(out, "changes.json"))
    text, found = said or (digest.text(data, args.link, at) + last, digest.changes(data))
    if args.baseline:
        below, more = digest.against(data, args.older, args.version)
        text, found = text + below, {**found, **more}
    for name, content in (("digest.txt", text), ("changes.json", json.dumps(found, indent=1, ensure_ascii=False) + "\n")):
        write(os.path.join(out, name), content, atomic_write)
    if args.falls:
        write(os.path.abspath(args.falls), json.dumps(digest.falls(data), indent=1, ensure_ascii=False) + "\n", atomic_write)
    print(f"{counted(found)}; wrote {out}/digest.txt and changes.json "
          f"({summary(data)}{'; in the words that this run left' if said else ''})")
    # words that a run left keep the command they had; an older run's have none
    step = next((line for line in text.splitlines() if "./bench bisect " in line), "") if said else digest.step_line(data, at, still=True)
    if step and not os.environ.get("CI") and not (args.show and step in text):
        print(step)
    if args.show:
        print("not shown: this log may be public" if os.environ.get("CI") else "\n" + text + digest.next_steps(data, at if step or not said else ""), end="" if not os.environ.get("CI") else "\n")
    return exit_code(found)


def write(path, content, atomic_write):
    """One whole file, readable by whoever may read a new file here (atomic_write's own is the owner's only)."""
    with atomic_write(path, encoding="utf-8") as fh:
        fh.write(content)
    mask = os.umask(0)
    os.umask(mask)
    os.chmod(path, 0o666 & ~mask)


def summary(data):
    from records import is_comparison, ynnpack_rounds
    from news import unknown_files
    from words import plural
    folder = data["folder"]
    parts = [plural(len(folder.rows), "run"), plural(len({line["device"] for line in data["lines"]}), "device")]
    if data["lines"] and (unknown := unknown_files(data))[0]:
        parts.append(f"{plural(unknown[0], 'model file')} that nobody can name, {plural(unknown[1], 'comparison')} not made for that reason")
    if folder.unusable:
        parts.append(f"{plural(len(folder.unusable), 'file')} without a usable number left out")
    if folder.broken:
        parts.append(f"{plural(len(folder.broken), 'unreadable file')} left out")
    if os.path.isdir(folder.raw) and (compared := sum(is_comparison(os.path.join(folder.raw, name)) for name in set(os.listdir(folder.raw)) - ynnpack_rounds(folder.raw))):
        parts.append(f"{plural(compared, 'folder')} of ./bench compare left out: see ./bench compare --report")
    return ", ".join(parts)


if __name__ == "__main__":
    sys.exit(main())

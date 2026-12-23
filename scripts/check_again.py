#!/usr/bin/env python3
"""Which lines of methodology/fastest-forms.tsv have to be checked again, and why? Nothing is kept: each start holds every line
against the makers' releases, files and guides of now, so a line comes back by itself when something new is out.

  python3 scripts/check_again.py                  # the count, and one paragraph for each thing that came out
  python3 scripts/check_again.py --json FILE      # the same for a program
  python3 scripts/check_again.py --take ID        # a person has read the changed guide ID: write its state of now into the list of sources

A line is to be checked again when
  release   a newer release of its runtime is out (a place of its column `watch`; scripts/release_watch.py)
  commit    the maker changed the code behind it on main without a release (a place with @main)
  file      a model file of its Hub repository is new or was changed, also under the same name; or the daily reading of the model list left
            out a file of that repository (left_out in scripts/newest_files.py)
  guide     the passage of a maker's guide or script that a setting of ours comes from reads differently now
            (methodology/setting-sources.tsv)
  age       nobody has looked at it for more than DAYS days
An entry goes when somebody has looked: the line's `checked_on` is a later day, or the same day and the line itself names the new
version or file. A guide's entry goes with --take.

methodology/setting-sources.tsv, one line for each setting of ours that a maker names: id; for = the lines it belongs to, as
"platform processor runtime", several joined by "; ", * for any; setting and value = what we set; ours = where that stands in this
repository; url = the page as it was read, on GitHub at its commit; part = "whole", "# a heading" of a Markdown page (that
section), or "lines: a regular expression" (the lines that match); sha256 of that part; read_on.

Exit codes: 0 everything was looked at (lines to check again or not); 2 something could not be, and it is named.
"""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastest_forms  # noqa: E402
import release_watch as watch  # noqa: E402

ROOT = watch.ROOT
DAYS = 7
SOURCES = os.path.join("methodology", "setting-sources.tsv")
SOURCE_COLUMNS = ("id", "for", "setting", "value", "ours", "url", "part", "sha256", "read_on")
BLOB = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/blob/([0-9a-f]{40})/([^#\s]+)")
# day: "YYYY-MM-DD", when it came out (age: the day of the last look; guide: the day it was read); place: as in the line's `watch`,
# "guide:<id>" for a source, "-" for age; what: the version, the commit, the file; words: one sentence; next: what to do
Due = collections.namedtuple("Due", "day place what kind words next")
NAME_OF = {place: w.name for w in watch.WATCHED for place in w.places}
RELEASE_OF = {"mlx-swift": "mlx-swift-lm"}      # whose release the column `release` holds, where that is not the runtime itself
A_TRIAL = "is it a faster form? A trial beside the present one"
STALE = 2       # a daily reading of the model list older than so many days is none
# due: {id: [Due]}; loose: [Due] of files that no line names; unknown: [what could not be looked at]
Report = collections.namedtuple("Report", "lines due loose unknown")


def sources(root=ROOT):
    """The lines of SOURCES as dicts, [] in a checkout without the file; ValueError when one is not whole."""
    path = os.path.join(root, SOURCES)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.reader((x for x in fh if not x.startswith("#")), delimiter="\t", quoting=csv.QUOTE_NONE))
    out = [dict(zip(SOURCE_COLUMNS, row)) for row in rows[1:]]
    if not rows or tuple(rows[0]) != SOURCE_COLUMNS or any(len(row) != len(SOURCE_COLUMNS) or not all(row) for row in rows):
        raise ValueError(f"{SOURCES}: nine columns, {', '.join(SOURCE_COLUMNS)}, and a word in each")
    for x in out:
        datetime.date.fromisoformat(x["read_on"])
        if "github.com/" in x["url"] and not BLOB.fullmatch(x["url"]):
            raise ValueError(f"{SOURCES}: {x['id']}: a page on GitHub is named at the commit it was read at, .../blob/<40 digits>/<path>")
        if not re.fullmatch(r"whole|#+ .+|lines: .+", x["part"]) or any(len(place.split(" ")) != 3 for place in x["for"].split("; ")):
            raise ValueError(f"{SOURCES}: {x['id']}: part or for is not in its form")
    if len({x["id"] for x in out}) != len(out):
        raise ValueError(f"{SOURCES}: an id stands twice")
    return out


def passage(text, part):
    """The part of a page that a setting comes from; None when the page has no such part."""
    lines = [line.rstrip() for line in text.splitlines()]
    if part == "whole":
        return "\n".join(lines)
    if part.startswith("lines: "):
        return "\n".join(line for line in lines if re.search(part[len("lines: "):], line)) or None
    if part not in lines:
        return None
    level, out, code = len(part) - len(part.lstrip("#")), [part], False
    for line in lines[lines.index(part) + 1:]:
        code ^= line.lstrip().startswith("```")       # a "# comment" in a block of code is no heading
        if not code and re.match(rf"#{{1,{level}}} ", line):
            break
        out.append(line)
    return "\n".join(out).rstrip()


def page_now(x):
    """The passage of a source as its page reads now, on GitHub on the default branch -> (sha256, text), (None, None) when it is gone."""
    at = BLOB.fullmatch(x["url"])
    url = f"https://raw.githubusercontent.com/{at[1]}/HEAD/{at[3]}" if at else x["url"].partition("#")[0]
    text = passage(watch.said_by(["curl", "-fsSL", url], f"the source {x['id']} ({url})"), x["part"])
    return (hashlib.sha256(text.encode()).hexdigest(), text) if text else (None, None)


def fits(x, line):
    """Does a source belong to a line of the table?"""
    place = fastest_forms.place_of(line)      # (platform, processor, runtime)
    return any(all(want in ("*", have) for want, have in zip(one.split(" "), place)) for one in x["for"].split("; "))


def guides(root=ROOT):
    """[(source, Due)] for every source whose passage reads differently now, and [why] for each that could not be read."""
    out, unknown, rows = [], [], sources(root)
    with ThreadPoolExecutor(8) as pool:
        for x, answer in [(x, pool.submit(page_now, x)) for x in rows]:
            try:
                now = answer.result()[0]
            except watch.NotRead as e:
                unknown.append(str(e))
                continue
            if now != x["sha256"]:
                words = (f"the maker's words behind our setting \"{x['setting']}: {x['value']}\" "
                         + ("changed" if now else "are gone from the page") + f" since {x['read_on']}")
                out.append((x, Due(x["read_on"], f"guide:{x['id']}", "read", "guide", words,
                                   f"read {x['url']} beside the page of now; is {x['value']} still what the maker names ({x['ours']})? "
                                   f"Then: python3 scripts/check_again.py --take {x['id']}")))
    return out, unknown


def left_out():
    """What the last daily reading of the model list left out: {"read_on": "2026-12-24", "files": [{"ref": "ORG/REPO/FILE", "day",
    "reason", ...}], "not_read": [what it did not get to]}; None where no reading says it."""
    try:
        import newest_files
        return newest_files.left_out()
    except (ImportError, AttributeError):
        return None


def names(line, what, kind="release"):
    """Does a line of the table itself name a version, a commit or a file? Then somebody has looked at it."""
    columns = "release", "form", "found", "source", "tried_release", "tried_threads", "tried_flags", "tried_file"
    text = " ".join(str(line.get(c) or "") for c in columns)
    if kind == "commit":
        return what[:7] in text
    return bool(re.search(rf"(?<![\w.])v?{re.escape(what.removeprefix('v'))}(?!\w|\.\d)", text))


def unseen(line, day, what, kind):
    """Is a thing that came out on `day` still to be looked at for this line?"""
    checked = line["checked_on"].isoformat()
    return day > checked or day == checked and not names(line, what, kind)


def of_watch(line, found):
    """[Due] of one line of the table from {name: Found}, what release_watch.look() says of the places in its column `watch`."""
    out = []
    for place in line["watch"]:
        f = found.get(NAME_OF.get(place, place))
        if f is None or not f.newest:
            continue        # look() has said why
        if place.startswith("hub:"):
            out += [Due(day, place, path, "file", f"{path} in {place[4:]} is new or was changed on {day}", A_TRIAL)
                    for path, day in (text.rsplit(" ", 1) for text in f.news) if unseen(line, day, path, "file")]
        elif place.endswith("@main"):
            out += [Due(day, place, sha, "commit", f"{sha} of {day} on main: {title}", f.action)
                    for sha, day, title in (text.split(" ", 2) for text in f.news) if unseen(line, day, sha, "commit")]
        elif f.day and unseen(line, f.day, f.newest, "release"):
            mine = fastest_forms.numbers(line["release"]) if f.name == RELEASE_OF.get(line["runtime"], line["runtime"]) else None
            if mine is None or fastest_forms.older(line["release"].partition("=")[0], f.newest):
                out.append(Due(f.day, place, f.newest, "release", f"{f.name} {f.newest} is out since {f.day}", f.action))
    return list({(d.kind, d.words): d for d in reversed(out)}.values())[::-1]      # two places of one runtime are one release


def look(root=ROOT, today=None, found=None, left=None):
    """Everything -> Report. `left`: left_out(); `found`: release_watch.look(), asked here where it is None. A thing that cannot be read is
    named in `unknown` and never counts as nothing new."""
    today = today or datetime.date.today()
    lines = fastest_forms.table(os.path.join(root, fastest_forms.TABLE))
    if not lines:
        return Report([], {}, [], [f"{fastest_forms.TABLE} has no lines"])
    found = {f.name: f for f in (watch.look() if found is None else found)}
    unknown = [f"{f.name}: {f.why}" for f in found.values() if f.why]
    due = {line["id"]: of_watch(line, found) for line in lines}
    try:
        changed, not_read = guides(root)
    except (OSError, ValueError) as e:
        changed, not_read = [], [str(e)]
    unknown += not_read
    for x, entry in changed:
        for line in lines:
            if fits(x, line):
                due[line["id"]].append(entry)
    loose = []
    if left is None:
        unknown.append("the files that the daily reading of the model list leaves out: no reading here says them")
    elif left["read_on"] < (today - datetime.timedelta(days=STALE)).isoformat():
        unknown.append(f"the files that the daily reading of the model list leaves out: its last reading is of {left['read_on']}")
    unknown += (left or {}).get("not_read", ())
    for f in (left or {}).get("files", ()):
        org, repo, path = f["ref"].split("/", 2)
        entry = Due(f["day"], f"hub:{org}/{repo}", path, "file", f"{f['ref']} of {f['day']} is in no list of ours: {f['reason']}",
                    "a row for it, or a word in the table why not")
        theirs = [line for line in lines if any(place.partition("@")[0] == entry.place for place in line["watch"])]
        for line in theirs:
            if unseen(line, f["day"], path, "file") and path not in [d.what for d in due[line["id"]]]:
                due[line["id"]].append(entry)
        loose += [] if theirs else [entry]
    for line in lines:
        if (today - line["checked_on"]).days > DAYS:
            due[line["id"]].append(Due(line["checked_on"].isoformat(), "-", "-", "age", f"not looked at for more than {DAYS} days",
                                       "hold it against the maker's release, files and guide of now, and write the day into checked_on"))
    return Report(lines, {k: v for k, v in due.items() if v}, loose, unknown)


def again(root=ROOT):
    """{id of a line: [Due]} of the lines to check again; a line without an entry has nothing to check."""
    return look(root, left=left_out()).due


def counts(r, root=ROOT):
    """The sentences that a morning needs first."""
    old = [line for line in r.lines if any(d.kind == "age" for d in r.due.get(line["id"], ()))]
    out = [f"lines older than {DAYS} days: {len(old)} of {len(r.lines)}"
           + (f" (the oldest: {min(old, key=lambda x: x['checked_on'])['id']}, {min(x['checked_on'] for x in old)})" if old else "")]
    new = {k for k, v in r.due.items() if any(d.kind != "age" for d in v)}
    things = {(d.place, d.what) for v in r.due.values() for d in v if d.kind != "age"}
    out.append(f"to check again because something came out: {len(new)} of {len(r.lines)} lines, {len(things)} things"
               + (": `python3 scripts/check_again.py`" if new else ""))
    try:
        import form_trial
        waits = {k for k, v in r.due.items() if any(d.kind in ("release", "file") for d in v)}
        alone = waits - set(form_trial.open_trials(root))
        out.append(f"of these, for a release or a file, without a trial yet: {len(alone)} of {len(waits)}")
    except (ImportError, AttributeError):
        pass        # without scripts/form_trial.py there is no count of trials
    return out


def paragraphs(r):
    """One sentence for each thing that came out, with the lines it belongs to; the newest first, then the files no line names."""
    by = collections.defaultdict(list)
    for name, entries in r.due.items():
        for d in entries:
            if d.kind != "age":
                by[d].append(name)
    newest_first = sorted(by.items(), key=lambda t: t[0], reverse=True)
    out = [f"{d.words}. Lines: {', '.join(ids)}. Next: {d.next}" for d, ids in newest_first]
    return out + [f"{d.words}. Next: {d.next}" for d in sorted(r.loose, reverse=True)]


def report(root=ROOT, whole=False):
    """Sentences for the morning report (scripts/night_report.py): the counts, what could not be looked at, and with `whole` one for
    each thing that came out. It asks the network and never raises for what it finds there.
    Where nobody answers it takes about six minutes, so a caller gives it a time limit."""
    try:
        r = look(root, left=left_out())
        return counts(r, root) + [f"not looked at: {why}" for why in r.unknown] + (paragraphs(r) if whole else [])
    except Exception as e:  # noqa: BLE001 - a morning without this part is better than none
        return [f"not known which lines of {fastest_forms.TABLE} have to be checked again: {type(e).__name__}: {e}"]


def take(name, root=ROOT, today=None):
    """A person has read a changed guide: its line of SOURCES gets the page of now, its commit and the day."""
    x = next((x for x in sources(root) if x["id"] == name), None)
    if x is None:
        raise ValueError(f"{SOURCES} has no line {name}")
    sha, _ = page_now(x)
    if not sha:
        raise ValueError(f"{x['url']}: the page has no part {x['part']!r} now: name another part or page by hand")
    new, at = dict(x, sha256=sha, read_on=(today or datetime.date.today()).isoformat()), BLOB.fullmatch(x["url"])
    if at:
        head = watch.said_by(["git", "ls-remote", f"https://github.com/{at[1]}", "HEAD"], f"the newest commit of {at[1]}")
        new["url"] = f"https://github.com/{at[1]}/blob/{re.match(r'[0-9a-f]{40}', head)[0]}/{at[3]}"
    path = os.path.join(root, SOURCES)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    row = lambda v: "\t".join(v[c] for c in SOURCE_COLUMNS) + "\n"  # noqa: E731
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text.replace(row(x), row(new)))
    return new


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", metavar="FILE", help="write what is to be checked again into FILE")
    ap.add_argument("--take", metavar="ID", help="the changed guide ID was read: write its state of now into " + SOURCES)
    args = ap.parse_args(argv)
    try:
        if args.take:
            new = take(args.take)
            print(f"{args.take}: {new['url']}, read on {new['read_on']}. Is the value still right "
                  f"({new['setting']}: {new['value']}, {new['ours']})?")
            return 0
        r = look(left=left_out())
    except (watch.NotRead, OSError, ValueError) as e:
        print(f"check_again: {e}", file=sys.stderr)
        return 2
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"again": {k: [d._asdict() for d in v] for k, v in r.due.items()}, "files": [d._asdict() for d in r.loose],
                       "not_read": r.unknown}, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
    print("\n".join(counts(r)))
    for text in paragraphs(r):
        print(f"\n- {text}")
    if r.unknown:
        print("\nCould not be looked at:\n" + "\n".join(f"- {why}" for why in r.unknown))
    return 2 if r.unknown else 0


if __name__ == "__main__":
    sys.exit(main())

"""Build SITE for GitHub Pages, using --before URL to find the last page of an earlier day.

With --hold DIR, sets that are not on the page at --page URL yet can wait (next/tools/door.py): for this build their folders are moved from
the records to DIR, which GitHub's own checkout can bear and a folder of yours could not. SITE then has waits.json, the list of them.

Beside SITE it writes log.txt, with everything the build says, and lists/ with left-out.tsv
(counts by reason and new omissions) and moved.tsv (changes over 20 percent and numbers no
longer shown). Only counts are printed.
"""
import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import csv
from datetime import datetime, timedelta
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import traceback
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import make
from tools import after_page, door

# make accepts watch.json alongside a complete group of these three files.
TAKEN = make.VIEW, make.PAIRS, make.INPUTS, make.WATCH
MARKS = "files.json"     # published beside them: the SHA-256 of each, so that files of two builds are not taken for one page
CARRIED = "before"
FORM = 3                 # of view.json and watch.json. Data of another form is not compared
FAR = 20


def fetch(address, carried=False):
    """Read one complete set of files. Only the page that is out has an index."""
    files, missing = {}, []
    if carried:
        address = address.rstrip("/") + "/" + CARRIED
    for name in ((MARKS, *TAKEN) if carried else ("", MARKS, *TAKEN)):
        try:
            with urllib.request.urlopen(address.rstrip("/") + "/" + name, timeout=60) as answer:
                files[name] = answer.read()
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            missing.append(name or "index.html")
    if not files:
        return None
    if missing:
        raise FileNotFoundError(f"Missing {', '.join(missing)}.")
    taken = {name: files[name] for name in TAKEN}
    if json.loads(files[MARKS]) != marks(taken):
        raise ValueError("The files are not of one build.")
    return {**taken, MARKS: files[MARKS]}


def made_at(files):
    """Read the page's own time in this computer's time zone."""
    try:
        stamp = make.timestamp(json.loads(files[make.VIEW])["made"]["at"])
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()
    except (KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError):
        return None


def waiting(address):
    """The list beside the page that is out. It is no part of files.json: a page without it is whole."""
    try:
        with urllib.request.urlopen(address.rstrip("/") + "/" + door.NAME, timeout=60) as answer:
            found = door.before(answer.read())
        if not found:
            print(f"{door.NAME} of the page that is out cannot be read. Its sets are asked anew.")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        found = None
    return found or dict(waits=[], went=[])


def hold(args, files, whole, now):
    """Move the sets that wait out of the records, and return the list."""
    page = (json.loads(files[make.VIEW]), json.loads(files[make.INPUTS])) if files else None
    was = dict(waits=[], went=[])
    if files or not whole:
        try:
            was = waiting(args.page)
        except Exception:
            if whole:
                raise
            traceback.print_exc()       # only a build that was asked for without a comparison comes here: the way out when the page that is out is broken
    held, wrong = door.lines(door.LINES.read_text(encoding="utf-8") if door.LINES.is_file() else "")
    asked = door.Door(args.records, page, was, held, now.date(), os.environ.get("READ_FIRST") == "on")
    found = asked.run()
    print(*wrong, *asked.said, *(f"{entry['set']} waits, needs {entry['needs']}: {entry['why']}" for entry in found["waits"]), sep="\n")
    args.hold.mkdir(parents=True)
    for entry in found["waits"]:
        shutil.move(args.records / entry["set"], args.hold / entry["set"])
    return found


def carried(address, today):
    """A missing or broken copy costs us the comparison for today only."""
    try:
        files = fetch(address, carried=True)
        if not files:
            return None, "there is no carried page"
        when = made_at(files)
        if not when or when.date() >= today:
            return None, "the carried page has no date from an earlier day"
        return files, "the carried page has another form"
    except Exception:
        traceback.print_exc()
        return None, "the carried page could not be read whole"


def known(files):
    """The data to compare with. None: the form of these files has changed since they were written."""
    try:
        view, watch = json.loads(files[make.VIEW]), json.loads(files[make.WATCH])
        if not view["contract"] == watch["contract"] == FORM or not isinstance(watch["changes"], list):
            raise ValueError("Another form")
        for name in (make.PAIRS, make.INPUTS):
            if not isinstance(json.loads(files[name]), list):
                raise ValueError(name)
        # make reads these dates before it starts a build.
        withheld = view.get("withheld", [])
        if not isinstance(withheld, list):
            raise ValueError("Expected a list of withheld rows")
        for entry in withheld:
            if not isinstance(entry["view"], str) or not isinstance(entry["row"], str):
                raise ValueError("Expected a view and row")
            datetime.strptime(entry["since"], "%Y-%m-%d")
        shown(view)
        left_out(view)
        for change in watch["changes"]:
            make.module("watch").signature(change)
        return view
    except (ArithmeticError, AttributeError, KeyError, RecursionError, TypeError, ValueError):
        traceback.print_exc()
        return None


def put(files, out):
    """Lay the files where the build looks for the page of the day before."""
    out.mkdir()
    for name in TAKEN:
        (out / name).write_bytes(files[name])
    # Fingerprints include local file identities. Never reuse a remote manifest.
    path = out / make.MANIFEST
    path.touch()
    prints = {name: make.fingerprint(out / name) for name in TAKEN}
    path.write_text(json.dumps(make.manifest(path, prints, None)), encoding="utf-8")


def marks(files):
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def shown(view):
    """Match the same row, runtime, view and measure even if the number id changed."""
    found, words = {}, {}
    for row in view["rows"]:
        words[row["id"]] = " ".join(str(row.get(k) or "-") for k in ("machine", "processor", "model", "condition", "task"))
        for runtime, cell in row["cells"].items():
            for name, measures in cell.get("show", {}).items():
                for measure, number in measures.items():
                    n = view["numbers"][str(number)]
                    value = n["values"][measure]
                    if isinstance(value, dict):
                        value = value["v"]
                    if type(value) not in (int, float) or not math.isfinite(value):
                        raise ValueError(measure)
                    found[row["id"], runtime, name, measure] = value, n.get("release"), n.get("day")
    return found, words


def left_out(view):
    entries = view["left_out"]
    if not isinstance(entries, list):
        raise ValueError("Expected a list of omissions")
    return Counter((r["why"], r.get("what") or "", r.get("source") or "") for r in entries)


def write(path, rows):
    with path.open("w", newline="", encoding="utf-8", errors="backslashreplace") as out:
        csv.writer(out, dialect="excel-tab").writerows(rows)


def lists(before, now, folder):
    """Write the two tables and return one line of counts."""
    folder.mkdir(exist_ok=True)
    out = left_out(now)
    fresh = out - left_out(before) if before else Counter()
    total, new = Counter(), Counter()
    for counts, some in (total, out), (new, fresh):
        for (why, *_), n in some.items():
            counts[why] += n
    reasons = sorted(total, key=lambda why: (-new[why], -total[why], why))
    write(folder / "left-out.tsv", [["count", "new", "why", "what", "source"],
                                    *([total[why], new[why], why, "", ""] for why in reasons),
                                    *(["", n, *row] for row, n in sorted(fresh.items()))])

    was, words = shown(before) if before else ({}, {})
    cells, more = shown(now)
    rows, gone, far = [], set(), set()
    for key, (old, release, day) in was.items():
        value, current, date = cells.get(key, (None, None, None))
        percent = ""
        if value is None:
            gone.add(key[:2])
        else:
            # Use the written decimals so exactly 20 percent stays out.
            if not old:
                continue
            change = (Fraction(str(value)) / Fraction(str(old)) - 1) * 100
            if abs(change) <= FAR:
                continue
            percent = round(float(min(change, 10 ** 9)), 1)     # a float cannot hold every ratio
            far.add(key[:2])
        rows.append([percent, *key[1:], old, "" if value is None else value, release, current, day, date,
                     more.get(key[0]) or words[key[0]], key[0]])
    header = ["percent", "runtime", "view", "measure", "before", "now", "release before", "release now",
              "day before", "day now", "line", "row"]
    rows.sort(key=lambda r: (r[0] == "", -abs(r[0] or 0), str(r)))
    write(folder / "moved.tsv", [header, *rows])
    counts = f"{len(now['rows'])} rows, {len(now['numbers'])} numbers, {sum(total.values())} left out for {len(total)} reasons"
    if not before:
        return counts
    return f"{counts}, {sum(fresh.values())} new omissions, {len(far)} cells changed by more than {FAR} %, {len(gone)} cells lost a value"


def build(site, args):
    now = datetime.now().astimezone()
    make.times.clear()
    make.times.begin("reading the page that is out")
    before, why = None, "Built without a comparison, as asked"
    out, whole = None, True
    if args.before or args.hold:
        try:
            files = out = fetch(args.before or args.page)
        except Exception:
            traceback.print_exc()
            whole = False
    if args.before:
        if not whole:
            return 1, ("The page that is out could not be read whole. It stays, and the next run tries once more. If that one says "
                       "the same, publish without a comparison: gh workflow run page.yml -f first=true, with this run's --ref and commit")
        why = "Built as the first page"
        if files:
            when = made_at(files)
            if args.skip_recent and when and timedelta(0) <= now - when < timedelta(hours=12):
                return 0, "The page went out in the last 12 hours. Nothing to build."
            reason = "the page that is out has another form"
            if when and when.date() == now.date():
                files, reason = carried(args.before, now.date())
            elif not when or when > now:
                files, reason = None, "the page that is out has no date from an earlier day"
            before = known(files) if files else None
            if before:
                put(files, site)
            else:
                why = f"Built without a comparison because {reason}"
                print(why)
    if args.hold:
        make.times.begin("asking which sets wait")
        held = hold(args, out, whole, now)
    here = os.environ.get("GITHUB_REPOSITORY")      # the page's head names where its records are, a fork its own
    code = make.main(["--records", str(args.records), "--out", str(site), "--made-at", now.isoformat(timespec="seconds"),
                      *(["--made-source", here] if here else [])])
    make.times.begin("listing what changed")
    if code:
        print(f"The build ended with {code}.")
        return code, "The build failed, or a check held the page back"
    if reasons := make.not_to_publish(site):
        print(*reasons, sep="\n")
        return 1, "The publication check held the page back"
    for name in TAKEN:
        if not (site / name).is_file():
            raise FileNotFoundError(name)
    (site / MARKS).write_text(json.dumps(marks({name: (site / name).read_bytes() for name in TAKEN})), encoding="utf-8")
    view = json.loads((site / make.VIEW).read_bytes())
    said = lists(before, view, site.with_name("lists"))
    if args.hold:
        (site / door.NAME).write_text(json.dumps(dict(made=view["made"]["at"], **held), ensure_ascii=False, indent=1), encoding="utf-8")
        said += "".join(f", {words}" for words in [after_page.waiting(held["waits"])] if words)
    if before:
        (site / CARRIED).mkdir()
        for name, data in files.items():
            (site / CARRIED / name).write_bytes(data)
    return 0, said if before else f"{why}. {said}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--before", metavar="URL")
    parser.add_argument("--skip-recent", action="store_true", help="Do nothing if the page went out in the last 12 hours")
    parser.add_argument("--records", type=Path, default=make.RAW)
    parser.add_argument("--hold", type=Path, metavar="DIR", help="A new folder for the sets that wait. Their folders leave the records")
    parser.add_argument("--page", metavar="URL", help="The page that is out, for --hold")
    args = parser.parse_args(argv)
    if bool(args.hold) != bool(args.page):
        parser.error("--hold and --page need each other")
    try:
        site = args.site.resolve()
        if site.exists():
            print("Choose a new folder for the page.")
            return 1
        site.parent.mkdir(parents=True, exist_ok=True)
        log = site.with_name("log.txt").open("w", encoding="utf-8", errors="backslashreplace")
    except (OSError, RuntimeError, ValueError):
        print("Check that the build can write its log.")
        return 1
    with log, redirect_stdout(log), redirect_stderr(log):
        try:
            code, message = build(site, args)
        except (Exception, SystemExit):
            traceback.print_exc()
            code, message = 1, "The page could not be prepared"
    print(message + (" (see log.txt in the lists artifact)." if code else ""))
    make.times.begin()
    for part, seconds in make.times.items():
        print(f"{seconds:5.0f} s {part}")
    return code


if __name__ == "__main__":
    sys.exit(main())

"""Build SITE for GitHub Pages, optionally comparing it with --before URL.

Beside SITE it writes log.txt, with everything the build says, and lists/ with left-out.tsv
(counts by reason and new omissions) and moved.tsv (changes over 20 percent and numbers no
longer shown). Only counts are printed.
"""
import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import csv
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

# make accepts watch.json alongside a complete group of these three files.
TAKEN = make.VIEW, make.PAIRS, make.INPUTS, make.WATCH
MARKS = "files.json"     # published beside them: the SHA-256 of each, so that files of two builds are not taken for one page
FORM = 3                 # of view.json and watch.json. Data of another form is not compared
FAR = 20


def fetch(address):
    """The files of the page that is out, whole and of one build. None: there is no page at all yet."""
    files, missing = {}, []
    for name in ("", MARKS, *TAKEN):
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
        raise FileNotFoundError(f"The page that is out has no {', '.join(missing)}.")
    taken = {name: files[name] for name in TAKEN}
    if json.loads(files[MARKS]) != marks(taken):
        raise ValueError("The files of the page that is out are not of one build.")
    return taken


def known(files):
    """The data to compare with. None: the form of these files has changed since they were written."""
    try:
        view, watch = json.loads(files[make.VIEW]), json.loads(files[make.WATCH])
        if not view["contract"] == watch["contract"] == FORM or not isinstance(watch["changes"], list):
            raise ValueError("Another form")
        shown(view)
        left_out(view)
        for change in watch["changes"]:
            make.module("watch").signature(change)
        return view
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        traceback.print_exc()
        return None


def put(files, out):
    """Lay the files where the build looks for the page of the day before."""
    out.mkdir()
    for name, data in files.items():
        (out / name).write_bytes(data)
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
    before, why = None, "Built without a comparison, as asked"
    if args.before:
        try:
            files = fetch(args.before)
        except Exception:
            traceback.print_exc()
            return 1, ("The page that is out could not be read whole. It stays, and the next run tries once more. If that one says "
                       "the same, publish without a comparison: gh workflow run page.yml -f first=true, with this run's --ref and commit")
        before = known(files) if files else None
        why = "Built without a comparison: the page that is out has another form" if files else "Built as the first page"
        if before:
            put(files, site)
    here = os.environ.get("GITHUB_REPOSITORY")      # the page's head names where its records are, a fork its own
    code = make.main(["--records", str(args.records), "--out", str(site), *(["--made-source", here] if here else [])])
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
    said = lists(before, json.loads((site / make.VIEW).read_bytes()), site.with_name("lists"))
    return 0, said if before else f"{why}. {said}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--before", metavar="URL")
    parser.add_argument("--records", type=Path, default=make.RAW)
    args = parser.parse_args(argv)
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
    return code


if __name__ == "__main__":
    sys.exit(main())

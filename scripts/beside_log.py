#!/usr/bin/env python3
"""What other programs did beside each launch of a Mac's set of runs, second by second: beside-counted.tsv in the set's folder.

A record names the other programs that were busy just before its launch. One that starts later is not in it, and one that ends before the
counted passes is in it for nothing. Where the computer keeps a log of its own with one line a second, this step reads it for
the seconds of the counted passes themselves, and scripts/build_summary.py goes by that (`beside_cores`, `beside_read`).

  python3 scripts/beside_log.py results/raw/<set of runs> ...     # scripts/dashboard_post.py does it for the sets it commits

The log is asked through a program on this computer, $BENCH_BESIDE_LOG or "beside_log" in ops/local-paths.json (docs/weekly-mac.md, "Other
programs beside a run"). Without one nothing is written, and the look before the launch stands, as it did.
"""
import calendar
import csv
import glob
import json
import math
import os
import re
import subprocess
import sys
import time

from bench_common import atomic_write

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "beside-counted.tsv"
COLUMNS = ("campaign", "file", "launch", "first_timestamp", "last_timestamp", "counted_passes", "counted_seconds", "covered_seconds",
           "mean_cores", "peak_cores")
SECONDS = 3      # of the log at least: counted passes that took less are read from up to two seconds before them on
ASK_S = 60


def program(root=ROOT):
    """The program that knows this computer's log, or ""."""
    said = os.environ.get("BENCH_BESIDE_LOG", "")
    if not said:
        try:
            with open(os.path.join(root, "ops", "local-paths.json"), encoding="utf-8") as fh:
                said = json.load(fh).get("beside_log", "")
        except (OSError, ValueError, AttributeError):
            return ""
    return os.path.expanduser(said) if isinstance(said, str) else ""


def second(timestamp):
    """The Unix second of a record's time, in either form that the runners write (…Z, …+00:00)."""
    return calendar.timegm(time.strptime(re.sub(r"(\.\d+)?(Z|\+00:00)$", "Z", timestamp), "%Y-%m-%dT%H:%M:%SZ"))


def records(path):
    """The records of a file. Some engines' files hold lines of the runner between them."""
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("runtime") and d.get("timestamp"):
                yield d


def launches(folder):
    """[(file, which launch of it, the times of its records)]. A launch begins with the pass that never counts (metrics.coldRun); one without
    a counted pass is left out, and so is a file with a time that cannot be read."""
    out = []
    for path in sorted(glob.glob(os.path.join(folder, "*.jsonl"))):
        found = []
        try:
            in_time = sorted(records(path), key=lambda d: second(d["timestamp"]))
        except (ValueError, TypeError):
            continue
        for d in in_time:
            if (d.get("metrics") or {}).get("coldRun"):
                found.append([])
            if found:
                found[-1].append(d["timestamp"])
        out += [(os.path.basename(path), n, times) for n, times in enumerate(found, 1) if len(times) > 1]
    return out


def ask(tool, first, last):
    """{second: cores} of the seconds between these two that the log has."""
    ran = subprocess.run([tool, str(first), str(last)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, timeout=ASK_S)
    if ran.returncode:
        raise OSError(f"it ended with {ran.returncode}")
    log = {int(at): float(cores) for at, cores in (line.split("\t") for line in ran.stdout.splitlines())}
    if not all(math.isfinite(cores) for cores in log.values()):
        raise ValueError("a second without a number")
    return log


def rows(folder, tool):
    """One line for each launch of which the log has a second, in the order of devices/beside-counted.tsv."""
    found = [(file, n, times, second(times[0]), second(times[-1])) for file, n, times in launches(folder)]
    if not found:
        return []
    log = ask(tool, min(min(first, last - SECONDS + 1) for *_, first, last in found), max(last for *_, last in found))
    out = []
    for file, n, times, first, last in found:
        cores = [log[at] for at in range(min(first, last - SECONDS + 1), last + 1) if at in log]
        if cores:
            out.append((os.path.basename(os.path.normpath(folder)), file, n, times[0], times[-1], len(times) - 1, last - first + 1,
                        len(cores), f"{sum(cores) / len(cores):.2f}", f"{max(cores):.2f}"))
    return sorted(out, key=lambda r: (r[0], r[1], r[3]))


def of_a_mac(folder):
    return os.path.normpath(folder).endswith("-mac")


def stored(folder):
    """The lines of the set's file, [] when it has none that can be read."""
    try:
        with open(os.path.join(folder, NAME), encoding="utf-8", newline="") as fh:
            header, *lines = csv.reader(fh, delimiter="\t")
    except (OSError, ValueError):
        return []
    return [tuple(line) for line in lines if len(line) == len(COLUMNS)] if tuple(header) == COLUMNS else []


def put(folder, lines):
    with atomic_write(os.path.join(folder, NAME), encoding="utf-8", newline="") as fh:
        csv.writer(fh, delimiter="\t", lineterminator="\n").writerows([COLUMNS, *sorted(lines, key=lambda r: (r[0], r[1], r[3]))])


def write(folder, tool):
    """beside-counted.tsv of one set of a Mac -> how many launches the log has. A line of an earlier call stays when the log has fewer of its seconds now."""
    found = rows(folder, tool) if of_a_mac(folder) else []
    if found:
        lines = {(line[1], line[3]): line for line in stored(folder)}
        for line in found:
            before = lines.get((line[1], line[3]))
            if not before or int(before[7]) <= line[7]:
                lines[line[1], line[3]] = line
        put(folder, lines.values())
    return len(found)


def leave_out(root, files):
    """Take the lines of these record files out of their sets' beside-counted.tsv: a row that stays back has none in the commit either."""
    for folder in sorted({os.path.dirname(f) for f in files}):
        at, gone = os.path.join(root, folder), {os.path.basename(f) for f in files if os.path.dirname(f) == folder}
        lines = stored(at)
        kept = [line for line in lines if line[1] not in gone]
        if kept and len(kept) < len(lines):
            put(at, kept)
        elif lines and not kept:
            os.remove(os.path.join(at, NAME))


def fill(root, dirs, tool=None):
    """The files of these sets, and never an error: a set goes on without one -> [what the ledger says of it]."""
    tool = program(root) if tool is None else tool
    done, said = 0, []
    for folder in dirs if tool else ():
        try:
            done += write(os.path.join(root, folder), tool)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as e:
            said.append(f"no log of other programs for {os.path.basename(os.path.normpath(folder))} ({type(e).__name__})")
    return ([f"other programs beside {done} launches"] if done else []) + said


def main(argv):
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 0 if argv else 2
    tool = program()
    if not tool:
        print("no program for this computer's log: $BENCH_BESIDE_LOG, or beside_log in ops/local-paths.json", file=sys.stderr)
        return 1
    for folder in argv:
        print(f"{folder}: " + ("; ".join(fill(os.getcwd(), [folder], tool)) or "the log has none of its launches" if of_a_mac(folder) else
                               "not looked at, the name of a Mac's set of runs ends in -mac"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

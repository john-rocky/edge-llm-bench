#!/usr/bin/env python3
"""mac_week_import — finished folders of `./bench cloud-week` from another Mac into results/raw, then the post.

  python3 scripts/mac_week_import.py FOLDER... [--check | --no-post]

FOLDER is <results>/raw/<date>-cloud-<name>-this-mac-mac as the run on that Mac left it, copied to this computer. Every
Mac calls itself this-mac there. Here a folder is named by the Mac's chip, such as <date>-cloud-<name>-m1-ultra-mac; a
second one of the same day gets -r2 behind the chip. Runs on lab phones come in with scripts/cloud_week_import.py.

Several folders are taken in the order of their start. Nothing of a folder is written before every check of it has passed:

  read     SESSION.json is closed (complete, or partial: a model was left out), names this folder and has a number; every
           record parses, is of the Mac that SESSION.json names, lies within its hours and comes from a program it names;
           every row of the list has a capture with all its runs, or a reason; every capture is of a job. SESSION.json does not name
           the first try of a row that was made again: one that the copy lost is not noticed
  machine  scripts/bench_common.py (DEVICE_DISPLAY) has a name for the Mac's model with the same chip in it. A Mac without
           one is refused: its numbers would stand under a code, or under another Mac's name
  twice    none of the records is in results/raw already
  private  the same privacy rules as in scripts/dashboard_post.py
  bring    the captures come along (the first try of a row that was made again too), with the list and with what the run said
           about its rows. Logs and the page of that Mac stay behind; a log can name what else was open there. SESSION.json is
           written in the form of the weekly job's own sessions, with the run's account of its jobs under `cloud_week`
  post     scripts/dashboard_post.py over all folders that were brought

A folder that is here already changes nothing: committed, it is exit 0; not committed (a post that was held or cut), it goes to
the post again.

Exit codes: 0 here (and posted), 1 a folder was refused, nothing of it written, 2 usage, 3 here, but the post held it or a later step
of the post failed, 4 here and posted, but the check for drops in speed ended with an error. The last line says what happened.
"""
import argparse
import collections
import contextlib
import datetime
import getpass
import glob
import json
import os
import re
import subprocess
import sys

import cloud_week_import as phones
from bench_common import DEVICE_DISPLAY, another_chip, drafter_of
from cloud_week_import import Refused, bring, clean, committed, git, private_faults, read_json, shown
from dashboard_post import NO_DROPS, UNSEEN
from mac_program import NAMES as MAC_PROGRAMS
from session_check import JOB, SESSION_SCHEMA, parse_time
from validate_cells import mac_capture_name, parse_line, without_mac_build

ROOT = phones.ROOT
RAW = phones.RAW
NAME = re.compile(r"(\d{4}-\d{2}-\d{2}-cloud-(?!first-|[a-z0-9-]*dashboard)[a-z0-9]+(?:-[a-z0-9]+)*?)-this-mac(?:-r\d+)?-mac")
CHIP = re.compile(r"Apple ([AM]\d+(?: (?:Pro|Max|Ultra))?)")
FIRST = ".attempt1"
BESIDE_CAPTURES = {"list.cells", "FLAGGED.txt", "SKIPPED.txt", "FAILURES.txt", "session_provenance.txt", "beside_pairs.json"}
LONGEST = datetime.timedelta(days=1)


def say(text):
    print(f"mac week import: {text}", flush=True)


def chip_word(chip):
    """The chip as a word of a folder's name."""
    return CHIP.fullmatch(chip)[1].lower().replace(" ", "-")


def machine_faults(session, records):
    """Why this Mac has no name here yet, or a wrong one."""
    mac = session["mac"]
    chip, shown_as = CHIP.fullmatch(str(mac.get("chip"))), DEVICE_DISPLAY.get(mac.get("model"))
    if not chip:
        return [f"SESSION.json names no Apple chip: {mac.get('chip')!r}"]
    if not shown_as:
        return [f"unknown Mac: {mac.get('model')} ({mac['chip']}). Give it a name in DEVICE_DISPLAY (scripts/bench_common.py) first"]
    if not re.search(rf"\b{re.escape(chip[1])}(?! (?:Pro|Max|Ultra))\b", shown_as):
        return [f"{mac['model']} is {shown_as} here, and SESSION.json says {mac['chip']}"]
    if any(another_chip(rec) for _, _, rec in records):
        return [f"{mac['model']} with another number of processor cores than {shown_as} has here"]
    return []


def session_faults(session, name):
    """What keeps SESSION.json from being the closed session of this folder."""
    if not NAME.fullmatch(name):
        return [f"the folder's name is not <date>-cloud-<name>-this-mac-mac: {name}"]
    if session.get("schema") != phones.CLOUD_SCHEMA or session.get("platform") != "mac":
        return [f"SESSION.json: {session.get('schema')!r} on {session.get('platform')!r}, not a weekly run on a Mac"]
    out = []
    if session.get("state") not in ("complete", "partial"):
        out.append(f"SESSION.json: state {session.get('state')!r}: only a closed folder with numbers is brought in")
    if os.path.basename(str(session.get("campaign") or "")) != name:
        out.append(f"SESSION.json is of {session.get('campaign')!r}, not of this folder")
    start, end = parse_time(session.get("started")), parse_time(session.get("ended"))
    if not start or not end or end < start:
        out.append(f"SESSION.json: started {session.get('started')!r}, ended {session.get('ended')!r}")
    shapes = {"jobs": list, "engines": dict, "rows_without_number": list, "list": dict, "mac": dict}
    out += [f"SESSION.json: no {key}" for key, kind in shapes.items() if not isinstance(session.get(key), kind)]
    return out


def rows_in(session):
    return [row for job in session["jobs"] for row in job["rows"]]


def measured_rows(job):
    return [] if job["state"] == "left" else [line["row"] for line in job.get("launches") or [] if line.get("state") == "measured"]


def captures_of(session):
    """The files that hold the numbers of this session: those of its jobs and the first row's."""
    anchor = session["mac"].get("anchor")
    return {name for job in session["jobs"] for name in job.get("captures") or []} | ({anchor} if anchor not in (None, "", "none") else set())


def helper_capture(row):
    """The full capture name for either half of a helper pair."""
    if "drafter=" in row:
        return mac_capture_name(*parse_line(row)[1:])


def runs_asked(job, capture, helpers):
    """A first try holds one launch. Plain rows keep the old minimum for names that begin alike."""
    name = capture.removesuffix(FIRST)
    rows = collections.Counter(helpers.get(name, ()))
    if not rows and "_drafter-" not in name:
        rows = collections.Counter(row for row in measured_rows(job) if "drafter=" not in row
                                   and capture.startswith("_".join(row.split()[1:4]).replace("/", "_").replace(".", "_")))
    def passes(row):
        runtime = row.split()[1]     # the Python drivers write their first pass beside those that count
        first = runtime in ("mlx-lm", "mlx-vlm") or (runtime == "llama.cpp" and "drafter=" in row)
        return int(re.search(r"\sruns=(\d+)|$", row)[1] or 4) + first
    return min((passes(row) * (1 if capture.endswith(FIRST) else times) for row, times in rows.items()), default=1)


def row_faults(session, found, listed):
    """Every capture belongs to a job, and every row of the list has its capture with all its runs, or its reason.
    found: {capture or first try: its records}, listed: the lines of list.cells."""
    sizes = {name: len(records) for name, records in found.items()}
    out, named, measured, there = [], collections.Counter(), 0, {name for name in sizes if not name.endswith(FIRST)}
    for job in session["jobs"]:
        own, those = set(job.get("captures") or []), measured_rows(job)
        named.update(own)
        measured += len(those)
        if job["state"] == "left":
            out += [] if job.get("reason") else [f"{job['name']} was left out without a reason"]
            continue
        builds = {}
        for name in sorted(own & there):
            record = found[name][0]
            if "_drafter-" in name and isinstance(record, dict):
                builds[without_mac_build(name, record.get("engineVersion"), record.get("engineArtifact"))] = name
        helpers = collections.defaultdict(list)
        for row in those:
            if name := helper_capture(row):
                actual = name if name in own else builds.get(name)
                if not actual:
                    out.append(f"{job['name']}: missing capture {name} for {row}")
                else:
                    helpers[actual].append(row)
        for name in sorted(own):
            if "_drafter-" in name and name not in helpers:
                out.append(f"{job['name']}: no measured row asks for {name}")
        launches = job.get("launches") or []
        if [line.get("row") for line in launches] != job["rows"] or any(
                line.get("state") != "measured" and not line.get("reason") for line in launches):
            out.append(f"{job['name']}: a row without a number or a reason")
        if (number := len(set(those))) > len(own):
            out.append(f"{job['name']}: {number} different rows have a number, and the job names {len(own)} captures")
        if cut := [name for name in sizes if name.removesuffix(FIRST) in own and sizes[name] < runs_asked(job, name, helpers)]:
            out.append(f"{job['name']}: {len(cut)} captures have fewer runs than their row asks for ({shown(cut, 1)}): a cut folder")
    if any(number > 1 for number in named.values()):
        out.append("two jobs name the same capture")
    if gone := captures_of(session) - there:
        out.append(f"{len(gone)} captures are not in the folder ({shown(gone, 1)}): a cut folder")
    if more := there - captures_of(session):
        out.append(f"{len(more)} captures are of no job ({shown(more, 1)})")
    rows = rows_in(session)
    if listed != rows:
        out.append("list.cells does not hold the rows of SESSION.json's jobs: a cut folder")
    if (measured, len(rows)) != (session.get("rows_with_records"), session.get("rows_planned")):
        out.append(f"SESSION.json counts {session.get('rows_with_records')} rows with a number of {session.get('rows_planned')}, "
                   f"its jobs {measured} of {len(rows)}")
    if not measured:
        out.append("no row has a number")
    return out


def of_its_programs(rec, session):
    """Is the version of this record one that the session names? It names those of the published program. MLX's Python package is no part of
    that: scripts/session_check.py holds its version to environment.lock.json."""
    runtime, version = str(rec.get("runtime")), rec.get("engineVersion")
    if runtime.startswith("litert-lm-python"):
        return bool(version)  # like Python MLX, checked against its own pin by session_check
    if runtime.startswith("llama.cpp-drafter-"):
        return bool(version) and version == session["mac"].get("llama_server")
    engines = session["engines"]
    for name in MAC_PROGRAMS:
        if runtime == name or runtime.startswith(name + "-"):
            return version in engines.get(name, [])
    versions = [found for name, found in engines.items() if runtime.startswith(name)]
    return not versions or any(version in found for found in versions)


def of_its_capture(rec, capture):
    """Does the name start with the record's runtime, model and task as the runner spells them?"""
    runtime = rec["runtime"].split("-")
    model, task = rec["model"]["id"], rec["task"]
    for end in range(len(runtime), 0, -1):
        stem = "_".join(("-".join(runtime[:end]), model, task)).replace("/", "_").replace(".", "_")
        if capture.startswith((stem + "_", stem + ".jsonl")):
            half = re.search(r"_drafter-([^_.]+)", capture[len(stem):])
            return drafter_of(rec["runtime"]) == (half and half[1])
    return False


def record_faults(rec, session, hours, capture):
    """What keeps a parsed record from being a run of this session."""
    if not isinstance(rec, dict) or not all(isinstance(rec.get(key), dict) for key in ("device", "model", "metrics")):
        return ["not a record"]
    out = []
    if rec.get("schemaVersion") != 1:
        out.append("not schema v1")
    if not all(isinstance(value, str) and value for value in (rec.get("id"), rec.get("runtime"), rec.get("task"), rec["model"].get("id"))):
        out.append("no id, runtime, task or model")
    elif not of_its_capture(rec, capture):
        out.append("does not match its capture name")
    if rec["device"].get("modelIdentifier") != session["mac"].get("model") or rec["device"].get("systemName") != "macOS":
        out.append(f"of {rec['device'].get('modelIdentifier')} with {rec['device'].get('systemName')}, not of the Mac in SESSION.json")
    if not of_its_programs(rec, session):
        out.append(f"{rec.get('runtime')} {rec.get('engineVersion')} is not among SESSION.json's engines")
    when = parse_time(rec.get("timestamp"))
    if when is None or not hours[0] <= when <= hours[1]:
        out.append("measured outside the hours SESSION.json gives")
    return out


def lines_of(folder, name):
    with contextlib.suppress(FileNotFoundError), open(os.path.join(folder, name), encoding="utf-8") as fh:
        return [line.strip() for line in fh if line.strip()]
    return []


def read_capture(folder, name):
    """-> [record, or None for a line that does not parse]; [None] for an empty file."""
    out = []
    for line in lines_of(folder, name):
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append(None)
    return out or [None]


def read_folder(folder):
    """-> (SESSION.json, [(capture, its line, record)]); Refused with every reason found."""
    name = os.path.basename(folder)
    try:
        session = read_json(os.path.join(folder, "SESSION.json"))
    except FileNotFoundError:
        raise Refused("no SESSION.json: the run never closed this folder") from None
    except (OSError, ValueError) as exc:
        raise Refused(f"SESSION.json does not parse ({exc}): a cut folder") from None
    if faults := session_faults(session if isinstance(session, dict) else {}, name):
        raise Refused("\n".join(faults))
    found = {os.path.basename(path): read_capture(folder, os.path.basename(path))
             for kind in ("*.jsonl", f"*.jsonl{FIRST}") for path in sorted(glob.glob(os.path.join(glob.escape(folder), kind)))
             if not os.path.islink(path)}
    # A first try counts only beside the row that was made again after it. It stays behind where that never happened (its model was left for
    # another night, or the row got no number), and where it ran a program that the session gave up.
    for capture in [name for name in found if name.endswith(FIRST)]:
        if capture.removesuffix(FIRST) not in captures_of(session) or not all(rec is None or of_its_programs(rec, session) for rec in found[capture]):
            del found[capture]
    start, end = parse_time(session["started"]), parse_time(session["ended"])
    if end == start:     # a power cut or a kill ended it, and the next start closed it without knowing when (this_mac.close_ended)
        times = [parse_time(rec.get("timestamp")) for records in found.values() for rec in records if isinstance(rec, dict)]
        end = max((when for when in times if when and when <= start + LONGEST), default=start)
        session.update(ended=end.isoformat(), interrupted=True)
    records, faults = [], {}
    for capture, those in found.items():
        for number, rec in enumerate(those):
            for fault in ["does not parse: a cut folder"] if rec is None else record_faults(rec, session, (start - phones.HOURS, end + phones.HOURS), capture):
                faults.setdefault(fault, []).append(capture)
            records.append((capture, number, rec))
    out = [f"{len(names)} records: {fault} ({shown(set(names), 1)})" for fault, names in faults.items()]
    out += row_faults(session, found, lines_of(folder, "list.cells"))
    if not out:
        ids = [rec["id"] for _, _, rec in records]
        out += [f"{len(ids) - len(set(ids))} records repeat an id of the same folder"] if len(ids) != len(set(ids)) else []
        out += machine_faults(session, records)
    if out:
        raise Refused("\n".join(out))
    return session, records


def places(records):
    """{campaign of results/raw: how many of these records it holds}."""
    ids, found = {rec["id"].encode() for _, _, rec in records}, {}
    for path in glob.iglob(os.path.join(glob.escape(os.path.join(ROOT, RAW)), "*-mac*", "*.jsonl*")):
        with open(path, "rb") as fh:
            data = fh.read()
        if number := sum(one in data for one in ids):
            campaign = os.path.relpath(path, os.path.join(ROOT, RAW)).split(os.sep)[0]
            found[campaign] = found.get(campaign, 0) + number
    return found


def name_here(name, session, records):
    """-> (the folder's name in results/raw, whether it is there already). Refused when a part of its records is there."""
    head, word = NAME.fullmatch(name)[1], chip_word(session["mac"]["chip"])
    own = re.compile(rf"{re.escape(head)}-{re.escape(word)}(?:-r\d+)?-mac")
    before = places(records)
    if len(before) == 1 and own.fullmatch(next(iter(before))) and sum(before.values()) == len(records):
        return next(iter(before)), True
    if before:
        raise Refused("measurements that are here already: " + ", ".join(f"{n} in {c}" for c, n in sorted(before.items())))
    n = 1
    while os.path.lexists(os.path.join(ROOT, RAW, new := f"{head}-{word}{f'-r{n}' if n > 1 else ''}-mac")):
        n += 1
    return new, False


def job_session(session, records, name):
    """SESSION.json as scripts/dashboard_job.py writes one, so that every reader of results/raw knows it."""
    mac = session["mac"]
    jobs = [{key: job[key] for key in ("name", "rows", "state", "reason", "model_files") if job.get(key) not in (None, "", [])} for job in session["jobs"]]
    return {
        "campaign": f"{RAW}/{name}", "phase": "payload", "cells": f"{RAW}/{name}/list.cells",
        # a key of its own: the weekly job's own Mac reads only sessions of its own key
        "device_key": f"cloud-week-{chip_word(mac['chip'])}", "device_display": DEVICE_DISPLAY[mac["model"]], "device_identifier": mac["model"],
        "platform": "mac", "attempt": 1, "started": session["started"], "ended": session["ended"], "admitted": True, "verdict": "COMPLETED",
        "reason": "cloud-week on a Mac of its own: no session anchor; each launch waited for a quiet Mac, and disturbed ones were made again",
        "anchor": None, "runner_exit": 0,
        # a planned row without a number has its reason in cloud_week.rows_without_number (scripts/session_check.py reads both)
        "cells_expected": session["rows_planned"], "cells_with_records": session["rows_with_records"], "records": len(records),
        "cloud_week": {"schema": session["schema"], "run": session.get("run"), "state": session["state"],
                       "interrupted": bool(session.get("interrupted")),
                       "list": {key: session["list"].get(key) for key in ("file", "sha256")}, "engines": session["engines"], "jobs": jobs,
                       "rows_planned": session["rows_planned"], "rows_without_number": session["rows_without_number"],
                       "rows_with_note": session.get("rows_with_note") or [], "mac": mac},
        "schema": SESSION_SCHEMA, "job": JOB,
    }


def flags_that_stand(data, records):
    """FLAGGED.txt without the lines on rows that have no record here: their model was left for another night after the line was written."""
    here = {(rec["runtime"], rec["model"]["id"], rec["task"]) for _, _, rec in records}

    def stands(line):
        parts = line.decode("utf-8", "replace").split()
        word, runtime, model, task = (parts + [""] * 4)[:4]
        half = next((w[8:] for w in parts[4:] if w.startswith("drafter=")), None)
        return word != "GATE_FAIL" or any(ran.startswith(runtime) and (of, on) == (model, task)
                                          and (not half or drafter_of(ran) == half) for ran, of, on in here)
    return b"".join(filter(stands, data.splitlines(keepends=True)))


def contents_of(folder, session, records, name, user):
    """-> ({path: bytes} of the folder as it will stand in results/raw, the names that stay behind)."""
    contents, left = {}, []
    comes = BESIDE_CAPTURES | {capture for capture, _, _ in records}
    for top in sorted(os.listdir(folder)):
        path = os.path.join(folder, top)
        if top == "SESSION.json":
            continue
        if top not in comes or os.path.islink(path) or not os.path.isfile(path):
            left.append(top)
            continue
        with open(path, "rb") as fh:
            data = fh.read()
        if top == "FLAGGED.txt" and not (data := flags_that_stand(data, records)):
            continue
        contents[top] = clean(top, data, user)
        if top not in BESIDE_CAPTURES and contents[top] != data:
            raise Refused("a record would be changed by the privacy check")
    doc = json.dumps(job_session(session, records, name), ensure_ascii=False, indent=1) + "\n"
    contents["SESSION.json"] = clean("SESSION.json", doc.encode(), user)
    if faults := private_faults(contents, [(capture, rec) for capture, _, rec in records]):
        raise Refused("\n".join(faults))
    return contents, left


def take(args, folder):
    """One folder -> (exit code, line, its place under results/raw or None)."""
    name = os.path.basename(folder)
    try:
        session, records = read_folder(folder)
        new, here = name_here(name, session, records)
        contents, left = contents_of(folder, session, records, new, args.user)
        rel = os.path.join(RAW, new)
        if here and not phones.same_dir(os.path.join(ROOT, rel), contents):
            raise Refused(f"{rel} is here with other contents")
    except (ValueError, TypeError, LookupError, AttributeError, OSError) as exc:
        return 1, f"REFUSED {name}: cannot read the folder or its records ({type(exc).__name__})", None
    except Refused as exc:
        reasons = str(exc).splitlines()
        for line in reasons:
            say(f"  - {line}")
        return 1, f"REFUSED {name}: {reasons[0]}" + (f" (and {len(reasons) - 1} more)" if len(reasons) > 1 else "") + "; nothing written", None
    without = session["rows_planned"] - session["rows_with_records"]
    what = (f"{new}: {session['rows_with_records']} rows of {DEVICE_DISPLAY[session['mac']['model']]}"
            + (f", {without} without a number and with a reason" if without else ""))
    if left := [top for top in left if not top.startswith("._")]:      # what tar on a Mac writes beside each file
        say(f"left behind: {shown(left, 9)}")
    if args.check:
        return 0, f"OK {what}; " + ("here already" if here else "not here yet") + "; nothing written (--check)", None
    if here and committed(ROOT, rel, contents):
        return 0, f"here and committed already, nothing changed: {what}", None
    if not here:
        bring(os.path.join(ROOT, rel), contents)
        say(f"written: {rel} ({len(contents)} files)")
    return 0, what, rel


def started(folder):
    """When a folder's session began. One that cannot say goes last and is refused by its own check."""
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
        return parse_time(read_json(os.path.join(folder, "SESSION.json")).get("started")).timestamp()
    return float("inf")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+", metavar="FOLDER", help="a finished folder of ./bench cloud-week from another Mac")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--check", action="store_true", help="every check, nothing written")
    how.add_argument("--no-post", action="store_true", help="bring the folders into results/raw and stop there")
    ap.add_argument("--user", default=getpass.getuser(), help="account for the privacy rules (default: this account)")
    args = ap.parse_args(argv)
    folders = [os.path.realpath(folder) for folder in args.folders]
    for folder in folders:
        if not os.path.isdir(folder):
            say(f"no such folder: {folder}")
            return 2
        if os.path.dirname(folder) == os.path.realpath(os.path.join(ROOT, RAW)):
            say("the folder is in results/raw already: give the one that `./bench cloud-week` wrote")
            return 2
    branch = git(ROOT, "rev-parse", "--abbrev-ref", "HEAD")[1].strip()
    if not args.check and not args.no_post and branch != "main":
        say(f"this checkout is on {branch or 'no branch'}; the page is made from main: nothing done")
        return 2
    codes, posts = [], []
    for folder in sorted(folders, key=started):
        code, line, rel = take(args, folder)
        codes.append(code)
        say(line)
        posts += [rel] if rel else []
    if args.no_post or not posts:
        return max(codes)
    code = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "dashboard_post.py"), *posts, "--user", args.user], cwd=ROOT).returncode
    if code == UNSEEN:
        say(f"done: {len(posts)} folders; {NO_DROPS}, the next post whose check works looks into them too")
    elif code:
        say(f"HELD: dashboard_post.py ended with {code}; the folders stay, and the same call posts them again"
            + (". A folder that it holds back holds back the others too: call again without it" if len(posts) > 1 else ""))
        code = 3
    else:
        say(f"done: {len(posts)} folder{'s' * (len(posts) > 1)}")
    return max(*codes, code)


if __name__ == "__main__":
    sys.exit(main())

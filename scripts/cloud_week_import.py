#!/usr/bin/env python3
"""cloud_week_import — one finished folder of `./bench cloud-week` into results/raw, then the post.

  python3 scripts/cloud_week_import.py FOLDER|FILE.tar.gz [--check | --no-post]
  python3 scripts/cloud_week_import.py --new SETTINGS.json [--check | --no-post]

--new reads the weekly run's bucket, oldest first. Committed runs are skipped. A held post is tried again.
A refusal gives exit 1 even when a later archive succeeds. Otherwise the first nonzero code stands.
An archive must contain a single folder of its own name, with at most 20,000 entries and 128 MiB of files.
The folder is `<results>/raw/<date>-cloud-<word>-<device>-<android|ios>/`: records in app-path-*/, SESSION.json
(cloud-week-session.v1), ddp/. The word is the setting `name` (week), or `release` for the run a new release starts.
`./bench cloud-week` calls its hook with exactly that one argument, so this script is
the hook of a checkout that keeps the records and renders a page from them:

  "hook": "python3 <checkout>/scripts/cloud_week_import.py"

In this order; the first step that says no ends it, and nothing is written before every check has passed:

  read     SESSION.json is closed (complete, or partial: a job failed and the others count) and names this folder, this
           device and its jobs; every record parses, is a schema-v1 record of this device with its Device Run session and
           job, and names the phone it ran on. A missing log, reply or Android model checksum, or an invalid
           measurement, leaves that record out of every number. More than half such records stops the import.
           The records and the configurations
           with a number are as many as SESSION.json counts, each of the others has a reason in it, no record comes from a
           session it does not name or from outside the run's own days, and ddp/ has the document and the output of each
           session
  twice    no record id and no execution's pass stands in the folder two times, or in another campaign of results/raw
  private  the account name and this host's device ids are replaced exactly as scripts/dashboard_post.py does; after
           that no path of a person's or a host's own folder is left, no id of an Apple device, and no serial number: no
           field that holds one, and no word or piece of a word in any file or file name whose sha256 is a serialSha256 of
           the records, in capital or small letters
  pins     main is fetched; the version pins that the week's plan took are noted when main had the same versions at that time, so
           that a pin that moves during the week does not hold it. Any other week is refused while this checkout has other versions
           for its first record than main: by the old ones an older program's numbers would pass. (Main cannot be fetched:
           nothing is noted, and the check reads this checkout's pins, whatever main has)
  bring    the known files are copied beside results/raw and moved in with one rename. The originals of scrubbed logs
           (ddp-raw/), an execution's whole logcat.txt, the system log of each launch (run1_logcat.txt; two thirds of a week's
           bytes, and no number is read from it), system.log and an iPhone's crash reports never come along, nor does the script
           that a unit ran (turns.sh: each record names its own command, wrapper.log has the order). SESSION.json is written in the
           form the job's own sessions have (dashboard-job-session.v1, platform ddp), with the run's own account of
           its jobs and of the rows without a number under `cloud_week`; amounts of money stay behind
  post     scripts/dashboard_post.py over the dir: session_check, the commit with results/summary, and each later step as
           ops/autopilot/switch.json and the checkout's own switch.local.json allow

A folder that is here already changes nothing: the same bytes, committed, are exit 0; the same bytes, not committed (a
post that was held or cut), go to the post again; other bytes under the same name are refused. Only the version pins in
SESSION.json may be new: a week that was held without them gets them at the next call.

Exit codes: 0 here (and posted), 1 refused, nothing written, 2 usage, 3 here, but the post held it or a later step of
the post failed (its log and REVIEW.md say why), 4 here and posted, but its check for drops in speed ended with an error: the
next post looks into this folder too, nothing is to be done. The last line always says what happened.
"""
import argparse
import collections
import contextlib
import io
import datetime
import getpass
import glob
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import other_repository  # noqa: E402
import published_devices  # noqa: E402
import measured_files  # noqa: E402
from cloud_week import archives  # noqa: E402
import switches  # noqa: E402
from bench_common import DEVICE_DISPLAY  # noqa: E402
import render_leaderboard  # noqa: E402
import run_flags  # noqa: E402
from build_summary import as_csv_row, context_tokens_of, device_row, why_no_number  # noqa: E402
from dashboard_post import (LOGCAT_FORMS, NO_DROPS, PUSH_BRANCH, SWITCH_REL, UNSEEN, device_forms, fetch_main, json_values,  # noqa: E402
                            name_forms, names_only, substitute)
from session_check import JOB, SESSION_SCHEMA, Repo, newest_litert, parse_time, registry_pin, sitting_day  # noqa: E402

RAW = os.path.join("results", "raw")
CLOUD_SCHEMA = "cloud-week-session.v1"
PIN_FILES = ("android/engine-pins.json", "windows/engine-pins.json", "environment.lock.json")     # as session_check.py reads them
# <date>-cloud-<the setting `name`, or release>-<device>[-r<run>, a second run of one day]-<system>
NAME = re.compile(r"(\d{4}-\d{2}-\d{2})-cloud-(?!first-|[a-z0-9]*dashboard)[a-z0-9]{1,16}-(.+)-(android|ios)")      # "dashboard" is the job's word for our own phones
OTHER_NAME = re.compile(r"\d{4}-\d{2}-\d{2}-cloud-(?:[a-z0-9]{1,16}-.+-mac|first-.+)")      # the Mac that starts the run; a first look of two runs
OS_NAME = {"android": "android", "ios": "ios"}      # the folder's last word -> the start of a record's systemName
# what a campaign dir of results/raw holds; anything else in the folder stays where it is and is named in the output
TOP_FILES = re.compile(r"(?:SESSION\.json|list\.cells|extra-pins\.json|FAILURES\.txt|FLAGGED\.txt|SKIPPED\.txt|console_[^/]+\.txt)")
TOP_DIRS = re.compile(r"app-path-[\w-]+|device-jsonl|ddp")
LAUNCH_LOG = r"(?:^|/)run\d+(?:_p\d+)?_logcat\.txt$"      # what the whole phone wrote during one launch
JOB_SCRIPT = r"(?:^|/)ddp-out/turns\.sh$"            # made from list.cells for the unit; each record names its own command
RECORDS = ("app-path-*", "device-jsonl")           # where scripts/build_summary.py reads them
POST_WRITES = {"REVIEW.md", "text_screen.json", "reply_fell.json"}     # files the post adds to a dir
HOURS = datetime.timedelta(hours=1)
SPEEDS = ("decodeTokensPerSecond", "promptTokensPerSecond")
# a folder of one person or one host; USER is what the scrub leaves, runner is every GitHub-hosted machine's
PRIVATE_PATH = re.compile(r"/(?:Users|home)/(?!(?:USER|runner|Shared)(?![\w.-]))[\w.-]+|/private/(?:tmp|var)/[\w.-]+|/var/folders/\w+")
SERIAL_FIELD = re.compile(r"(?i)^(?:android_?)?serial(?:_?(?:no|number))?$|^udid$")
SERIAL_LINE = re.compile(r"(?i)\b(?:ro\.(?:boot\.)?serialno|serial ?number|udid)\b[\"'\]]*\s*[:=]\s*[\"'\[]*([0-9A-Za-z-]{6,})")
WORD = re.compile(r"[0-9A-Za-z]{6,}")
PIECES = range(8, 21)      # how long a serial number is that stands inside a longer word
DIGEST = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# an Apple device id: a chip number that starts with four zeros, or any word of its form
APPLE_ID = re.compile(r"(?i)0000[0-9a-f]{4}-[0-9a-f]{16}|(?<![0-9a-z])[0-9a-f]{8}-[0-9a-f]{16}(?![0-9a-z])")
SHA = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """exit 1: the reasons, one per line"""


def shown(items, n=3):
    items = sorted(items)
    return ", ".join(map(str, items[:n])) + (f" and {len(items) - n} more" if len(items) > n else "")


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- read

def arm_base(runtime):
    return re.sub(r"-(?:cpu|gpu|npu)$", "", runtime)


def file_of(rec):
    """The model file: its sha256 where the record or its Device Run job has one (an iPhone app hashes nothing), else its name."""
    model, ddp = rec.get("model") or {}, (rec.get("conditions") or {}).get("ddp") or {}
    sha = model.get("sha256") or ddp.get("modelSha256")
    return measured_files.model_sha256(sha) if measured_files.is_sha256(sha) else file_name(rec)


def file_name(rec):
    model = rec.get("model") or {}
    return os.path.basename(str(model.get("file") or model.get("primaryFile") or ""))


def row_of(rec):
    """What makes two records runs of one configuration."""
    c, model = rec.get("conditions") or {}, rec.get("model") or {}
    metrics = rec.get("metrics") or {}
    value = metrics.get("contextTokensConfigured")
    if isinstance(value, float) and not math.isfinite(value):
        metrics = {}
    return (rec.get("runtime"), rec.get("engineVersion"), c.get("engineBuild") or "", model.get("id"), file_of(rec),
            rec.get("task"), context_tokens_of(rec, metrics))


def has_speed(rec):
    return any(type(v) in (int, float) and v > 0 for v in ((rec.get("metrics") or {}).get(k) for k in SPEEDS))


def rows_in(records):
    """-> (the configurations with a number, those whose every run ended without one). A row that starts warm is one of its own."""
    rows = collections.defaultdict(bool)
    for rel, rec in records:
        rows[row_of(rec), "__warm" in os.path.basename(rel)] |= has_speed(rec)
    return [k for k, v in rows.items() if v], [k for k, v in rows.items() if not v]


def phone_of(rec):
    """The phone a record ran on: the hash of its serial number, else the one execution that held it."""
    return (rec.get("device") or {}).get("serialSha256") or ((rec.get("conditions") or {}).get("ddp") or {}).get("executionId")


def pass_of(rec):
    """One pass of one launch on the platform: two records with the same are one measurement."""
    d = (rec.get("conditions") or {}).get("ddp") or {}
    return (d.get("executionId"), rec.get("runtime"), rec.get("engineVersion"), file_of(rec),
            rec.get("task"), rec.get("timestamp"), (rec.get("conditions") or {}).get("iterationIndex"))


def record_faults(rec, device, platform, sessions, engines):
    """What keeps a parsed record from being a run of this folder."""
    if not isinstance(rec, dict):
        return ["not a record"]
    dev, cond, model = (rec.get(k) if isinstance(rec.get(k), dict) else {} for k in ("device", "conditions", "model"))
    ddp = [d if isinstance(d, dict) else {} for d in (dev.get("ddp"), cond.get("ddp"))]
    out = []
    if rec.get("schemaVersion") != 1:
        out.append("not schema v1")
    missing = [n for n, v in (("id", rec.get("id")), ("runtime", rec.get("runtime")), ("engineVersion", rec.get("engineVersion")),
                              ("model.id", model.get("id")), ("model file", file_of(rec)), ("task", rec.get("task")),
                              ("device.modelIdentifier", dev.get("modelIdentifier")), ("conditions.ddp.jobId", ddp[1].get("jobId")),
                              ("conditions.ddp.executionId", ddp[1].get("executionId"))) if not (isinstance(v, str) and v)]
    if missing:
        out.append("no " + ", ".join(missing))
    if any(d.get("deviceId") != device for d in ddp):
        out.append(f"of device {shown({str(d.get('deviceId')) for d in ddp})}, not {device}")
    if not str(dev.get("systemName") or "").lower().startswith(OS_NAME[platform]):
        out.append(f"systemName {dev.get('systemName')!r} in a folder for {platform}")
    if ddp[1].get("sessionId") not in sessions:
        out.append(f"from session {ddp[1].get('sessionId')}, which SESSION.json does not name")
    if not phone_of(rec):
        out.append("does not name its phone")
    versions = {k: v for k, v in engines.items() if k and (rec.get("runtime") or "").startswith(arm_base(k))}
    if not any(rec.get("engineVersion") in v for v in versions.values()):
        out.append(f"{rec.get('runtime')} {rec.get('engineVersion')} is not among SESSION.json's engines")
    return out


def measurement_faults(rec, platform, path, folder):
    """What is wrong with this measurement alone, once its identity has been checked."""
    out = []
    if platform == "android" and not measured_files.is_sha256(rec["model"].get("sha256")):
        out.append("missing or invalid sha256 of the model file")
    for key, label in (("rawLog", "raw log"), ("decodedText", "decoded reply")):
        ref = (rec.get("provenance") or {}).get(key)
        if not ref:
            if key == "rawLog" and platform == "android":
                out.append("the record names no raw log")
        elif os.path.isabs(ref) or ".." in ref.split("/"):
            raise Refused(f"unsafe {key} path in a record")
        elif not any(os.path.isfile(p) and os.path.getsize(p) for p in
                     (os.path.join(os.path.dirname(path), ref), os.path.join(folder, ref))):
            out.append(f"the {label} is missing or empty")
    metrics = rec.get("metrics") or {}
    speeds = [metrics.get(k) for k in SPEEDS]
    if any(isinstance(v, float) and not math.isfinite(v) for v in metrics.values()) or any(
            v is not None and (type(v) not in (int, float) or v < 0) for v in (*speeds, metrics.get("firstTokenLatencyMS"))):
        out.append("a speed or latency is invalid or a measurement is not finite")
    return out


def session_faults(s, name):
    m = NAME.fullmatch(name)
    if not m:
        return [f"the folder's name is not <date>-cloud-<week|release|a name>-<device>-<android|ios>: {name}"]
    if s.get("schema") != CLOUD_SCHEMA:
        return [f"SESSION.json: schema {s.get('schema')!r}, not {CLOUD_SCHEMA}"]
    out = []
    if s.get("state") not in ("complete", "partial"):       # partial: closed, and a job of it failed; its rows have a reason each
        out.append(f"SESSION.json: state {s.get('state')!r}: only a closed folder with numbers is brought in")
    if os.path.basename(str(s.get("campaign") or "").rstrip("/")) != name:
        out.append(f"SESSION.json is of {s.get('campaign')!r}, not of this folder")
    if not s.get("device") or m[2] != s["device"] and not m[2].startswith(f"{s['device']}-r") or s.get("platform") != m[3]:
        out.append(f"SESSION.json is of {s.get('device')} ({s.get('platform')}), the folder's name says {m[2]} ({m[3]})")
    start, end = parse_time(s.get("started")), parse_time(s.get("ended"))
    if not start or not end or end < start:
        out.append(f"SESSION.json: started {s.get('started')!r}, ended {s.get('ended')!r}")
    shapes = {"jobs": list, "engines": dict, "rows_without_number": list, "list": dict}
    out += [f"SESSION.json: no {k}" for k, t in shapes.items() if not isinstance(s.get(k), t)]
    out += [f"SESSION.json: {k} {s.get(k)!r} is not a count" for k in ("records", "rows_planned", "rows_with_records")
            if not isinstance(s.get(k), int) or isinstance(s.get(k), bool) or s[k] < 0]
    if not out:
        if any(not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", sid)
               for j in s["jobs"] if isinstance(j, dict) and (sid := j.get("session"))):
            out.append("SESSION.json: invalid session id")
        bad = [j for j in s["jobs"] if not isinstance(j, dict) or not j.get("name") or not j.get("state")]
        out += [f"SESSION.json: {len(bad)} jobs without a name or a state"] if bad or not s["jobs"] else []
        if any(not isinstance(r, dict) or not r.get("row") or not r.get("reason") or "record" in r for r in s["rows_without_number"]):
            out.append("SESSION.json: invalid planned row or missing reason")
    return out


def platform_faults(folder, session, records, restore=None):
    """ddp/ has the document and some output of each session that a record or a complete job names, whatever else a session left."""
    documents = set()
    for path in glob.glob(os.path.join(glob.escape(folder), "ddp", "session-*.json")):
        try:
            documents.add(str(read_json(path).get("name")).rsplit("/", 1)[-1])
        except (OSError, ValueError, AttributeError):
            pass
    named = {r["conditions"]["ddp"]["sessionId"] for _, r in records} | {j["session"] for j in session["jobs"] if j["state"] == "complete" and j.get("session")}

    def has_output(s):
        return any(not archives.LEFT_OUT.search(os.path.join(base, f)) for base, _, files in os.walk(os.path.join(folder, "ddp", s)) for f in files)

    bare = [s for s in named if s not in documents or not has_output(s)]
    if bare and restore and named <= documents:
        restore(folder, session, bare)
        if any(not has_output(s) for s in bare):
            raise Refused("session outputs are no longer in the bucket")
        return []
    return [f"ddp/ lacks the document or the output of {len(bare)} sessions ({shown(bare, 1)}): a cut folder"] if bare else []


def read_folder(folder, restore=None):
    """-> (SESSION.json, [(path in the folder, record)]); Refused with every reason found."""
    name = os.path.basename(folder)
    try:
        session = read_json(os.path.join(folder, "SESSION.json"))
    except FileNotFoundError:
        raise Refused("no SESSION.json: the run never closed this folder")
    except (OSError, ValueError) as e:
        raise Refused(f"SESSION.json does not parse ({e}): a cut folder")
    faults = session_faults(session if isinstance(session, dict) else {}, name)
    if faults:
        raise Refused("\n".join(faults))
    device, platform = session["device"], session["platform"]
    sessions = {j.get("session") for j in session["jobs"]} - {None, ""}
    records, by_fault, excluded = [], collections.defaultdict(list), {}
    # a run that a second start picked up again says when that start was: its first jobs are older, not older than its name
    start = min(parse_time(session["started"]), parse_time(name[:10] + "T00:00:00Z")) - HOURS
    end = parse_time(session["ended"]) + HOURS
    for path in sorted(p for d in RECORDS for p in glob.glob(os.path.join(glob.escape(folder), d, "*.json"))):
        rel = os.path.relpath(path, folder)
        try:
            rec = read_json(path)
        except (OSError, ValueError):
            by_fault["does not parse: a cut folder"].append(rel)
            continue
        found = record_faults(rec, device, platform, sessions, session["engines"])
        when = parse_time(rec.get("timestamp")) if isinstance(rec, dict) else None
        if when is None or not start <= when <= end:
            found.append("measured outside the hours SESSION.json gives")
        if not found and (reasons := measurement_faults(rec, platform, path, folder)):
            excluded[rel] = ", ".join(reasons)
        for f in found:
            by_fault[f].append(rel)
        records.append((rel, rec))
    faults = [f"{len(names)} records: {f} ({shown(names, 1)})" for f, names in by_fault.items()]
    if not faults and len({r["device"]["modelIdentifier"] for _, r in records}) > 1:
        faults.append("records name different phone models")
    if not records and not faults:
        faults.append("no records")
    if not faults:
        if len(records) != session["records"]:
            faults.append(f"SESSION.json counts {session['records']} records, the folder holds {len(records)}: a cut folder")
        faults += platform_faults(folder, session, records, restore)
        if 2 * len(excluded) > len(records):
            faults.append(f"more than half the records are bad ({len(excluded)} of {len(records)})")
        # Check the original inventory before adding reasons. An invalid speed may have
        # been the only one for a configuration the session counted.
        numbers, none = rows_in(records)
        affected = {(row_of(r), "__warm" in os.path.basename(rel)) for rel, r in records if rel in excluded}
        possible = set(numbers) | affected
        usable = [(rel, rec) for rel, rec in records if rel not in excluded]
        # a run that a flag keeps out of every number has a speed and is none, and so is a row that a table leaves empty; older sessions
        # counted them
        count, _ = rows_in([(rel, rec) for rel, rec in usable if not why_no_number(os.path.join(folder, rel), rec)])
        cells = collections.defaultdict(list)
        for rel, rec in usable:
            if row := device_row(os.path.join(folder, rel), rec, {}, campaign="one"):
                cells[row_of(rec), "__warm" in os.path.basename(rel)].append(as_csv_row(row))
        count = [k for k in count if render_leaderboard.has_number(cells[k], render_leaderboard.on_lab_phone(cells[k][0]))]
        if not len(count) <= session["rows_with_records"] <= len(possible):
            faults.append(f"SESSION.json counts {session['rows_with_records']} configurations with a number, the folder holds {len(possible)}: a cut folder")
        missing = max(session["rows_planned"] - session["rows_with_records"], len(set(none) - affected))
        if missing > len(session["rows_without_number"]):
            faults.append(f"{missing} planned configurations have no number and only {len(session['rows_without_number'])} a reason")
        faults += twice(records)
    if faults:
        raise Refused("\n".join(faults))
    if excluded:
        session["rows_with_records"] = len(count)
        session["rows_without_number"].extend({"row": rel, "record": rel, "reason": reason} for rel, reason in excluded.items())
    return session, records


# ---------------------------------------------------------------- twice

def pass_keys(rec):
    """Compare both witnesses. A missing checksum must not hide a copy of the same pass."""
    key = pass_of(rec)
    yield key
    if name := file_name(rec):
        yield (*key[:3], (rec["model"].get("id"), name), *key[4:])


def twice(records):
    out, ids, passes = collections.Counter(), set(), set()
    for _, rec in records:
        if rec["id"] in ids:
            out["record id"] += 1
        keys = set(pass_keys(rec))
        if passes & keys:
            out["pass of one execution"] += 1
        ids.add(rec["id"])
        passes.update(keys)
    return [f"{n} records repeat a {what} of the same folder" for what, n in out.items()]


def counted_before(repo, name, records):
    """The campaigns of results/raw, this one left out, that hold one of these records or passes: {campaign: how many}."""
    ids, passes, seen = {r["id"] for _, r in records}, {key for _, r in records for key in pass_keys(r)}, collections.Counter()
    executions = {p[0] for p in passes}
    raw = os.path.join(repo, RAW)
    for path in (p for d in RECORDS for p in glob.iglob(os.path.join(glob.escape(raw), "*", d, "*.json"))):
        campaign = os.path.relpath(path, raw).split(os.sep)[0]
        if campaign == name or not os.path.isdir(os.path.join(raw, campaign, "ddp")):
            continue
        try:
            rec = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and (rec.get("id") in ids or (
                ((rec.get("conditions") or {}).get("ddp") or {}).get("executionId") in executions and not passes.isdisjoint(pass_keys(rec)))):
            seen[campaign] += 1
    return dict(seen)


# ---------------------------------------------------------------- what comes along

def stays_behind():
    return re.compile(f"{archives.LEFT_OUT.pattern}|{LAUNCH_LOG}|{JOB_SCRIPT}")


def files_of(folder):
    """-> ({path in the folder: its file}, the top names left behind). A link is never followed."""
    out, left = {}, []
    for top in sorted(os.listdir(folder)):
        path = os.path.join(folder, top)
        if os.path.islink(path) or not (TOP_FILES.fullmatch(top) and os.path.isfile(path) or TOP_DIRS.fullmatch(top) and os.path.isdir(path)):
            left.append(top)
            continue
        if os.path.isfile(path):
            out[top] = path
        for base, _, names in os.walk(path):
            for n in names:
                file = os.path.join(base, n)
                rel = os.path.relpath(file, folder)
                if os.path.islink(file):
                    raise Refused(f"{rel} is a link")
                if not stays_behind().search(rel.replace(os.sep, "/")):
                    out[rel] = file
    return out, left


def without_money(value):
    """A reason names the limit in dollars where the limit stopped a job; the page looks for the words that stand here."""
    if isinstance(value, dict):
        return {k: without_money(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_money(v) for v in value]
    return re.sub(r"over the limit of \S+ dollars", "over the spending limit", value) if isinstance(value, str) else value


def pins_of(session, records):
    """-> ({"commit", "on_main_at"}, "") when the plan of the week took the versions that main had pinned at that time, as a sitting of
    the weekly job notes them (session_check.py, taken): then a pin that moves later does not hold the week. Else (None, why), and the
    check reads the pins that this checkout had at the first record. Refused, when main had other versions at that record than this
    checkout has for it: an older program's week would pass here. Versions are compared as the check reads them, so that a pin file
    in which only a note changed is no other."""
    first = min((r["timestamp"] for _, r in records), key=parse_time)
    runtimes, day, repo = sorted({r["runtime"] for _, r in records}), sitting_day(os.path.basename(session["campaign"]), parse_time(first)), Repo(ROOT)
    repo.registry_commits()

    def newest(before, where):
        return git(ROOT, "log", "-1", "--first-parent", "--format=%H", f"--before={before}", where, "--", *PIN_FILES)[1].strip()

    def versions(commit):
        pins, lock, _ = repo.registry_at(parse_time(first), day, commit)
        if not lock.get("arms") or (session["platform"] == "android" and not pins.get("android_pins")):
            raise Refused("cannot read the version pins for this run")
        return [registry_pin(session["platform"], rt, pins, lock, day)[0] for rt in runtimes] + [newest_litert(pins, lock, day)[1]]

    took, main = session.get("pins"), "HEAD"
    if took is not None and (not isinstance(took, dict) or not DIGEST.fullmatch(str(took.get("commit"))) or not parse_time(took.get("at"))):
        raise Refused("SESSION.json has unreadable version pins")
    if git(ROOT, "remote", "get-url", "origin")[0] == 0:
        if fetch_main(ROOT)[0]:
            versions(None)
            return None, "main could not be fetched"
        main = f"refs/remotes/origin/{PUSH_BRANCH}"
    commit = (took or {}).get("commit")
    if commit and DIGEST.fullmatch(commit) and git(ROOT, "merge-base", "--is-ancestor", commit, "HEAD")[0] == 0:
        # a plan made in a clone of depth 1 names that clone's only commit; the check takes nothing but the change of the pins itself
        commit = git(ROOT, "log", "-1", "--first-parent", "--format=%H", commit, "--", *PIN_FILES)[1].strip() or commit
        then = newest(took["at"], main)
        if then and versions(commit) == versions(then):
            return {"commit": commit, "on_main_at": took["at"]}, ""
    here, there = newest(first, "HEAD"), newest(first, main)
    local = versions(here)
    if there and local != versions(there):
        raise Refused(f"main had other versions pinned at the first record ({there[:8]}) than this checkout has for it ({here[:8] or 'none'}): "
                      "bring the checkout to main, and the same call brings the week in")
    return None, "main had other versions when it was made, or its commit is not here" if commit else "it does not say which ones it took"


def job_session(session, records, contents):
    """SESSION.json as scripts/dashboard_job.py writes a lab phone's, so that every reader of results/raw knows it."""
    name = os.path.basename(session["campaign"].rstrip("/"))
    device = session["device"]
    ident = records[0][1]["device"]["modelIdentifier"]
    jobs = [{k: without_money(j.get(k)) for k in ("name", "rows", "state", "reason", "session", "minutes_billed") if j.get(k) not in (None, "")}
            for j in session["jobs"]]
    minutes = [j["minutes_billed"] for j in jobs if isinstance(j.get("minutes_billed"), (int, float))]
    # the rows as they ran, a new release's among them; the list they were made from is named under cloud_week
    listed = f"{RAW}/{name}/list.cells" if "list.cells" in contents else str(session["list"].get("file") or "")
    return {
        "campaign": f"{RAW}/{name}", "phase": "payload", "cells": listed,
        # a key of its own: the weekly lab session of the job (s26-ddp) reads only sessions of its own key
        "device_key": f"cloud-week-{device}",
        "device_display": f"{session.get('device_name') or DEVICE_DISPLAY.get(ident, ident)} (DDP {device})",
        "device_identifier": f"{ident} (DDP {device})",
        "platform": "ddp", "attempt": 1, "started": session["started"], "ended": session["ended"],
        "admitted": True, "verdict": "COMPLETED",
        "reason": "cloud-week: lab phones, no session anchor; each run carries its cap marks and the text check",
        "anchor": None, "runner_exit": 0,
        # a planned configuration without a number has its reason in cloud_week.rows_without_number (scripts/session_check.py reads both)
        "cells_expected": session["rows_planned"], "cells_with_records": session["rows_with_records"], "records": session["records"],
        "ddp": {"id": device, "sessions": sorted({r["conditions"]["ddp"]["sessionId"] for _, r in records}),
                "jobs": len(jobs), "device_minutes": round(sum(minutes), 1)},
        "cloud_week": {"schema": CLOUD_SCHEMA, "run": session.get("run"), "state": session["state"],
                       "list": {k: session["list"].get(k) for k in ("file", "sha256")},
                       "engines": session["engines"], "jobs": jobs, "rows_planned": session["rows_planned"],
                       "rows_without_number": without_money(session["rows_without_number"])},
        "schema": SESSION_SCHEMA, "job": JOB,
    }


def clean(rel, data, user):
    """The bytes of a file as the post would leave them; Refused when a name stands where a JSON value would change."""
    if b"\0" in data[:8192]:
        return data
    forms = (name_forms(user) if user and user != "USER" else []) + device_forms()
    forms += LOGCAT_FORMS if "logcat" in os.path.basename(rel) else []
    text = data.decode("utf-8", "surrogateescape")
    new, n = substitute(text, forms)
    if n:
        before = json_values(text)
        if before is not None and not names_only(before, (json_values(new) or [None]), forms):
            raise Refused(f"{rel}: the account name stands where replacing it changes the file's values")
    return new.encode("utf-8", "surrogateescape")


def fields(value):
    """Every (key, value) of a JSON document."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from fields(v)
    elif isinstance(value, list):
        for v in value:
            yield from fields(v)


def has_serial(text, hashes, known):
    """Is a word of the text, or a piece of one, the serial number of a phone of the records, in capital or small letters? known: the words
    looked at before."""
    for word in set(WORD.findall(text)):
        if word not in known:
            pieces = {word}
            if re.search(r"\d", word) and not DIGEST.fullmatch(word):
                pieces |= {word[i:i + n] for n in PIECES for i in range(len(word) - n + 1)}
            known[word] = any(hashlib.sha256(p.encode()).hexdigest() in hashes for piece in pieces for p in {piece, piece.upper(), piece.lower()})
        if known[word]:
            return True
    return False


def private_faults(contents, records):
    """No serial number and no private path in what would be written. contents: {path: bytes}."""
    hashes = {str((r.get("device") or {}).get("serialSha256")) for _, r in records}
    known, by_fault = {}, collections.defaultdict(list)
    for rel, data in contents.items():
        if has_serial(rel, hashes, known) or APPLE_ID.search(rel):
            by_fault["the number of a phone in a file's name"].append(f"in {rel.split('/')[0]}")
            continue
        if b"\0" in data[:8192]:
            by_fault["a binary file"].append(rel)
            continue
        text = data.decode("utf-8", "surrogateescape")
        if PRIVATE_PATH.search(text):
            by_fault["a path of a person's or a host's own folder"].append(rel)
        if has_serial(text, hashes, known):
            by_fault["the serial number of a phone"].append(rel)
        if APPLE_ID.search(text):
            by_fault["the id of an Apple device"].append(rel)
        plain = any(not SHA.fullmatch(m[1]) for m in SERIAL_LINE.finditer(text))
        if rel.endswith((".json", ".jsonl")):
            plain = plain or any(SERIAL_FIELD.search(k) and isinstance(v, str) and v and not SHA.fullmatch(v) and not v.startswith("<")
                                 for doc in json_values(text) or [] for k, v in fields(doc))
        if plain:
            by_fault["a field for a serial number that holds no hash"].append(rel)
    # never the value itself: this text goes into logs
    return [f"{len(names)} files: {f} ({shown(names, 1)})" for f, names in by_fault.items()]


# ---------------------------------------------------------------- bring

def same_dir(there, contents):
    """Does the dir hold exactly these bytes (the post's own files apart)?"""
    have = {os.path.relpath(os.path.join(base, n), there) for base, _, names in os.walk(there) for n in names}
    if have - POST_WRITES != set(contents):
        return False
    return all(open(os.path.join(there, rel), "rb").read() == data for rel, data in contents.items())


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")}
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout


def but_for_the_pins(there, contents):
    """Does the dir hold these bytes, but for the version pins in its SESSION.json? A week is held without them, too."""
    try:
        with open(os.path.join(there, "SESSION.json"), "rb") as fh:
            have = fh.read()
        docs = [{k: v for k, v in json.loads(d).items() if k != "pins"} for d in (have, contents["SESSION.json"])]
    except (OSError, ValueError, AttributeError):
        return False
    return docs[0] == docs[1] and same_dir(there, {**contents, "SESSION.json": have})


def committed(repo, rel, contents):
    """Is every file of the dir in HEAD, with these bytes?"""
    rc, out = git(repo, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", rel)
    names = {os.path.relpath(p, rel) for p in out.split("\0") if p}
    return rc == 0 and set(contents) <= names and git(repo, "diff", "--quiet", "HEAD", "--", rel)[0] == 0


def bring(there, contents):
    """Write the dir beside results/raw and move it in with one rename."""
    stage = os.path.join(os.path.dirname(os.path.dirname(there)), f".incoming-{os.path.basename(there)}-{os.getpid()}")
    try:
        for rel, data in contents.items():
            path = os.path.join(stage, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)
        os.makedirs(os.path.dirname(there), exist_ok=True)
        os.rename(stage, there)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def nightly_still_on(repo, device):
    """The schedule's own weekly session of the same lab phone, while this checkout's switches turn it on -> (its key, the file
    that turns it on), else None."""
    try:
        switch = switches.read(os.path.join(repo, SWITCH_REL))
        devices = read_json(os.path.join(repo, "ops", "dashboard-v1", "schedule.json"))["devices"]
    except (OSError, ValueError, KeyError, AttributeError):
        return None
    key = next((key for key, d in devices.items() if isinstance(d, dict) and d.get("platform") == "ddp" and d.get("ddp_id") == device), None)
    return (key, switch.source["ddp_weekly"]) if key and switch.values["ddp_weekly"] else None


def say(text):
    print(f"cloud-week import: {text}", flush=True)


def run(args):
    if args.new is not None:
        return from_bucket(args)
    folder = os.path.realpath(args.folder)
    if os.path.isdir(folder):
        code, line = run_folder(args, folder)
    elif args.folder.endswith(".tar.gz") and os.path.isfile(folder):
        name = os.path.basename(args.folder).removesuffix(".tar.gz")
        try:
            with open(folder, "rb") as source:
                code, line = from_archive(args, name, source)
        except OSError:
            code, line = 1, f"REFUSED {name}: cannot read the archive"
    else:
        code, line = 2, f"no such folder or archive: {args.folder}"
    say(line)
    return code or 0


def from_archive(args, name, source, bucket=None):
    limits = archives.Limits()

    def restore(folder, session, missing):
        import cloud
        import run_ddp
        try:
            for sid in sorted(missing):
                cloud.pull_outputs(bucket, os.path.join(folder, "ddp"), sid, sid, limits=limits, left_out=stays_behind())
        except archives.Invalid as exc:
            raise Refused(f"session outputs: {exc}") from exc
        except (cloud.StoreError, OSError, SystemExit) as exc:
            raise Refused("session outputs are missing or unreadable") from exc
        if session["platform"] == "android":
            run_ddp.scrub_campaign(folder)

    try:
        with tempfile.TemporaryDirectory() as scratch:
            folder = archives.unpack(source, name, scratch, limits)
            return run_folder(args, folder, restore if bucket else None)
    except archives.Invalid as exc:
        return 1, f"REFUSED {name}: {exc}"
    except (OSError, ValueError, TypeError, LookupError, AttributeError, RecursionError, OverflowError):
        return 1, f"REFUSED {name}: cannot read the archive or its records"


def from_bucket(args):
    """Only the outcome goes to the screen. Storage errors and the post can quote account names."""
    drivers = os.path.join(os.path.dirname(__file__), "cloud_week")
    if drivers not in sys.path:
        sys.path.insert(0, drivers)
    import settings
    from store import Bucket
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            s = settings.load(args.new)
            bucket = Bucket(s["bucket"], s["name"])
            listed = sorted(bucket.list("raw/"))
    except (Exception, SystemExit):
        say("cannot list the archives, check the settings and the sign-in")
        return 2

    def report(line):
        for value in (s["project"], s["bucket"].removeprefix("gs://").split("/")[0]):
            if value:
                line = line.replace(value, "<account>")
        say(" ".join(line.splitlines()))

    known = other_repository.folders(ROOT)
    known.update(os.path.basename(d) for d in git(ROOT, "ls-tree", "-d", "--name-only", "HEAD", "--", RAW + "/")[1].splitlines())
    if args.no_post or args.check:
        known.update(os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(glob.escape(ROOT), RAW, "*", "SESSION.json")))
    weeks = [(m[1], size) for path, size in listed if (m := re.fullmatch(r"raw/([^/]+)\.tar\.gz", path))
             and not OTHER_NAME.fullmatch(m[1])]
    if all(name in known for name, _ in weeks):
        say("nothing new")
        return 0
    status = 0
    for name, size in weeks:
        if name in known:
            report(f"{name}: was here")
            continue
        try:
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                if size > archives.MAX_BYTES:
                    raise Refused("archive too large")
                data = bucket.read(f"raw/{name}.tar.gz")
                if data is None or len(data) != size:
                    raise Refused("archive missing or incomplete")
                code, line = from_archive(args, name, io.BytesIO(data), bucket)
        except Refused as exc:
            code, line = 1, str(exc)
        except (Exception, SystemExit):
            code, line = 1, "cannot read the archive from the bucket"
        if code is None:
            report(line)
            continue
        if code in (0, UNSEEN):
            result = line
        else:
            result = "not taken: " + line.removeprefix(f"REFUSED {name}: ").splitlines()[0]
        report(f"{name}: {result}")
        if code == 1 or not status:
            status = code
    return status


def run_folder(args, folder, restore=None):
    name = os.path.basename(folder)
    rel = os.path.join(RAW, name)
    there = os.path.join(ROOT, rel)
    if os.path.realpath(there) == folder:
        return 2, "the folder is in results/raw already: give the one `./bench cloud-week` wrote"
    if OTHER_NAME.fullmatch(name):
        return 0, f"{name} is no lab phone's weekly run: nothing to do here"
    route = other_repository.route(ROOT)
    blocked = other_repository.unpublished(ROOT)
    skip = f"{name}: not taken: unpublished device, no other repository set"
    if not route and blocked.search(name):
        return None, skip
    branch = git(ROOT, "rev-parse", "--abbrev-ref", "HEAD")[1].strip()
    if not args.check and not args.no_post and branch != "main":
        return 2, f"this checkout is on {branch or 'no branch'}; the page is made from main: nothing done"
    try:
        session, records = read_folder(folder, restore)
        files, left = files_of(folder)
        job = job_session(session, records, files)
        unpublished = blocked.search(name + " " + published_devices.identity(job)) or any(
            blocked.search(published_devices.identity(r)) for _, r in records)
        away = route and route.matches(job)
        if unpublished and not route:
            return None, skip
        if (unpublished and not away) or (away and route.lost):
            raise Refused("the other repository is not available for this device")
        target = route.path if away else ROOT
        before = counted_before(ROOT, name, records)
        if away:
            before.update(counted_before(target, name, records))
        if before:
            raise Refused("measurements that are here already: " + ", ".join(f"{n} in {c}" for c, n in sorted(before.items())))
        record_paths = {rel for rel, _ in records}
        if not record_paths <= files.keys():
            raise Refused("a record is outside the files to import")
        contents = {}
        for path, source in files.items():
            if path == "SESSION.json":
                continue
            with open(source, "rb") as fh:
                data = fh.read()
            contents[path] = clean(path, data, args.user)
            if path in record_paths and contents[path] != data:
                raise Refused("a record would be changed by the privacy check")
        pins, why = pins_of(session, records)
        if pins:
            job["pins"] = pins
        doc = json.dumps(job, ensure_ascii=False, indent=1) + "\n"
        contents["SESSION.json"] = clean("SESSION.json", doc.encode(), args.user)
        faults = private_faults(contents, records)
        here = os.path.lexists(there)
        other = here and not same_dir(there, contents)
        if other and not but_for_the_pins(there, contents):
            faults.append(f"{rel} is here with other contents")
        if faults:
            raise Refused("\n".join(faults))
    except (ValueError, TypeError, LookupError, AttributeError, OverflowError, OSError) as e:
        return 1, f"REFUSED {name}: cannot read the folder, records or version pins ({type(e).__name__})"
    except Refused as e:
        reasons = str(e).splitlines()
        for line in reasons:
            say(f"  - {line}")
        return 1, f"REFUSED {name}: {reasons[0]}" + (f" (and {len(reasons) - 1} more)" if len(reasons) > 1 else "") + "; nothing written"
    excluded = run_flags.incomplete_records(job)
    kept = [(path, r) for path, r in records if path not in excluded]
    note = ""
    if excluded:
        note = ", 1 record excluded" if len(excluded) == 1 else f", {len(excluded)} records excluded"
    planned = len(session["rows_without_number"]) - len(excluded)
    what = (f"{name}: {len(kept)} runs of {len(rows_in(kept)[0])} configurations on {len({phone_of(r) for _, r in kept})} lab phones"
            + (f", {planned} without a number and with a reason" if planned else "") + note)
    if left:
        say(f"left behind: {shown(left, 9)}")
    if why:
        say(f"note: the version pins of its plan are not noted, {why}; the check reads the ones this checkout had at the first record")

    def success(line, code=0):
        if args.new:
            line = "would be taken (--check)" if args.check else "taken" + (" (--no-post)" if args.no_post else "")
            if code == UNSEEN:
                line += ", the check for drops failed"
            line += note
        return code, line

    if args.check:
        return success(f"OK {what}; " + ("here already" if here else "not here yet") + "; nothing written (--check)")
    if here and committed(target, rel, contents):
        return success(f"here and committed already, nothing changed: {what}")
    if other and pins:       # held before they were known
        path = os.path.join(there, "SESSION.json")
        with open(path + ".part", "wb") as fh:
            fh.write(contents["SESSION.json"])
        os.replace(path + ".part", path)
        say(f"{rel}/SESSION.json names the version pins of the plan now")
    if not here:
        bring(there, contents)
        say(f"written: {rel} ({len(contents)} files)")
    if args.no_post:
        return success(f"in results/raw, not committed (--no-post): {what}")
    rc = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "dashboard_post.py"), rel, "--user", args.user],
                        cwd=ROOT, capture_output=bool(args.new)).returncode
    on = nightly_still_on(ROOT, session["device"])
    if on:
        say(f"note: the weekly session {on[0]} measures the same lab phone and is still on (ddp_weekly in {os.path.dirname(SWITCH_REL)}/{on[1]}): both are paid for")
    if rc == UNSEEN:
        return success(f"done: {what}; {NO_DROPS}, the next post whose check works looks into them too", UNSEEN)
    if rc:
        return 3, f"HELD {what}: dashboard_post.py ended with {rc}; {rel} stays, and the same call posts it again"
    return success(f"done: {what}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--new", metavar="SETTINGS.json", help="take new archives from the bucket of these settings")
    source.add_argument("folder", nargs="?", help="one finished folder of ./bench cloud-week or its .tar.gz archive")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--check", action="store_true", help="every check, nothing written")
    how.add_argument("--no-post", action="store_true", help="bring the folder into results/raw and stop there")
    ap.add_argument("--user", default=getpass.getuser(), help="the account name that is replaced (default: this account)")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())

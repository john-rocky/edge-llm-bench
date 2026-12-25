#!/usr/bin/env python3
"""Self-test of scripts/cloud_week_import.py: folders in the form ./bench cloud-week writes, made from records of results/raw,
into a small checkout in a temp dir. No device, no network, no gcloud; the checkout this runs from is only read.

  python3 scripts/cloud_week_import_selftest.py                  # every case; the last line says how many
  python3 scripts/cloud_week_import_selftest.py --make DIR       # only write the test folders under DIR/raw/

The test needs the campaigns named by LAB_S26, DESK (a, t and native-t) and DESK_OLD under results/raw/.
Some test jobs combine lab records with renamed records from an attached phone.
Their numbers show whether the join is right. They say nothing about any runtime.
"""
import argparse
import collections
import contextlib
import csv
import datetime
import glob
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import cloud_week_import  # noqa: E402
import run_flags  # noqa: E402
from session_check import Check  # noqa: E402

RAW = os.path.join(ROOT, "results", "raw")
SPACE = uuid.UUID("6f0c51a2-6d0b-4b7e-9d55-0c5c1f0a51ed")
S26, ULTRA = "2026-12-23-cloud-week-m1q-36-android", "2026-12-20-cloud-week-pa3q-35-android"
SECOND = "2026-12-23-cloud-week-pa1q-36-r0002-android"      # a second run of one day; one of its eight jobs failed
LAB_S26 = "2026-12-23-dashboard-v1-s26-ddp-m1q-36-android"
TEXT, FORCED = "long-context-1024-gen256", "native-benchmark-1024x256"
DESK, DESK_OLD = "2026-12-23-dashboard-v1-s26-{}-android", "2026-12-20-dashboard-v1-s26-t-android"
ALL = ("litert-lm-cpu", "litert-lm-gpu", "llama.cpp")
# folder -> (catalog id, the phone's name, the campaign whose phone it is, {job: [(campaign, runtimes, a word of the model id, tasks or None)]})
MADE = {
    S26: ("m1q-36", "Galaxy S26", LAB_S26, {
        "qwen3-0.6b": [(LAB_S26, ALL, "Qwen3-0.6B", None), (DESK.format("a"), ("llama.cpp",), "Qwen3-0.6B", (TEXT,))],
        "qwen3.5-0.8b": [(LAB_S26, ALL, "Qwen3.5-0.8B", None), (DESK.format("t"), ("llama.cpp",), "Qwen3.5-0.8B", (TEXT,)),
                         (DESK.format("native-t"), ALL, "Qwen3.5-0.8B", (FORCED,))],
        "lfm3-1.7b": [(LAB_S26, ALL, "LFM3-1.7B", None), (DESK.format("t"), ("llama.cpp",), "LFM3-1.7B", (TEXT,)),
                      (DESK.format("native-t"), ALL, "LFM3-1.7B", (FORCED,))]}),
    ULTRA: ("pa3q-35", "Galaxy S25 Ultra", LAB_S26, {
        "lfm3-vl-2b": [(LAB_S26, ALL, "LFM3-1.7B", (TEXT,)), (DESK_OLD, ("llama.cpp",), "LFM3-1.7B", (TEXT,))],
        "qwen3.5-0.8b": [(LAB_S26, ALL, "Qwen3.5-0.8B", (TEXT,))]}),
}
MADE[SECOND] = ("pa1q-36", "Galaxy S25", LAB_S26, {f"job-{n}": [(LAB_S26, (arm,), word, (task,))] for n, (arm, word, task) in enumerate([
    (arm, "Qwen3-0.6B", task) for task in (TEXT, "short-chat") for arm in ALL[:2]] + [("litert-lm-cpu", "Qwen3.5-0.8B", TEXT), (
        "litert-lm-gpu", "Qwen3.5-0.8B", TEXT), ("litert-lm-gpu", "LFM3-1.7B", TEXT)], 1)})
IDENT = {ULTRA: "Galaxy S25 Ultra", SECOND: "Galaxy S25"}
# a job that failed: the row as the list writes it, and the reason SESSION.json gives
LOST = {SECOND: ("android litert-lm litert-community/gemma-4-E2B-it-litert-lm native-benchmark-1024x256 backend=gpu engine-build=v0.21.0-pregpu "
              "file=gemma-4-E2B-it.litertlm regime=warm", "no phone of this kind was free for 45 minutes")}
RENAMED = {"lfm3-vl-2b": ("LiquidAI/LFM3-1.7B-GGUF", "LiquidAI/LFM3-VL-2B-GGUF")}    # job -> a desk record's model id, and its test name
# a week with a new release: these runs stand in the folder a second time, as if the release had run beside them
NEW, NEW_JOB = "v0.22.0", (S26, "qwen3-0.6b", "litert-lm-gpu", TEXT)
ROW = ("android litert-lm litert-community/Qwen3-0.6B long-context-1024-gen256 backend=gpu engine-build={0}-pregpu "
       "file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048{1}\n")
# what the runs were measured with; llama.cpp moved between the two days
PINNED, LLAMA = {"litert-lm": "v0.21.0", "llama.cpp": "b13368"}, dict(tag="b13368", since="2026-12-21", previous={"tag": "b12986"})
# what the records of the test folders ran: the made-up checkout pins it, whatever this repository pins by now
RAN = {"litert-lm": "v0.21.0", "llama.cpp": "b13368"}
passed = failed = 0


def ok(cond, what, detail=""):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    if not cond:
        print(f"FAIL  {what}" + (f"\n      {detail}" if detail else ""))


def dump(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def made_id(*parts):
    return str(uuid.uuid5(SPACE, "/".join(map(str, parts))))


def make(out, name):
    """Write the test folder `name` under out/raw/ -> its path."""
    device, phone, lab_campaign, jobs = MADE[name]
    folder = os.path.join(out, "raw", name)
    lab = load(sorted(glob.glob(os.path.join(RAW, lab_campaign, "app-path-*", "*.json")))[0])
    lab["device"]["modelIdentifier"] = IDENT.get(name, lab["device"]["modelIdentifier"])
    engines, times, rows, listed = collections.defaultdict(set), [], set(), []
    for n, (job, sources) in enumerate(jobs.items(), 1):
        unit, session, latest = f"TESTPHONE{n:04d}", f"session-{made_id(name, job)[:8]}", None
        for campaign, runtimes, word, tasks in sources:
            for path in sorted(glob.glob(os.path.join(RAW, campaign, "app-path-*", "*.json"))):
                rec = load(path)
                if rec["runtime"] not in runtimes or word not in rec["model"]["id"] or tasks and rec["task"] not in tasks:
                    continue
                if campaign == lab_campaign:
                    if name == ULTRA:
                        rec["timestamp"] = "2026-12-20" + rec["timestamp"][10:]
                    latest = max(latest or "", rec["timestamp"][:19])
                else:                   # a desk run takes its turn after the lab's runs
                    if job in RENAMED:      # a file of that name nobody knows: the bytes of the real one belong to its own name
                        rec["model"]["id"] = rec["model"]["id"].replace(*RENAMED[job])
                        rec["model"]["sha256"] = hashlib.sha256(rec["model"]["id"].encode()).hexdigest()
                    latest = (datetime.datetime.fromisoformat(latest) + datetime.timedelta(seconds=30)).isoformat()
                    rec["timestamp"] = latest + "Z"
                rec["id"] = made_id(name, job, rec["id"])
                rec["device"] = {**{k: v for k, v in lab["device"].items() if k not in ("ddp", "serialSha256")},
                                 **{k: v for k, v in rec["device"].items() if k.startswith("battery")},
                                 "serialSha256": hashlib.sha256(unit.encode()).hexdigest(),
                                 "ddp": {"deviceId": device, "buildFingerprint": lab["device"]["ddp"]["buildFingerprint"]}}
                rec["conditions"]["ddp"] = {"sessionId": session, "jobId": made_id(name, job), "executionId": made_id(name, job, "execution"),
                                            "deviceId": device, "runIndex": (rec["conditions"].get("ddp") or {}).get("runIndex")}
                rec["provenance"].pop("ddpSessionDir", None)
                dump(os.path.join(folder, "app-path-android", os.path.basename(path)), rec)
                if (name, job, rec["runtime"], rec["task"]) == NEW_JOB:
                    later = datetime.datetime.fromisoformat(rec["timestamp"][:19]) + datetime.timedelta(seconds=7)
                    twin = dict(rec, id=made_id(rec["id"], NEW), engineVersion=NEW, timestamp=later.isoformat() + "Z",
                                conditions=dict(rec["conditions"], engineBuild=f"{NEW}-pregpu", engineCommand=re.sub(
                                    r"/engines/[^/\s:]+/", f"/engines/{NEW}-pregpu/", rec["conditions"]["engineCommand"])))
                    dump(os.path.join(folder, "app-path-android", re.sub(r"_(20\d\d-)", rf"__beside{NEW}_\1", os.path.basename(path), count=1)), twin)
                    engines["litert-lm"].add(NEW)
                    rows.add((job, NEW, rec["model"]["sha256"], rec["task"]))
                for key in ("rawLog", "decodedText"):
                    if rec["provenance"].get(key):
                        shutil.copy(os.path.join(os.path.dirname(path), rec["provenance"][key]), os.path.join(folder, "app-path-android"))
                engines[re.sub(r"-[cg]pu$", "", rec["runtime"])].add(rec["engineVersion"])
                times.append(rec["timestamp"][:19])
                rows.add((job, rec["runtime"], rec["model"]["sha256"], rec["task"]))
        listed.append({"name": job, "rows": sum(r[0] == job for r in rows), "state": "complete", "reason": "", "session": session,
                       "minutes_estimated": 20, "minutes_billed": 18.5, "dollars": 1.54})
        dump(os.path.join(folder, "ddp", f"session-{n}.json"), {"name": f"projects/made-up/locations/global/sessions/{session}"})
        write(f"ddp/{session}/{job}/ddp-out/turns.txt", "a b\n")(folder)
    if name == NEW_JOB[0]:
        write("list.cells", ROW.format("v0.21.0", "") + ROW.format(NEW, f" beside={NEW}"))(folder)
    without = [{"row": f"{phone} llama.cpp-gpu Qwen3-0.6B", "reason": "over the limit of 30 dollars" if name == S26 else "test data: this row was not run"}]
    if name in LOST:
        row, why = LOST[name]
        without = [{"row": row, "reason": why}]
        listed.append({"name": "job-8", "rows": [row], "state": "failed", "reason": why, "session": None, "minutes_estimated": 20,
                       "minutes_billed": 0, "dollars": 0})
        write("app-path-android/FAILURES.txt", f"{' '.join(row.split()[1:4])} ddp={device} session=session-0 job=job-8 no-job-report\n")(folder)
    dump(os.path.join(folder, "SESSION.json"), {
        "schema": "cloud-week-session.v1", "run": "0001", "device": device, "device_name": phone, "platform": "android", "campaign": name,
        "started": min(times) + "Z", "ended": max(times) + "Z", "state": "partial" if name in LOST else "complete", "engines": {k: sorted(v) for k, v in engines.items()},
        "list": {"file": "ddp-weekly-v1.cells", "sha256": "0" * 64}, "jobs": listed, "rows_planned": len(rows) + 1,
        "records": len(records_of(folder)), "rows_with_records": len(rows), "rows_without_number": without,
        "money": {"price_per_minute": 0.083, "estimated": 5.0, "most": 9.0, "billed": 4.6, "week_so_far": 4.6, "limit": 25}})
    return folder


# ---------------------------------------------------------------- a small checkout

def clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(top, *args, at=None):
    dates = {"GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at} if at else {}
    p = subprocess.run(["git", "-C", top, *args], capture_output=True, text=True, env={**clean_env(), **dates})
    if p.returncode:
        raise SystemExit(f"git {' '.join(args)}: {p.stderr}")
    return p.stdout


def pin(top, engine, label):
    """ENGINE's pin in the checkout becomes LABEL; a label that the registry does not have gets the entries of the one before it."""
    path = os.path.join(top, "android", "engine-pins.json")
    pins, before = load(path), None
    before, pins["android_pins"][engine] = pins["android_pins"][engine], label
    for name in [n for n in pins[engine] if n == before or n.startswith(f"{before}-")]:
        pins[engine].setdefault(label + name[len(before):], pins[engine][name])
    dump(path, pins)
    path = os.path.join(top, "environment.lock.json")
    lock = load(path)
    for block in lock["arms"][engine].values():
        if isinstance(block, dict):
            block.update({k: label for k, v in block.items() if v == before})
    dump(path, lock)


def checkout(tmp, name="bench"):
    """The code, the registries and one campaign of this checkout, committed on main in a repository of its own."""
    top = os.path.join(tmp, name)
    for d in ("scripts", "android/bench", "android/ddp", "models", "ops", "schema", "matrices", "devices", "methodology", "prompts/text"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(top, d), ignore=shutil.ignore_patterns("__pycache__", "local-paths.json"))
    for f in ("environment.lock.json", "android/engine-pins.json", ".gitignore"):
        shutil.copy(os.path.join(ROOT, f), os.path.join(top, f))
    for engine, label in RAN.items():
        pin(top, engine, label)
    dump(os.path.join(top, "ops", "autopilot", "switch.json"), {"push_bench": False, "push_page": False, "publish": False, "page_repo": "",
                                                              "ddp_weekly": False, "ddp_max_sessions": 0})
    os.makedirs(os.path.join(top, "results", "raw"))
    shutil.copytree(os.path.join(RAW, LAB_S26), os.path.join(top, "results", "raw", LAB_S26))
    subprocess.run([sys.executable, "scripts/build_summary.py"], cwd=top, check=True, capture_output=True)
    # the runs in these folders are of the releases of their days: the pins stay on them here, whatever this checkout pins by now
    pins, lock = (load(os.path.join(top, f)) for f in ("android/engine-pins.json", "environment.lock.json"))
    pins["android_pins"].update(PINNED)
    lock["arms"]["llama.cpp"].update(LLAMA)
    dump(os.path.join(top, "android/engine-pins.json"), pins)
    dump(os.path.join(top, "environment.lock.json"), lock)
    git(top, "init", "-q", "-b", "main")
    git(top, "config", "user.name", "test")
    git(top, "config", "user.email", "test@example.com")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "start")
    return top


def call(top, folder, *flags):
    """The command as the hook starts it -> (exit code, last line, output)."""
    p = subprocess.run([sys.executable, os.path.join(top, "scripts", "cloud_week_import.py"), folder, *flags], capture_output=True, text=True,
                       env=clean_env())
    lines = [ln for ln in (p.stdout + p.stderr).splitlines() if ln.strip()]
    return p.returncode, lines[-1] if lines else "", p.stdout + p.stderr


def call_here(top, folder, *flags):
    """The same in this process, for the many calls that end before the post."""
    cloud_week_import.ROOT, said = top, io.StringIO()
    with contextlib.redirect_stdout(said):
        rc = cloud_week_import.main([folder, *flags])
    return rc, said.getvalue().strip().splitlines()[-1], said.getvalue()


def state(top):
    """Every file of the checkout outside .git and logs/, by content."""
    out = {}
    for base, dirs, names in os.walk(top):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__") and not (base == top and d == "logs")]
        for n in names:
            with open(os.path.join(base, n), "rb") as fh:
                out[os.path.relpath(os.path.join(base, n), top)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def records_of(folder):
    return sorted(glob.glob(os.path.join(folder, "app-path-*", "*.json")))


# ---------------------------------------------------------------- the cases

def record(edit):
    """Change the folder's first record."""
    def do(folder):
        path = records_of(folder)[0]
        rec = load(path)
        edit(rec)
        dump(path, rec)
    return do


def session(**new):
    def do(folder):
        path = os.path.join(folder, "SESSION.json")
        dump(path, dict(load(path), **new))
    return do


def write(name, data):
    def do(folder):
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode())
    return do


def cut_record(folder):
    path = records_of(folder)[3]
    with open(path, "rb+") as fh:
        fh.truncate(os.path.getsize(path) // 2)


def drop_row(folder):
    """All records of one configuration gone, as after a copy that stopped."""
    first = load(records_of(folder)[0])
    for p in records_of(folder):
        r = load(p)
        if (r["runtime"], r["model"]["sha256"], r["task"]) == (first["runtime"], first["model"]["sha256"], first["task"]):
            os.remove(p)


def no_speeds(folder):
    """Every run of one configuration ended without a speed, and SESSION.json counts a number for it."""
    first = load(records_of(folder)[0])
    for p in records_of(folder):
        r = load(p)
        if (r["runtime"], r["model"]["sha256"], r["task"]) == (first["runtime"], first["model"]["sha256"], first["task"]):
            dump(p, dict(r, metrics={"coldRun": True}))


def drop_records(folder):
    """Two records of a configuration that keeps others gone."""
    rows = collections.defaultdict(list)
    for p in records_of(folder):
        r = load(p)
        rows[r["runtime"], r["model"]["sha256"], r["task"]].append(p)
    for p in max(rows.values(), key=len)[1:3]:
        os.remove(p)


def repeat_record(folder):
    path = records_of(folder)[0]
    shutil.copy(path, path.replace(".json", "_copy.json"))


def crashed(rec):
    """The record of a launch whose engine ended with an error before it counted a token."""
    rec["metrics"].update({k: None for k in ("promptTokenCount", "generatedTokenCount", "decodeTokensPerSecond", "promptTokensPerSecond", "firstTokenLatencyMS")
                           if k in rec["metrics"]})
    rec["conditions"].update(exitCode=3, protocolFlags=["engine-exit-3", "prompt-token-count-mismatch", "decode-token-count-mismatch"])
    if "gpuAccelerator" in rec["conditions"]:
        rec["conditions"].update(gpuAccelerator="unknown", gpuAcceleratorLine=None)
    return rec


def crashes(folder):
    """One launch of a LiteRT-LM row on the processor crashed, and every launch of one on the GPU, both of the task whose token counts the checker reads
    -> the row without a number."""
    kept, lost = (sorted(p for p in records_of(folder) if (r := load(p))["runtime"] == arm and r["task"] == FORCED and "0.8B" in r["model"]["id"])
                  for arm in ("litert-lm-cpu", "litert-lm-gpu"))
    assert len(kept) > 1 and lost, (kept, lost)
    for path in (kept[0], *lost):
        dump(path, crashed(load(path)))
    row = {"row": "android litert-lm litert-community/Qwen3.5-0.8B native-benchmark-1024x256 backend=gpu", "reason": f"every run failed, exit code 3 ({len(lost)} of {len(lost)} runs)"}
    s = load(os.path.join(folder, "SESSION.json"))
    session(state="partial", rows_with_records=s["rows_with_records"] - 1, rows_without_number=[*s["rows_without_number"], row])(folder)
    return row


def same_pass(folder):
    path = records_of(folder)[0]
    dump(path.replace(".json", "_again.json"), dict(load(path), id=made_id("another id")))


def an_original(folder):
    """A record that results/raw has under another campaign."""
    src = sorted(glob.glob(os.path.join(RAW, LAB_S26, "app-path-android", "*.json")))[0]
    record(lambda r: r.update(id=load(src)["id"]))(folder)


REFUSALS = [
    ("a run without one number", session(state="failed"), "state 'failed'"),
    ("a folder that is not closed", session(state=None), "state None"),
    ("no SESSION.json", lambda f: os.remove(os.path.join(f, "SESSION.json")), "no SESSION.json"),
    ("SESSION.json cut off", write("SESSION.json", '{"schema": "cloud-week'), "does not parse"),
    ("another folder's SESSION.json", session(campaign="2026-12-13-cloud-week-pa3q-35-android"), "not of this folder"),
    ("SESSION.json of another phone", session(device="m1q-36"), "the folder's name says pa3q-35"),
    ("a record cut off", cut_record, "does not parse"),
    ("a configuration's records missing", drop_row, "the folder holds"),
    ("two records of a configuration missing", drop_records, "SESSION.json counts 27 records, the folder holds 25"),
    ("a run that did not count its records", session(records=None), "records None is not a count"),
    ("ddp/ missing", lambda f: shutil.rmtree(os.path.join(f, "ddp")), "the output of 2 sessions"),
    ("the documents of the sessions missing", lambda f: [os.remove(p) for p in glob.glob(os.path.join(f, "ddp", "session-*.json"))], "the output of 2 sessions"),
    ("the output of one session missing", lambda f: shutil.rmtree(sorted(glob.glob(os.path.join(f, "ddp", "session-*", "")))[0]), "the output of 1 sessions"),
    ("a log outside the folder", record(lambda r: r["provenance"].update(rawLog="../log")), "unsafe rawLog"),
    ("unreadable pins", session(pins={"commit": "bad"}), "unreadable version pins"),
    ("a planned configuration without records or reason", session(rows_without_number=[]), "only 0 a reason"),
    ("a record twice", repeat_record, "repeat a record id"),
    ("one pass under two ids", same_pass, "repeat a pass of one execution"),
    ("a record of another campaign", an_original, f"here already: 1 in {LAB_S26}"),
    ("a record from a session nobody named", record(lambda r: r["conditions"]["ddp"].update(sessionId="session-other")), "does not name"),
    ("a different model identifier", record(lambda r: r["device"].update(modelIdentifier="other")), "different phone models"),
    ("a serial on an excluded record", record(lambda r: (r["model"].update(sha256=None), r["device"].update(serial="ABCD1234567"))),
     "field for a serial number"),
    ("an unverified copy of the same pass", lambda f: (same_pass(f), record(lambda r: r["model"].update(sha256=None))(f)),
     "repeat a pass of one execution"),
    ("a record of another phone model", record(lambda r: r["device"]["ddp"].update(deviceId="m1q-36")), "not pa3q-35"),
    ("a record of another week", record(lambda r: r.update(timestamp="2026-12-13T10:00:00Z")), "outside the hours"),
    ("a record without its phone", record(lambda r: (r["device"].pop("serialSha256"), r["conditions"]["ddp"].pop("executionId"))),
     "does not name its phone"),
    ("a version nobody named", record(lambda r: r.update(engineVersion="v0.99.0")), "is not among SESSION.json's engines"),
    ("a configuration that lost its speeds", no_speeds, "a cut folder"),

    ("a serial number in its field", record(lambda r: r["device"]["ddp"].update(serial="ABCD1234567")), "field for a serial number"),
    ("a serial number in a log, under no name", write("FAILURES.txt", "unit TESTPHONE0001 went away\n"), "the serial number of a phone"),
    ("a serial number in small letters", write("FAILURES.txt", "unit testphone0001 went away\n"), "the serial number of a phone"),
    ("a serial number with a letter joined at its end", write("ddp/wrapper.log", "unit TESTPHONE0001x went away\n"), "the serial number of a phone"),
    ("a serial number inside a word", write("ddp/wrapper.log", "log_unitTESTPHONE0001log\n"), "the serial number of a phone"),
    ("a serial number in a file's name", write("ddp/TESTPHONE0001.txt", "x\n"), "in a file's name"),
    ("an Apple device id in a log, under no name", write("FAILURES.txt", "unit 00008150-000A1B2C3D4E5F60 went away\n"), "the id of an Apple device"),
    ("an Apple device id in small letters with a letter joined", write("ddp/wrapper.log", "00008150-000a1b2c3d4e5f60x\n"), "the id of an Apple device"),
    ("a serial number in a property list", write("ddp/provenance.txt", "[ro.serialno]: [48XYZTEST99]\n"), "field for a serial number"),
    ("another host's home folder", write("ddp/plan-1.json", '{"cells": "/home/somebody/bench/x.cells"}'), "own folder"),
    ("a temp folder of the host", write("ddp/plan-1.json", '{"out": "/private/tmp/run-1/x"}'), "own folder"),
    ("a binary file", write("ddp/blob.dat", b"\x00\x01\x02"), "a binary file"),
    ("a link", lambda f: os.symlink("/etc/hosts", os.path.join(f, "ddp", "hosts")), "is a link"),
]


def read_by_the_checker(runs, rt="litert-lm-gpu"):
    """What session_check's two rules on LiteRT-LM's runs find in a cell: (counts, accelerator, flags) per run."""
    check = Check.__new__(Check)
    check.findings, check.notes, check.path, check.texts, check.repo = [], [], ".", {}, argparse.Namespace(top=".")
    items = [("run.json", {"task": FORCED, "runtime": rt, "model": {"id": "a/b"}, "provenance": {},
                   "metrics": {"contextTokensConfigured": 2048, "promptTokenCount": counts and counts[0], "generatedTokenCount": counts and counts[1]},
                   "conditions": {"gpuAccelerator": accelerator, "protocolFlags": flags}}) for counts, accelerator, flags in runs]
    check.check_cell_protocol("cell", items, rt, FORCED)
    check.check_cell_gpu_accelerator("cell", items, "android", rt)
    return [f["rule"] for f in check.findings]


def checker_cases():
    good, wrong = ((1024, 256), "prebuilt-dynamic", []), ((1024, 128), "prebuilt-dynamic", [])
    for flag in ("engine-exit-3", "engine-exit--9", "engine-timeout"):
        crash = (None, "unknown", [flag])
        for what, runs, rules in (("one launch", [good, crash], []), ("every launch", [crash, crash], []), ("a crash beside wrong counts", [crash, wrong], ["protocol-off"]),
                                  ("wrong counts and a crash in one run", [good, ((1024, 128), "prebuilt-dynamic", [flag])], ["protocol-off"]),
                                  ("a crash beside a static accelerator", [crash, ((1024, 256), "static-source", [])], ["gpu-accelerator-static"])):
            ok(read_by_the_checker(runs) == rules, f"the checker, {flag}: {what}", read_by_the_checker(runs))
    for flags in ([], ["engine-exit-0"], ["prompt-token-count-mismatch"]):
        ok(read_by_the_checker([good, (None, "unknown", flags)]) == ["protocol-off", "gpu-accelerator-static"], f"a run without counts that did not crash is read: {flags}")


def packed(folder, extra=None, select=cloud_week_import.archives.member):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        tar.add(folder, os.path.basename(folder), filter=select)
        if extra:
            tar.addfile(extra)
    return data.getvalue()


def archives(tmp, top, good, start):
    path = os.path.join(tmp, ULTRA + ".tar.gz")
    with open(path, "wb") as fh:
        fh.write(packed(good))
    rc, last, text = call(top, path, "--check")
    ok(rc == 0 and f"OK {ULTRA}: 27 runs" in last, "a whole archive passes the folder checks", text)
    for limit in ("MAX_BYTES", "MAX_FILES"):
        with mock.patch.object(cloud_week_import.archives, limit, 1):
            rc, last, text = call_here(top, path, "--check")
            ok(rc == 1 and "too many" in last, limit, text)
    for member, kind, reason in [(ULTRA + "/link", tarfile.SYMTYPE, "link"), (ULTRA + "/hard", tarfile.LNKTYPE, "link"),
                                 (ULTRA + "/fifo", tarfile.FIFOTYPE, "special"), (ULTRA + "/../out", tarfile.REGTYPE, "outside"),
                                 ("/outside", tarfile.REGTYPE, "outside"), ("other/file", tarfile.REGTYPE, "outside")]:
        extra = tarfile.TarInfo(member)
        extra.type = kind
        if extra.issym() or extra.islnk():
            extra.linkname = ULTRA + "/SESSION.json"
        with open(path, "wb") as fh:
            fh.write(packed(good, extra))
        rc, last, text = call_here(top, path, "--no-post")
        ok(rc == 1 and reason in last, f"archive refused: {member}", text)
    ok(state(top) == start, "archive checks and refusals wrote nothing in the checkout")


def cases(tmp, part=None):
    good = make(os.path.join(tmp, "results"), ULTRA)
    top = checkout(tmp)
    start = state(top)
    if part in (None, "refused"):
        archives(tmp, top, good, start)
        checker_cases()
        refused(tmp, top, good, start)
    if part in (None, "incomplete"):
        incomplete(tmp, shutil.copytree(good, os.path.join(tmp, "measurement", ULTRA)))
    if part in (None, "brought"):
        brought(top, good, start)
    if part in (None, "moves"):
        pin_moves(tmp)
    if part in (None, "failed"):
        failed_job(top, make(os.path.join(tmp, "results"), SECOND))
    if part in (None, "crashed"):
        crashed_launches(top, make(os.path.join(tmp, "results"), S26))


def refused(tmp, top, good, start):
    for what, spoil, reason in REFUSALS:
        bad = os.path.join(tmp, "bad", ULTRA)
        shutil.copytree(good, bad)
        spoil(bad)
        rc, last, text = call_here(top, bad)
        ok(rc == 1 and last.startswith(f"cloud-week import: REFUSED {ULTRA}") and reason in text, f"refused: {what}", text)
        ok(not re.search("(?i)TESTPHONE|ABCD1234567|48XYZTEST99|A1B2C3D4", text), f"no serial number in the output: {what}")
        shutil.rmtree(os.path.dirname(bad))
    ok(state(top) == start, "no refusal wrote anything")

    renamed = os.path.join(tmp, "x", "2026-12-20-my-folder")
    shutil.copytree(good, renamed)
    ok(call(top, renamed)[0] == 1, "refused: a folder with another name")
    os.rename(renamed, os.path.join(tmp, "x", "2026-12-20-cloud-dashboard-pa3q-35-android"))
    rc, last, _ = call(top, os.path.join(tmp, "x", "2026-12-20-cloud-dashboard-pa3q-35-android"))
    ok(rc == 1 and "the folder's name is not" in last, "refused: a name the page reads as our own phones'", last)
    ok(call(top, os.path.join(tmp, "nowhere"))[0] == 2, "no such folder is a usage error")
    for other in ("2026-12-20-cloud-week-this-mac-mac", "2026-12-20-cloud-first-pa3q-35-android"):
        os.makedirs(os.path.join(tmp, other))
        rc, last, _ = call(top, os.path.join(tmp, other))
        ok(rc == 0 and "nothing to do here" in last, f"no lab phone's weekly run: no error, nothing done: {other}", last)

    # the run a new release starts, a setting `name` of one's own, a second run of one day whatever the run is called
    for name in ("2026-12-20-cloud-release-pa3q-35-android", "2026-12-20-cloud-mine-pa3q-35-android", "2026-12-20-cloud-release-pa3q-35-rv0.22.0-android"):
        other = os.path.join(tmp, "x", name)
        shutil.copytree(good, other)
        session(campaign=name)(other)
        rc, last, text = call(top, other, "--check")
        ok(rc == 0 and last.startswith(f"cloud-week import: OK {name}: 27 runs"), f"taken: {name}", text)
        session(device="pa3q-3")(other)
        rc, last, text = call(top, other, "--check")
        ok(rc == 1 and "the folder's name says" in text, f"refused: {name} of another phone", text)

    rc, last, text = call(top, good, "--check")
    ok(rc == 0 and "OK" in last and "nothing written" in last and state(top) == start, "--check says OK and writes nothing", text)

    git(top, "checkout", "-q", "-b", "side")
    rc, last, _ = call(top, good)
    ok(rc == 2 and "main" in last and state(top) == start, "a checkout on another branch posts nothing", last)
    git(top, "checkout", "-q", "main")


def incomplete(tmp, good):
    top = checkout(tmp, "incomplete")
    there = os.path.join(top, "results", "raw", ULTRA)
    folder = shutil.copytree(good, os.path.join(tmp, "incomplete-week", ULTRA))
    paths = records_of(folder)
    # Repeat the launches under distinct executions. One record can have several faults.
    for i in range(len(paths), 198):
        r = load(paths[i % len(paths)])
        r["id"] = made_id("repeat", i)
        r["conditions"]["ddp"]["executionId"] = made_id("execution", i)
        dump(os.path.join(folder, "app-path-android", f"repeat-{i}.json"), r)
    session(records=198)(folder)
    paths = records_of(folder)
    for i, path in enumerate(paths[:100]):
        if i in (4, 99):
            rc, last, text = call(top, folder, "--check")
            ok(rc == 0 and f"{i} records excluded" in last and not os.path.exists(there),
               f"{i} bad records of 198 pass the check without writing", text)
        if i == 4:
            archive = os.path.join(tmp, ULTRA + ".tar.gz")
            with open(archive, "wb") as fh:
                fh.write(packed(folder))
        r = load(path)
        r["model"]["sha256"] = None
        if i >= 4:
            r["metrics"]["decodeTokensPerSecond"] = -1
        dump(path, r)
    rc, last, text = call(top, folder, "--no-post")
    ok(rc == 1 and "more than half" in last and not os.path.exists(there), "100 bad records stop the import", text)
    rc, last, text = call(top, archive, "--no-post")
    ok(rc == 0 and "194 runs" in last and "4 records excluded" in last, "four null checksums in an older archive", text)
    s = load(os.path.join(there, "SESSION.json"))
    expected = {os.path.relpath(p, folder) for p in paths[:4]}
    missing = s["cloud_week"]["rows_without_number"]
    ok(len(missing) == 5 and {e["record"] for e in missing if "sha256" in e["reason"]} == expected,
       "the four records are named with the original reason for the unmeasured configuration")
    ok(len(records_of(there)) == 198 and all(open(os.path.join(there, rel), "rb").read() == open(os.path.join(folder, rel), "rb").read()
                                             for rel in expected), "the four original records keep their null checksums")
    subprocess.run([sys.executable, "scripts/build_summary.py"], cwd=top, check=True, capture_output=True)
    with open(os.path.join(top, "results", "summary", "device-runs.csv"), newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r["campaign"] == f"results/raw/{ULTRA}"]
    flagged = {os.path.relpath(r["source"], r["campaign"]) for r in rows if run_flags.INCOMPLETE in run_flags.left_out(r)}
    ok(len(rows) == 198 and flagged == expected, "only the four records get the flag that ends a run", flagged)

    # Exercise the actual post, including its own log checks.
    other = checkout(tmp, "post-incomplete")
    for path, key, value in zip(records_of(good), ("rawLog", "decodedText", "decodeTokensPerSecond", "firstTokenLatencyMS"),
                                ("missing.log", "missing.txt", float("nan"), -1)):
        r = load(path)
        r["provenance" if isinstance(value, str) else "metrics"][key] = value
        dump(path, r)
    rc, last, text = call(other, good)
    ok(rc == 0 and "4 records excluded" in last, "the post accepts missing evidence and impossible measurements", text)


def brought(top, good, start):
    there = os.path.join(top, "results", "raw", ULTRA)

    # what stays behind, what is replaced
    user, run = "somebody", os.path.join("ddp", "session-1", "j01", "execution-000")
    for name, data in (("ddp/plan-1.json", '{"cells": "/Users/somebody/code/x.cells"}'), ("ddp-raw/run1_logcat.txt", "TESTPHONE0001"), ("ddp/._plan-1.json", b"\x00\x05"),
                       (f"{run}/logcat.txt", "TESTPHONE0001 and the lab's network"), (f"{run}/system.log", "TESTPHONE0001"),
                       (f"{run}/artifacts/ddp-out/turns.sh", "ARMS='a b'\n"),
                       (f"{run}/BenchmarkApp-2026-12-20.ips", '{"crashReporterKey": "TESTPHONE0001"}'), ("notes.md", "not ours")):
        write(name, data)(good)
    rc, last, text = call(top, good, "--no-post", "--user", user)
    now = state(top)
    names = set(now) - set(start)
    ok(rc == 0 and names and all(p.startswith(f"results/raw/{ULTRA}/") for p in names) and all(now[p] == h for p, h in start.items()),
       "the folder is in results/raw and nothing else changed", text)
    ok(not any(re.search(r"ddp-raw|execution-000|\.ips|\._|notes\.md", p) for p in names) and "left behind: ddp-raw, notes.md" in text,
       "originals of scrubbed logs, whole logs, the script of a unit and unknown files stay behind, and the output says so", text)
    ok(load(os.path.join(there, "ddp", "plan-1.json"))["cells"] == "/Users/USER/code/x.cells", "the account name is replaced")
    ok(len(records_of(there)) == len(records_of(good)) and all(
        load(p) == load(os.path.join(there, "app-path-android", os.path.basename(p))) for p in records_of(good)), "every record arrives with the same values")
    s = load(os.path.join(there, "SESSION.json"))
    ok(s["schema"] == "dashboard-job-session.v1" and s["admitted"] is True and s["ddp"]["id"] == "pa3q-35" and s["device_key"] == "cloud-week-pa3q-35",
       "SESSION.json is in the form of the job's lab sessions, under a key of its own", s)
    ok(s["device_identifier"] == "Galaxy S25 Ultra (DDP pa3q-35)" and s["device_display"] == "Galaxy S25 Ultra (DDP pa3q-35)",
       "SESSION.json names the phone as a lab phone", (s["device_identifier"], s["device_display"]))
    ok(s["cloud_week"]["rows_without_number"] and not re.search(r"dollar|money|price", json.dumps(s)), "it keeps the reasons and no amount of money", s)

    # what the post's own exit code becomes
    real, told = subprocess.run, {}
    for code in (1, cloud_week_import.UNSEEN):
        def ends(cmd, *a, _code=code, **k):
            return subprocess.CompletedProcess(cmd, _code) if any(str(x).endswith("dashboard_post.py") for x in cmd) else real(cmd, *a, **k)
        with mock.patch.object(cloud_week_import.subprocess, "run", ends):
            told[code] = call_here(top, good, "--user", user)[:2]
    ok(told[1][0] == 3 and "HELD" in told[1][1] and told[4][0] == 4 and "HELD" not in told[4][1] and "posts it again" not in told[4][1]
       and told[4][1].startswith("cloud-week import: done") and cloud_week_import.NO_DROPS in told[4][1],
       "posted, and the check for drops ended with an error: said as posted, with a code of its own; held is another", told)

    # the same call goes on where the first one stopped, and a third one changes nothing
    rc, last, text = call(top, good, "--user", user)
    ok(rc == 0 and last.startswith("cloud-week import: done"), "the same folder again: posted", text)
    ok("ddp_weekly" not in text, "no note where no weekly session of the schedule measures this phone")
    head = git(top, "rev-parse", "HEAD")
    ok(git(top, "log", "--format=%s", "-1").startswith("results 2026-12-20 Galaxy S25 Ultra lab units") and not git(top, "status", "--porcelain").strip(),
       "one commit holds the folder and the summary", git(top, "log", "--format=%s", "-1") + git(top, "status", "--porcelain"))
    before = state(top)
    rc, last, text = call(top, good, "--user", user)
    ok(rc == 0 and "nothing changed" in last and state(top) == before and git(top, "rev-parse", "HEAD") == head,
       "a call with a folder that is posted changes nothing", text)

    # what the session check writes into a posted folder does not make it another folder; any other file does
    for name, same in (("reply_fell.json", True), ("text_screen.json", True), ("reply_other.json", False)):
        path = os.path.join(there, name)
        kept = os.path.exists(path)
        if not kept:
            with open(path, "w") as fh:
                fh.write("{}\n")
        rc, last, text = call(top, good, "--check", "--user", user)
        ok((rc == 0 and "here already" in last) if same else (rc == 1 and "other contents" in text),
           f"{name} in the posted folder: {'the same folder' if same else 'another one, refused'}", text)
        if not kept:
            os.remove(path)

    with open(os.path.join(top, "results", "summary", "device-runs.csv"), newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r["campaign"] == f"results/raw/{ULTRA}"]
    ok(len(rows) == len(records_of(good)) and {r["device"] for r in rows} == {"Galaxy S25 Ultra (DDP pa3q-35)"},
       "the summary has one line per record, under the lab phone's own name", len(rows))

    record(lambda r: r["metrics"].update(decodeTokensPerSecond=99.0))(good)
    rc, last, text = call(top, good, "--user", user)
    ok(rc == 1 and "other contents" in last and state(top) == before, "other numbers under the same name are refused", text)


def pin_moves(tmp):
    """The pin moves before the folder is brought in: the week is read by the pins its plan took, unless main had others by then."""
    made = []

    def change(top, *at):
        return git(top, "log", "-1", "--first-parent", "--format=%H", *at, "--", *cloud_week_import.PIN_FILES).strip()

    def week(hours, elsewhere=False, moves=True, shallow=False):
        """A week planned two hours before its first record, and a checkout whose pin moves HOURS from that record; ELSEWHERE: on its
        origin's main only; not MOVES: only a note in the pin file changes; SHALLOW: planned in a clone of depth 1, whose only commit changed
        a word -> (folder, checkout, the pins of the plan)"""
        made.append(hours)
        good, top = make(os.path.join(tmp, f"moves-{len(made)}"), ULTRA), checkout(tmp, f"moved-{len(made)}")
        git(top, "commit", "-q", "--amend", "--no-edit", at="2026-12-01T00:00:00Z")
        first = datetime.datetime.fromisoformat(load(os.path.join(good, "SESSION.json"))["started"][:19])
        plan = {"commit": git(top, "rev-parse", "HEAD").strip(), "at": (first - datetime.timedelta(hours=2)).isoformat() + "Z"}
        if shallow:
            with open(os.path.join(top, "words.md"), "w", encoding="utf-8") as fh:
                fh.write("words\n")
            git(top, "add", "words.md")
            git(top, "commit", "-q", "-m", "words", at=(first - datetime.timedelta(hours=3)).isoformat() + "Z")
            git(tmp, "clone", "-q", "--depth", "1", f"file://{top}", f"{top}-shallow")
            plan["commit"] = change(f"{top}-shallow")
        where = top
        if elsewhere:
            where = f"{top}-origin"
            git(tmp, "clone", "-q", top, where)
            git(top, "remote", "add", "origin", where)
            git(where, "config", "user.name", "test")
            git(where, "config", "user.email", "test@example.com")
        if moves:
            pin(where, "litert-lm", NEW)
        else:
            path = os.path.join(where, "environment.lock.json")
            dump(path, dict(load(path), note="another word"))
        git(where, "commit", "-q", "-am", "pin", at=(first + datetime.timedelta(hours=hours)).isoformat() + "Z")
        return good, top, plan

    def noted(top):
        path = os.path.join(top, "results", "raw", ULTRA, "SESSION.json")
        return load(path).get("pins") if os.path.exists(path) else "no folder"

    def is_posted(got):
        return got[0] == 0 and got[1].startswith("cloud-week import: done")

    def is_held(got):
        return got[0] == 3 and "HELD" in got[1] and "engine-stamp" in got[2]
    for hours, says, good_end, what in (
            (5, True, True, "the pin moves after the week"), (-1.2, True, True, "the pin moves between the week's plan and its first record"),
            (-9, True, False, "the pin had moved before the week, and an older program measured")):
        good, top, plan = week(hours)
        session(pins=plan)(good)
        got = call(top, good)
        ok((is_posted if good_end else is_held)(got), f"{what}: {'posted' if good_end else 'held'}", got[2])
    good, top, plan = week(-1.2)
    got = call(top, good)
    ok(is_held(got) and "it does not say which ones it took" in got[2] and noted(top) is None, "a plan that says nothing of its pins: held, and why", got[2])
    session(pins=plan)(good)
    got = call(top, good)
    ok(is_posted(got) and noted(top) == {"commit": plan["commit"], "on_main_at": plan["at"]}, "a held week whose pins are known now: posted", got[2])
    session(pins=None)(good)
    got = call(top, good)
    ok(got[0] == 0 and "here and committed already" in got[1] and noted(top)["commit"] == plan["commit"] and not git(top, "status", "--porcelain"),
       "a posted week that comes with other pins: nothing changed", got[2])
    good, top, plan = week(5)
    session(pins=plan)(good)
    call(top, good, "--no-post")
    session(pins=None)(good)
    got = call(top, good, "--no-post")
    ok(got[0] == 0 and noted(top)["commit"] == plan["commit"], "pins that were noted once stay", got[2])
    good, top, plan = week(-30, elsewhere=True)
    session(pins=plan)(good)
    got = call(top, good)
    ok(got[0] == 1 and "REFUSED" in got[1] and "main had other versions pinned" in got[1] and noted(top) == "no folder",
       "an older program's week in a checkout with the same old pins: nothing written", got[2])
    git(top, "merge", "-q", "--ff-only", "origin/main")
    got = call(top, good)
    ok(is_held(got), "the same, once the checkout is at main: held", got[2])
    good, top, plan = week(-1.2, elsewhere=True)
    session(pins=plan)(good)
    got = call(top, good)
    ok(is_posted(got) and noted(top)["commit"] == plan["commit"], "a week planned before the move, in a checkout without it: posted", got[2])
    good, top, plan = week(-1.2, shallow=True)
    session(pins=plan)(good)
    took, got = change(top, plan["commit"]), call(top, good)
    ok(is_posted(got) and took != plan["commit"] and noted(top) == {"commit": took, "on_main_at": plan["at"]},
       "a week planned in a clone of depth 1: posted, with the change of the pins that its commit stands on", got[2])
    good, top, plan = week(5, elsewhere=True)
    got = call(top, good)
    ok(is_posted(got) and noted(top) is None, "a plan that says nothing of its pins, and main moved after the week: posted", got[2])
    good, top, plan = week(-30, elsewhere=True, moves=False)
    session(pins=plan)(good)
    got = call(top, good)
    ok(is_posted(got) and noted(top)["commit"] == plan["commit"], "only a note in main's pin file had changed: posted", got[2])
    good, top, plan = week(5)
    git(top, "remote", "add", "origin", f"{top}-nowhere")
    session(pins=plan)(good)
    got = call(top, good)
    ok(is_posted(got) and "main could not be fetched" in got[2] and noted(top) is None, "main cannot be fetched: read by this checkout's pins", got[2])


def failed_job(top, p11):
    """One job of eight failed: the seven others are brought and posted, and the eighth's row has its reason."""
    rc, last, text = call(top, p11)
    s = load(os.path.join(top, "results", "raw", SECOND, "SESSION.json"))
    ok(rc == 0 and "7 configurations on 7 lab phones, 1 without a number and with a reason" in last, "one failed job of eight keeps no other row away", text)
    ok((s["cells_with_records"], s["cells_expected"]) == (7, 8) and s["cloud_week"]["rows_without_number"] == [dict(zip(("row", "reason"), LOST[SECOND]))],
       "seven rows and one reason", s["cloud_week"]["rows_without_number"])
    ok("7/8 configurations" in git(top, "log", "--format=%s", "-1"), "the commit says seven of eight", git(top, "log", "--format=%s", "-1"))


def crashed_launches(top, s26):
    """Launches of LiteRT-LM that crashed keep no other row away. The note that the schedule's own weekly session of this phone is still on, and
    the switch that ends that session: what turns it on is the checkout's own file."""
    own = os.path.join(top, "ops", "autopilot", "switch.local.json")
    dump(own, {"ddp_weekly": True, "ddp_max_sessions": 16})
    lost = crashes(s26)
    rc, last, text = call(top, s26)
    ok(rc == 0 and last.startswith("cloud-week import: done"), "crashed launches of LiteRT-LM keep no other row away", text)
    ok("both are paid for" in text and "s26-ddp" in text and "switch.local.json" in text, "the note on the weekly session that measures the same phone", text)
    s = load(os.path.join(top, "results", "raw", S26, "SESSION.json"))
    ok([r["reason"] for r in s["cloud_week"]["rows_without_number"]] [:1] == ["over the spending limit"] and "dollar" not in json.dumps(s),
       "a job the limit stopped is said without the amount", s["cloud_week"]["rows_without_number"])
    ok(s["cloud_week"]["rows_without_number"][1:] == [lost], "the row whose every launch crashed has its reason", s["cloud_week"]["rows_without_number"])
    ok(s["cells"] == f"results/raw/{S26}/list.cells", "the list that ran, with the new release's rows, is read from the folder", s["cells"])
    probe = ("import sys, datetime; sys.path.insert(0, 'scripts'); import dashboard_job as j; on = j.load_switch()[0]; "
             "print(*j.ddp_due('s26-ddp', {'interval_days': 6}, datetime.datetime(2027, 1, 20), [], on, None))")
    said = []
    for on in (True, False):
        dump(own, dict(load(own), ddp_weekly=on))
        p = subprocess.run([sys.executable, "-B", "-c", probe], cwd=top, capture_output=True, text=True, env=clean_env())
        said.append(p.stdout + p.stderr)
    ok(said[0].startswith("True due:") and said[1].startswith("False off:"), "ddp_weekly false: the schedule's own lab session is never due", said)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--make", metavar="DIR", help="write the test folders under DIR/raw/ and stop")
    ap.add_argument("--part", choices=("refused", "incomplete", "brought", "moves", "failed", "crashed"),
                    help="a part of the cases, for a host with a time limit: what is refused, what is brought and posted, a pin that moves, a week with a failed job, "
                         "one with crashed launches")
    args = ap.parse_args(argv)
    if args.make:
        for name in MADE:
            print(make(args.make, name))
        return 0
    with tempfile.TemporaryDirectory(prefix="cloud-week-import-") as tmp:
        cases(os.path.realpath(tmp), args.part)
    print(f"cloud-week import selftest: {passed} checks passed, {failed} FAILED" if failed else f"cloud-week import selftest OK ({passed} checks)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

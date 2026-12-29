#!/usr/bin/env python3
"""Device-free, network-free selftest of the DDP backend (android/ddp/; design:
results/raw/2026-10-15-ddp-backend-dev/DESIGN.md).

  BENCH_ANDROID_BIN_DIR=<dir with <pinned tag>/> ./android/ddp/selftest.py   # exit 0 = pass; temp kept on failure

1. plan (no subprocess, no network): matrices/dashboard-text-v1.cells on akita-35, m1q-36
   and caiman-35 (no schedule key): their jobs and sessions; skip reasons with their
   key (the GPU rows' side build: side-build-not-wired-on-ddp); each job's --command= = run_campaign.planned_command's engine command, --env / --mask apart;
   the request against the API contract's field names and limits; the engine files against the
   pins (one changed byte stops the plan); the CPU-cap wait per id (devices.json cpucapWaitSeconds:
   m1q-36 0, akita-35 the default 300); --project / --bucket in the plan and the request; bench
   matrix --ddp --dry-run with a gcloud on PATH that must never run, its summary line naming the
   project and bucket passed; run_ddp.model_file itself on a fake HF cache whose snapshot links to a
   blob named by a 64-hex string that is not the file's sha256 (huggingface_hub 2.2.0 names a
   Xet-stored file's blob by its xet hash), through a fake huggingface_hub module (no package, no
   network): the sha256 is the file's, a billed run passes on the Hub's LFS sha256 and stops on another;
   a row's revision= reaches model_file (the cache lookup, the billed download and the Hub's LFS
   sha256 at that commit; one more dry-run line), a row without one stays on main.
   --engine-build <label>: android/scripts/pins_add.py into a temp copy of the pins (the entry, every
   other key byte for byte, its refusals), the plan and record.witness with that copy, bench passing
   the flag; build_litert_lm_main.sh's dry run with a stand-in git (each ref form's label, nothing run
   but ls-remote).
   Paired cells use a fake pinned build and prompt fixture, independently of the installed engine.
2. the wrapper: --print_shell = run_cell.sampler_shell for every planned job, the command arg
   whole or split at its spaces; a host run with stand-in device tools (runs, files, exit codes, a
   failing and a timed-out engine, the budget, bad args; always exit 0).
3. the attached-phone route's FAKESELF campaign (android/bench/selftest.py's fake device tool, round mode)
   for the record layout the DDP records must carry.
4. the billed path against a fake gcloud (a temp dir as the bucket) and a fake Device Run REST
   server: upload of the missing objects only, one POST per session, poll, session, pull, the pulled
   logcats scrubbed (no lab string left beside ddp/, the originals in ddp-raw/, ddp/scrub.json's
   counts), records; a 4xx body kept verbatim; the records' keys, witness, model sha, conditions.ddp,
   conditions.engineCache (built / loaded / GPU not-loaded / GPU loaded / absent), raw log, the 1K
   cell's two iterations and text check, firstEver, the uuid5 ids; --records-only writes the same
   files again; the witness of a changed sha; conditions.engineBuild (record.litert_build_name) of a
   plan-wide --engine-build whose entry stamps another tag's engine_version, not of a label the
   witness did not see or that is its own engineVersion, and a CPU delegate on its GPU signature flagged.
5. scripts/build_summary.py into a temp dir: the device column of a DDP row, never the attached
   phone's; render_leaderboard's tree key and arm_row apart; render_dashboard's devices_for. Then
   render_leaderboard.latest_session on a temp summary of those columns: a cell that mixes version tags
   and a label keeps the newest tag's session (arm_row and render_dashboard.build too), a label-only
   cell keeps timestamp order.
   Before it: android/ddp/test_token_refresh.py (synthetic answers): the token's refresh after a 401, a GET without an answer
   asked again, a POST sent once.
6. android/ddp/scrub.py: each rule on one line and what it keeps; the file form (the original copied
   once, a second scrub writing the same bytes and counts, bytes that are not UTF-8 kept); the CLI.
"""
import collections
import concurrent.futures
import contextlib
import copy
import csv
import glob
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import uuid
from argparse import Namespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, HERE)
# the form before the same-state-rule, which BENCH_TWO_PASS=0 still runs; test_two_pass_ddp.py checks the default
os.environ["BENCH_TWO_PASS"] = "0"
os.environ["BENCH_MEASURED_FILES"] = os.devnull + "/none"   # isolate the fixtures from the real record
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
import run_ddp  # noqa: E402
import short_waits  # noqa: E402
import record  # noqa: E402

TAG = run_cell.load_pins()["android_pins"]["litert-lm"]  # the pinned LiteRT-LM Android tag (android/engine-pins.json)
# a library the pinned build ships (its pins entry's so_files: v0.21.0 carries libwebgpu_dawn.so, the builds before it
# libLiteRtOpenClAccelerator.so), the file the tamper checks change one byte of
PIN_LIB = next(iter(run_cell.load_pins()["litert-lm"][TAG]["so_files"]))
# the pin's engine files: its two tools and its so_files (v0.18.0: seven .so, v0.19.0: five)
ENGINE_FILES = 2 + len(run_cell.load_pins()["litert-lm"][TAG]["so_files"])
import scrub  # noqa: E402

os.environ["BENCH_GPU_MEMORY"] = "0"      # its shell texts have no GPU memory reads; test_ddp_gpu_memory.py has them

DASHBOARD = os.path.join(ROOT, "matrices", "dashboard-text-v1.cells")
FIXTURES = os.path.join(ROOT, "android", "bench", "testdata", "litert-lm")
LEGACY_SHORT_FIXTURE = os.path.join(FIXTURES, "synthetic-v0.18-chat.console.txt")
SHORT_FIXTURE = os.path.join(FIXTURES, "synthetic-v0.21-cpu.console.txt")
LONG_FIXTURE = os.path.join(FIXTURES, "synthetic-v0.18-two.console.txt")
PROJECT = "fake-project"
BUCKET = "gs://fake-bucket"
PAYING = [name for two in run_ddp.billing.PAIRS for name in two]    # a caller's own project and bucket stay out of every case
os.environ["BENCH_LOCAL_PATHS"] = "/no-such-folder/local-paths.json"        # nor what this computer's own file names
# the request's field paths, from the SDK's devicerun v1alpha messages (SessionConfig, JobConfig,
# JobAction, AndroidNativeBinary, InputFile, GcsPath, AllocationConfig, DeviceConfig,
# DeviceRequirement, DeviceAction, AndroidPushFilesDeviceAction(+FileConfig),
# AndroidPullFilesDeviceAction, SessionConfigSessionOutputFileDirectoryConfig); labels are user keys
J = "sessionConfig.jobConfigs[]"
A = J + ".allocationConfig.deviceConfigs[].actions[]"
ALLOWED = {
    "sessionConfig", "sessionConfig.displayName", "sessionConfig.outputDirectoryConfig",
    "sessionConfig.outputDirectoryConfig.gcsOutputDirectory",
    "sessionConfig.outputDirectoryConfig.gcsOutputDirectory.path", "sessionConfig.jobConfigs",
    J + ".displayName", J + ".action", J + ".action.androidNativeBinary",
    J + ".action.androidNativeBinary.androidNativeBinary",
    J + ".action.androidNativeBinary.androidNativeBinary.gcsInputFile",
    J + ".action.androidNativeBinary.androidNativeBinary.gcsInputFile.path",
    J + ".action.androidNativeBinary.args", J + ".action.androidNativeBinary.executionTimeout",
    J + ".allocationConfig", J + ".allocationConfig.deviceConfigs",
    J + ".allocationConfig.deviceConfigs[].requirement", J + ".allocationConfig.deviceConfigs[].requirement.deviceId",
    J + ".allocationConfig.deviceConfigs[].actions",
    A + ".androidPushFiles", A + ".androidPushFiles.fileConfigs", A + ".androidPushFiles.fileConfigs[].sourceFile",
    A + ".androidPushFiles.fileConfigs[].sourceFile.gcsInputFile",
    A + ".androidPushFiles.fileConfigs[].sourceFile.gcsInputFile.path",
    A + ".androidPushFiles.fileConfigs[].destinationPath",
    A + ".androidPullFiles", A + ".androidPullFiles.paths", A + ".androidLogcat",
    J + ".labels", J + ".labels.*"}
DISPLAY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

_fails = []
_count = [0]


def ok(cond, msg):
    _count[0] += 1
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def key_layout(rec):
    out = []
    for k, v in rec.items():
        out += [f"{k}.{sub}" for sub in v] if isinstance(v, dict) else [k]
    return out


def field_paths(obj, prefix=""):
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else k
            if prefix.endswith(".labels"):
                path = prefix + ".*"
            out.add(path)
            out |= field_paths(v, path)
    elif isinstance(obj, list):
        for v in obj:
            out |= field_paths(v, prefix + "[]") if isinstance(v, (dict, list)) else set()
    return out


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)


def plan_args(bin_dir, **kw):
    return Namespace(bin_dir=bin_dir, job_timeout=kw.get("job_timeout", 3600), jobs_per_session=8,
                     dry_run=kw.get("dry_run", True), bucket=BUCKET, project=PROJECT,
                     litert_only=kw.get("litert_only", False))


# ---------------------------------------------------------------- 1. plan

def left_out_on(line, key=None):
    """Whether a list's line names this phone in its exclude-on= (any phone, without `key`)."""
    said = re.search(r" exclude-on=(\S+)", line)
    return bool(said) and (key is None or any(key in part.split(":")[0].split(",") for part in said[1].split(";")))


def flat_rows():
    """The weekly list's LiteRT-LM rows on the pinned flat build: a plan's jobs with --litert-only."""
    with open(DASHBOARD) as f:
        return [x for x in f if x.startswith("android litert-lm ") and "engine-build=" not in x and "anchor=1" not in x]


def check_plan(tmp, bin_dir, models):
    print("--- 1. plan: dashboard cells on akita-35 / m1q-36 / caiman-35 (no subprocess, no network, no HF cache)")
    plans = {}

    def fake_model(model_id, filename, dry_run):  # a selftest file per model name, never the HF cache
        path = models.get(filename)
        if path is None:
            path = models[filename] = os.path.join(tmp, "models", filename)
            write(path, f"weights of {filename}\n")
        return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}

    no_switch = {k: v for k, v in os.environ.items() if k != "BENCH_DDP_ALL_RUNTIMES"}
    with patch.object(subprocess, "run", side_effect=AssertionError("subprocess in a plan")), \
            patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess in a plan")), \
            patch.object(run_ddp, "model_file", fake_model), patch.dict(os.environ, no_switch, clear=True):
        for dev in ("akita-35", "m1q-36", "caiman-35"):
            plans[dev] = run_ddp.plan(DASHBOARD, dev, f"selftest-{dev}-android", plan_args(bin_dir, litert_only=True))
    # the weekly LiteRT-LM GPU rows run the side build v0.21.0-pregpu (engine-build=). With --litert-only a row's side
    # build stays out (side-build-not-wired-on-ddp, ahead of exclude-on), so the CPU rows are the jobs here; the weekly
    # slot runs them all, as every plan does by default (check_weekly_slot)
    # every android llama.cpp row (pinned rows and any beside=<tag> twins, which go when their release becomes
    # the pin) is out with --litert-only: count them from the matrix so a pin move does not stale this check
    with open(DASHBOARD) as f:
        llama_rows = sum(1 for line in f if line.startswith("android llama.cpp "))
    flat, on8a, on_any = flat_rows(), sum(left_out_on(x, "pixel8a") for x in flat_rows()), sum(map(left_out_on, flat_rows()))
    want = {dev: (len(flat) - out, -((out - len(flat)) // 8), llama_rows, on, key) for dev, out, on, key in (
        ("akita-35", on8a, on8a, "pixel8a"), ("m1q-36", 0, 0, None), ("caiman-35", on_any, 0, None))}
    for dev, (jobs, sessions, rt, on, key) in want.items():
        p = plans[dev]
        reasons = [r for _, r, _ in p["skips"]]
        keyed = [(r, k) for _, r, k in p["skips"] if k]
        ok(len(p["jobs"]) == jobs and len(p["sessions"]) == sessions,
           f"{dev}: {len(p['jobs'])} jobs in {len(p['sessions'])} session(s) (want {jobs} / {sessions})")
        ok(reasons.count("runtime-not-wired-on-ddp") == rt and len(keyed) == on
           and all(k == key for _, k in keyed),
           f"{dev}: skips = {rt} llama.cpp rows + {on} exclude-on rows with key {key} "
           f"(got {reasons.count('runtime-not-wired-on-ddp')} + {len(keyed)}: {sorted({k for _, k in keyed})})")
    # a newer release beside the pinned rows (beside=<tag>) runs side builds too: not one of these rows
    sides = {dev: sum(r == "side-build-not-wired-on-ddp" and "beside" not in c["opts"] for c, r, _ in plans[dev]["skips"])
             for dev in want}
    with open(DASHBOARD) as f:
        side_rows = sum(x.startswith("android litert-lm ") and "engine-build=" in x and "beside=" not in x for x in f)
    ok(side_rows and all(n == side_rows for n in sides.values()),
       f"with --litert-only the {side_rows} LiteRT-LM GPU rows on the side build skip as "
       f"side-build-not-wired-on-ddp ({sides})")
    check_weekly_slot(tmp, bin_dir, fake_model)
    unk = [r for _, r, _ in plans["caiman-35"]["skips"] if r == "ddp-device-key-unknown"]
    ok(len(unk) == on_any > 0 and all(j["mask"] == "" for j in plans["caiman-35"]["jobs"]),
       f"caiman-35 (no schedule key): the {on_any} litert-lm CPU rows with an exclude-on skip as ddp-device-key-unknown, "
       f"no mask (got {len(unk)})")
    sched = run_ddp.load_json(run_ddp.SCHEDULE)["devices"]
    bad_cmd, bad_req = [], []
    for dev in ("akita-35", "m1q-36"):
        p = plans[dev]
        mask = sched[p["device"]["scheduleKey"]]["cpu_mask"]
        for j in p["jobs"]:
            full, binname, _ = run_campaign.planned_command(j["cell"])
            env = run_cell.launch_env(None, j["backend"], j["runtime"])
            affinity = f"taskset {run_cell.CPU_MASK} " if run_cell.CPU_MASK else ""
            core = full[len(f"cd {run_cell.DEV_DIR} && {env} {affinity}"):]
            a = dict(x[2:].split("=", 1) for x in j["args"])
            own = run_cell.phone_settings.cpu_mask(j["runtime"], p["device"]["identifier"], mask)
            if (a["command"] != core or a["env"] != env or a["binname"] != binname
                    or a["mask"] != (own or "none") or a["dir"] != run_cell.DEV_DIR):
                bad_cmd.append((dev, j["index"], a["command"], core))
        for s in p["sessions"]:
            body = s["request"]
            extra = field_paths(body) - ALLOWED
            for jc in body["sessionConfig"]["jobConfigs"]:
                nb = jc["action"]["androidNativeBinary"]
                acts = jc["allocationConfig"]["deviceConfigs"][0]["actions"]
                push = acts[0]["androidPushFiles"]["fileConfigs"]
                pull = acts[1]["androidPullFiles"]["paths"]
                t = re.fullmatch(r"(\d+)s", nb["executionTimeout"])
                labels = jc["labels"]
                problems = [w for w, bad in (
                    ("fields", extra), ("push>50", len(push) > 50), ("pull!=1", pull != [run_ddp.OUTPUT_DIR]),
                    ("labels>16", len(labels) > 16),
                    ("label sizes", any(len(k.encode()) > 32 or len(v.encode()) > 1024 for k, v in labels.items())),
                    ("displayName", len(jc["displayName"].encode()) > 63 or not DISPLAY_NAME.match(jc["displayName"])),
                    ("session displayName", len(body["sessionConfig"]["displayName"].encode()) > 63
                     or not DISPLAY_NAME.match(body["sessionConfig"]["displayName"])),
                    ("executionTimeout", not t or not 60 <= int(t.group(1)) <= 10800),
                    ("args>100", len(nb["args"]) > 100),
                    ("one action per type", len({k for act in acts for k in act}) != len(acts)),
                    ("command last", not nb["args"][-1].startswith("--command="))) if bad]
                if problems:
                    bad_req.append((dev, jc["displayName"], problems))
    ok(not bad_cmd, f"every job's --command= = planned_command's engine command, --env / --binname / --mask / --dir "
                    f"apart (mask = the schedule key's cpu_mask, none for an engine that sets its own cores there) "
                    f"({bad_cmd[:1]})")
    ok(not bad_req, f"requests: contract field names only, push <= 50, pull = [{run_ddp.OUTPUT_DIR}], labels <= 16 "
                    f"(key <= 32 B, value <= 1024 B), displayName <= 63 B and the regex, executionTimeout '<n>s' in "
                    f"60..10800, args <= 100, one action per type, --command= last ({bad_req[:1]})")
    j1 = plans["akita-35"]["jobs"][0]
    ok(len(j1["push"]) == ENGINE_FILES + 2 and [f["kind"] for f in j1["push"]].count("engine") == ENGINE_FILES
       and j1["wrapper"]["object"].endswith("/ddp_cell.sh") and all(f["sha256"] in f["object"] for f in j1["push"]),
       f"push = {ENGINE_FILES} engine files + model + prompt, content-addressed objects; the wrapper is the job's binary")
    pins = run_cell.load_pins()["litert-lm"][TAG]
    want_sha = {"litert_lm_main": pins["litert_lm_main_sha256"],
                "litert_lm_advanced_main": pins["litert_lm_advanced_main_sha256"], **pins["so_files"]}
    got_sha = {f["name"]: f["sha256"] for f in j1["push"] if f["kind"] == "engine"}
    ok(got_sha == want_sha, f"the {ENGINE_FILES} engine files' sha256 = android/engine-pins.json litert-lm {TAG}")
    # D14: the CPU-cap wait is the id's cpucapWaitSeconds (m1q-36 0), else the attached-phone route's 300 s
    default_wait = 300 if "CPUCAP_WAIT" not in os.environ else run_cell.CPUCAP_WAIT
    waits = {dev: sorted({a for j in plans[dev]["jobs"] for a in j["args"] if a.startswith("--cpucap_wait=")})
             for dev in plans}
    ok(waits == {"m1q-36": ["--cpucap_wait=0"], "akita-35": [f"--cpucap_wait={default_wait}"],
                 "caiman-35": [f"--cpucap_wait={default_wait}"]}
       and plans["m1q-36"]["device"]["cpucapWait"] == 0
       and f"--thermal_wait={run_campaign.THERMAL_WAIT}" in plans["m1q-36"]["jobs"][0]["args"],
       f"cpu-cap wait per id: m1q-36 --cpucap_wait=0 (devices.json), akita-35 / caiman-35 {default_wait} (absent key); "
       f"thermal gate unchanged ({waits})")
    bad_wait = {"_doc": "", "x-1": {"scheduleKey": None, "display": "X", "product": "x", "cpucapWaitSeconds": -1}}
    devices_json = os.path.join(tmp, "devices-bad.json")
    json.dump(bad_wait, open(devices_json, "w"))
    with patch.object(run_ddp, "DEVICES", devices_json):
        try:
            run_ddp.device_entry("x-1")
            refused = None
        except SystemExit as exc:
            refused = str(exc)
    ok(refused is not None and "cpucapWaitSeconds" in refused, f"a negative cpucapWaitSeconds stops the plan ({refused})")
    # --project / --bucket: in the plan and in every path of the request
    paths = [v for s in plans["akita-35"]["sessions"] for v in re.findall(r'"path": "([^"]+)"', json.dumps(s["request"]))]
    ok(plans["akita-35"]["project"] == PROJECT and plans["akita-35"]["bucket"] == BUCKET and paths
       and all(v.startswith(BUCKET + "/automation/") for v in paths),
       f"the plan carries --project / --bucket; every request path is under {BUCKET}/automation/ ({len(paths)} paths)")
    # one changed byte in one engine file stops the plan before anything else
    bad_bin = os.path.join(tmp, "bad-bin")
    shutil.copytree(os.path.join(bin_dir, TAG), os.path.join(bad_bin, TAG))
    victim = os.path.join(bad_bin, TAG, PIN_LIB)
    os.chmod(victim, 0o644)
    with open(victim, "r+b") as fh:
        fh.seek(1000)
        b = fh.read(1)
        fh.seek(1000)
        fh.write(bytes([b[0] ^ 1]))
    try:
        run_ddp.plan(DASHBOARD, "akita-35", "selftest-bad", plan_args(bad_bin, litert_only=True))
        stopped = None
    except SystemExit as exc:
        stopped = str(exc)
    ok(stopped is not None and PIN_LIB in stopped and "is not the pin's" in stopped,
       f"an engine file one byte off its pin stops the plan, naming it ({stopped})")
    shutil.rmtree(bad_bin)
    return plans


def check_weekly_slot(tmp, bin_dir, fake_model):
    """The dashboard job's weekly lab-unit slot (ops/dashboard-v1/schedule.json s26-ddp: its cells file and env;
    scripts/dashboard_job.py hands the env to the plan and the run) runs the weekly set's LiteRT-LM GPU rows on their
    side build (2026-11-03): the env sets BENCH_DDP_ALL_RUNTIMES=1, so run_ddp wires each row's engine-build=
    and pushes that build to engines/<tag>/ beside the flat one. The side build's files are stand-ins in a temp bin
    dir with their sha256 in a copy of the pins (CI's bin dir holds the pinned build only); the flat CPU rows push
    the pinned build's real files. With BENCH_DDP_ALL_RUNTIMES=0 the same file's GPU rows skip as side-build-not-wired-on-ddp."""
    sched = run_ddp.load_json(run_ddp.SCHEDULE)["devices"]["s26-ddp"]
    cells_file = os.path.join(ROOT, sched["cells"])
    env = sched.get("env") or {}
    anchors, payload, _ = run_campaign.parse_cells(cells_file)
    rows = anchors + payload
    # that file has the pinned release only: the weekly rows of a newer one beside it (beside=<tag>) have no copy there
    w_anchors, w_payload = ([c for c in cells if "beside" not in c["opts"]]
                            for cells in run_campaign.parse_cells(DASHBOARD)[:2])
    ok([c["row"] for c in rows] == [c["row"] for c in w_payload if c["runtime"] == "litert-lm"],
       "the weekly DDP file mirrors every pinned Android LiteRT-LM payload row in order")
    # one phone can run another file of a model than its neighbours: this unit is an S26 and leaves out the rows whose exclude-on= names it
    run = [c for c in w_anchors + w_payload if c["runtime"] == "litert-lm" and not left_out_on(" " + c["row"], "s26")]
    weekly_gpu = sorted((c["model_id"], c["task"], c["opts"].get("engine-build"))
                        for c in run if c["opts"].get("backend") == "gpu")
    pins = run_cell.load_pins()
    temp_pins = copy.deepcopy(pins)
    slot_bin = os.path.join(tmp, "weekly-slot-bin")
    os.makedirs(slot_bin)
    os.symlink(os.path.join(os.path.abspath(bin_dir), TAG), os.path.join(slot_bin, TAG))
    stand = {}
    for label in sorted({b for _, _, b in weekly_gpu if b}):
        entry = temp_pins["litert-lm"][label]
        names = ["litert_lm_main", "litert_lm_advanced_main"] + sorted(entry.get("so_files") or {})
        for name in names:
            write(os.path.join(slot_bin, label, name), f"stand-in {label} {name}\n")
        stand[label] = {n: hashlib.sha256(f"stand-in {label} {n}\n".encode()).hexdigest() for n in names}
        entry["litert_lm_main_sha256"] = stand[label]["litert_lm_main"]
        entry["litert_lm_advanced_main_sha256"] = stand[label]["litert_lm_advanced_main"]
        entry["so_files"] = {n: s for n, s in stand[label].items() if n.endswith(".so")}

    def plan(switch_env):
        base = {k: v for k, v in os.environ.items() if k != "BENCH_DDP_ALL_RUNTIMES"}
        with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)), \
                patch.object(subprocess, "run", side_effect=AssertionError("subprocess in a plan")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess in a plan")), \
                patch.object(run_ddp, "model_file", fake_model), patch.dict(os.environ, dict(base, **switch_env),
                                                                             clear=True):
            return run_ddp.plan(cells_file, sched["ddp_id"], "selftest-weekly-slot-android", plan_args(slot_bin))
    p, p0, p1 = plan(env), plan({"BENCH_DDP_ALL_RUNTIMES": "0"}), plan({})
    gpu = [j for j in p["jobs"] if j["backend"] == "gpu"]
    cpu = [j for j in p["jobs"] if j["backend"] == "cpu"]
    flat = entry_shas(pins["litert-lm"][TAG])
    bad = []
    for j in gpu:
        label = j["engineBuild"]
        engines = {f["name"]: f for f in j["push"] if f["kind"] == "engine"}
        if (label not in stand or j["engineTag"] != label or {n: f["sha256"] for n, f in engines.items()} != stand[label]
                or any(f["device"] != f"{run_cell.ENGINES_DIR}/{label}/{n}" for n, f in engines.items())
                or f"LD_LIBRARY_PATH={run_cell.ENGINES_DIR}/{label}" not in j["env"]):
            bad.append(j["displayName"])
    for j in cpu:
        engines = {f["name"]: f for f in j["push"] if f["kind"] == "engine"}
        if (j["engineBuild"] or j["engineTag"] != TAG or {n: f["sha256"] for n, f in engines.items()} != flat
                or any(f["device"] != f"{run_cell.DEV_DIR}/{n}" for n, f in engines.items())):
            bad.append(j["displayName"])
    chats = [j for j in gpu + cpu if j["task"] == "short-chat"]
    ok({j["backend"] for j in chats} == {"cpu", "gpu"}
       and all(j["binname"] == "litert_lm_advanced_main" and not j["paired"]
               and "--binname=litert_lm_advanced_main" in j["args"]
               and "--max_output_tokens=128 --num_iterations=1 --async=false --benchmark "
                   "--benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 --use_session=false" in j["command"]
               and "--max_num_tokens" not in j["command"] for j in chats),
       "weekly flat and side short-chat plans: one capped advanced_main launch with the real prompt")
    got_gpu = sorted((j["modelId"], j["task"], j["engineBuild"]) for j in gpu)
    ok(env.get("BENCH_DDP_ALL_RUNTIMES") == "1" and [k for _, _, k in p["skips"]] == ["s26"] * (len(rows) - len(run))
       and len(p["jobs"]) == len(run) and got_gpu == weekly_gpu and len(cpu) == len(run) - len(gpu) and not bad
       and len(p["sessions"]) == -(-len(run) // 8),
       f"the weekly slot (schedule.json s26-ddp: {sched['cells']}, env {env}) on {sched['ddp_id']}: {len(p['jobs'])} jobs "
       f"in {len(p['sessions'])} sessions, {len(p['skips'])} skipped for exclude-on; its {len(gpu)} GPU jobs = the weekly set's LiteRT-LM GPU rows, "
       f"each on its engine-build ({sorted({b for _, _, b in got_gpu})}) pushed to {run_cell.ENGINES_DIR}/<tag>/ with "
       f"LD_LIBRARY_PATH there; its {len(cpu)} CPU jobs on the pinned {TAG} (off: {bad[:2]})")
    skipped = [c for c, r, _ in p0["skips"] if r == "side-build-not-wired-on-ddp"]
    side_rows = [c for c in rows if c["opts"].get("engine-build")]
    ok(len(p0["jobs"]) == len(rows) - len(side_rows) and len(skipped) == len(side_rows) > 0
       and all(c["opts"].get("backend") == "gpu" for c in skipped),
       f"the same file without the env: the {len(skipped)} GPU rows skip as side-build-not-wired-on-ddp, "
       f"{len(p0['jobs'])} CPU jobs")


def check_bench_dry_run(tmp, bin_dir):
    print("--- 1b. bench matrix --ddp --dry-run: no gcloud, other platforms skipped, no summary")
    trap = os.path.join(tmp, "trap-bin")
    marker = os.path.join(tmp, "gcloud-was-called")
    write(os.path.join(trap, "gcloud"), f"#!/bin/sh\necho \"$@\" >> {marker}\nexit 1\n", 0o755)
    env = dict(os.environ, PATH=trap + os.pathsep + "/usr/bin:/bin", BENCH_ANDROID_BIN_DIR=bin_dir)
    for name in ("BENCH_DDP_ALL_RUNTIMES", *PAYING):
        env.pop(name, None)
    summary_csv = os.path.join(ROOT, "results", "summary", "device-runs.csv")
    before = os.path.getmtime(summary_csv) if os.path.exists(summary_csv) else None
    r = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "matrix", DASHBOARD, "--ddp", "akita-35",
                        "--dry-run", "--campaign", "selftest-dry"], env=env, capture_output=True, text=True)
    after = os.path.getmtime(summary_csv) if os.path.exists(summary_csv) else None
    jobs = sum(not left_out_on(x, "pixel8a") for x in flat_rows())
    ok(r.returncode == 0 and "skip: ios rows are not run on DDP" in r.stdout
       and "skip: mac rows are not run on DDP" in r.stdout and f'"jobs": {jobs},' in r.stdout + ",",
       f"bench --ddp akita-35 --dry-run: rc 0, ios / mac rows skipped, {jobs} jobs (rc {r.returncode}, {r.stderr[-300:]!r})")
    with open(DASHBOARD) as f:
        others = sum(1 for x in f if x.startswith("android ") and ("engine-build=" in x or x.startswith("android llama.cpp "))
                     and "anchor=1" not in x and not left_out_on(x, "pixel8a"))
    ok(r.stdout.count('"reason": "engine-build-not-on-this-host"') == others > 0,
       f"the {others} rows of builds that are not on this host are left out with that reason")
    ok(not os.path.exists(marker), "the dry run never ran gcloud (a gcloud first on PATH that records calls)")
    dry = next((json.loads(x)["summary"] for x in r.stdout.splitlines() if x.startswith('{"summary"')), {})
    ok(dry.get("project") == "$PROJECT" and dry.get("bucket") == "gs://$PROJECT-devicerun",
       f"no --project, no --bucket: the dry run's summary line shows the placeholders ({dry})")
    with open(DASHBOARD) as f:
        elsewhere = collections.Counter(x.split()[0] for x in f if x.strip() and not x.startswith(("#", "android ")))
    skips = [json.loads(x) for x in r.stdout.splitlines() if x.startswith('{"skip": ')]
    left_out = sum(x.get("rows", 1) for x in skips)
    ok([(x["skip"], x["reason"]) for x in skips if "rows" in x]
       == [(f"{n} {name} row(s)", "not-an-android-row") for name, n in sorted(elsewhere.items())],
       "the rows of each other platform have a skip line, so the lines add up to the number of the summary")
    ok(len(elsewhere) > 1 and dry.get("skipped") == left_out and dry.get("otherPlatforms") == dict(elsewhere)
       and f", {left_out} row(s) skipped ({', '.join(f'{n} {name}' for name, n in sorted(elsewhere.items()))}: only android rows run "
           "here); " in r.stdout.splitlines()[-1],
       f"the last line counts the rows of other platforms too and says why they are left out ({r.stdout.splitlines()[-1:]})")
    ok(before == after, "the dry run rebuilt no summary")
    r2 = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "matrix", DASHBOARD, "--dry-run"],
                        env=env, capture_output=True, text=True)
    ok(r2.returncode == 2 and "--dry-run is for --ddp only" in r2.stderr,
       f"bench matrix --dry-run without --ddp refuses (rc {r2.returncode})")
    # another team's project and bucket: through bench to run_ddp, in the summary line and the request
    r3 = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "matrix", DASHBOARD, "--ddp", "m1q-36",
                         "--dry-run", "--campaign", "selftest-dry-other", "--project", "other-team-project",
                         "--bucket", "gs://other-team-bucket/"], env=env, capture_output=True, text=True)
    summary = next((json.loads(x)["summary"] for x in r3.stdout.splitlines() if x.startswith('{"summary"')), {})
    sessions = [json.loads(x) for x in r3.stdout.splitlines() if x.startswith('{"session"')]
    ok(r3.returncode == 0 and summary.get("project") == "other-team-project"
       and summary.get("bucket") == "gs://other-team-bucket" and summary.get("cpucapWaitSeconds") == 0
       and sessions and all('"gs://other-team-bucket/automation/' in json.dumps(s["request"])
                            and "$PROJECT" not in json.dumps(s["request"]) for s in sessions),
       f"bench --ddp m1q-36 --dry-run --project other-team-project --bucket gs://other-team-bucket/: the summary line "
       f"names both (trailing / dropped) and cpucapWaitSeconds 0, every request path in that bucket "
       f"(rc {r3.returncode}, {summary})")
    r4 = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "matrix", DASHBOARD, "--project", "x"],
                        env=env, capture_output=True, text=True)
    r5 = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "matrix", DASHBOARD, "--ddp", "akita-35",
                         "--dry-run", "--project", "x", "--bucket", "s3://other-team-bucket"], env=env, capture_output=True, text=True)
    ok(r4.returncode == 2 and "for --ddp only" in r4.stderr and r5.returncode != 0 and "gs://<bucket>" in r5.stderr,
       f"--project without --ddp refuses (rc {r4.returncode}); a --bucket of another store refuses (rc {r5.returncode})")
    ok(not os.path.exists(marker), "none of the dry runs ran gcloud")


def check_model_file(tmp):
    print("--- 1c. model_file: the sha256 of the file, not the cache blob's name (a fake huggingface_hub, no network)")
    # the HF cache as huggingface_hub 2.2.0 wrote a Xet-stored file (2026-10-16): the snapshot links to the shared
    # hub/blobs/<2 hex>/<xet hash>, a 64-hex name that is not the sha256 of the bytes
    model_id, filename = "litert-community/Qwen3-1.7B", "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"
    hub_dir = os.path.join(tmp, "hf-cache", "hub")
    xet = hashlib.sha256(b"a xet hash, not the sha256 of the bytes").hexdigest()
    blob = os.path.join(hub_dir, "blobs", xet[:2], xet)
    write(blob, f"weights of {filename} in a fake HF cache\n")
    snap = os.path.join(hub_dir, "models--" + model_id.replace("/", "--"), "snapshots", "0" * 40, filename)
    os.makedirs(os.path.dirname(snap))
    os.symlink(os.path.relpath(blob, os.path.dirname(snap)), snap)
    write(os.path.join(hub_dir, "models--" + model_id.replace("/", "--"), "refs", "main"), "0" * 40)
    sha, size = run_cell.sha256_file(blob), os.path.getsize(blob)
    other = hashlib.sha256(b"other bytes").hexdigest()
    hub_lfs, calls = [sha], []

    def hf_hub_download(repo_id, name, revision=None):
        calls.append((repo_id, name, revision))
        return snap

    class HfApi:
        def model_info(self, repo_id, files_metadata=False):
            lfs = types.SimpleNamespace(sha256=hub_lfs[0], size=size) if hub_lfs[0] else None
            return types.SimpleNamespace(siblings=[types.SimpleNamespace(rfilename=filename, size=size, lfs=lfs)])

    hub = types.ModuleType("huggingface_hub")
    hub.hf_hub_download, hub.HfApi = hf_hub_download, HfApi
    with patch.dict(sys.modules, {"huggingface_hub": hub}), patch.dict(os.environ):
        os.environ["HF_HUB_CACHE"] = hub_dir
        dry, dry_calls = run_ddp.model_file(model_id, filename, True), list(calls)
        billed = run_ddp.model_file(model_id, filename, False)
        hub_lfs[0] = None
        no_lfs = run_ddp.model_file(model_id, filename, False)
        hub_lfs[0] = other
        try:
            run_ddp.model_file(model_id, filename, False)
            stopped = None
        except SystemExit as exc:
            stopped = str(exc)
        asked, record = len(calls), {}
        measured_files = run_ddp.measured_files
        with patch.object(measured_files, "recorded", lambda *key: record.get(key)):
            record[(model_id, filename)] = {"repo": model_id, "file": filename, "sha256": sha, "bytes": size,
                                            "since": "2026-10-16", "revision": "1" * 40}
            measured = run_ddp.model_file(model_id, filename, False)   # the Hub names `other` now: not asked
            asked_measured = len(calls)
            record[(model_id, filename)]["sha256"] = other
            try:
                run_ddp.model_file(model_id, filename, False)
                not_measured = None
            except SystemExit as exc:
                not_measured = str(exc)
    ok(dry == {"local": os.path.realpath(blob), "bytes": size, "sha256": sha} and sha != xet and dry_calls == [],
       f"dry run on a blob named by a 64-hex string that is not its sha256: sha256 = the file's hash, local = the "
       f"blob, from the cache only ({str(dry.get('sha256'))[:12]}…, downloads asked {dry_calls})")
    ok(measured == dry and asked_measured == asked,
       "a file models/measured-files.json names is taken from this host though the Hub has other bytes now")
    ok(not_measured is not None and "measured is" in not_measured and calls[-1] == (model_id, filename, "1" * 40),
       f"a recorded file this host lacks is asked at its own commit, and other bytes stop the run ({not_measured})")
    ok(billed == dry and no_lfs == dry and calls[:3] == [(model_id, filename, None)] * 3,
       "billed path: the hash = the Hub's LFS sha256 passes; a file the Hub gives no LFS sha256 passes on the size alone")
    ok(stopped is not None and f"sha256 {sha}" in stopped and f"the Hub's LFS sha256 is {other}" in stopped,
       f"billed path: a hash other than the Hub's LFS sha256 stops it, naming both ({stopped})")


def check_model_revision(tmp, bin_dir):
    print("--- 1c2. revision=: a row's Hub commit reaches model_file; a row without one stays on main (a fake huggingface_hub)")
    # the engine bisect of 2026-10-18 pins the Qwen3 1.7B file of 2026-09-17: the Hub's main moved on 2026-10-09
    model_id, filename = "litert-community/Qwen3-1.7B", "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"
    rev, hub_dir = "73fbc3fe8271c162a603ee66f6e7ed25b6211195", os.path.join(tmp, "rev-cache")
    repo = os.path.join(hub_dir, "models--" + model_id.replace("/", "--"))
    files = {name: os.path.join(repo, "snapshots", name if name == rev else "2" * 40, filename) for name in ("main", rev)}
    for name, path in files.items():
        write(path, f"{filename} at {name}\n")
    write(os.path.join(repo, "refs", "main"), "2" * 40)
    shas = {name: run_cell.sha256_file(path) for name, path in files.items()}
    calls = []

    def hf_hub_download(repo_id, name, local_files_only=False, revision=None):
        calls.append(("download", revision, local_files_only))
        return files[revision or "main"]

    class HfApi:
        def model_info(self, repo_id, files_metadata=False, revision=None):
            calls.append(("info", revision))
            path = files[revision or "main"]
            lfs = types.SimpleNamespace(sha256=shas[revision or "main"], size=os.path.getsize(path))
            return types.SimpleNamespace(siblings=[types.SimpleNamespace(rfilename=filename, size=os.path.getsize(path),
                                                                         lfs=lfs)])

    hub = types.ModuleType("huggingface_hub")
    hub.hf_hub_download, hub.HfApi = hf_hub_download, HfApi
    cells = os.path.join(tmp, "revision.cells")
    write(cells, f"android litert-lm {model_id} short-chat backend=gpu file={filename} runs=1 revision={rev}\n"
                 f"android litert-lm {model_id} short-chat backend=cpu file={filename} runs=1\n")
    buf = io.StringIO()
    measured = run_ddp.measured_files
    with patch.dict(sys.modules, {"huggingface_hub": hub}), patch.dict(os.environ, HF_HUB_CACHE=hub_dir), \
         patch.object(measured, "recorded", lambda *_: None), patch.object(measured, "content_at", lambda *_: None):
        billed = run_ddp.model_file(model_id, filename, False, revision=rev)
        asked = list(calls)
        p = run_ddp.plan(cells, "m1q-36", "selftest-revision-android", plan_args(bin_dir))
        with contextlib.redirect_stdout(buf):
            run_ddp.print_plan(p)
    with_rev, without = p["jobs"]
    model = {j["index"]: next(f for f in j["push"] if f["kind"] == "model") for j in p["jobs"]}
    ok(billed["sha256"] == shas[rev] and asked == [("download", rev, False), ("info", rev)],
       "billed path at revision=: the download and the Hub's LFS sha256 are that commit's")
    ok(model[with_rev["index"]]["sha256"] == shas[rev] and with_rev.get("modelRevision") == rev
       and model[without["index"]]["sha256"] == shas["main"] and "modelRevision" not in without
       and calls == asked,
       "plan: the revision= row pushes that commit's file (its own bucket object), the other row main's, no key added")
    lines = [line for line in buf.getvalue().splitlines() if '"modelRevision"' in line]
    ok(lines == [json.dumps({"job": with_rev["index"], "modelRevision": rev})],
       f"dry run: one more line for the revision= row, none for the other ({lines})")


# ---------------------------------------------------------------- 1d. --engine-build: a pins entry other than the pin

PINS_ADD = os.path.join(ROOT, "android", "scripts", "pins_add.py")
BUILD_SH = os.path.join(ROOT, "android", "scripts", "build_litert_lm_main.sh")
LABEL = "main-012345678"  # a stand-in build's label, of the form build_litert_lm_main.sh gives main at a commit
# a stand-in git for build_litert_lm_main.sh's dry run: ls-remote answers from a refs file, any other call fails
FAKE_GIT = """#!/bin/sh
echo "$*" >> %(log)r
if [ "$1" = ls-remote ]; then
  shift 2
  if [ $# -eq 0 ]; then cat %(refs)r; exit 0; fi
  for r in "$@"; do awk -v r="$r" '$2 == r' %(refs)r; done
  exit 0
fi
exit 99
"""
FAKE_REFS = ("1111111111111111111111111111111111111111\tHEAD\n"
             "1111111111111111111111111111111111111111\trefs/heads/main\n"
             "2222222222222222222222222222222222222222\trefs/heads/feature/x-y\n"
             "3333333333333333333333333333333333333333\trefs/pull/42/head\n"
             "4444444444444444444444444444444444444444\trefs/tags/v9.9.9\n"
             "5555555555555555555555555555555555555555\trefs/tags/v9.9.8\n"
             "6666666666666666666666666666666666666666\trefs/tags/v9.9.8^{}\n")


def pins_add(*argv):
    return subprocess.run([sys.executable, PINS_ADD] + list(argv), capture_output=True, text=True)


def entry_shas(entry):
    return {"litert_lm_main": entry.get("litert_lm_main_sha256"),
            "litert_lm_advanced_main": entry.get("litert_lm_advanced_main_sha256"), **(entry.get("so_files") or {})}


def check_engine_build(tmp, bin_dir, models):
    print(f"--- 1d. --engine-build {LABEL}: android/scripts/pins_add.py writes the entry into a copy of the pins; "
          "the plan, the witness and bench read it; build_litert_lm_main.sh's dry run with a stand-in git")
    real = os.path.join(ROOT, "android", "engine-pins.json")
    real_bytes = open(real, "rb").read()
    pins_path = os.path.join(tmp, "engine-pins.json")
    shutil.copyfile(real, pins_path)
    original = open(pins_path, "rb").read()
    names = ["litert_lm_main", "litert_lm_advanced_main"] + sorted(run_cell.load_pins()["litert-lm"][TAG]["so_files"])
    label_bin = os.path.join(tmp, "label-bin")
    build = os.path.join(label_bin, LABEL)
    for name in names:
        write(os.path.join(build, name), f"stand-in {name}\n")
    want = {name: hashlib.sha256(f"stand-in {name}\n".encode()).hexdigest() for name in names}
    # (i) pins_add.py
    r = pins_add("--pins", pins_path, "--dry-run", LABEL, build)
    printed = json.loads(r.stdout) if r.returncode == 0 else {}
    ok(r.returncode == 0 and list(printed) == [LABEL] and entry_shas(printed[LABEL]) == want
       and open(pins_path, "rb").read() == original,
       f"pins_add.py --dry-run: rc 0, {{label: entry}} on stdout with the {len(names)} sha256 hashlib reads of the "
       f"stand-in files, the pins file unchanged (rc {r.returncode})")
    before = json.load(open(pins_path))
    r = pins_add("--pins", pins_path, LABEL, build)
    after = json.load(open(pins_path))
    entry = after.get("litert-lm", {}).get(LABEL, {})
    rest = copy.deepcopy(after)
    rest.get("litert-lm", {}).pop(LABEL, None)
    ending = "\n" if original.endswith(b"\n") else ""
    others = (sorted(after) == sorted(before)
              and all(json.dumps(after[k], sort_keys=True) == json.dumps(before[k], sort_keys=True)
                      for k in before if k != "litert-lm")
              and all(json.dumps(after["litert-lm"].get(k), sort_keys=True) == json.dumps(v, sort_keys=True)
                      for k, v in before["litert-lm"].items()))
    ok(r.returncode == 0 and r.stdout.strip() == f"pins: {LABEL} added ({len(names) - 2} so files)"
       and entry_shas(entry) == want and list(entry) == ["requested_tag", "observed", "litert_lm_main_sha256",
                                                          "litert_lm_advanced_main_sha256", "so_files", "built"]
       and entry.get("requested_tag") == LABEL and entry.get("built", "").startswith("android/scripts/pins_add.py ")
       and list(after["litert-lm"])[-1] == LABEL and others
       and (json.dumps(rest, indent=2) + ending).encode() == original,
       f"pins_add.py: rc 0, '{r.stdout.strip()}'; the entry = the {len(names)} sha256 under the other entries' keys; "
       f"android_pins, the other engines and the {len(before['litert-lm'])} litert-lm entries before it unchanged "
       f"(json.dumps(sort_keys=True) per key), the file less the entry = the original bytes, its ending included")
    snap = open(pins_path, "rb").read()
    r2 = pins_add("--pins", pins_path, LABEL, build)
    refused_kept = open(pins_path, "rb").read() == snap
    r3 = pins_add("--pins", pins_path, "--replace", "--note", "selftest replace", LABEL, build)
    again = json.load(open(pins_path))
    ok(r2.returncode == 2 and "--replace" in r2.stderr and refused_kept and r3.returncode == 0
       and "replaced" in r3.stdout and entry_shas(again["litert-lm"][LABEL]) == want
       and again["litert-lm"][LABEL]["built"] == "selftest replace"
       and list(again["litert-lm"]) == list(after["litert-lm"]),
       f"the same label again: rc 2 naming --replace, nothing written (rc {r2.returncode}); --replace: rc 0, "
       f"the entry written over in its place (rc {r3.returncode})")

    def broken(tag, change):
        d = os.path.join(tmp, "label-bin-" + tag, "main-0123456ab")
        shutil.copytree(build, d)
        change(d)
        snap = open(pins_path, "rb").read()
        res = pins_add("--pins", pins_path, "main-0123456ab", d)
        return res, open(pins_path, "rb").read() == snap
    r4, kept4 = broken("no-main", lambda d: os.remove(os.path.join(d, "litert_lm_main")))
    ok(r4.returncode == 2 and "no litert_lm_main" in r4.stderr and "nothing written" in r4.stderr and kept4,
       f"a dir without litert_lm_main (the T1c kit's shape): rc 2, stderr names it, nothing written (rc {r4.returncode})")
    pointer = "version https://git-lfs.github.com/spec/v1\noid sha256:" + "0" * 64 + "\nsize 3416880\n"
    r5, kept5 = broken("lfs", lambda d: write(os.path.join(d, names[2]), pointer))
    ok(r5.returncode == 2 and "git-lfs pointer" in r5.stderr and names[2] in r5.stderr and kept5,
       f"a git-lfs pointer in place of {names[2]}: rc 2, stderr names the file, nothing written (rc {r5.returncode})")
    snap = open(pins_path, "rb").read()
    r6 = pins_add("--pins", pins_path, "bad/label", build)
    ok(r6.returncode == 2 and "bad/label" in r6.stderr and open(pins_path, "rb").read() == snap,
       f"label bad/label: rc 2, nothing written (rc {r6.returncode})")
    # (ii) the plan reads the label's entry (run_ddp and record call run_cell.load_pins)
    temp_pins = json.load(open(pins_path))

    def fake_model(model_id, filename, dry_run):  # the selftest's model files, never the HF cache
        path = models.get(filename)
        if path is None:
            path = models[filename] = os.path.join(tmp, "models", filename)
            write(path, f"weights of {filename}\n")
        return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}

    def plan(engine_build, bin_root):
        args = plan_args(bin_root)
        args.engine_build = engine_build
        return run_ddp.plan(DASHBOARD, "akita-35", "selftest-engine-build-android", args)
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)), \
            patch.object(subprocess, "run", side_effect=AssertionError("subprocess in a plan")), \
            patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess in a plan")), \
            patch.object(run_ddp, "model_file", fake_model):
        p = plan(LABEL, label_bin)
        p0 = plan(None, bin_dir)
        try:
            plan("nope", label_bin)
            nope = None
        except SystemExit as exc:
            nope = str(exc)
    engines = [[f for f in j["push"] if f["kind"] == "engine"] for j in p["jobs"]]
    ok(p["engineTag"] == LABEL and len(p["jobs"]) == len(p0["jobs"]) > 0
       and all(j["engineTag"] == LABEL and j["labels"]["engine"] == run_ddp.label_value(LABEL) for j in p["jobs"])
       and all({f["name"]: f["sha256"] for f in e} == want and len(e) == len(names) for e in engines)
       and all(f["object"] == f"{run_ddp.INPUTS}/engines/litert-lm/{LABEL}/{f['sha256']}/{f['name']}"
               and f["device"] == f"{run_cell.DEV_DIR}/{f['name']}" and f["local"] == os.path.join(build, f["name"])
               for e in engines for f in e),
       f"plan(engine_build={LABEL}) on akita-35: engineTag and every job's labels.engine the label, the {len(names)} "
       f"engine pushes from <bin-dir>/{LABEL}/ with the entry's sha256, objects engines/litert-lm/{LABEL}/<sha256>/<name> "
       f"({len(p['jobs'])} jobs)")
    j0 = p0["jobs"][0] if p0["jobs"] else {"push": [], "labels": {}}
    ok(p0["engineTag"] == TAG and j0["labels"].get("engine") == run_ddp.label_value(TAG)
       and {f["name"]: f["sha256"] for f in j0["push"] if f["kind"] == "engine"} == entry_shas(temp_pins["litert-lm"][TAG]),
       f"plan(engine_build=None) with the label in the pins: android_pins' {TAG} and its files, as before")
    ok(nope is not None and "has no litert-lm nope entry" in nope and "android/scripts/pins_add.py" in nope,
       f"plan(engine_build='nope'): stops naming android/scripts/pins_add.py ({nope})")
    # (iii) the witness stamps the label from the unit's sha256
    dev = {f"{run_cell.DEV_DIR}/{n}": s for n, s in want.items()}
    off = dict(dev, **{f"{run_cell.DEV_DIR}/{names[2]}": "0" * 64})
    w1 = record.witness("litert_lm_main", dev, temp_pins)
    w2 = record.witness("litert_lm_advanced_main", dev, temp_pins)
    w3 = record.witness("litert_lm_main", off, temp_pins)
    ok(w1 == (LABEL, want["litert_lm_main"]) and w2 == (LABEL, want["litert_lm_advanced_main"])
       and w3[0].startswith(f"unknown (on-device {LABEL} litert_lm_main with lib {names[2]} unmatched"),
       f"record.witness of the unit's sha256: {w1[0]} for either tool; one .so off -> {w3[0][:70]}")
    # llama.cpp CPU side build (GGML_BACKEND_DL=ON): shared launcher sha across b10903/b11721/b12110
    # stamps the tag whose so_files match, and cell_engine_files also stages libggml-cpu*.so in bin/
    llama_dir = os.path.join(label_bin, "llama-b99999")
    write(os.path.join(llama_dir, "bin", "llama-cli"), "launcher\n", 0o755)
    write(os.path.join(llama_dir, "bin", "llama-bench"), "bench\n", 0o755)
    write(os.path.join(llama_dir, "lib", "libggml.so"), "ggml-b99999\n")
    write(os.path.join(llama_dir, "lib", "libggml-cpu-android_armv9.2_2.so"), "cpu-b99999\n")
    lcli_sha = hashlib.sha256(b"launcher\n").hexdigest()
    lbench_sha = hashlib.sha256(b"bench\n").hexdigest()
    lggml_sha = hashlib.sha256(b"ggml-b99999\n").hexdigest()
    lcpu_sha = hashlib.sha256(b"cpu-b99999\n").hexdigest()
    llama_pins = {"llama.cpp": {
        "b10903": {"llama_cli_sha256": lcli_sha, "llama_bench_sha256": lbench_sha,
                   "so_files": {"libggml.so": "0" * 64}},
        "b99999": {"llama_cli_sha256": lcli_sha, "llama_bench_sha256": lbench_sha,
                   "so_files": {"libggml.so": lggml_sha, "libggml-cpu-android_armv9.2_2.so": lcpu_sha}}}}
    letag, lfiles = run_ddp.cell_engine_files(
        label_bin, {"runtime": "llama.cpp", "opts": {"engine-build": "b99999"}}, llama_pins, TAG)
    ldev_paths = {f["device"]: f["object"] for f in lfiles}
    eng_root = f"{run_cell.ENGINES_DIR}/b99999"
    lw = record.witness("llama-cli", {
        f"{eng_root}/bin/llama-cli": lcli_sha,
        f"{eng_root}/lib/libggml.so": lggml_sha,
        f"{eng_root}/lib/libggml-cpu-android_armv9.2_2.so": lcpu_sha,
    }, llama_pins, engine_dir=eng_root)
    ok(letag == "b99999"
       and f"{eng_root}/bin/libggml-cpu-android_armv9.2_2.so" in ldev_paths
       and ldev_paths[f"{eng_root}/bin/libggml-cpu-android_armv9.2_2.so"]
           == ldev_paths[f"{eng_root}/lib/libggml-cpu-android_armv9.2_2.so"]
       and f"{eng_root}/bin/libggml.so" not in ldev_paths
       and lw == ("b99999", lcli_sha),
       "llama.cpp CPU side build: libggml-cpu*.so staged in bin/ + lib/ (shared GCS object), "
       f"record.witness skips earlier matching launcher sha -> {lw[0]}")
    # (iv) bench passes --engine-build to the driver (a subprocess reads the real pins: the pinned tag named
    # explicitly plans as before, the stand-in label stops naming pins_add.py)
    trap = os.path.join(tmp, "trap-bin-engine-build")
    marker = os.path.join(tmp, "gcloud-was-called-engine-build")
    write(os.path.join(trap, "gcloud"), f"#!/bin/sh\necho \"$@\" >> {marker}\nexit 1\n", 0o755)
    env = dict(os.environ, PATH=trap + os.pathsep + "/usr/bin:/bin", BENCH_ANDROID_BIN_DIR=bin_dir)
    summary_csv = os.path.join(ROOT, "results", "summary", "device-runs.csv")
    mtime = os.path.getmtime(summary_csv) if os.path.exists(summary_csv) else None
    bench = [sys.executable, os.path.join(ROOT, "bench"), "matrix", DASHBOARD]
    r7 = subprocess.run(bench + ["--ddp", "akita-35", "--dry-run", "--campaign", "selftest-dry-eb", "--engine-build", TAG],
                        env=env, capture_output=True, text=True)
    summary = next((json.loads(x)["summary"] for x in r7.stdout.splitlines() if x.startswith('{"summary"')), {})
    driver = next((x for x in r7.stdout.splitlines() if x.startswith("$ ") and "run_ddp.py" in x), "")
    ok(r7.returncode == 0 and driver.endswith(f" --engine-build {TAG}") and summary.get("engine") == TAG
       and summary.get("jobs") == len(p0["jobs"]),
       f"bench --ddp akita-35 --dry-run --engine-build {TAG}: run_ddp.py started with --engine-build {TAG}, the summary "
       f"line's engine {summary.get('engine')}, {summary.get('jobs')} jobs (rc {r7.returncode})")
    r8 = subprocess.run(bench + ["--ddp", "akita-35", "--dry-run", "--campaign", "selftest-dry-eb2", "--engine-build", LABEL],
                        env=env, capture_output=True, text=True)
    ok(r8.returncode == 1 and f"has no litert-lm {LABEL} entry" in r8.stderr and "android/scripts/pins_add.py" in r8.stderr,
       f"bench --ddp --engine-build {LABEL} with the real pins: the driver stops naming android/scripts/pins_add.py "
       f"(rc {r8.returncode})")
    r9 = subprocess.run(bench + ["--engine-build", LABEL], env=env, capture_output=True, text=True)
    r10 = subprocess.run(bench + ["--ddp", "akita-35", "--dry-run", "--campaign", "selftest-dry-eb3", "--engine-build",
                                  "bad/label"], env=env, capture_output=True, text=True)
    after_mtime = os.path.getmtime(summary_csv) if os.path.exists(summary_csv) else None
    ok(r9.returncode == 2 and "--engine-build is for --ddp only" in r9.stderr and r10.returncode == 2
       and "a pins label" in r10.stderr and not os.path.exists(marker) and mtime == after_mtime,
       f"--engine-build without --ddp refuses (rc {r9.returncode}); --engine-build bad/label refuses (rc "
       f"{r10.returncode}); no gcloud call, no summary rebuilt")
    # (v) the two scripts parse
    import py_compile
    try:
        py_compile.compile(PINS_ADD, cfile=os.path.join(tmp, "pins_add.pyc"), doraise=True)
        compiled = True
    except py_compile.PyCompileError as exc:
        compiled = str(exc)
    rb = subprocess.run(["bash", "-n", BUILD_SH], capture_output=True, text=True)
    ok(compiled is True and rb.returncode == 0 and os.access(PINS_ADD, os.X_OK) and os.access(BUILD_SH, os.X_OK),
       f"pins_add.py compiles, bash -n build_litert_lm_main.sh passes, both executable ({compiled}, {rb.stderr[-200:]!r})")
    # (vi) build_litert_lm_main.sh's dry run: each ref form's label and commit from git ls-remote; nothing else run
    fake = os.path.join(tmp, "fake-git-bin")
    git_log = os.path.join(tmp, "fake-git.log")
    refs = os.path.join(tmp, "fake-refs.txt")
    write(refs, FAKE_REFS)
    write(os.path.join(fake, "git"), FAKE_GIT % {"log": git_log, "refs": refs}, 0o755)
    bazel_log = os.path.join(tmp, "fake-bazelisk.log")
    write(os.path.join(fake, "bazelisk"), f"#!/bin/sh\necho \"$*\" >> {bazel_log}\nexit 99\n", 0o755)
    home = os.path.join(tmp, "build-home")
    ndk = os.path.join(tmp, "ndk", "29.0.0")
    os.makedirs(home)
    os.makedirs(ndk)
    cases = [({"LITERTLM_REF": "main"}, 0, "main-111111111", "1" * 40),
             ({"LITERTLM_REF": "feature/x-y"}, 0, "feature-x-y-222222222", "2" * 40),
             ({"LITERTLM_REF": "pr/42"}, 0, "pr42-333333333", "3" * 40),
             ({"LITERTLM_REF": "ABCDEF0123456789abcdef0123456789abcdef01"}, 0, "main-abcdef012",
              "abcdef0123456789abcdef0123456789abcdef01"),
             ({"LITERTLM_REF": "3333333"}, 0, "main-333333333", "3" * 40),
             ({"LITERTLM_TAG": "v9.9.8"}, 0, "v9.9.8", "6" * 40),
             ({"LITERTLM_REF": "v9.9.9"}, 0, "v9.9.9", "4" * 40),
             ({"LITERTLM_REF": "x", "LITERTLM_TAG": "y"}, 1, None, None),
             ({"LITERTLM_REF": "no-such-ref"}, 1, None, None)]
    bad, outs = [], {}
    for extra, want_rc, want_label, want_commit in cases:
        e = {"PATH": fake + os.pathsep + "/usr/bin:/bin", "HOME": home, "ANDROID_NDK_HOME": ndk,
             "LITERTLM_DRY_RUN": "1", **extra}
        res = subprocess.run([BUILD_SH], env=e, capture_output=True, text=True, timeout=60)
        got = dict(x.split("=", 1) for x in res.stdout.splitlines() if re.match(r"^(label|commit)=", x))
        outs[want_label] = res.stdout
        if (res.returncode != want_rc or got.get("label") != want_label or got.get("commit") != want_commit
                or (want_rc and "ERROR" not in res.stderr)):
            bad.append((extra, res.returncode, got, res.stderr[-160:]))
    pr = outs.get("pr42-333333333", "")
    ok(not bad and "fetch --depth 1 origin refs/pull/42/head" in pr
       and "src=~/.cache/apple-silicon-llm-bench/litert-lm-pr42-333333333\n" in pr
       and "pins_add.py pr42-333333333 " in pr and " --requested pr/42 " in pr and pr.rstrip().endswith("written"),
       f"build_litert_lm_main.sh LITERTLM_DRY_RUN=1 with a stand-in git: main, a branch with a slash, pr/42, a full "
       f"sha in capitals, a short sha (a ref's tip), an annotated tag (its peeled commit), a tag via LITERTLM_REF -> "
       f"their labels and commits; both variables or an unknown ref -> exit 1; the pr/42 run prints its fetch, "
       f"src and pins_add lines ({bad[:1]})")
    calls = open(git_log).read().splitlines() if os.path.exists(git_log) else []
    made = [n for n in os.listdir(home)] + [c[2] for c in cases if c[2] and os.path.exists(
        os.path.join(ROOT, "android", "bin", c[2]))]
    ok(calls and all(c.startswith("ls-remote ") for c in calls) and not os.path.exists(bazel_log) and not made,
       f"the dry runs called git ls-remote only ({len(calls)} calls), never bazelisk, and created nothing under HOME "
       f"or android/bin ({made[:3]})")
    ok(open(real, "rb").read() == real_bytes, "android/engine-pins.json itself unchanged by every check above")


# ---------------------------------------------------------------- 2. the wrapper

def check_wrapper_strings(plans):
    print("--- 2. ddp_cell.sh --print_shell = run_cell.sampler_shell, every planned job, arg whole or split")
    bad = []
    n = 0
    for dev in ("akita-35", "m1q-36"):
        for j in plans[dev]["jobs"]:
            a = dict(x[2:].split("=", 1) for x in j["args"])
            want = run_cell.sampler_shell(a["command"], a["binname"], f"{run_cell.DEV_DIR}/run_out.txt", a["env"],
                                          "" if a["mask"] == "none" else f"taskset {a['mask']} ",
                                          f"timeout -k 5 {a['timeout']} ")
            for split in (False, True):
                argv = j["args"][:-1] + (j["args"][-1].split(" ") if split else [j["args"][-1]])
                got = subprocess.run(["sh", run_ddp.WRAPPER, "--print_shell=1"] + argv,
                                     capture_output=True, text=True).stdout.rstrip("\n")
                n += 1
                if got != want:
                    bad.append((dev, j["displayName"], split))
    ok(not bad and n == 2 * sum(len(plans[dev]["jobs"]) for dev in ("akita-35", "m1q-36")) > 0, f"{n} wrapper strings byte-equal to sampler_shell (differ: {bad[:2]})")


FAKE_DEVICE_TOOLS = {
    "getprop": """#!/bin/sh
case "$1" in
  ro.product.model) echo "Pixel 8a" ;;
  ro.product.device) echo akita ;;
  ro.build.fingerprint) echo "google/akita/akita:16/FAKE.251005.001/1:user/release-keys" ;;
  ro.serialno) echo HOSTRUN0001 ;;
  ro.build.version.release) echo 16 ;;
  ro.build.version.security_patch) echo 2026-05-05 ;;
  ro.soc.model) echo "Tensor G3" ;;
esac
""",
    "dumpsys": """#!/bin/sh
case "$1" in
  thermalservice) echo "Thermal Status: ${FAKE_THERMAL:-0}" ;;
  battery) printf '  level: 100\\n  status: 2\\n  USB powered: true\\n  temperature: 316\\n' ;;
  power) echo "  mWakefulness=Awake" ;;
esac
""",
    "settings": "#!/bin/sh\necho 0\n",
    "logcat": "#!/bin/sh\n[ \"$1\" = -d ] && echo \"10-15 00:00:00.000 1 1 I fake: logcat line\"\nexit 0\n",
    "taskset": "#!/bin/sh\nshift\nexec \"$@\"\n",
    # a tenth of the time asked for, by the wrapper (a second in every launch, the cooldowns) and by the fake engine alike
    "sleep": """#!/bin/sh
PATH=/usr/bin:/bin
exec sleep "$(awk "BEGIN { print $1 / 10 }")"
""",
    # only the processes of this wrapper run: others go beside it, here and in other tests on the machine
    "pgrep": """#!/bin/sh
PATH=/usr/bin:/bin
[ "$(uname)" = Linux ] && set -- -s 0 "$@"
exec pgrep "$@"
""",
    "timeout": """#!/usr/bin/env python3
import subprocess, sys
a = sys.argv[1:]
grace = 1.0
if a[0] == "-k":
    grace, a = float(a[1]), a[2:]
p = subprocess.Popen(a[1:])
try:
    sys.exit(p.wait(timeout=float(a[0])))
except subprocess.TimeoutExpired:
    p.terminate()
    try:
        p.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    sys.exit(124)
""",
    "sha256sum": """#!/usr/bin/env python3
import hashlib, os, sys
rc = 0
for f in sys.argv[1:]:
    if os.path.isfile(f):
        print(hashlib.sha256(open(f, "rb").read()).hexdigest() + "  " + f)
    else:
        sys.stderr.write("sha256sum: " + f + ": No such file or directory\\n")
        rc = 1
sys.exit(rc)
""",
}
FAKE_ENGINE = """#!/bin/sh
sleep "${FAKE_ENGINE_SLEEP:-1.2}"
cat "$FAKE_ENGINE_OUT"
exit "${FAKE_ENGINE_RC:-0}"
"""


def engine_lines(fixture):
    """A fixture's engine output: the text between ===ENGINE_OUTPUT=== and EXIT_CODE=."""
    text = open(fixture).read()
    text = text.split("===ENGINE_OUTPUT===\n", 1)[1]
    return text[:text.rindex("EXIT_CODE=")]


def bench_block(prefill_tps, decode_tps, ttft_s, header="BenchmarkInfo:"):
    """One iteration of LiteRT-LM's own benchmark mode, 1,024 tokens in and 256 out, as it prints it."""
    return (
        f"{header}\n"
        f"  Time to first token: {ttft_s} sec.\n"
        f"  Prefill Turn 1: Processed 1024 tokens in 5.0s duration.\n"
        f"    Prefill Speed: {prefill_tps} tokens/sec.\n"
        f"  Decode Turn 1: Processed 256 tokens in 5.0s duration.\n"
        f"    Decode Speed: {decode_tps} tokens/sec.\n"
    )


def check_pair(tmp):
    print("--- 1b. paired cells: plan, wrapper alternation, split records (fake pinned build)")
    root = os.path.join(tmp, "pair-fixture")
    bin_dir = os.path.join(root, "bin")
    tag = "v0.21.0-pregpu"
    build = os.path.join(bin_dir, tag)
    # Log the model actually selected by each engine process and emit a real two-iteration fixture.
    engine = '''#!/bin/sh
for arg in "$@"; do
  case "$arg" in
    --model_path=*) echo "${arg##*/}" >> "$PAIR_TRACE"; echo "$arg" ;;
  esac
done
''' + FAKE_ENGINE.split("\n", 1)[1]
    write(os.path.join(build, "litert_lm_advanced_main"), engine)
    write(os.path.join(build, "litert_lm_main"), "unused\n")
    write(os.path.join(build, "libFake.so"), "library\n")
    sha = lambda name: run_cell.sha256_file(os.path.join(build, name))
    pins = {"android_pins": {"litert-lm": tag}, "litert-lm": {tag: {
        "built": "built 2026-12-19, checked 2026-12-20",
        "litert_lm_main_sha256": sha("litert_lm_main"),
        "litert_lm_advanced_main_sha256": sha("litert_lm_advanced_main"),
        "so_files": {"libFake.so": sha("libFake.so")}}}}
    task = "long-context-1024-gen256"
    write(os.path.join(root, "prompts", "text", "budgets.tsv"), f"{task}\t256\n")
    write(os.path.join(root, "prompts", "text", "versions.tsv"), f"{task}\tv1\n")
    write(os.path.join(root, "prompts", "text", task + ".txt"), "test prompt\n")
    files = ("old.litertlm", "new.litertlm")
    for filename in files:
        write(os.path.join(root, filename), f"weights of {filename}\n")

    def fake_model(model_id, filename, dry_run):
        path = os.path.join(root, filename)
        return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}

    cells = os.path.join(root, "pair.cells")
    base = f"android litert-lm org/model {task} backend=gpu engine-build={tag} context-tokens=2048 runs=2 cooldown=1"
    a, b = (f"{base} file={filename} pair=old-new\n" for filename in files)
    args = plan_args(bin_dir)
    args.all_runtimes = True

    def make_plan(rows):
        write(cells, "".join(rows))
        return run_ddp.plan(cells, "m1q-36", "selftest-pair-android", args)

    with patch.object(run_ddp, "ROOT", root), patch.object(run_campaign, "ROOT", root), \
            patch.object(run_cell, "ROOT", root), patch.object(run_cell, "load_pins", return_value=pins), \
            patch.object(run_ddp, "model_file", fake_model), patch.object(subprocess, "run", side_effect=AssertionError("subprocess in a plan")):
        plan = make_plan([a, b])
        separate = make_plan([a.replace(" pair=old-new", ""), b.replace(" pair=old-new", "")])
        job = plan["jobs"][0]
        request = plan["sessions"][0]["request"]["sessionConfig"]["jobConfigs"]
        ok(len(plan["jobs"]) == len(request) == 1 and len(separate["jobs"]) == 2
           and job["pair"] == "old-new" and [c["file"] for c in job["cells"]] == list(files),
           "two pair=old-new rows become one job/request; unlabelled rows remain separate jobs")
        pushed_models = [f for f in job["push"] if f["kind"] == "model"]
        ok([f["name"] for f in pushed_models] == list(files) and len(job["push"]) == 6
           and all(c["modelDevice"] in c["command"] for c in job["cells"])
           and f"--pair_command={job['cells'][1]['command']}" in job["args"]
           and job["args"][-1] == f"--command={job['cells'][0]['command']}",
           "paired job pushes both models, shared engine/prompt once, and carries both commands")
        ok(job["totalLaunches"] == 4 and job["executionTimeout"] == 2 * args.job_timeout
           and job["perRunTimeout"] == min(run_ddp.RUN_TIMEOUT_CAP, (2 * args.job_timeout - run_ddp.PULL_MARGIN - 60 - 3) // 4)
           and job["estimate"]["jobSeconds"] == sum(j["estimate"]["jobSeconds"] for j in separate["jobs"]) + 1,
           "pair timeout and estimate account for four launches and three cooldowns")
        args.job_timeout = 7200
        capped = make_plan([a, b])["jobs"][0]
        ok(capped["executionTimeout"] == run_ddp.JOB_TIMEOUT_CAP, "pair job timeout is capped at the API limit")
        budget_job = make_plan([row.replace("runs=2 cooldown=1", "runs=3 cooldown=60")
                                for row in (a, b)])["jobs"][0]
        args.job_timeout = 3600
        legacy_rows = [row.replace(" context-tokens=2048", "") for row in (a, b)]
        legacy_plan = make_plan(legacy_rows)
        legacy = legacy_plan["jobs"][0]
        legacy_request = legacy_plan["sessions"][0]["request"]["sessionConfig"]["jobConfigs"][0]
        legacy_separate = make_plan([row.replace(" pair=old-new", "") for row in legacy_rows])["jobs"]
        ok(len({c["stem"] for c in legacy["cells"]}) == 2
           and all("__ctxdefault_file" in c["stem"] and f"--cell={c['stem']}" in c["args"]
                   and c["labels"]["cell"] == run_ddp.label_value(c["stem"]) for c in legacy["cells"])
           and legacy["stem"] == legacy["cells"][0]["stem"]
           and f"--cell={legacy['stem']}" in legacy_request["action"]["androidNativeBinary"]["args"]
           and legacy_request["labels"]["cell"] == run_ddp.label_value(legacy["stem"])
           and len({j["stem"] for j in legacy_separate}) == 2 and all("__ctxdefault_file" in j["stem"] for j in legacy_separate)
           and "_file" not in make_plan([legacy_rows[0].replace(" pair=old-new", "")])["jobs"][0]["stem"],
           "stems that would be one carry the file, in a pair and in two jobs, and are the same in cell plans and cloud request; a stem alone stays as it was")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            run_ddp.print_plan(plan)
        lines = output.getvalue().splitlines()
        summary = next(json.loads(line)["summary"] for line in lines if line.startswith('{"summary":'))
        ok(json.loads(lines[0])["cells"][1]["file"] == files[1] and "2x2" in output.getvalue()
           and summary["jobs"] == 1 and summary["deviceMinutes"] == round(job["estimate"]["jobSeconds"] / 60, 1),
           "print_plan lists both cells, 2x2 runs, one job and its combined device minutes")
        mixed = make_plan([a, a.replace(" pair=old-new", ""), b])
        ok(len(mixed["jobs"]) == 2 and [j["index"] for j in mixed["jobs"]] == [1, 2]
           and mixed["jobs"][0]["pair"] == "old-new" and "pair" not in mixed["jobs"][1],
           "nonconsecutive paired rows merge in first-occurrence order alongside a normal job")
        for rows, why in (([a], "exactly two"), ([a, b, b], "exactly two"),
                          ([a, b.replace("org/model", "org/other")], "model_id"),
                          ([a, b.replace(task, "short-chat")], "task"),
                          ([a, b.replace("backend=gpu", "backend=cpu")], "backend"),
                          ([a, b.replace("litert-lm", "llama.cpp")], "runtime"),
                          ([a, b.replace("2048", "4096")], "context-tokens"),
                          ([a, b.replace("runs=2", "runs=3")], "runs"),
                          ([a, b.replace("cooldown=1", "cooldown=2")], "cooldown"),
                          ([a, a], "different file"), ([a, b.strip() + " manual=1\n"], "only one row")):
            try:
                make_plan(rows)
                refused = None
            except SystemExit as exc:
                refused = str(exc)
            ok(refused is not None and "pair=old-new" in refused and why in refused,
               f"pair plan refuses {why} ({refused})")

    tools = os.path.join(root, "host-tools")
    for name, contents in FAKE_DEVICE_TOOLS.items():
        write(os.path.join(tools, name), contents, 0o755)
    dev = os.path.join(root, "host-dev")
    for f in job["push"]:
        dest = f["device"].replace(run_cell.DEV_DIR, dev, 1)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(f["local"], dest)
    out = os.path.join(dev, "ddp-out")
    trace = os.path.join(root, "trace.txt")
    engine_out = os.path.join(root, "engine-out.txt")
    write(engine_out, engine_lines(os.path.join(FIXTURES, "s26-v0.19.0-gpu-qwen3-0.6b-long-context-1024-gen256.console.txt")))
    env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""),
               FAKE_ENGINE_OUT=engine_out, PAIR_TRACE=trace)
    argv = [arg.replace(run_cell.DEV_DIR, dev) for arg in job["args"]]
    argv = ["--timeout=20" if arg.startswith("--timeout=") else
            "--budget=0" if arg.startswith("--budget=") else
            "--thermal_wait=0" if arg.startswith("--thermal_wait=") else arg for arg in argv]
    # Simulate the platform splitting both command arguments at their spaces.
    argv = [word for arg in argv for word in arg.split(" ")]
    r = subprocess.run(["sh", run_ddp.WRAPPER] + argv, env=env, capture_output=True, text=True, timeout=120)
    expected = [os.path.basename(c["modelDevice"]) for c in job["cells"]]
    actual = record.read(trace).splitlines() if os.path.isfile(trace) else []
    ok(r.returncode == 0 and actual == expected * 2,
       f"wrapper runs A B A B with split command arguments ({actual}, rc {r.returncode})")
    ok(record.read(os.path.join(out, "wrapper.log")).count("cooldown 1 s") == 3
       and all(os.path.isfile(os.path.join(out, side, f"run{i}{suffix}"))
               for side in ("a", "b") for i in (1, 2)
               for suffix in (".log", ".state", ".exit", ".err", ".engine.txt", "_logcat.txt"))
       and all(record.parse_state(record.read(os.path.join(out, side, f"run{i}.state")))["gate"].get("cpucap_waited_s") is not None
               for side in ("a", "b") for i in (1, 2)),
       "three cooldowns, per-launch gate state and separate logs/exits/logcats for both cells")
    # An insufficient budget must stop both sides before either starts.
    budget_out = os.path.join(dev, "budget-out")
    budget_args = ["--budget=99" if arg == "--budget=0" else
                   f"--output_dir={budget_out}" if arg.startswith("--output_dir=") else arg for arg in argv]
    r = subprocess.run(["sh", run_ddp.WRAPPER] + budget_args, env=env, capture_output=True, text=True, timeout=120)
    ok(r.returncode == 0 and record.read(trace).splitlines() == expected * 2
       and all(os.path.isfile(os.path.join(budget_out, side, "run1.skipped")) for side in ("a", "b")),
       "pair budget refuses to start a round without time for both launches")

    legacy_out = os.path.join(dev, "legacy-out")
    legacy_args = [arg.replace(run_cell.DEV_DIR, dev) for arg in legacy["args"]]
    legacy_args = ["--budget=1" if arg.startswith("--budget=") else
                   f"--output_dir={legacy_out}" if arg.startswith("--output_dir=") else arg for arg in legacy_args]
    r = subprocess.run(["sh", run_ddp.WRAPPER] + legacy_args, env=env, capture_output=True, text=True, timeout=30)
    prov_text = record.read(os.path.join(legacy_out, "provenance.txt"))
    ok(r.returncode == 0 and f"cell: {legacy['stem']}" in prov_text.splitlines()
       and f"--cell={legacy['stem']}" in record.parse_provenance(prov_text)["args"],
       "device provenance carries the final legacy pair stem from the saved plan")

    check_pair_budget(root, budget_job)

    campaign = os.path.join(root, "campaign")
    rel = f"session-pair/{job['displayName']}/execution-pair"
    art = os.path.join(campaign, "ddp", rel, "artifacts", record.OUTPUT_DIR.lstrip("/"))
    shutil.copytree(out, art)
    prov = os.path.join(art, "provenance.txt")
    write(prov, record.read(prov).replace(dev, run_cell.DEV_DIR))
    rec_out = os.path.join(campaign, "app-path-android")
    os.makedirs(rec_out)
    session = {"name": "sessions/session-pair", "sessionReport": {"jobReports": [{
        "id": "job-pair", "displayName": job["displayName"], "executionReports": [{
            "id": "execution-pair", "displayName": "execution-pair", "result": {"resultType": "PASSED"}}]}]}}
    with patch.object(run_cell, "load_pins", return_value=pins), patch.object(record, "ROOT", root):
        written, notes = record.write_session(plan["sessions"][0], session, campaign, rec_out)
        recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(rec_out, "*.json")))]
        ok(len(written) == 4 and all(clean for _, clean in written) and len(recs) == 8,
           f"record.py writes both cells' two runs and both iterations per run ({notes})")
        for side, c in zip(("a", "b"), job["cells"]):
            rows = [row for row in recs if row["conditions"]["ddp"].get("pairSide") == side]
            model = next(f for f in c["push"] if f["kind"] == "model")
            ok(len(rows) == 4 and all(row["model"]["file"] == os.path.basename(c["modelDevice"])
               and row["model"]["sha256"] == model["sha256"] and row["model"]["bytes"] == model["bytes"]
               and row["conditions"]["ddp"]["pair"] == "old-new"
               and row["conditions"]["ddp"]["jobId"] == "job-pair"
               and row["conditions"]["ddp"]["serialSha256"] == scrub.serial_sha256("HOSTRUN0001")
               and row.get("unit") == scrub.serial_sha256("HOSTRUN0001")[:10]
               and row.get("release_day") == "2026-12-19"
               and row["engineVersion"] == tag
               and c["modelDevice"].split("/")[-1] in record.read(os.path.join(rec_out, row["provenance"]["rawLog"]))
               for row in rows) and sorted(row["conditions"]["ddp"]["runIndex"] for row in rows) == [1, 1, 2, 2],
               f"cell {side}: own file, sha, log and run indices; same pair label, job and serial")
        ok(len({row["id"] for row in recs}) == 8 and len({row["conditions"]["launchID"] for row in recs}) == 4,
           "pair records and launch UUIDs are distinct across cells and runs")
        before = snapshot(rec_out)
        run_ddp.write_json(os.path.join(campaign, "ddp", "plan-1.json"), plan["sessions"][0])
        run_ddp.write_json(os.path.join(campaign, "ddp", "session-1.json"), session)
        rc = run_ddp.records_only(campaign)
        ok(rc == 0 and snapshot(rec_out) == before,
           "records-only recreates both cells' files and UUIDs byte for byte")
        os.rename(os.path.join(art, "b", "run2.log"), os.path.join(art, "b", "run2.unpulled"))
        rc = run_ddp.records_only(campaign)
        failures = record.read(os.path.join(rec_out, "FAILURES.txt"))
        after = snapshot(rec_out)
        a_stem = job["cells"][0]["stem"]
        ok(rc == 1 and "clean=1/2" in failures and job["cells"][1]["cellId"] in failures
           and job["cells"][0]["cellId"] not in failures
           and sum(f.endswith(".json") for f in after) == 6
           and all(after.get(f) == contents for f, contents in before.items() if f.startswith(a_stem)),
           "records-only handles a missing B launch, removes its stale records and keeps A intact")


def check_pair_budget(tmp, job):
    """Advance a fake clock by the full planner timeout at every launch, with a hot gate."""
    tools = os.path.join(tmp, "budget-tools")
    for name, contents in FAKE_DEVICE_TOOLS.items():
        write(os.path.join(tools, name), contents, 0o755)
    clock = os.path.join(tmp, "budget-clock")
    write(clock, "0\n")
    write(os.path.join(tools, "date"), '''#!/bin/sh
read now < "$PAIR_CLOCK"
case "$1" in
  +%s%N) echo "${now}000000000" ;;
  *) echo "$now" ;;
esac
''', 0o755)
    write(os.path.join(tools, "sleep"), '''#!/bin/sh
read now < "$PAIR_CLOCK"
echo "$((now + $1))" > "$PAIR_CLOCK"
''', 0o755)
    # Stand in for the sampled engine invocation exactly at --timeout plus 5 s of
    # sampler overhead; the wrapper still runs its actual gates and round admission.
    write(os.path.join(tools, "sh"), '''#!/bin/sh
[ "$1" = -c ] || exit 2
sleep "$PAIR_LAUNCH_TIME"
sleep 5
echo EXIT_CODE=0
''', 0o755)
    dev = os.path.join(tmp, "budget-dev")
    out = os.path.join(dev, "ddp-out")
    env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""),
               PAIR_CLOCK=clock, PAIR_LAUNCH_TIME=str(job["perRunTimeout"]), FAKE_THERMAL="2")
    argv = [arg.replace(run_cell.DEV_DIR, dev) for arg in job["args"]]
    r = subprocess.run([shutil.which("sh"), run_ddp.WRAPPER] + argv,
                       env=env, capture_output=True, text=True, timeout=60)
    ok(r.returncode == 0 and all(os.path.isfile(os.path.join(out, side, f"run{i}.exit"))
                                 for side in ("a", "b") for i in range(1, job["runs"] + 1))
       and not glob.glob(os.path.join(out, "*", "*.skipped"))
       and int(record.read(clock)) <= job["executionTimeout"] - run_ddp.PULL_MARGIN,
       "hot gates preserve the planner's budget for all three A/B rounds at full launch timeout plus sampler overhead")


def check_pair_two_launch(tmp):
    print("--- 1c. paired llama-bench: physical launch order and per-arm phase artifacts")
    tools = os.path.join(tmp, "pair-2l-tools")
    for name, contents in FAKE_DEVICE_TOOLS.items():
        write(os.path.join(tools, name), contents, 0o755)
    dev = os.path.join(tmp, "pair-2l-dev")
    engine = os.path.join(dev, "llama-bench")
    write(engine, '''#!/bin/sh
echo "$*" >> "$PAIR_TRACE"
echo "$*"
case "$*" in
  "a prefill") exit 7 ;;
  "b decode") exit 9 ;;
esac
''', 0o755)
    out = os.path.join(dev, "ddp-out")
    trace = os.path.join(dev, "trace.txt")
    env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""), PAIR_TRACE=trace)
    argv = ["--runs=2", "--cooldown=1", "--launch_cooldown=1", "--binname=llama-bench",
            f"--dir={dev}", f"--output_dir={out}", "--timeout=20", "--thermal_wait=0", "--cpucap_wait=0",
            f"--pair_command2={engine} b decode", f"--pair_command={engine} b prefill",
            f"--command2={engine} a decode", f"--command={engine} a prefill"]
    # Exercise the actual engine processes, including the platform's split command args.
    r = subprocess.run(["sh", run_ddp.WRAPPER] + [word for arg in argv for word in arg.split(" ")],
                       env=env, capture_output=True, text=True, timeout=60)
    actual = record.read(trace).splitlines() if os.path.isfile(trace) else []
    ok(r.returncode == 0 and actual == ["a prefill", "b prefill", "a decode", "b decode"] * 2
       and record.read(os.path.join(out, "wrapper.log")).count("cooldown 1 s") == 7,
       f"two-launch pairs alternate physical processes by phase, seven cooldowns in two rounds ({actual})")
    ok(all(os.path.isfile(os.path.join(out, side, f"run{i}_p{p}{suffix}"))
           for side in ("a", "b") for i in (1, 2) for p in (1, 2)
           for suffix in (".log", ".state", ".exit", ".err", ".engine.txt", "_logcat.txt"))
       and all(record.read(os.path.join(out, side, f"run{i}.exit")).strip() == code
               and f"{side} prefill" in record.read(os.path.join(out, side, f"run{i}.log"))
               and f"{side} decode" in record.read(os.path.join(out, side, f"run{i}.log"))
               for side, code in (("a", "7"), ("b", "9")) for i in (1, 2)),
       "each arm keeps its phase artifacts, combined log, and first nonzero exit code after interleaving")


def check_pair_builds(tmp):
    print("--- 1d. one model file on two engine builds: plan, own links and caches, records of two releases")
    root = os.path.join(tmp, "pair-builds")
    bin_dir = os.path.join(root, "bin")
    # The engine stand-in writes a cache beside the model path it is given, as LiteRT-LM does, and says so when
    # another build has left one there.
    engine = '''#!/bin/sh
for arg in "$@"; do
  case "$arg" in
    --model_path=*)
      M="${arg#*=}"
      echo "BUILD $M" >> "$PAIR_TRACE"
      [ -f "$M" ] || echo "NO MODEL $M" >> "$PAIR_TRACE"
      if [ -f "$M.cache" ] && [ "$(cat "$M.cache")" != "BUILD" ]; then echo "FOREIGN CACHE $M" >> "$PAIR_TRACE"; fi
      echo "BUILD" > "$M.cache" ;;
  esac
done
''' + FAKE_ENGINE.split("\n", 1)[1]
    pins = {"android_pins": {"litert-lm": "v0.21.0"}, "litert-lm": {}}
    for tag, release in (("v0.21.0", None), ("v0.21.0-pregpu", "v0.21.0"), ("v0.22.0", None),
                         ("v0.22.0-pregpu", "v0.22.0")):
        for name, text in (("litert_lm_advanced_main", engine.replace("BUILD", tag)),
                           ("litert_lm_main", f"unused {tag}\n"), ("libFake.so", f"library {tag}\n")):
            write(os.path.join(bin_dir, tag, name), text)
        sha = {n: run_cell.sha256_file(os.path.join(bin_dir, tag, n))
               for n in ("litert_lm_main", "litert_lm_advanced_main", "libFake.so")}
        pins["litert-lm"][tag] = {"litert_lm_main_sha256": sha["litert_lm_main"],
                                  "litert_lm_advanced_main_sha256": sha["litert_lm_advanced_main"],
                                  "so_files": {"libFake.so": sha["libFake.so"]},
                                  **({"engine_version": release} if release else {})}
    task = "long-context-1024-gen256"
    write(os.path.join(root, "prompts", "text", "budgets.tsv"), f"{task}\t256\n")
    write(os.path.join(root, "prompts", "text", "versions.tsv"), f"{task}\tv1\n")
    write(os.path.join(root, "prompts", "text", task + ".txt"), "test prompt\n")
    write(os.path.join(root, "m.litertlm"), "weights\n")

    def fake_model(model_id, filename, dry_run):
        path = os.path.join(root, "m.litertlm")
        return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}

    cells = os.path.join(root, "builds.cells")
    row = f"android litert-lm org/model {task} backend=%s file=m.litertlm context-tokens=2048 runs=2 cooldown=0 pair=%s"
    gpu_old = row % ("gpu", "gpu") + " engine-build=v0.21.0-pregpu\n"
    gpu_new = row % ("gpu", "gpu") + " engine-build=v0.22.0-pregpu beside=v0.22.0\n"
    cpu_old = row % ("cpu", "cpu") + "\n"
    cpu_new = row % ("cpu", "cpu") + " engine-build=v0.22.0 beside=v0.22.0\n"
    args = plan_args(bin_dir)
    args.all_runtimes = True

    def make_plan(rows):
        write(cells, "".join(rows))
        return run_ddp.plan(cells, "m1q-36", "selftest-pair-builds-android", args)

    patches = [patch.object(run_ddp, "ROOT", root), patch.object(run_campaign, "ROOT", root),
               patch.object(run_cell, "ROOT", root), patch.object(run_cell, "load_pins", return_value=pins),
               patch.object(run_ddp, "model_file", fake_model)]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        plan = make_plan([gpu_old, gpu_new, cpu_old, cpu_new])
        gpu, cpu = plan["jobs"]
        engines = run_cell.ENGINES_DIR
        name = "org_model_m.litertlm"
        flat = f"{run_cell.DEV_DIR}/models/{name}"
        ok([len(j["cells"]) for j in (gpu, cpu)] == [2, 2]
           and [c["engineTag"] for c in gpu["cells"]] == ["v0.21.0-pregpu", "v0.22.0-pregpu"]
           and [c["engineTag"] for c in cpu["cells"]] == ["v0.21.0", "v0.22.0"],
           "one file with two builds is one job, on the GPU and on the CPU")
        ok([re.search(r"--model_path=(\S+)", c["command"]).group(1) for j in (gpu, cpu) for c in j["cells"]]
           == [f"{engines}/v0.21.0-pregpu/models/{name}", f"{engines}/v0.22.0-pregpu/models/{name}",
               flat, f"{engines}/v0.22.0/models/{name}"]
           and all("--model_links=1" in j["args"] for j in (gpu, cpu))
           and all(c["modelDevice"] == flat for j in (gpu, cpu) for c in j["cells"]),
           "every side build reads the model through a link in its own folder; the pinned build reads the file itself")
        ok(all(sum(f["kind"] == "model" for f in j["push"]) == 1 and sum(f["kind"] == "engine" for f in j["push"]) == 6
               for j in (gpu, cpu)), "the model is pushed once, each build with its own tools and library")
        ok(all("__beside" not in j["cells"][0]["stem"] and j["cells"][1]["stem"] == j["cells"][0]["stem"] + "__besidev0.22.0"
               for j in (gpu, cpu)), "the newer release's records carry the mark __beside<tag> in their name")
        for rows, why in (([gpu_old, gpu_new.replace("m.litertlm", "other.litertlm")], "both differ"),
                          ([gpu_old, gpu_new.replace("runs=2", "runs=2 max-tokens=64")], "max-tokens differs too"),
                          ([gpu_old, gpu_new.replace(" beside=v0.22.0", "")], "need beside=<tag>"),
                          ([gpu_old, gpu_old], "two different engine-build= values"),
                          ([gpu_old, gpu_new.replace("beside=v0.22.0", "beside=v0.22.0").replace(
                              "engine-build=v0.22.0-pregpu", "engine-build=v0.21.0-pregpu")], "beside=<tag> requires"),
                          ([gpu_old, gpu_new.replace("v0.22.0", "v0.23.0")], "no litert-lm v0.23.0-pregpu entry")):
            try:
                make_plan(rows)
                refused = None
            except SystemExit as exc:
                refused = str(exc)
            ok(refused is not None and why in refused, f"refused: {why} ({refused})")
        pins["litert-lm"]["v0.22.0-pregpu"]["engine_version"] = "v0.21.9"
        try:
            make_plan([gpu_old, gpu_new])
            refused = None
        except SystemExit as exc:
            refused = str(exc)
        pins["litert-lm"]["v0.22.0-pregpu"]["engine_version"] = "v0.22.0"
        ok(refused is not None and "is release v0.21.9" in refused,
           f"a build that the registry gives to another release is not run under this one's name ({refused})")

        tools = os.path.join(root, "host-tools")
        for tool, contents in FAKE_DEVICE_TOOLS.items():
            write(os.path.join(tools, tool), contents, 0o755)
        engine_out = os.path.join(root, "engine-out.txt")
        campaign = os.path.join(root, "campaign")
        rec_out = os.path.join(campaign, "app-path-android")
        os.makedirs(rec_out)
        reports = []
        for j, fixture, want in ((gpu, "s26-v0.19.0-gpu-qwen3-0.6b-long-context-1024-gen256.console.txt",
                                  ["v0.21.0-pregpu", "v0.22.0-pregpu"]),
                                 (cpu, "synthetic-v0.18-two.console.txt",
                                  ["v0.21.0", "v0.22.0"])):
            backend = j["backend"]
            dev = os.path.join(root, f"host-dev-{backend}")
            for f in j["push"]:
                dest = f["device"].replace(run_cell.DEV_DIR, dev, 1)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(f["local"], dest)
            trace = os.path.join(root, f"trace-{backend}.txt")
            write(engine_out, engine_lines(os.path.join(FIXTURES, fixture)))
            env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""),
                       FAKE_ENGINE_OUT=engine_out, PAIR_TRACE=trace)
            argv = ["--timeout=20" if a.startswith("--timeout=") else "--budget=0" if a.startswith("--budget=")
                    else a.replace(run_cell.DEV_DIR, dev) for a in j["args"]]
            r = subprocess.run(["sh", run_ddp.WRAPPER] + [w for a in argv for w in a.split(" ")], env=env,
                               capture_output=True, text=True, timeout=120)
            lines = record.read(trace).splitlines() if os.path.isfile(trace) else []
            caches = sorted(os.path.relpath(c, dev) for c in glob.glob(os.path.join(dev, "**", "*.cache"), recursive=True))
            ok(r.returncode == 0 and [x.split()[0] for x in lines] == want * 2 and len(caches) == 2,
               f"{backend}: the two builds run in turns and each keeps its own cache ({lines}, {caches}, rc {r.returncode})")
            rel = f"session-builds/{j['displayName']}/execution-1"
            art = os.path.join(campaign, "ddp", rel, "artifacts", record.OUTPUT_DIR.lstrip("/"))
            shutil.copytree(os.path.join(dev, "ddp-out"), art)
            prov = os.path.join(art, "provenance.txt")
            write(prov, record.read(prov).replace(dev, run_cell.DEV_DIR))
            reports.append({"id": f"job-{backend}", "displayName": j["displayName"], "executionReports": [{
                "id": "execution-1", "displayName": "execution-1", "result": {"resultType": "PASSED"}}]})
        stack.enter_context(patch.object(record, "ROOT", root))
        session = {"name": "sessions/session-builds", "sessionReport": {"jobReports": reports}}
        record.write_session(plan["sessions"][0], session, campaign, rec_out)
        recs = {f: json.load(open(f)) for f in glob.glob(os.path.join(rec_out, "*.json"))}
        got = sorted({(rec["runtime"], "__besidev0.22.0" in os.path.basename(f), rec["engineVersion"],
                       rec["conditions"].get("engineBuild"), rec["conditions"]["ddp"]["pairSide"])
                      for f, rec in recs.items()}, key=str)
        ok(len(recs) == 16 and got == sorted([
            ("litert-lm-gpu", False, "v0.21.0", "v0.21.0-pregpu", "a"),
            ("litert-lm-gpu", True, "v0.22.0", "v0.22.0-pregpu", "b"),
            ("litert-lm-cpu", False, "v0.21.0", None, "a"),
            ("litert-lm-cpu", True, "v0.22.0", None, "b")], key=str),
           f"each record names the release that ran, and only the newer one carries the mark ({len(recs)}, {got})")


TURNS_ENGINE = '''#!/bin/sh
# stands in for every engine: one trace line per launch, then what its real tool prints
NAME="${0##*/}"
LAST=""
for arg in "$@"; do LAST="$arg"; case "$arg" in '{'*) echo "JSON $arg" >> "$TURNS_TRACE" ;; esac; done
echo "$NAME $*" >> "$TURNS_TRACE"
case "$*" in
  *hang.gguf*) sleep 60 ;;
  *crash.gguf*) echo "cannot load"; exit 3 ;;
  *--benchmark_prefill_tokens=1024*) cat "$FAKE_ENGINE_OUT.warm" ;;
  *"-n 0 "*) echo '[{"n_prompt":1024,"n_gen":0,"n_depth":0,"avg_ts":61.5,"stddev_ts":0,"devices":"GPUOpenCL","backends":"OpenCL","gpu_info":"","n_gpu_layers":99,"flash_attn":0,"n_ubatch":512}]' ;;
  *"-p 0 "*) echo '[{"n_prompt":0,"n_gen":256,"n_depth":1024,"avg_ts":21.5,"stddev_ts":0,"devices":"GPUOpenCL","backends":"OpenCL","gpu_info":"","n_gpu_layers":99,"flash_attn":0,"n_ubatch":512}]' ;;
  *) case "$NAME" in
       llama-cli) echo "A short answer about the passage, long enough to be read as text."; echo "[ Prompt: 80.0 t/s | Generation: 22.0 t/s ]" ;;
       *) cat "$FAKE_ENGINE_OUT" ;;
     esac ;;
esac
sleep 1.1
'''


def check_turns(tmp):
    print("--- 1e. rows in turns: one job, commands from a pushed file, one tar per build, a crash and a hang")
    root = os.path.join(tmp, "turns")
    build_dir = os.path.join(root, "bin")
    pins = {"android_pins": {"litert-lm": "v0.21.0", "llama.cpp": "b13368"}, "litert-lm": {}, "llama.cpp": {}}
    for tag in ("v0.21.0", "v0.21.0-pregpu"):
        for name in ("litert_lm_advanced_main", "litert_lm_main"):
            write(os.path.join(build_dir, tag, name), TURNS_ENGINE + f"# {tag}\n")
        write(os.path.join(build_dir, tag, "libFake.so"), f"{tag}\n")
        sha = {n: run_cell.sha256_file(os.path.join(build_dir, tag, n))
               for n in ("litert_lm_main", "litert_lm_advanced_main", "libFake.so")}
        pins["litert-lm"][tag] = {"litert_lm_main_sha256": sha["litert_lm_main"], "engine_version": "v0.21.0",
                                  "litert_lm_advanced_main_sha256": sha["litert_lm_advanced_main"],
                                  "so_files": {"libFake.so": sha["libFake.so"]}}
    for tag, sub, lib in (("b13368", "", ""), ("b13368-snapdragon", "bin", "lib")):
        base = os.path.join(build_dir, f"llama-{tag}")
        for name in ("llama-cli", "llama-bench"):
            write(os.path.join(base, sub, name), TURNS_ENGINE + f"# {tag}\n")
        for name in ("libllama.so", "libllama-quantize-impl.so"):
            write(os.path.join(base, lib, name), f"{tag}\n")
        pins["llama.cpp"][tag] = {"llama_cli_sha256": run_cell.sha256_file(os.path.join(base, sub, "llama-cli")),
                                  "llama_bench_sha256": run_cell.sha256_file(os.path.join(base, sub, "llama-bench")),
                                  "so_files": {"libllama.so": run_cell.sha256_file(os.path.join(base, lib, "libllama.so"))}}
    script = {"threads": 4, "GGML_HEXAGON_OPPOLL": None}
    pins["llama.cpp"]["b13368-snapdragon"]["script_settings"] = script
    task = "long-context-1024-gen256"
    write(os.path.join(root, "prompts", "text", "budgets.tsv"), f"{task}\t256\n")
    write(os.path.join(root, "prompts", "text", "versions.tsv"), f"{task}\tv1\n")
    write(os.path.join(root, "prompts", "text", task + ".txt"), "test prompt\n")

    def fake_model(model_id, filename, dry_run):
        path = os.path.join(root, "models", filename)
        write(path, f"weights of {filename}\n")
        return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}

    cells = os.path.join(root, "turns.cells")
    end = "cooldown=0 turns=q35"     # the rest after a launch of the row; the second row rests 1 s
    rows = [f"android litert-lm org/Q native-benchmark-1024x256 backend=cpu regime=warm file=q.litertlm runs=3 {end}",
            f"android litert-lm org/Q {task} backend=gpu engine-build=v0.21.0-pregpu context-tokens=2048 file=q.litertlm runs=2 "
            + end.replace("=0", "=1"),
            f"android llama.cpp org/G native-benchmark-1024x256 file=Qwen3.5-q.gguf runs=3 {end}",
            f"android llama.cpp org/G {task} context-tokens=2048 file=Qwen3.5-q.gguf runs=2 {end} pair=files",
            f"android llama.cpp org/G {task} context-tokens=2048 file=crash.gguf runs=3 {end}",
            f"android llama.cpp org/G {task} context-tokens=2048 file=hang.gguf runs=2 {end} pair=files",
            f"android llama.cpp org/G native-benchmark-1024x256 backend=gpu engine-build=b13368-snapdragon "
            f"file=Qwen3.5-q.gguf runs=1 {end}"]
    args = plan_args(build_dir)

    def make_plan(lines, device="m1q-36", **kw):
        write(cells, "\n".join(lines) + "\n")
        for k, v in kw.items():
            setattr(args, k, v)
        return run_ddp.plan(cells, device, "selftest-turns-android", args)

    def refusal(lines, **kw):
        try:
            make_plan(lines, **kw)
        except SystemExit as exc:
            return str(exc)
        return None

    with contextlib.ExitStack() as stack:
        for p in (patch.object(run_ddp, "ROOT", root), patch.object(run_campaign, "ROOT", root),
                  patch.object(run_cell, "ROOT", root), patch.object(run_cell, "load_pins", return_value=pins),
                  patch.object(record, "ROOT", root), patch.object(run_ddp, "model_file", fake_model),
                  # the order and the waits on a phone whose clock is held down: test_turns.py
                  patch.object(run_ddp, "device_entry", lambda key, real=run_ddp.device_entry: {**real(key), "clockHeld": None})):
            stack.enter_context(p)
        plan = make_plan(rows)
        job = plan["jobs"][0]
        letters = "abcdefg"
        ok(len(plan["jobs"]) == 1 and not plan["skips"] and len(job["cells"]) == 7 and job["turns"] == "q35"
           and job["legs"] == ["1:a", "1:b"] + ["2:" + x for x in "gfedcba"] + ["3:" + x for x in "acdef"] + ["4:e", "4:c"],
           f"seven rows of three builds and three run counts are one job; first the launches that do not count, then every second round "
           f"runs backwards, and a row with more launches runs on alone ({job['legs']})")
        kinds = [f["kind"] for f in job["push"]]
        ok(kinds.count("pack") == 4 and "engine" not in kinds and kinds.count("model") == 4 and kinds.count("turns") == 1
           and not any("quantize" in m["name"] for f in job["push"] for m in f.get("files", [])),
           f"the engines go as one tar per build, without the libraries of tools that no row runs ({kinds})")
        ok(all("command" not in a.split("=")[0] for a in job["args"]) and "--model_links=1" in job["args"]
           and f"--wait_total={run_ddp.turns.WAIT_TOTAL}" in job["args"]
           and run_ddp.turns.launch_seconds({"task": "native-benchmark-1000x100"}, "llama.cpp-cpu", 1e9,
                                            {"llama.cpp-cpu": [100, 10]}, ["x -r 1", "x -r 2"], 1) == [23.5, 33.5],
           "no command among the job's arguments; one total for all waits; the estimate reads llama-bench's -r")
        seconds = job["estimate"]["jobSeconds"]
        ok(600 <= job["executionTimeout"] <= run_ddp.JOB_TIMEOUT_CAP and seconds < job["executionTimeout"],
           f"the job's time limit follows its estimate ({seconds} s, limit {job['executionTimeout']} s)")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_ddp.print_plan(plan)
        ok("turns=q35 7 rows" in out.getvalue(), "the plan's table names the job in turns")
        no_adreno = make_plan(rows, device="akita-35")
        ok(len(no_adreno["jobs"][0]["cells"]) == 6
           and [r for _, r, _ in no_adreno["skips"]] == ["llama.cpp-opencl-needs-an-adreno-gpu"],
           "on a phone without an Adreno GPU llama.cpp's OpenCL row is left out with its reason, the others run")
        pins["llama.cpp"]["b1-snapdragon"] = {"llama_cli_sha256": "0", "llama_bench_sha256": "0", "script_settings": script}
        away = make_plan([r.replace("engine-build=b13368-snapdragon", "engine-build=b1-snapdragon") for r in rows])
        ok([r for _, r, _ in away["skips"]] == ["engine-build-not-on-this-host"] and len(away["jobs"][0]["cells"]) == 6,
           "a build that is not on this host leaves its row out with a reason")
        del pins["llama.cpp"]["b13368-snapdragon"]["script_settings"]
        silent = make_plan(rows)
        pins["llama.cpp"]["b13368-snapdragon"]["script_settings"] = script
        ok([r for _, r, _ in silent["skips"]] == ["engine-build-without-script-settings"] and len(silent["jobs"][0]["cells"]) == 6,
           f"a Snapdragon build whose own script's settings are not stated leaves its row out with a reason ({silent['skips']})")
        ok("two jobs" in (refusal([*rows[:5], rows[5].replace(" turns=q35", "")]) or "") and "whole number" in (refusal(
            [rows[0], rows[1].replace("cooldown=1", "cooldown=x")]) or "") and "one name" in (refusal(
                [rows[1], rows[1].replace("v0.21.0-pregpu", "v0.21.0")]) or ""),
           "refused: a pair in two jobs, a rest that is no number, two builds of one file without beside=")
        alone = make_plan([rows[3].replace(" turns=q35 pair=files", ""), rows[0].replace(" turns=q35", "")])["jobs"]
        ok(alone[0].get("turns") == "" and any(a.startswith("--turns=") for a in alone[0]["args"])
           and "turns" not in alone[1] and any(a.startswith("--command=") for a in alone[1]["args"]),
           "a single row whose command has quotes goes through the file; a plain one keeps its arguments")
        named = make_plan(rows[:1], files={"org/Q": {"q.litertlm": {"sha256": "ab" * 32, "bytes": 123}}})["jobs"][0]
        model = next(f for f in named["push"] if f["kind"] == "model")
        ok(model["sha256"] == "ab" * 32 and model["bytes"] == 123 and model["local"] is None
           and model["object"].endswith(f"/models/{'ab' * 32}/q.litertlm") and model["hub"]["repo"] == "org/Q",
           "a model file named by sha256 and size is planned without being on this host")
        args.files = None

        # the unit
        tools = os.path.join(root, "host-tools")
        for tool, contents in FAKE_DEVICE_TOOLS.items():
            write(os.path.join(tools, tool), contents, 0o755)
        dev = os.path.join(root, "host-dev")
        for f in job["push"]:
            dest = f["device"].replace(run_cell.DEV_DIR, dev, 1)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            local_path = run_ddp.turns.local_file(f, os.path.join(root, "upload"), run_cell.DEV_DIR)
            shutil.copyfile(local_path, dest)
            if f["kind"] == "turns":
                # the test's folder, and a short time limit for the row that hangs
                text = f["text"].replace(run_cell.DEV_DIR, dev).replace("ARM_f_LIMIT=180", "ARM_f_LIMIT=4")
                write(dest, text)
        trace = os.path.join(root, "trace.txt")
        engine_out = os.path.join(root, "engine-out.txt")
        write(engine_out, engine_lines(os.path.join(
            FIXTURES, "s26-v0.19.0-gpu-qwen3-0.6b-long-context-1024-gen256.console.txt")))
        write(engine_out + ".warm", bench_block(120.5, 41.0, 8.49) + bench_block(195.8, 49.2, 5.23))
        env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""), FAKE_ENGINE_OUT=engine_out,
                   TURNS_TRACE=trace)
        argv = [a.replace(run_cell.DEV_DIR, dev) for a in job["args"]]
        shown = subprocess.run(["sh", run_ddp.WRAPPER, "--print_shell=1"] + argv, env=env, capture_output=True, text=True)
        want = []
        for c, limit in zip(job["cells"], (None,) * 5 + (4, None)):
            for cmd in [c["command"]] + ([c["command2"]] if c.get("command2") else []):
                want.append(run_cell.sampler_shell(cmd, c["binname"], f"{run_cell.DEV_DIR}/run_out.txt", c["env"], "",
                                                   f"timeout -k 5 {limit or c['perRunTimeout']} ").replace(run_cell.DEV_DIR, dev))
        ok(shown.stdout.splitlines() == want, "every launch is run_cell.sampler_shell's string, quotes included")
        r = subprocess.run(["sh", run_ddp.WRAPPER] + argv, env=env, capture_output=True, text=True, timeout=240)
        lines = record.read(trace).splitlines() if os.path.isfile(trace) else []
        out_dir = os.path.join(dev, "ddp-out")
        reasons = {os.path.relpath(p, out_dir): record.read(p).strip()
                   for p in glob.glob(os.path.join(out_dir, "*", "*.skipped"))}
        ok(r.returncode == 0 and lines.count('JSON {"enable_thinking":true}') == 2
           and sum("crash.gguf" in x for x in lines) == 2 and sum("hang.gguf" in x for x in lines) == 1,
           f"the quoted argument arrives whole; a row that fails twice, or hangs once, is not started again (rc {r.returncode})")
        ok(set(reasons) == {"e/run3.skipped", "f/run2.skipped"} and "failed" in reasons["e/run3.skipped"]
           and "time limit" in reasons["f/run2.skipped"],
           f"its later runs carry the reason, the other rows go on ({reasons})")
        ok(os.path.isfile(os.path.join(out_dir, "turns.sh")) and not glob.glob(os.path.join(dev, "packs", "*.tar"))
           and record.read(os.path.join(out_dir, "wrapper.log")).count("unpacked") == 4,
           "the four tars are unpacked and removed, the launches' file is kept with the output")
        art = os.path.join(root, "campaign", "ddp", "session-turns", job["displayName"], "execution-1", "artifacts",
                           record.OUTPUT_DIR.lstrip("/"))
        shutil.copytree(out_dir, art)
        prov = os.path.join(art, "provenance.txt")
        write(prov, record.read(prov).replace(dev, run_cell.DEV_DIR))
        rec_out = os.path.join(root, "campaign", "app-path-android")
        os.makedirs(rec_out)
        session = {"name": "sessions/session-turns", "sessionReport": {"jobReports": [{
            "id": "job-1", "displayName": job["displayName"], "executionReports": [{
                "id": "execution-1", "displayName": "execution-1", "result": {"resultType": "PASSED"}}]}]}}
        written, notes = record.write_session(run_ddp.stored_plan(plan["sessions"][0]), session,
                                              os.path.join(root, "campaign"), rec_out)
        recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(rec_out, "*.json")))]
        twice = os.path.join(root, "twice")     # one row in two turns= jobs that start within one second
        os.makedirs(twice)
        for _ in (1, 2):
            record.write_session(run_ddp.stored_plan(plan["sessions"][0]), session, os.path.join(root, "campaign"), twice)
        texts = [t for f in glob.glob(os.path.join(twice, "*.json")) for t in [json.load(open(f))["provenance"].get("decodedText")] if t]
        ok(texts and len(set(texts)) == len(texts),
           f"two jobs of one row that start in one second keep a text each ({len(set(texts))} files for {len(texts)} records)")
        by_row = {x: [q for q in recs if q["conditions"]["ddp"]["turnsRow"] == x] for x in letters}
        ok([len(by_row[x]) for x in letters] == [3, 4, 3, 2, 2, 1, 1] and len(written) == sum(c["runs"] for c in job["cells"])
           and {q["conditions"]["ddp"]["turns"] for q in recs} == {"q35"},
           f"each row has its records and its place in the job ({[len(by_row[x]) for x in letters]})")
        sides = {x: {(q["conditions"]["ddp"].get("pair"), q["conditions"]["ddp"].get("pairSide")) for q in by_row[x]} for x in "adf"}
        ok(sides == {"a": {(None, None)}, "d": {("files", "a")}, "f": {("files", "b")}}, f"a pair in turns: its records say the pair and the side ({sides})")
        ok([q["conditions"]["ddp"]["turnsLeg"] for q in by_row["a"]] == ["1", "9", "10"]
           and [q["conditions"]["ddp"]["restBeforeSeconds"] for q in by_row["a"]] == [0, 1, 0]
           and len({q["id"] for q in recs}) == len(recs), "a record says which launch of the job it was; ids are distinct")
        marks = {x: [(q["conditions"]["ddp"]["turnsLeg"], bool(q["metrics"].get("firstEver"))) for q in by_row[x]] for x in "abc"}
        ok(marks["a"] == [("1", True), ("9", False), ("10", False)] and not any(first for _, first in marks["c"])
           and sorted(marks["b"]) == [("2", True), ("2", True), ("8", False), ("8", False)],
           f"a row's first launch, which builds LiteRT-LM's file cache, is marked with all its passes and does not count ({marks})")
        bench = by_row["c"][0]
        ok(bench["metrics"].get("promptTokensPerSecond") == 61.5 and bench["metrics"].get("decodeTokensPerSecond") == 21.5
           and bench["engineVersion"] == "b13368"
           and by_row["g"][0]["engineVersion"] == "b13368-snapdragon"
           and by_row["g"][0]["conditions"]["threads"] == 4 and by_row["g"][0]["conditions"]["hexagonOpPoll"] == "engine default"
           and by_row["b"][0]["engineVersion"] == "v0.21.0"
           and by_row["d"][0]["metrics"].get("decodeTokensPerSecond") == 22.0,
           "speeds and the engine that ran are read per row")
        ok(any("failed" in n and "run 3" in n for n in notes) and any("time limit" in n for n in notes),
           "the reasons of the runs that were not started are in the notes")

        # a job that runs out of time stops between two rounds, so every row keeps the same number of runs that count: the first one of
        # LiteRT-LM builds its file cache and does not
        for f in glob.glob(os.path.join(dev, "ddp-out", "**", "*"), recursive=True):
            if os.path.isfile(f):
                os.remove(f)
        short = make_plan([rows[0], rows[2]])["jobs"][0]
        text = next(f["text"] for f in short["push"] if f["kind"] == "turns").replace(run_cell.DEV_DIR, dev)
        # a rest of 4 s between two launches: after two rounds 12 s are gone on the fastest host, and the 50 s of the next no longer fit in 60
        write(os.path.join(dev, "turns.sh"), re.sub(r"_REST=\d+", "_REST=4", re.sub(r"_NEED=\d+", "_NEED=25", text)))
        def run_short(out, **change):
            argv = [next((f"--{k}={v}" for k, v in change.items() if a.startswith(f"--{k}=")), a).replace(run_cell.DEV_DIR, dev)
                    for a in short["args"] if not a.startswith("--output_dir=")] + [f"--output_dir={out}"]
            return subprocess.run(["sh", run_ddp.WRAPPER] + argv, env=dict(env, FAKE_THERMAL="1"), capture_output=True,
                                  text=True, timeout=120)
        os.remove(os.path.join(tools, "sleep"))     # a budget is counted in real seconds, so the waits of this run are real ones
        r = run_short(out_dir, budget=60)
        write(os.path.join(tools, "sleep"), FAKE_DEVICE_TOOLS["sleep"], 0o755)
        runs = {x: len(glob.glob(os.path.join(out_dir, x, "run?.exit"))) for x in "ab"}
        ok(r.returncode == 0 and runs["a"] - 1 == runs["b"] and 1 <= runs["b"] < 3
           and os.path.isfile(os.path.join(out_dir, "a", "run3.skipped")) and os.path.isfile(os.path.join(out_dir, "b", "run3.skipped")),
           f"out of time, the job stops between two rounds: both rows have the same number of runs that count ({runs})")
        write(os.path.join(dev, "turns.sh"), text)
        warm = os.path.join(dev, "warm-out")
        r = run_short(warm, thermal_wait=30, wait_total=3)
        waits = [int(record.parse_state(record.read(p))["gate"]["thermal_gate_waited_s"])
                 for p in glob.glob(os.path.join(warm, "*", "*.state"))]
        ok(r.returncode == 0 and len(waits) == 9 and 3 <= sum(waits) <= 5,
           f"a phone that stays warm costs the wait once, not before each of its launches ({waits})")


def check_checksums():
    text = """309897ee0d757f68bb9026c2a18c0379bbfad7d7c4161b556b484ed129d0ade3  /data/local/tmp/llmbench/models/litert-community_LFM3-1.7B-LiteRT_LFM3-1.7B_mixed_int4_ekv2048.litertlm
e8c6469c94b13bc713dee589ffa52dcffcd2d66dff416e8923467cbb9b718b64  /data/local/tmp/llmbench/models/litert-community_LFM3-1.7Bsha256sum: /data/local/tmp/llmbench/models/*/*: No such file or directory
sha256sum: /data/local/tmp/llmbench/prompts/*: No such file or directory
-LiteRT_LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm
e3b22fac7544f1e3d66f2b169909920987cc127ba59fb60e7fbad86a91ad472a  /data/local/tmp/llmbench/turns.sh
"""
    cpu, first = text.splitlines()[0].split()
    gpu = "e8c6469c94b13bc713dee589ffa52dcffcd2d66dff416e8923467cbb9b718b64"
    second = first.replace("_int4_", "_int4_gpu_")
    script = "/data/local/tmp/llmbench/turns.sh"
    paths = {first, second, script}
    ok(record.parse_provenance(text, paths)["sha"] == {first: cpu, second: gpu, script: text.splitlines()[-1].split()[0]},
       "two diagnostics inside the model path leave all three checksums whole")

    line = f"{gpu}  {second}"
    error = "sha256sum: /data/local/tmp/llmbench/prompts/*: No such file or directory\n"
    ok(all(record.parse_provenance(line[:n] + error + line[n:] + "\n", paths)["sha"] == {second: gpu}
           for n in range(len(line) + 1)), "a diagnostic at every position of a checksum line")
    missing = f"sha256sum: {second}: No such file or directory\n"
    absent = record.parse_provenance(text.splitlines()[0] + "\n" + missing, paths)
    ok(absent["sha"] == {first: cpu}, "a missing model has no checksum even beside a similar file")
    other = f"{gpu}  {second}.other"
    bad = [missing, line[1:], "0" + line, "g" + line[1:], line[:20] + "\n" + line[20:], other[:70] + error + other[70:] + "\n"]
    ok(all(not record.parse_provenance(one, paths)["sha"] for one in bad),
       "no checksum for a missing file, an invalid digest, an unplanned path or a broken line")
    ok(record.parse_provenance(other, paths)["sha"] == {second + ".other": gpu}, "a line that nothing interrupted counts for every file")


def check_wrapper_host_run(tmp):
    check_checksums()
    print("--- 2b. ddp_cell.sh on this host with stand-in device tools")
    tools = os.path.join(tmp, "host-tools")
    for name, text in FAKE_DEVICE_TOOLS.items():
        write(os.path.join(tools, name), text, 0o755)
    dev = os.path.join(tmp, "host-dev")
    write(os.path.join(dev, "litert_lm_advanced_main"), FAKE_ENGINE, 0o644)
    write(os.path.join(dev, "litert_lm_main"), "not run\n")
    write(os.path.join(dev, "libFake.so"), "fake lib\n")
    write(os.path.join(dev, "models", "m.litertlm"), "weights\n")
    write(os.path.join(dev, "prompts", "short-chat.txt"), "Explain what on-device AI means in simple terms.\n")
    engine_out = os.path.join(tmp, "engine-out.txt")
    write(engine_out, engine_lines(SHORT_FIXTURE))
    env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""), FAKE_ENGINE_OUT=engine_out)

    def chat_command(backend, engine_dir=None):
        return run_cell.engine_command("litert-lm", backend, f"{dev}/models/m.litertlm", "short-chat",
                                       f"{dev}/prompts/short-chat.txt", 128, None, None, engine_dir=engine_dir)[0]

    command = chat_command("cpu")

    def run(out, extra_env=None, command=command, **kw):
        a = {"runs": 2, "cooldown": 0, "mask": "f0", "env": "LD_LIBRARY_PATH=.", "binname": "litert_lm_advanced_main",
             "dir": dev, "output_dir": out, "timeout": 20, "thermal_wait": 2, "cpucap_wait": 1, "budget": 0,
             "cell": "host-cell", **kw}
        argv = [f"--{k}={v}" for k, v in a.items()] + ([f"--command={command}"] if command is not None else [])
        return subprocess.run(["sh", run_ddp.WRAPPER] + argv, env=dict(env, **(extra_env or {})),
                              capture_output=True, text=True, timeout=180, start_new_session=True)

    # a row's LiteRT-LM side build (engine-build=, BENCH_DDP_ALL_RUNTIMES=1): its tools and libs side by side in
    # engines/<tag>/ (run_cell.SIDE_DIRS), pushed without the execute bit. Before 2026-11-03 the wrapper
    # read the sha256 of neither (record.witness: engine unknown, the sitting held at engine-stamp)
    def unit(name):
        """A device folder of its own: the wrapper keeps the output of the engine that runs in <dir>/run_out.txt."""
        return shutil.copytree(dev, os.path.join(tmp, f"host-dev-{name}"))

    dirs = {name: unit(name) for name in ("slow", "fail", "budget", "hot", "bad", "side")}
    side = os.path.join(dirs["side"], "engines", "v0.0.0-selftest-side")
    write(os.path.join(side, "litert_lm_advanced_main"), FAKE_ENGINE, 0o644)
    write(os.path.join(side, "litert_lm_main"), "not run\n", 0o644)
    write(os.path.join(side, "libLiteRtGpuAccelerator.so"), "fake gpu accelerator\n")
    # one wrapper run each, in a device folder, an output folder and a session of its own, so they go at the same time
    pool = concurrent.futures.ThreadPoolExecutor(4)
    at_once = {name: pool.submit(run, os.path.join(dev, f"ddp-out-{name}"), **{"runs": 1, "dir": dirs[name], **how}) for name, how in {
        "slow": dict(extra_env={"FAKE_ENGINE_SLEEP": "30"}, timeout=2),
        "fail": dict(extra_env={"FAKE_ENGINE_RC": "3"}),
        "budget": dict(runs=2, timeout=20, budget=100, cooldown=30),
        "hot": dict(extra_env={"FAKE_THERMAL": "2"}, thermal_wait=1),
        "bad": dict(command=None),
        "side": dict(command=chat_command("gpu", side), env=f"LD_LIBRARY_PATH={side}")}.items()}
    pool.shutdown(wait=False)

    out = os.path.join(dev, "ddp-out")
    r = run(out)
    prov = record.parse_provenance(open(os.path.join(out, "provenance.txt")).read()) \
        if os.path.exists(os.path.join(out, "provenance.txt")) else {"props": {}, "args": [], "sha": {}}
    sums = record.read(os.path.join(out, "provenance.txt")).split("sha256:\n")[-1].splitlines()
    ok(any(line.startswith("sha256sum: ") for line in sums) and
       all(line.startswith("sha256sum: ") for line in sums[len(prov["sha"]):]),
       "the wrapper writes the errors after all the checksums")
    logs = [open(os.path.join(out, f"run{i}.log")).read() if os.path.exists(os.path.join(out, f"run{i}.log")) else ""
            for i in (1, 2)]
    ok(r.returncode == 0 and all("===ENGINE_OUTPUT===" in t and "EXIT_CODE=0" in t and "BenchmarkInfo:" in t
                                 for t in logs),
       f"2 runs: exit 0, each run<i>.log = sampler output, ===ENGINE_OUTPUT===, the engine's output, EXIT_CODE=0 "
       f"(rc {r.returncode}, {r.stderr[-200:]!r})")
    ok(prov["props"].get("ro.serialnoSha256") == scrub.serial_sha256("HOSTRUN0001") and len(prov["args"]) == 13
       and prov["args"][-1] == f"--command={command}"
       and f"{dev}/litert_lm_advanced_main" in prov["sha"] and f"{dev}/models/m.litertlm" in prov["sha"],
       f"provenance.txt: getprop values, every arg (13), sha256 of the engine, model and prompt files "
       f"({len(prov['args'])} args, {len(prov['sha'])} shas)")
    st = record.parse_state(open(os.path.join(out, "run1.state")).read()) \
        if os.path.exists(os.path.join(out, "run1.state")) else {"gate": {}, "start": {}, "end": {}}
    ok(st["start"].get("epoch", "").isdigit() and st["end"].get("epoch", "").isdigit()
       and record.thermal(st["start"].get("thermal"))[0] == 0
       and record.battery(st["start"].get("battery"))["batteryLevel"] == 1.0
       and record.screen(st["start"].get("wakefulness"), st["start"].get("stay_on"))["screen"] == "on-usb"
       and st["gate"].get("thermal_gate_timed_out") == "0",
       f"run1.state: start / end epoch, thermal, battery, screen and the gate results read back ({st['gate']})")
    ok(all(os.path.exists(os.path.join(out, f)) for f in ("run1.exit", "run1.engine.txt", "run1_logcat.txt",
                                                          "run2.exit", "wrapper.log"))
       and open(os.path.join(out, "run1.exit")).read().strip() == "0",
       "run<i>.exit (0), run<i>.engine.txt, run<i>_logcat.txt, wrapper.log written")
    out_split = os.path.join(dev, "ddp-out-split")
    a_split = subprocess.run(["sh", run_ddp.WRAPPER, "--runs=1", "--cooldown=0", "--mask=none", "--env=LD_LIBRARY_PATH=.",
                              "--binname=litert_lm_advanced_main", f"--dir={dev}", f"--output_dir={out_split}", "--timeout=20",
                              "--thermal_wait=1", "--cpucap_wait=1", "--budget=0", "--cell=host-cell"]
                             + ("--command=" + command).split(" "), env=env, capture_output=True, text=True, timeout=120)
    t = open(os.path.join(out_split, "run1.log")).read() if os.path.exists(os.path.join(out_split, "run1.log")) else ""
    ok(a_split.returncode == 0 and "EXIT_CODE=0" in t and "BenchmarkInfo:" in t,
       "--command= split at its spaces into separate args runs the same engine command")
    out_fail = os.path.join(dev, "ddp-out-fail")
    r = at_once["fail"].result()
    t = open(os.path.join(out_fail, "run1.log")).read() if os.path.exists(os.path.join(out_fail, "run1.log")) else ""
    ok(r.returncode == 0 and "EXIT_CODE=3" in t and open(os.path.join(out_fail, "run1.exit")).read().strip() == "3",
       f"an engine that exits 3: EXIT_CODE=3, run1.exit 3, the wrapper still exits 0 (rc {r.returncode})")
    out_slow = os.path.join(dev, "ddp-out-slow")
    r = at_once["slow"].result()
    ok(r.returncode == 0 and os.path.exists(os.path.join(out_slow, "run1.exit"))
       and open(os.path.join(out_slow, "run1.exit")).read().strip() == "124",
       f"an engine past --timeout: timeout ends it (exit 124 in run1.exit), the wrapper exits 0 (rc {r.returncode})")
    out_budget = os.path.join(dev, "ddp-out-budget")
    r = at_once["budget"].result()
    ok(r.returncode == 0 and os.path.exists(os.path.join(out_budget, "run1.log"))
       and not os.path.exists(os.path.join(out_budget, "run2.log"))
       and "not started" in (open(os.path.join(out_budget, "run2.skipped")).read()
                             if os.path.exists(os.path.join(out_budget, "run2.skipped")) else ""),
       "--budget 100 s with a 20 s run timeout and a 30 s cooldown: run 1 runs, run 2 is not started (run2.skipped)")
    out_hot = os.path.join(dev, "ddp-out-hot")
    r = at_once["hot"].result()
    st = record.parse_state(open(os.path.join(out_hot, "run1.state")).read()) \
        if os.path.exists(os.path.join(out_hot, "run1.state")) else {"gate": {}}
    ok(r.returncode == 0 and st["gate"].get("thermal_gate_timed_out") == "1",
       "a unit at thermal status 2: the gate times out after --thermal_wait, the run still runs, recorded")
    out_bad = os.path.join(dev, "ddp-out-bad")
    r = at_once["bad"].result()
    ok(r.returncode == 0 and not glob.glob(os.path.join(out_bad, "run*.log"))
       and "bad args" in (open(os.path.join(out_bad, "wrapper.log")).read()
                          if os.path.exists(os.path.join(out_bad, "wrapper.log")) else ""),
       "no --command: no run, the reason in wrapper.log, exit 0")
    # the side build
    out_side = os.path.join(dev, "ddp-out-side")
    r = at_once["side"].result()
    prov = record.parse_provenance(open(os.path.join(out_side, "provenance.txt")).read()) \
        if os.path.exists(os.path.join(out_side, "provenance.txt")) else {"sha": {}}
    t = open(os.path.join(out_side, "run1.log")).read() if os.path.exists(os.path.join(out_side, "run1.log")) else ""
    want = {f"{side}/{n}": hashlib.sha256(open(os.path.join(side, n), "rb").read()).hexdigest()
            for n in ("litert_lm_main", "litert_lm_advanced_main", "libLiteRtGpuAccelerator.so")}
    ok(r.returncode == 0 and "EXIT_CODE=0" in t and all(prov["sha"].get(p) == s for p, s in want.items())
       and os.access(os.path.join(side, "litert_lm_advanced_main"), os.X_OK),
       f"a LiteRT-LM side build in engines/<tag>/ pushed without the execute bit: the wrapper sets it (the run exits "
       f"0) and provenance.txt holds the sha256 of its litert_lm_main, litert_lm_advanced_main and .so "
       f"({sorted(p.rsplit('/', 1)[1] for p in want if p in prov['sha'])})")


def check_two_launch_llama_bench(tmp, bin_dir):
    print("--- 2c. two-launch llama-bench on DDP: plan, ddp_cell.sh host run, logcat regex, record.py merge")
    tools = os.path.join(tmp, "host-tools")
    dev = os.path.join(tmp, "host-dev-2l")
    eng_tag = "b99999-2l"
    eng_root = os.path.join(dev, "engines", eng_tag)
    bench_bin = os.path.join(eng_root, "bin", "llama-bench")
    fake_bench = """#!/bin/sh
sleep 1.1
pwd >> "$0.started-in"
case "$*" in
  *"-p 1024 -n 0"*)
    echo '[{"n_prompt":1024,"n_gen":0,"n_depth":0,"avg_ts":612.5,"stddev_ts":3.2,"devices":"CPU","backends":"CPU","gpu_info":"","n_gpu_layers":0,"flash_attn":0,"n_ubatch":512}]'
    ;;
  *"-p 0 -n 256 -d 1024"*)
    echo '[{"n_prompt":0,"n_gen":256,"n_depth":1024,"avg_ts":48.2,"stddev_ts":0.4,"devices":"CPU","backends":"CPU","gpu_info":"","n_gpu_layers":0,"flash_attn":0,"n_ubatch":512}]'
    ;;
  *)
    echo "unexpected args: $*" >&2
    exit 9
    ;;
esac
"""
    write(bench_bin, fake_bench, 0o644)
    write(os.path.join(eng_root, "bin", "llama-cli"), "cli\n", 0o644)
    write(os.path.join(eng_root, "lib", "libggml.so"), "ggml\n")
    model_local = os.path.join(tmp, "models", "m2l.gguf")
    write(model_local, "fake gguf\n")
    model_dev = os.path.join(dev, "models", "org_m_m2l.gguf")
    write(model_dev, "fake gguf\n")

    bench_sha = run_cell.sha256_file(bench_bin)
    cli_sha = run_cell.sha256_file(os.path.join(eng_root, "bin", "llama-cli"))
    ggml_sha = run_cell.sha256_file(os.path.join(eng_root, "lib", "libggml.so"))
    temp_pins = copy.deepcopy(run_cell.load_pins())
    temp_pins.setdefault("llama.cpp", {})[eng_tag] = {
        "llama_cli_sha256": cli_sha, "llama_bench_sha256": bench_sha,
        "so_files": {"libggml.so": ggml_sha},
    }
    local_bin = os.path.join(tmp, "bin-2l")
    shutil.copytree(eng_root, os.path.join(local_bin, f"llama-{eng_tag}"))
    cells_2l = os.path.join(tmp, "two-launch.cells")
    write(cells_2l, f"android llama.cpp org/m native-benchmark-1024x256 engine-build={eng_tag} file=m2l.gguf runs=1\n")
    pair_cells = os.path.join(tmp, "two-launch-pair.cells")
    write(pair_cells, "".join(f"android llama.cpp org/m native-benchmark-1024x256 engine-build={eng_tag} "
                              f"file={name} runs=1 cooldown=0 pair=2l\n" for name in ("m2l.gguf", "m2l-new.gguf")))

    def fake_model(model_id, filename, dry_run):
        return {"local": model_local, "bytes": os.path.getsize(model_local), "sha256": run_cell.sha256_file(model_local)}

    args_2l = plan_args(local_bin)
    args_2l.all_runtimes = True
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)), \
            patch.object(run_ddp, "model_file", fake_model):
        p2 = run_ddp.plan(cells_2l, "m1q-36", "selftest-2l-android", args_2l)
        pair_job = run_ddp.plan(pair_cells, "m1q-36", "selftest-2l-pair-android", args_2l)["jobs"][0]
    j2 = p2["jobs"][0] if p2["jobs"] else {}
    ok(len(p2["jobs"]) == 1 and not p2["skips"] and j2.get("twoLaunch") is True
       and j2["args"][-1].startswith("--command=") and any(a.startswith("--command2=") for a in j2["args"])
       and "-p 1024 -n 0" in j2["command"] and "-p 0 -n 256 -d 1024" in j2["command2"],
       f"two-launch plan: 1 job, 0 skips, twoLaunch=True, --command2 before --command= last ({j2.get('args', [])[-3:]})")
    limit, budget = (int(next(a for a in j2["args"] if a.startswith(f"--{key}=")).split("=")[1]) for key in ("timeout", "budget"))
    ok(j2["runs"] == 1 and budget - (2 * limit + j2["cooldown"] + 60) >= 240,
       f"a row that starts once: its two launches and the 60 s of the wrapper leave the unit minutes to get ready ({limit} of {budget} s a launch)")

    # drafter=on|off: llama.cpp's helper model is a second file, pushed to the unit for the half that runs with it
    helper_cells = os.path.join(tmp, "helper.cells")
    write(helper_cells, "".join(f"android llama.cpp org/m short-chat engine-build={eng_tag} file=m2l.gguf runs=1 drafter-file=h.gguf drafter={half}\n"
                                for half in ("off", "on")))
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)), \
            patch.object(run_ddp, "model_file", fake_model):
        off, on = run_ddp.plan(helper_cells, "m1q-36", "selftest-helper-android", args_2l)["jobs"]
    helper = f"{run_cell.DEV_DIR}/models/org_m_h.gguf"
    pushed = [[f["device"] for f in j["push"] if f["kind"] == "drafter"] for j in (off, on)]
    ok(pushed == [[], [helper]] and off["command"].replace("--spec-type none", f"-md {helper} --spec-type draft-mtp") == on["command"]
       and len({off["stem"], on["stem"], off["arm"], on["arm"]}) == 4,
       f"drafter=: the two jobs differ in the switch alone, and only the one with the helper model gets its file ({pushed})")

    # a side build starts in its own folder (run_cell.start_dir): the plan of a row that is one launch, and the wrapper's shell
    one_cells = os.path.join(tmp, "one-launch.cells")
    write(one_cells, f"android llama.cpp org/m long-context-1024-gen256 engine-build={eng_tag} file=m2l.gguf runs=1\n")
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)), \
            patch.object(run_ddp, "model_file", fake_model):
        try:
            j1 = run_ddp.plan(one_cells, "m1q-36", "selftest-1l-android", args_2l)["jobs"][0]
        except SystemExit as exc:
            j1 = {"command": str(exc)}
    ok(j1["command"].startswith(f"{run_cell.ENGINES_DIR}/{eng_tag}/bin/llama-cli "),
       f"a side build's one-launch row is planned: {j1['command'][:120]}")
    shells = {}
    for name, backend in ((eng_tag, None), (f"{eng_tag}-snapdragon", "gpu"), (f"{eng_tag}-snapdragon", "npu"), ("", None)):
        with patch.object(run_cell, "script_settings", lambda _: {"threads": 4, "GGML_HEXAGON_OPPOLL": None}):
            env = run_cell.launch_env(name and f"{run_cell.ENGINES_DIR}/{name}", backend)
        shown = subprocess.run(["sh", run_ddp.WRAPPER, "--print_shell=1", "--mask=none", *(f"--env={tok}" for tok in env.split()),
                                "--binname=llama-cli", f"--dir={run_cell.DEV_DIR}", "--timeout=20", "--command=llama-cli -h"],
                               capture_output=True, text=True).stdout.rstrip("\n")
        want = run_cell.sampler_shell("llama-cli -h", "llama-cli", f"{run_cell.DEV_DIR}/run_out.txt", env, "", "timeout -k 5 20 ")
        shells[name or "flat", backend] = shown == want, re.findall(r"(?:^|; )(cd \S+) && ", shown)[0]
    ok(all(same for same, _ in shells.values()) and [folder for _, folder in shells.values()] == [
        f"cd {run_cell.DEV_DIR}{below}" for below in (
            f"/engines/{eng_tag}/lib", *[f"/engines/{eng_tag}-snapdragon/bin"] * 2, "")],
       f"the wrapper starts each llama.cpp build where run_cell does: {shells}")

    out_2l = os.path.join(dev, "ddp-out")
    cmd1 = f"{eng_root}/bin/llama-bench -m {model_dev} -t 4 -p 1024 -n 0 -r 1 -o json"
    cmd2 = f"{eng_root}/bin/llama-bench -m {model_dev} -t 4 -p 0 -n 256 -d 1024 -r 2 -o json"
    env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""))
    argv = [
        "sh", run_ddp.WRAPPER, "--runs=1", "--cooldown=0", "--launch_cooldown=0", "--mask=none",
        f"--env=LD_LIBRARY_PATH={eng_root}/lib", "--binname=llama-bench", f"--dir={dev}",
        f"--output_dir={out_2l}", "--timeout=20", "--thermal_wait=1", "--cpucap_wait=1",
        "--budget=0", "--cell=llama-bench-2l", f"--command2={cmd2}", f"--command={cmd1}",
    ]
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
    ok(r.returncode == 0
       and all(os.path.isfile(os.path.join(out_2l, f)) for f in (
           "run1_p1.log", "run1_p1.state", "run1_p1.exit", "run1_p1_logcat.txt",
           "run1_p2.log", "run1_p2.state", "run1_p2.exit", "run1_p2_logcat.txt",
           "run1.log", "run1.exit"))
       and open(os.path.join(out_2l, "run1.exit")).read().strip() == "0"
       and bool(run_ddp.LOGCAT.match("run1_p1_logcat.txt"))
       and bool(run_ddp.LOGCAT.match("run1_p2_logcat.txt")),
       f"ddp_cell.sh two-launch run: p1/p2 logs, states, exits, logcats (matched by LOGCAT), combined run1.log (rc {r.returncode})")
    folders = record.read(bench_bin + ".started-in").split() if os.path.isfile(bench_bin + ".started-in") else []
    ok(folders == [f"{eng_root}/lib"] * 2, f"both launches ran in the side build's own folder: {folders}")

    exec_dir = os.path.join(tmp, "exec-2l")
    art_dir = os.path.join(exec_dir, "artifacts", record.OUTPUT_DIR.lstrip("/"))
    shutil.copytree(out_2l, art_dir)
    # rewrite provenance paths to DEV_DIR so record.witness matches DEV_DIR/engines/<tag>/...
    prov_path = os.path.join(art_dir, "provenance.txt")
    write(prov_path, open(prov_path).read().replace(dev, run_cell.DEV_DIR))
    rec_out = os.path.join(tmp, "rec-2l")
    os.makedirs(rec_out)
    meta = {
        "sessionId": "session-2l", "jobId": "job-2l", "jobDisplayName": j2["displayName"],
        "executionId": "exec-2l", "jobStartTime": "2026-12-01T00:00:00Z", "jobEndTime": "2026-12-01T00:05:00Z",
        "executionStartTime": "2026-12-01T00:00:00Z", "executionEndTime": "2026-12-01T00:05:00Z",
        "resultType": "PASSED", "ddpSessionDir": "ddp/session-2l/j01/exec-2l",
    }
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
        written, _ = record.records_for_execution(j2, exec_dir, rec_out, meta)
    recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(rec_out, "*.json")))]
    r0 = recs[0] if recs else {}
    ok(len(written) == 1 and written[0][1] is True and len(recs) == 1
       and r0.get("engineVersion") == eng_tag
       and r0["metrics"].get("promptTokensPerSecond") == 612.5
       and r0["metrics"].get("promptTokenCount") == 1024
       and r0["metrics"].get("decodeTokensPerSecond") == 48.2
       and r0["metrics"].get("generatedTokenCount") == 256
       and r0["metrics"].get("harnessStamp", "").endswith("+llama-bench-d1024")
       and len(r0["conditions"].get("launches", [])) == 2
       and r0["conditions"].get("elapsedScope") == "both-launches-and-the-cooldown-between",
       f"record.py two-launch merge: clean record with p1 prefill 612.5, p2 decode 48.2, 2 launches, +llama-bench-d1024 ({r0.get('metrics')})")

    pair_out = os.path.join(dev, "pair-out")
    for f in pair_job["push"]:
        if f["kind"] == "model":
            shutil.copyfile(f["local"], f["device"].replace(run_cell.DEV_DIR, dev))
    pair_args = [arg.replace(run_cell.DEV_DIR, dev) for arg in pair_job["args"]]
    pair_args = ["--timeout=20" if arg.startswith("--timeout=") else
                 "--budget=0" if arg.startswith("--budget=") else
                 f"--output_dir={pair_out}" if arg.startswith("--output_dir=") else arg for arg in pair_args]
    r = subprocess.run(["sh", run_ddp.WRAPPER] + pair_args, env=env, capture_output=True, text=True, timeout=120)
    pair_exec = os.path.join(tmp, "exec-pair-2l")
    pair_art = os.path.join(pair_exec, "artifacts", record.OUTPUT_DIR.lstrip("/"))
    shutil.copytree(pair_out, pair_art)
    prov_path = os.path.join(pair_art, "provenance.txt")
    write(prov_path, record.read(prov_path).replace(dev, run_cell.DEV_DIR))
    pair_rec = os.path.join(tmp, "rec-pair-2l")
    os.makedirs(pair_rec)
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
        written, _ = record.records_for_execution(pair_job, pair_exec, pair_rec,
                                                  {**meta, "jobDisplayName": pair_job["displayName"],
                                                   "executionId": "exec-pair-2l"})
    recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(pair_rec, "*.json")))]
    ok(r.returncode == 0 and pair_job["pairLaunchOrder"] == "a-prefill,b-prefill,a-decode,b-decode"
       and len(written) == len(recs) == 2 and all(clean for _, clean in written)
       and {row["conditions"]["ddp"]["pairSide"] for row in recs} == {"a", "b"}
       and all(row["metrics"]["promptTokensPerSecond"] == 612.5 and row["metrics"]["decodeTokensPerSecond"] == 48.2
               and len(row["conditions"]["launches"]) == 2
               and row["conditions"]["elapsedScope"] == "both-launches-and-intervening-pair-launch-and-cooldowns"
               and "cooldownBeforeSeconds" not in row["conditions"]["launches"][1]
               and "gapBeforeSecondsWithOtherArmLaunch" in row["conditions"]["launches"][1]
               for row in recs),
       "paired two-launch records preserve per-arm metrics and identify the interleaved elapsed span; the decode "
       "launch's gap (the other arm's prefill between) is not reported as a cooldown")


def check_warm_native(tmp):
    print("--- 2d. LiteRT-LM native-benchmark regime=warm on DDP: select_cells, plan, record.py, records-only")
    eng_tag = "v9.9.9-warm"
    local_bin = os.path.join(tmp, "bin-warm")
    eng_dir = os.path.join(local_bin, eng_tag)
    write(os.path.join(eng_dir, "litert_lm_main"), "main\n", 0o755)
    write(os.path.join(eng_dir, "litert_lm_advanced_main"), "adv\n", 0o755)
    write(os.path.join(eng_dir, "libLiteRt.so"), "so\n")
    model_local = os.path.join(tmp, "models", "mwarm.litertlm")
    write(model_local, "fake litertlm\n")

    main_sha = run_cell.sha256_file(os.path.join(eng_dir, "litert_lm_main"))
    adv_sha = run_cell.sha256_file(os.path.join(eng_dir, "litert_lm_advanced_main"))
    so_sha = run_cell.sha256_file(os.path.join(eng_dir, "libLiteRt.so"))
    model_sha = run_cell.sha256_file(model_local)
    temp_pins = copy.deepcopy(run_cell.load_pins())
    temp_pins["android_pins"]["litert-lm"] = eng_tag
    temp_pins.setdefault("litert-lm", {})[eng_tag] = {
        "litert_lm_main_sha256": main_sha,
        "litert_lm_advanced_main_sha256": adv_sha,
        "so_files": {"libLiteRt.so": so_sha},
    }

    opencl = os.path.join(tmp, "opencl.cells")
    write(opencl, "android llama.cpp org/G-GGUF short-chat backend=gpu file=g.gguf runs=2\n")
    planned = {}
    for name, gpu in (("grizzly-37", run_ddp.device_entry("grizzly-37").get("gpu")), ("no gpu key", None),
                      ("adreno", "adreno")):
        kept, skips = run_ddp.select_cells(opencl, "grizzly-37", None, all_runtimes=True, gpu=gpu)
        planned[name] = [len(kept), [reason for _, reason, _ in skips]]
    left = [0, ["llama.cpp-opencl-needs-an-adreno-gpu"]]
    with open(run_ddp.DEVICES) as fh:
        unnamed = [k for k, v in json.load(fh).items() if not k.startswith("_") and not v.get("gpu")]
    ok(planned == {"grizzly-37": left, "no gpu key": left, "adreno": [1, []]} and not unnamed,
       f"llama.cpp's OpenCL rows are planned on an Adreno GPU alone, and every phone names its GPU "
       f"({planned}, without one: {unnamed})")

    cells_endurance = os.path.join(tmp, "endurance.cells")
    for value in ("0", "1"):
        write(cells_endurance, f"android litert-lm org/m endurance-chat-30m backend=cpu engine-build={eng_tag} "
                               f"ynnpack={value} file=mwarm.litertlm runs=1\n")
        try:
            run_ddp.select_cells(cells_endurance, "m1q-36", None, all_runtimes=True)
            refused = None
        except SystemExit as exc:
            refused = str(exc)
        ok(refused and "endurance-chat takes no ynnpack=" in refused,
           f"DDP refuses ynnpack={value} on CPU endurance before planning a job")

    cells_warm = os.path.join(tmp, "warm-native.cells")
    write(
        cells_warm,
        "android litert-lm org/m native-benchmark-1024x256 backend=gpu file=mwarm.litertlm runs=1\n"
        "android litert-lm org/m native-benchmark-1024x256 backend=gpu regime=warm file=mwarm.litertlm runs=1\n"
        f"android litert-lm org/m native-benchmark-1024x256 backend=cpu engine-build={eng_tag} ynnpack=1 regime=warm file=mwarm.litertlm runs=1\n"
        f"android litert-lm org/m native-benchmark-1024x256 backend=cpu engine-build={eng_tag} ynnpack=0 regime=warm file=mwarm.litertlm runs=1\n"
        "android litert-lm org/m native-benchmark-1024x256 backend=cpu regime=warm file=mwarm.litertlm runs=1\n"
        "android litert-lm org/m short-chat backend=gpu regime=warm file=mwarm.litertlm runs=1\n",
    )

    def fake_model(model_id, filename, dry_run):
        return {"local": model_local, "bytes": os.path.getsize(model_local), "sha256": model_sha}

    args_w = plan_args(local_bin)
    args_w.all_runtimes = True
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)), \
            patch.object(run_ddp, "model_file", fake_model):
        pw = run_ddp.plan(cells_warm, "m1q-36", "selftest-warm-android", args_w)
    cold_job = pw["jobs"][0] if len(pw["jobs"]) > 0 else {}
    warm_job = pw["jobs"][1] if len(pw["jobs"]) > 1 else {}
    ynn_warm_job = pw["jobs"][2] if len(pw["jobs"]) > 2 else {}
    skip_reasons = [(c["task"], r) for c, r, _ in pw["skips"]]
    ok(len(pw["jobs"]) == 5
       and skip_reasons == [("short-chat", "warm-regime-not-supported")]
       and "--num_iterations=" not in cold_job.get("command", "")
       and "regime" not in cold_job
       and not cold_job.get("stem", "").endswith("__warm")
       and warm_job.get("regime") == "warm"
       and warm_job.get("command", "").endswith("--num_iterations=2 --speculative_decoding=off")
       and warm_job.get("stem") == cold_job.get("stem", "") + "__warm"
       and warm_job.get("displayName", "").endswith("-warm")
       and ynn_warm_job.get("regime") == "warm"
       and ynn_warm_job.get("arm") == "litert-lm-cpu-ynnpack"
       and "--enable_ynnpack=true --num_iterations=2" in ynn_warm_job.get("command", "")
       and ynn_warm_job.get("stem", "").endswith("__warm"),
       f"warm native plan: cold unchanged, warm GPU + warm CPU-YNNPACK side build append --num_iterations=2 and __warm stem, "
       f"short-chat regime=warm skipped ({skip_reasons}, warm={warm_job.get('command')}, ynn={ynn_warm_job.get('command')})")

    def _make_exec(name, engine_output):
        exec_dir = os.path.join(tmp, f"exec-{name}")
        art_dir = os.path.join(exec_dir, "artifacts", record.OUTPUT_DIR.lstrip("/"))
        prov = (
            "ro.product.model: SM-S942U1\n"
            "ro.product.device: m1q\n"
            "ro.build.fingerprint: samsung/m1q/m1q:16/BP2A/1:user/release-keys\n"
            "ro.serialno: FAKE1234\n"
            "ro.build.version.release: 16\n"
            "ro.build.version.security_patch: 2026-11-01\n"
            "ro.soc.model: SM8850\n"
            "sha256:\n"
            f"{main_sha}  {run_cell.DEV_DIR}/litert_lm_main\n"
            f"{adv_sha}  {run_cell.DEV_DIR}/litert_lm_advanced_main\n"
            f"{so_sha}  {run_cell.DEV_DIR}/libLiteRt.so\n"
            f"{adv_sha}  {run_cell.ENGINES_DIR}/{eng_tag}/litert_lm_advanced_main\n"
            f"{so_sha}  {run_cell.ENGINES_DIR}/{eng_tag}/libLiteRt.so\n"
            f"{model_sha}  {warm_job['modelDevice']}\n"
        )
        write(os.path.join(art_dir, "provenance.txt"), prov)
        state = (
            "gate_thermal_waited=0\ngate_thermal_timed_out=0\n"
            "gate_cpucap_waited=0\ngate_cpucap_timed_out=0\n"
            "start_epoch=1797200000\nstart_ns=1797200000000000000\n"
            "start_thermal=Thermal Status: 0\nstart_wakefulness=mWakefulness=Awake\n"
            "start_stay_on=3\nstart_battery_begin\n  level: 95\n  status: 2\n  temperature: 300\n"
            "start_battery_end\nend_epoch=1797200010\nend_ns=1797200010000000000\n"
            "end_thermal=Thermal Status: 0\nend_battery_begin\n  level: 95\n  status: 2\n"
            "  temperature: 305\nend_battery_end\n"
        )
        write(os.path.join(art_dir, "run1.state"), state)
        console = (
            "CPUPOLICY policy0 2800000 0-5\nCPUMAX 2800000\n"
            "VmRSS:   102400 kB\nVmHWM:   122880 kB\nCpus_allowed_list: 0-5\n"
            "===ENGINE_OUTPUT===\n"
            "INFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered.\n"
            f"{engine_output}\n"
            "EXIT_CODE=0\n"
        )
        write(os.path.join(art_dir, "run1.log"), console)
        write(os.path.join(art_dir, "run1.exit"), "0\n")
        return exec_dir

    good_out = (
        bench_block(120.5, 41.0, 8.49)
        + bench_block(195.8, 49.2, 5.23)
        + bench_block(999.0, 999.0, 1.00, header="Aggregated BenchmarkInfo (median over 2 iterations):")
    )
    meta = {
        "sessionId": "session-warm", "jobId": "job-warm", "jobDisplayName": warm_job["displayName"],
        "executionId": "exec-warm", "jobStartTime": "2026-12-14T00:00:00Z", "jobEndTime": "2026-12-14T00:05:00Z",
        "executionStartTime": "2026-12-14T00:00:00Z", "executionEndTime": "2026-12-14T00:05:00Z",
        "resultType": "PASSED", "ddpSessionDir": "ddp/session-warm/j02/exec-warm",
    }
    partition = ("VERBOSE: Replacing 3 out of 3 node(s) with delegate (YNNPackDelegate) node, "
                 "yielding 1 partitions for subgraph 0 (decode).\n")
    for job, requested, suffix, flag, clean in (
            (pw["jobs"][2], "on", "-ynnpack", "true", True),
            (pw["jobs"][3], "off", "-xnnpack", "false", False),
            (pw["jobs"][4], "default", "", None, True)):
        arm = "litert-lm-cpu" + suffix
        command = job["command"]
        ok(job["arm"] == arm and job["stem"].startswith(arm + "_")
           and (f"--enable_ynnpack={flag} " in command if flag else "--enable_ynnpack" not in command),
           f"cpu {requested}: {arm} command and stem")
        out = os.path.join(tmp, arm)
        os.makedirs(out)
        log = "enable_ynnpack: auto\n" + partition + good_out
        with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
            written, _ = record.records_for_execution(job, _make_exec(arm, log), out, meta)
        c = json.load(open(written[0][0] + ".json"))["conditions"]
        ok(written[0][1] == clean and c["ynnpackRequested"] == requested and c["cpuKernels"] == "ynnpack"
           and c["ynnpackMode"] == "auto" and c["ynnpackLines"] == {"ops": 0, "partitions": 1},
           f"cpu {requested}: YNNPACK partition, clean={clean}")

    side = dict(pw["jobs"][4], engineBuild=eng_tag)
    side_out = os.path.join(tmp, "side-default")
    os.makedirs(side_out)
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
        written, _ = record.records_for_execution(side, _make_exec("side-default", partition + good_out), side_out, meta)
    rec = json.load(open(written[0][0] + ".json"))
    c = rec["conditions"]
    ok(rec["engineVersion"] == eng_tag and not written[0][1] and "backend-not-registered" in c.get("protocolFlags", [])
       and c.get("backendOffReason") == "1 YNNPACK lines without --enable_ynnpack",
       "default CPU side build with tag equal to version requires an auto echo")

    rec_out = os.path.join(tmp, "rec-warm")
    os.makedirs(rec_out)
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
        written, _ = record.records_for_execution(warm_job, _make_exec("warm-ok", good_out), rec_out, meta)
    recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(rec_out, "*.json")))]
    r0 = recs[0] if recs else {}
    nb = r0.get("conditions", {}).get("nativeBenchmark", {})
    wu = r0.get("conditions", {}).get("warmupIteration") or {}
    ok(len(written) == 1 and written[0][1] is True and len(recs) == 1
       and r0["metrics"].get("coldRun") is False
       and r0["metrics"].get("firstEver") is False
       and r0["metrics"].get("promptTokensPerSecond") == 195.8
       and r0["metrics"].get("decodeTokensPerSecond") == 49.2
       and r0["conditions"].get("regime") == "warm"
       and not r0["conditions"].get("protocolFlags")
       and wu.get("promptTokensPerSecond") == 120.5 and wu.get("decodeTokensPerSecond") == 41.0
       and nb.get("iterationsRequested") == 2 and nb.get("iterationsParsed") == 2
       and nb.get("measuredIteration") == 2 and nb.get("countsMatch") is True,
       f"warm native record: iter 2 measured (195.8/49.2), coldRun=False, firstEver=False, "
       f"iter 1 in warmupIteration, Aggregated cut ({r0.get('metrics')}, {nb})")

    # Failure case: only 1 iteration printed -> flagged, no rate kept, clean=False
    bad_out = bench_block(120.5, 41.0, 8.49)
    rec_bad = os.path.join(tmp, "rec-warm-bad")
    os.makedirs(rec_bad)
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
        w_bad, _ = record.records_for_execution(warm_job, _make_exec("warm-bad", bad_out), rec_bad, meta)
    rb = json.load(open(sorted(glob.glob(os.path.join(rec_bad, "*.json")))[0]))
    ok(len(w_bad) == 1 and w_bad[0][1] is False
       and "benchmark-iteration-count-1-expected-2" in rb["conditions"].get("protocolFlags", [])
       and "promptTokensPerSecond" not in rb["metrics"]
       and "decodeTokensPerSecond" not in rb["metrics"]
       and rb["conditions"]["nativeBenchmark"]["measuredIteration"] is None
       and (rb["conditions"].get("warmupIteration") or {}).get("decodeTokensPerSecond") == 41.0,
       f"warm native 1-iter failure: flagged, no rate recorded, clean=False ({rb['conditions'].get('protocolFlags')})")

    # --records-only isolation: rewriting a cold-only plan keeps sibling __warm captures untouched
    camp_dir = os.path.join(tmp, "camp-iso")
    ddp_dir = os.path.join(camp_dir, "ddp")
    app_dir = os.path.join(camp_dir, "app-path-android")
    os.makedirs(ddp_dir)
    os.makedirs(app_dir)
    exec_cold = _make_exec("cold-iso", bad_out)
    shutil.copytree(exec_cold, os.path.join(ddp_dir, "session-iso", "j01", "exec-iso"))
    cold_only_plan = {"index": 1, "displayName": "s1", "jobs": [cold_job]}
    write(os.path.join(ddp_dir, "plan-1.json"), json.dumps(cold_only_plan))
    write(os.path.join(ddp_dir, "session-1.json"), json.dumps({
        "name": "projects/p/locations/global/sessions/session-iso",
        "sessionReport": {"jobReports": [{
            "jobId": "job-iso", "displayName": cold_job["displayName"],
            "executionReports": [{
                "executionId": "exec-iso", "resultType": "PASSED",
                "outputFiles": [{"gcsOutputFile": {"path": "gs://b/automation/sessions/session-iso/j01/exec-iso/artifacts/x"}}],
            }],
        }]},
    }))
    warm_sentinel = os.path.join(app_dir, f"{warm_job['stem']}_2026-12-14T00-00-00_run1.json")
    write(warm_sentinel, '{"keep": true}\n')
    with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(temp_pins)):
        rc_iso = run_ddp.records_only(camp_dir)
    ok(rc_iso == 0 and os.path.isfile(warm_sentinel),
       f"records_only on cold-only plan leaves sibling __warm capture intact (rc={rc_iso})")


# ---------------------------------------------------------------- 3. the attached-phone route's FAKESELF records

def attached_records(tmp, raw_root, models):
    print("--- 3. the attached-phone route's FAKESELF campaign (round mode) for the record layout")
    spec = importlib.util.spec_from_file_location("bench_selftest", os.path.join(ROOT, "android", "bench", "selftest.py"))
    bench_selftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench_selftest)
    state = os.path.join(tmp, "fakeself-state")
    dev = os.path.join(state, "dev")
    tools = os.path.join(tmp, "fakeself-tools")
    os.makedirs(dev)
    # android/bench/selftest.py's fake device tools (its FAKE_<TOOL> templates), on PATH under their names
    for attr in dir(bench_selftest):
        if attr.startswith("FAKE_") and isinstance(getattr(bench_selftest, attr), str):
            write(os.path.join(tools, attr[len("FAKE_"):].lower()), getattr(bench_selftest, attr) % {
                "state": state, "on_task": bench_selftest.ON_TASK, "off_task": bench_selftest.OFF_TASK,
                "bench_htp0": bench_selftest.BENCH_HTP0, "side_lines": bench_selftest.SIDE_LINES,
                "npu_lines": bench_selftest.NPU_LINES}, 0o755)
    for name in ("litert_lm_main", "litert_lm_advanced_main"):
        write(os.path.join(dev, name), "fake " + name)
    json.dump([25.0, 24.5, 20.6, 20.1], open(os.path.join(state, "schedule.json"), "w"))
    cells = os.path.join(tmp, "fakeself.cells")
    write(cells, f"android litert-lm litert-community/Qwen3-1.7B short-chat backend=cpu file={models['Qwen3_1.7B.litertlm']}\n"
                 f"android litert-lm litert-community/Qwen3-1.7B long-context-1024-gen256 backend=gpu "
                 f"file={models['Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm']} context-tokens=2048\n")
    env = dict(os.environ, PATH=tools + os.pathsep + os.environ.get("PATH", ""), BENCH_ANDROID_SERIAL="FAKESELF",
               BENCH_RAW_ROOT=raw_root, CAMPAIGN="selftest-attached-android", ROUNDS="1", COOLDOWN="0",
               THERMAL_WAIT="5", GATE_COOLDOWN="0", CPUCAP_WAIT="1", BENCH_TEST_LOCK_DIR=tmp)
    for k in ("BENCH_ROUND_WAKEFULNESS", "BENCH_TEXT_CHECK", "BENCH_SITTING", "BENCH_STRICT_SMOKE"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells],
                       env=env, capture_output=True, text=True)
    out = os.path.join(raw_root, "selftest-attached-android", "app-path-android")
    recs = {os.path.basename(f): json.load(open(f)) for f in sorted(glob.glob(os.path.join(out, "*.json")))}
    short = [r_ for n, r_ in recs.items() if "_short-chat_" in n]
    long_ = [r_ for n, r_ in recs.items() if "_long-context-1024-gen256_" in n]
    ok(r.returncode == 0 and len(short) == 1 and len(long_) == 2,
       f"FAKESELF campaign: 1 short-chat record + 2 iteration records of the 1K launch (rc {r.returncode}, "
       f"{len(short)} + {len(long_)}; {r.stderr[-300:]!r})")
    head = ""
    if short:
        log = open(os.path.join(out, short[0]["provenance"]["rawLog"])).read()
        head = log.split("===ENGINE_OUTPUT===", 1)[0]
    ok("CPUPOLICY" in head and "VmRSS" in head and "CPUMAX" in head,
       "the FAKESELF console's sampler lines (CPUPOLICY, VmHWM / VmRSS / Cpus_allowed_list, CPUMAX) taken for the fake unit")
    return out, short, long_, head


# ---------------------------------------------------------------- 4. the billed path, faked

FAKE_GCLOUD = '''#!/usr/bin/env python3
import os, shutil, sys
ROOT = %(bucket_root)r
LOG = %(log)r
a = sys.argv[1:]
open(LOG, "a").write(" ".join(a) + "\\n")
open(LOG + ".for", "a").write(os.environ.get("CLOUDSDK_CORE_PROJECT", "the-one-gcloud-is-set-to") + " " + " ".join(a) + "\\n")


def local(url):
    assert url.startswith("gs://"), url
    return os.path.join(ROOT, url[len("gs://"):].rstrip("/"))


if a[:2] == ["auth", "print-access-token"]:
    print("fake-token-0001")
elif a[:3] == ["config", "get-value", "project"]:
    print(os.environ.get("FAKE_GCLOUD_PROJECT", ""))
elif a[:2] == ["storage", "ls"]:
    if not os.path.exists(local(a[2])):
        sys.stderr.write("ERROR: (gcloud.storage.ls) One or more URLs matched no objects.\\n")
        sys.exit(1)
    print(a[2])
elif a[:3] == ["storage", "cp", "-r"]:
    src, dst = local(a[3]), a[4]
    shutil.copytree(src, os.path.join(dst, os.path.basename(src)), dirs_exist_ok=True)  # as gcloud: over it
elif a[:2] == ["storage", "cp"]:
    dst = local(a[3])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "w").write("uploaded %%s %%d\\n" %% (a[2], os.path.getsize(a[2])))
else:
    sys.exit(2)
'''


# a lab unit's logcat lines, one rule of android/ddp/scrub.py each (documentation / test values only:
# RFC 7042 MAC 00:00:5e:00:53:xx, RFC 3849 2001:db8::/32, RFC 4193 fd.., test PLMN 001-01, the IMEI
# example 490154203237518), then a line of what stays
FAKE_HASH_SSID = hashlib.sha256(b"fake-lab-ssid-01").hexdigest()
FAKE_HASH_BSSID = hashlib.sha256(b"00:00:5e:00:53:42").hexdigest()
FAKE_LAB_LOGCAT = (
    '10-15 03:00:01.100  1000  1100 I WifiClientModeImpl: SSID: "fake-lab-ssid-01", BSSID: 00:00:5e:00:53:42, '
    'MAC: 02:00:00:00:00:00, Security type: 2\n'
    '10-15 03:00:01.200  1000  1100 D WifiService: getSsid():"fake-lab-ssid-01",networkId=1\n'
    '10-15 03:00:01.300  1000  1100 I SemWifiCoex: connected pBssid:00:00:5e, rssi:-50 freq:5180\n'
    f'10-15 03:00:01.400  1000  1100 I MobileWips: detected [ssid: {FAKE_HASH_SSID}, bssid: {FAKE_HASH_BSSID}]\n'
    '10-15 03:00:01.500  1000  1100 I SemWifi: BSSID: 00:00:5e:**:**:42, MAC: 02:00:00:00:00:00\n'
    '10-15 03:00:01.600  1000  1100 D DhcpClient: lease 10.123.45.67/22 gateway 10.123.44.1 dns 172.20.33.44 '
    '192.168.77.88 mask 255.255.255.0\n'
    '10-15 03:00:01.700  1000  1100 D ApfFilter: RA prefix 2001:db8:abcd:12::/64 dns fd12:3456:789a:1::53 '
    'from fe80::200:5eff:fe00:5342%wlan0\n'
    '10-15 03:00:01.800  1000  1100 I Telephony: iccid=89001012012341234012 imei: 490154203237518 '
    'imsi=001010123456789\n'
    '10-15 03:00:01.900  1000  1100 I Keep: SSID: <unknown ssid> lo ::1 any :: 0.0.0.0 dns 8.8.8.8 '
    'zero 00:00:00:00:00:00 rand 02:00:00:00:00:00 epoch 1792058400\n')
FAKE_LAB_EXEC = '10-15 03:00:02.000  1000  1100 I WifiConfigManager: SSID: "fake-lab-ssid-02" saved\n'
FAKE_LAB_RUN = '10-15 03:00:02.000  1000  1100 D WifiScanner: roam candidate fake-lab-ssid-02 rssi -61\n'
# per logcat: the common lines + one ssid (quoted in the execution's, bare in a run's: known from the session)
FAKE_LAB_COUNTS = {"ssid": 3, "hash": 2, "ip6": 3, "mac": 2, "mac-part": 1, "ip": 4, "id": 3}
FAKE_LAB_STRINGS = ["fake-lab-ssid-01", "fake-lab-ssid-02", "00:00:5e:00:53:42", "pBssid:00:00:5e", FAKE_HASH_SSID,
                    FAKE_HASH_BSSID, "00:00:5e:**:**:42", "10.123.45.67", "10.123.44.1", "172.20.33.44",
                    "192.168.77.88", "2001:db8:abcd:12", "fd12:3456:789a:1", "fe80::200:5eff:fe00:5342",
                    "89001012012341234012", "490154203237518", "001010123456789"]
FAKE_LAB_KEPT = ["02:00:00:00:00:00", "00:00:00:00:00:00", " ::1 ", " :: ", "8.8.8.8", "255.255.255.0",
                 "<unknown ssid>", "0.0.0.0", "epoch 1792058400"]
# the cache lines of a LiteRT-LM raw log (android/ddp/record.py engine_cache), as the v0.18.0 CLI prints them
XNNPACK_BUILD_LINE = ("VERBOSE: XNNPack weight cache build for '/data/local/tmp/llmbench/models/"
                      "litert-community_Qwen3-1.7B_Qwen3_1.7B.litertlm_1792058400_29.xnnpack_cache' started.\n")
XNNPACK_LOADED_LINE = ("VERBOSE: XNNPack weight cache loaded from '/data/local/tmp/llmbench/models/"
                       "litert-community_Qwen3-1.7B_Qwen3_1.7B.litertlm_1792058400_29.xnnpack_cache'.\n")
GPU_GRAPH_LINE = ("I0000 00:00:1792058699.900000    4242 delegate_kernel.cc:1017] Initializing OpenCL-based API "
                  "from serialized data.\n")
GPU_LOADED_LINE = ("I0000 00:00:1792058700.100000    4242 delegate_kernel.cc:866] Initialized InferenceContext "
                   "from serialized data.\n")


def synthesize_session(st, sid, body):
    """The unit's side of one session: what ddp_cell.sh would leave in ddp-out for each job (the
    FAKESELF sampler lines + a fixture console per run with the run's cache lines, provenance
    with the pushed objects' shas, logcats with the lab network's identifiers), in the fake bucket;
    -> the Session resource."""
    jobs = []
    for jc in body["sessionConfig"]["jobConfigs"]:
        a = {}
        argv = jc["action"]["androidNativeBinary"]["args"]
        for x in argv:
            k, _, v = x[2:].partition("=")
            a[k] = v
        exec_id = str(uuid.UUID(int=len(st["executions"]) + 1))
        st["executions"].append(exec_id)
        rel = f"automation/sessions/{sid}/{jc['displayName']}/execution-{exec_id}"
        base = os.path.join(st["bucket_root"], "fake-bucket", rel)
        out = os.path.join(base, "artifacts", a["output_dir"].lstrip("/"))
        pushes = jc["allocationConfig"]["deviceConfigs"][0]["actions"][0]["androidPushFiles"]["fileConfigs"]
        shas = [(re.search(r"/([0-9a-f]{64})/", p["sourceFile"]["gcsInputFile"]["path"]).group(1), p["destinationPath"])
                for p in pushes]
        sha = dict((d, s) for s, d in shas)
        prov =["date: Wed Oct 15 03:00:00 PDT 2026", "epoch: 1792058400"]
        prov += [f"{k}: {v}" for k, v in st["props"].items()]
        prov += ["kernel: Linux localhost 6.1 aarch64 Toybox", "taskset: /system/bin/taskset",
                 "timeout: /system/bin/timeout", f"cell: {a['cell']}", f"argc: {len(argv)}"]
        prov += [f"arg: {x}" for x in argv] + ["sha256:"] + [f"{s}  {d}" for d, s in sha.items()]
        write(os.path.join(out, "provenance.txt"), "\n".join(prov) + "\n")
        fixture = LONG_FIXTURE if "--num_iterations=2" in a["command"] else SHORT_FIXTURE
        gpu = "--backend=gpu" in a["command"]
        # Supply the fake unit's per-run cache state below.
        with open(fixture) as fh:
            console = "".join(line for line in fh if record.XNNPACK_BUILT not in line)
        t0 = 1792058400
        for i in range(1, int(a["runs"]) + 1):
            start = t0 + (i - 1) * 300
            batt = "  level: 96\n  status: 2\n  USB powered: true\n  temperature: 301\n"
            write(os.path.join(out, f"run{i}.state"),
                  f"run={i}\nthermal_gate_waited_s=0\nthermal_gate_timed_out=0\ncpucap_waited_s=0\n"
                  f"cpucap_timed_out=0\ncpucap_caps=\nstart_epoch={start}\nstart_ns={start}123456789\n"
                  f"start_thermal=Thermal Status: 0\nstart_wakefulness=  mWakefulness=Dozing\nstart_stay_on=0\n"
                  f"start_battery_begin\n{batt}start_battery_end\nend_epoch={start + 41}\n"
                  f"end_ns={start + 41}023456789\nend_thermal=Thermal Status: 1\nend_wakefulness=  mWakefulness=Dozing\n"
                  f"end_stay_on=0\nend_battery_begin\n{batt.replace('301', '322')}end_battery_end\n")
            # CPU: run 1 builds the XNNPACK weight cache, later runs load it; GPU (the 1K fixture holds no such
            # line): every run sets up a graph, run 1 compiles it, later runs load the serialized InferenceContext
            if gpu:
                cache = GPU_GRAPH_LINE + (GPU_LOADED_LINE if i > 1 else "")
            else:
                cache = XNNPACK_LOADED_LINE if i > 1 else XNNPACK_BUILD_LINE
            write(os.path.join(out, f"run{i}.log"),
                  st["sampler_head"] + console.replace("===ENGINE_OUTPUT===\n", "===ENGINE_OUTPUT===\n" + cache, 1))
            write(os.path.join(out, f"run{i}.err"), "")
            write(os.path.join(out, f"run{i}.exit"), "0\n")
            write(os.path.join(out, f"run{i}.engine.txt"), engine_lines(fixture))
            write(os.path.join(out, f"run{i}_logcat.txt"), FAKE_LAB_LOGCAT + FAKE_LAB_RUN)
        write(os.path.join(out, "wrapper.log"), "fake wrapper log\n")
        write(os.path.join(base, "logcat.txt"), FAKE_LAB_LOGCAT + FAKE_LAB_EXEC)
        files = sorted(glob.glob(os.path.join(base, "**", "*"), recursive=True))
        outputs = [{"gcsOutputFile": {"path": "gs://fake-bucket/" + os.path.relpath(f, os.path.join(st["bucket_root"], "fake-bucket"))}}
                   for f in files if os.path.isfile(f)]
        times = {"startTime": "2026-10-15T10:00:00.000Z", "endTime": "2026-10-15T10:20:00.000Z"}
        jobs.append({"id": str(uuid.UUID(int=1000 + len(jobs))), "displayName": jc["displayName"],
                     "executionReports": [{"id": exec_id, "displayName": f"execution-{exec_id}",
                                           "startTime": "2026-10-15T10:01:00.000Z", "endTime": "2026-10-15T10:19:00.000Z",
                                           "status": {"statusType": "DONE"}, "result": {"resultType": "PASSED"},
                                           "outputFiles": outputs}],
                     **times, "status": {"statusType": "DONE"}, "result": {"resultType": "PASSED"},
                     "labels": jc["labels"]})
    return {"name": f"projects/{PROJECT}/locations/global/sessions/{sid}", "sessionConfig": body["sessionConfig"],
            "sessionReport": {"id": str(uuid.uuid4()), "jobReports": jobs, "startTime": "2026-10-15T09:59:00.000Z",
                              "endTime": "2026-10-15T10:21:00.000Z", "status": {"statusType": "DONE"},
                              "result": {"resultType": "PASSED"}}}


class FakeDeviceRun(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj):
        data = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        st = self.server.st
        st.setdefault("urls", []).append(self.path)
        st["auth"].append(self.headers.get("Authorization"))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != f"/projects/{PROJECT}/locations/global/sessions":
            return self.send(404, {"error": {"code": 404}})
        if st.get("reject"):
            return self.send(400, st["reject"])
        fault = st["faults"].pop(0) if st.get("faults") else None   # None, "refuse" or "lose", a POST each
        if fault == "refuse":
            return self.send(429, {"error": {"code": 429, "message": "no quota"}})
        st["posts"].append(body)
        sid = f"session-test{len(st['posts']):04d}"
        name = f"projects/{PROJECT}/locations/global/operations/operation-test-{len(st['posts'])}"
        st["ops"][name] = {"polls": 0, "session": synthesize_session(st, sid, body)}
        if fault == "lose":   # the session is made and the caller never hears of it
            self.close_connection = True
            return
        self.send(200, {"name": name, "metadata": {"@type": "type.googleapis.com/google.cloud.devicerun.v1alpha.OperationMetadata",
                                                   "createTime": "2026-10-15T09:58:00.000Z",
                                                   "target": f"projects/{PROJECT}/locations/global/sessions/{sid}",
                                                   "verb": "create", "requestedCancellation": False, "apiVersion": "v1alpha"},
                        "done": False})

    def do_GET(self):
        st = self.server.st
        st.setdefault("urls", []).append(self.path)
        st["auth"].append(self.headers.get("Authorization"))
        if st.get("down"):
            return self.send(503, {"error": {"code": 503}})
        path = self.path.lstrip("/")
        if path in st["ops"]:
            op = st["ops"][path]
            op["polls"] += 1
            sess = op["session"]
            meta = {"createTime": "2026-10-15T09:58:00.000Z", "target": sess["name"], "verb": "create"}
            if op["polls"] < 2:
                return self.send(200, {"name": path, "metadata": meta, "done": False})
            return self.send(200, {"name": path, "metadata": dict(meta, endTime="2026-10-15T10:22:00.000Z",
                                                                  statusMessage="Session is finished"),
                                   "done": True, "response": dict(sess, **{"@type": "Session"})})
        for op in st["ops"].values():
            if path == op["session"]["name"]:
                return self.send(200, op["session"])
        self.send(404, {"error": {"code": 404, "message": f"no {path}"}})


def run_driver(argv, env):
    out = io.StringIO()
    rc = None
    with patch.object(sys, "argv", ["run_ddp.py"] + argv), patch.dict(os.environ, env), \
            contextlib.redirect_stdout(out):
        try:
            rc = run_ddp.main()
        except SystemExit as exc:
            rc = exc
    return rc, out.getvalue()


def check_billed_path(tmp, raw_root, bin_dir, models, sampler_head, att_short, att_long):
    print("--- 4. the billed path against a fake gcloud and a fake Device Run server")
    gbin = os.path.join(tmp, "gcloud-bin")
    bucket_root = os.path.join(tmp, "bucket")
    glog = os.path.join(tmp, "gcloud.log")
    write(os.path.join(gbin, "gcloud"), FAKE_GCLOUD % {"bucket_root": bucket_root, "log": glog}, 0o755)
    props = {"ro.product.model": "Pixel 8a", "ro.product.device": "akita",
             "ro.build.fingerprint": "google/akita/akita:16/FAKE.251005.001/7:user/release-keys",
             "ro.serialno": "FAKEDDP0001", "ro.build.version.release": "16",
             "ro.build.version.security_patch": "2026-09-05", "ro.soc.model": "Tensor G3"}
    st = {"posts": [], "ops": {}, "auth": [], "executions": [], "bucket_root": bucket_root, "props": props,
          "sampler_head": sampler_head}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDeviceRun)
    server.st = st
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    cells = os.path.join(tmp, "e2e.cells")
    write(cells, "android litert-lm litert-community/Qwen3-1.7B short-chat backend=cpu file=Qwen3_1.7B.litertlm runs=2\n"
                 "android litert-lm litert-community/Qwen3-1.7B long-context-1024-gen256 backend=gpu "
                 "file=Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm context-tokens=2048 runs=2\n"
                 "android llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat file=Qwen3-1.7B-Q4_K_M.gguf\n")
    env = {"PATH": gbin + os.pathsep + os.environ.get("PATH", ""), "BENCH_RAW_ROOT": raw_root}

    def fake_model(model_id, filename, dry_run):
        path = models[filename]
        return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}

    common = ["--device", "akita-35", "--endpoint", endpoint, "--bucket", BUCKET, "--project", PROJECT,
              "--poll-seconds", "0.05", "--bin-dir", bin_dir]
    with patch.object(run_ddp, "model_file", fake_model):
        rc, printed = run_driver([cells, "--campaign", "selftest-ddp-akita-35-android"] + common, env)
    campaign = os.path.join(raw_root, "selftest-ddp-akita-35-android")
    ddp = os.path.join(campaign, "ddp")
    out = os.path.join(campaign, "app-path-android")
    gcalls = open(glog).read().splitlines() if os.path.exists(glog) else []
    uploads = [c for c in gcalls if c.startswith("storage cp ") and not c.startswith("storage cp -r")]
    ok(rc in (0, 1) and len(st["posts"]) == 1 and len(uploads) == ENGINE_FILES + 5,
       f"one POST for the session's 2 jobs; {ENGINE_FILES + 5} objects uploaded ({ENGINE_FILES} engine, 2 models, 2 prompts, "
       f"the wrapper) "
       f"(rc {rc}, posts {len(st['posts'])}, uploads {len(uploads)}){'' if rc in (0, 1) else printed[-600:]}")
    req = json.load(open(os.path.join(ddp, "request-1.json"))) if os.path.exists(os.path.join(ddp, "request-1.json")) else None
    ok(req is not None and st["posts"] and req == scrub.nameless(st["posts"][0], PROJECT, BUCKET) != st["posts"][0]
       and all(a == "Bearer fake-token-0001" for a in st["auth"]) and len(st["auth"]) >= 4,
       f"ddp/request-1.json = the body POSTed, without the project's and the bucket's names; every call carried "
       f"the gcloud token ({len(st['auth'])} calls)")
    named = [os.path.basename(p) for p in glob.glob(os.path.join(ddp, "*.json"))
             if PROJECT in open(p).read() or BUCKET[len("gs://"):] in open(p).read()]
    ok(not named, f"no stored request, operation, session or plan of ddp/ names the project or the bucket ({named})")
    op = json.load(open(os.path.join(ddp, "operation-1.json"))) if os.path.exists(os.path.join(ddp, "operation-1.json")) else {}
    sess_ok = os.path.exists(os.path.join(ddp, "session-1.json"))
    ok(op.get("done") is True and sess_ok and os.path.isdir(os.path.join(ddp, "session-test0001")),
       "polled until done (ddp/operation-1.json), ddp/session-1.json, the session pulled into ddp/session-test0001/")
    skipped = open(os.path.join(out, "SKIPPED.txt")).read() if os.path.exists(os.path.join(out, "SKIPPED.txt")) else ""
    ok("reason=engine-build-not-on-this-host" in skipped, "SKIPPED.txt names the llama.cpp row and its reason")
    recs = {os.path.basename(f): json.load(open(f)) for f in sorted(glob.glob(os.path.join(out, "*.json")))}
    short = [(n, r) for n, r in recs.items() if "_short-chat_" in n]
    long_ = [(n, r) for n, r in recs.items() if "_long-context-1024-gen256_" in n]
    ok(len(short) == 2 and len(long_) == 4, f"records: 2 short-chat runs, 2 x 2 iterations of the 1K cell "
                                            f"(got {len(short)} + {len(long_)})")
    required = all(r.get("schemaVersion") == 1 and r.get("runtime") and r.get("task") and r.get("timestamp")
                   and r.get("model", {}).get("id") and r.get("model", {}).get("quantization") for r in recs.values())
    ok(bool(recs) and required, "every record carries result.v1's required keys")
    added = {"conditions.ddp", "conditions.engineCache", "device.ddp", "provenance.ddpSessionDir", "provenance.wrapper",
             "provenance.wrapperSha256"}
    for label, ddp_rec, att_rec in (("short-chat", short[0][1] if short else None, att_short[0] if att_short else None),
                                    ("1K iteration 1", long_[0][1] if long_ else None,
                                     next((r for r in att_long if r["conditions"].get("iterationIndex") == 1), None))):
        if not ddp_rec or not att_rec:
            ok(False, f"{label}: a DDP and an attached-phone record to compare")
            continue
        # the lab phone's short chat is a stored console of v0.21.0, whose engine times its first output token; the fake
        # attached phone prints one of before
        # conditions.clockWait is the attached route's: a lab launch waits by its own limit (cpucapWaitSeconds), said in run<N>.state
        d, a = set(key_layout(ddp_rec)) - {"metrics.firstStepMS"}, set(key_layout(att_rec)) - {"conditions.clockWait"}
        ok(d >= a and d - a == added, f"{label}: DDP record keys ⊇ the attached-phone record's; added only "
           f"{sorted(added)} (missing {sorted(a - d)}, extra {sorted(d - a - added)})")
    pins = run_cell.load_pins()["litert-lm"][TAG]
    s1 = short[0][1] if short else {}
    l1 = long_[0][1] if long_ else {}
    ok(s1.get("engineVersion") == TAG and s1.get("engineArtifact") == pins["litert_lm_advanced_main_sha256"]
       and l1.get("engineVersion") == TAG and l1.get("engineArtifact") == pins["litert_lm_advanced_main_sha256"],
       f"witness: {TAG} + the launched tool's sha, read from the unit's provenance.txt")
    ok(len(short) == 2 and all(r["conditions"]["outputTokenBudget"] == 128
       and r["conditions"]["engineCommand"].startswith("./litert_lm_advanced_main ")
       and r["conditions"].get("speculativeDecoding") is False
       and r["conditions"]["textCheck"]["status"] == "PASS"
       and r["conditions"]["ynnpackMode"] == "auto" and r["conditions"]["ynnpackLines"]["partitions"] == 3
       and r["metrics"]["generatedTokenCount"] == 128 and r["metrics"]["decodeTokensPerSecond"] == 16
       and open(os.path.join(out, r["provenance"]["decodedText"])).read().endswith("[/thought]")
       for _, r in short), "DDP short-chat: command, cap, Turn 1 rate and checked thought text")
    want_model = run_cell.sha256_file(models["Qwen3_1.7B.litertlm"])
    ok(s1.get("model", {}).get("sha256") == want_model and s1.get("provenance", {}).get("modelShaSource") == "device"
       and s1.get("model", {}).get("file") == "litert-community_Qwen3-1.7B_Qwen3_1.7B.litertlm",
       "model.sha256 = the provenance.txt sha of the pushed model, modelShaSource device, file = the device name")
    c = s1.get("conditions", {}).get("ddp", {})
    fields = ["sessionId", "jobId", "executionId", "deviceId", "deviceKey", "buildFingerprint", "serialSha256", "product",
              "jobStartTime", "jobEndTime", "executionStartTime", "executionEndTime", "executionTimeout",
              "resultType", "runIndex"]
    ok(list(c) == fields and c["sessionId"] == "session-test0001" and c["deviceId"] == "akita-35"
       and c["deviceKey"] == "pixel8a" and c["serialSha256"] == scrub.serial_sha256("FAKEDDP0001") and c["product"] == "akita"
       and c["buildFingerprint"] == props["ro.build.fingerprint"] and c["executionTimeout"] == "3600s"
       and c["resultType"] == "PASSED" and c["runIndex"] == 1
       and s1.get("device", {}).get("ddp") == {"deviceId": "akita-35", "buildFingerprint": props["ro.build.fingerprint"],
                                               "serialSha256": scrub.serial_sha256("FAKEDDP0001")},
       f"conditions.ddp: all 15 fields from the session report and the unit; device.ddp ({c})")
    raw = os.path.join(out, s1.get("provenance", {}).get("rawLog", "-"))
    pulled = glob.glob(os.path.join(ddp, "session-test0001", "j01-*", "execution-*", "artifacts", "data", "local",
                                    "tmp", "llmbench", "ddp-out", "run1.log"))
    ok(os.path.exists(raw) and pulled and open(raw).read() == open(pulled[0]).read()
       and s1["provenance"]["ddpSessionDir"].startswith("ddp/session-test0001/j01-"),
       "provenance.rawLog = a copy of the pulled run1.log beside the record; ddpSessionDir names the execution")
    ok(s1.get("conditions", {}).get("cpuAffinity") == "none" and s1["metrics"].get("harnessStamp")
       == "2026-08-android-cli-v1+ddp-route-c" and s1["conditions"].get("screen") == "off-usb (mWakefulness=Dozing)"
       and s1["conditions"].get("elapsedSeconds") == 40.9 and s1["device"].get("batteryLevel") == 0.96
       and s1["conditions"].get("batteryTemperatureFinalC") == 32.2 and s1["conditions"].get("thermalRawStatusFinal") == 1,
       "cpuAffinity = the applied mask (none: LiteRT-LM sets its own cores on this phone), harnessStamp +ddp-route-c, "
       "screen / elapsed (ns) / battery / thermal from run1.state")
    regimes = sorted((r["conditions"].get("iterationIndex"), r["conditions"].get("regime")) for _, r in long_)
    texts = [r["provenance"].get("decodedText") for _, r in long_]
    ok(regimes == [(1, "cold"), (1, "cold"), (2, "warm"), (2, "warm")]
       and all(r["conditions"].get("textCheck") for _, r in long_)
       and all(t and os.path.exists(os.path.join(out, t)) for t in texts),
       f"1K cell: per run a cold and a warm record, each with textCheck and its .decoded.txt ({regimes})")
    first = sorted((n, r["metrics"].get("firstEver")) for n, r in short + long_)
    want_first = [(n, True if ("_run1" in n and "_iter2" not in n) else None) for n, _ in first]
    ok(first == want_first, f"firstEver on run 1 only (its iteration 1 in the 1K cell) ({[f for _, f in first]})")
    check_engine_cache(short, long_)
    check_ids(recs)
    check_pull_scrub(campaign, os.path.join(bucket_root, "fake-bucket", "automation", "sessions"))
    check_records_only(campaign, rc)
    # a re-run uploads nothing: every object is in the bucket now
    with patch.object(run_ddp, "model_file", fake_model):
        rc2, _ = run_driver([cells, "--campaign", "selftest-ddp-again-android"] + common, env)
    gcalls2 = open(glog).read().splitlines()[len(gcalls):]
    ok(rc2 in (0, 1) and not [x for x in gcalls2 if x.startswith("storage cp ") and not x.startswith("storage cp -r")]
       and len([x for x in gcalls2 if x.startswith("storage ls ")]) == ENGINE_FILES + 5,
       f"a second campaign checks the {ENGINE_FILES + 5} objects (storage ls) and uploads none (rc {rc2})")
    # a 4xx answer to the POST: its body kept verbatim, nothing else
    st["reject"] = {"error": {"code": 400, "message": "Invalid value at 'session.session_config' (fake)",
                              "status": "INVALID_ARGUMENT"}}
    with patch.object(run_ddp, "model_file", fake_model):
        rc3, _ = run_driver([cells, "--campaign", "selftest-ddp-rejected-android"] + common, env)
    err = os.path.join(raw_root, "selftest-ddp-rejected-android", "ddp", "error-1.json")
    ok(isinstance(rc3, SystemExit) and os.path.exists(err) and json.load(open(err)) == st["reject"]
       and not glob.glob(os.path.join(raw_root, "selftest-ddp-rejected-android", "app-path-android", "*.json")),
       f"a 400 to the POST: the driver stops, ddp/error-1.json holds the body verbatim, no record ({rc3})")
    st.pop("reject")
    # --resume: a session POSTed by an earlier driver that stopped while it polled -> no second POST
    with patch.object(run_ddp, "model_file", fake_model), patch.dict(os.environ, env):
        p = run_ddp.plan(cells, "akita-35", "selftest-ddp-resume-android",
                         plan_args(bin_dir, dry_run=False))
    import urllib.request
    posted = json.load(urllib.request.urlopen(urllib.request.Request(
        f"{endpoint}/projects/{PROJECT}/locations/global/sessions", method="POST",
        data=json.dumps(p["sessions"][0]["request"]).encode(),
        headers={"Authorization": "Bearer fake-token-0001", "Content-Type": "application/json"})))
    n_posts = len(st["posts"])
    with patch.object(run_ddp, "model_file", fake_model):
        rc4, _ = run_driver([cells, "--campaign", "selftest-ddp-resume-android", "--resume", posted["name"]] + common, env)
    resumed = glob.glob(os.path.join(raw_root, "selftest-ddp-resume-android", "app-path-android", "*.json"))
    ok(rc4 in (0, 1) and len(st["posts"]) == n_posts and len(resumed) == 6,
       f"--resume <operation>: no new POST, the session polled, pulled and recorded (rc {rc4}, {len(resumed)} records)")
    # --resume of a run that was cut: a session is billed once. Two sessions here (two jobs, one a session).
    def drive(name, *more):
        """-> (exit code or what stopped it, POSTs it made)"""
        before = len(st["posts"])
        with patch.object(run_ddp, "model_file", fake_model), short_waits.short(run_ddp, waits=()):
            try:
                rc, _ = run_driver([cells, "--campaign", f"selftest-ddp-{name}-android", "--jobs-per-session", "1",
                                    *more] + common, env)
            except OSError as exc:   # a POST that got no answer
                rc = exc
        return rc, len(st["posts"]) - before

    def stored(name, file):
        return os.path.join(raw_root, f"selftest-ddp-{name}-android", "ddp", file)

    def operation(name, n=1):
        with open(stored(name, f"operation-create-{n}.json")) as fh:
            return json.load(fh)["name"]

    def done(rc):
        return rc in (0, 1)

    def stops(rc, *words):
        return isinstance(rc, SystemExit) and all(w in str(rc) for w in words) and "\n" not in str(rc)

    st["down"] = True
    first = drive("cut-at-once", "--sessions-at-once")
    st.pop("down")
    second = drive("cut-at-once", "--sessions-at-once", "--resume", operation("cut-at-once"))
    ok(not done(first[0]) and first[1] == 2 and done(second[0]) and second[1] == 0
       and os.path.exists(stored("cut-at-once", "session-2.json")),
       f"--sessions-at-once, the wait dies, --resume the first operation: both sessions collected, nothing POSTed again "
       f"(posts {first[1]} then {second[1]}, rc {second[0]})")
    st["down"] = True
    first = drive("cut-in-turn")
    st.pop("down")
    second = drive("cut-in-turn", "--resume", operation("cut-in-turn"))
    third = drive("cut-in-turn", "--resume", operation("cut-in-turn"))
    ok(first[1] == 1 and done(second[0]) and second[1] == 1 and done(third[0]) and third[1] == 0,
       f"one session after the other, cut in the first, --resume: the second, never asked for, is POSTed once; a second "
       f"--resume POSTs nothing (posts {first[1]}, {second[1]}, {third[1]})")
    st["faults"] = [None, "refuse"]
    first = drive("refused", "--sessions-at-once")
    second = drive("refused", "--sessions-at-once", "--resume", operation("refused"))
    go_on = "--resume " + operation("refused").replace(run_ddp.PROJECT_PLACEHOLDER, PROJECT)
    ok(first[1] == 1 and stops(first[0], "session 2", "429", "billed: 1", go_on) and done(second[0]) and second[1] == 1,
       f"the second session's POST refused (429): the stop names session 1 and how to go on; --resume POSTs the second "
       f"once (posts {first[1]} then {second[1]}: {first[0]})")
    st["faults"] = [None, "lose"]
    first = drive("no-answer", "--sessions-at-once")
    second = drive("no-answer", "--sessions-at-once", "--resume", operation("no-answer"))
    ok(first[1] == 2 and stops(first[0], "session 2", "may exist", "--resume ") and second[1] == 0
       and stops(second[0], "session 2", "not stored here")
       and os.path.exists(stored("no-answer", "session-1.json")),
       f"the second session made and its answer lost, --resume: the first collected, one sentence, nothing POSTed "
       f"(posts {first[1]} then {second[1]}: {second[0]})")
    st["down"] = True
    drive("old-run", "--sessions-at-once")
    st.pop("down")
    given = operation("old-run")
    os.remove(stored("old-run", "operation-create-2.json"))
    if os.path.exists(stored("old-run", "creates.json")):   # a run of the code before this file
        os.remove(stored("old-run", "creates.json"))
    second = drive("old-run", "--sessions-at-once", "--resume", given)
    ok(second[1] == 0 and stops(second[0], "session 2", "not stored here"),
       f"--resume where a session's stored operation is missing: stops, nothing POSTed (posts {second[1]}: {second[0]})")
    st["down"] = True
    drive("other-plan", "--sessions-at-once")
    st.pop("down")
    given = operation("other-plan")
    for file, key in (("operation-create-2.json", "name"), ("creates.json", "2")):
        if os.path.exists(stored("other-plan", file)):
            with open(stored("other-plan", file)) as fh:
                doc = json.load(fh)
            doc[key] = operation("cut-in-turn")
            write(stored("other-plan", file), json.dumps(doc))
    second = drive("other-plan", "--sessions-at-once", "--resume", given)
    ok(second[1] == 0 and stops(second[0], "session 2", "not this plan")
       and not os.path.exists(stored("other-plan", "session-1.json")),
       f"--resume where a stored operation is another plan's: stops before anything (posts {second[1]}: {second[0]})")
    # the same command once more, without --resume: nothing the dir shows as asked for is POSTed again
    def again(name, faults, down=False):
        """-> (POSTs of the first run, what stopped the second, POSTs of the second)"""
        st["faults"], st["down"] = list(faults), down
        first = drive(name, "--sessions-at-once")
        st.pop("down")
        second = drive(name, "--sessions-at-once")
        return first[1], second[0], second[1]

    lost = again("again-lost", ["lose"])
    ok((lost[0], lost[2]) == (1, 0) and stops(lost[1], "session 1", "asked for before", "no answer is stored"),
       f"the same command after a POST whose answer was lost: stops, nothing POSTed (posts {lost[0]} then {lost[2]}: {lost[1]})")
    refused = again("again-refused", [None, "refuse"])
    ok((refused[0], refused[2]) == (1, 0) and stops(refused[1], "session 1", "asked for before", "--resume its operation"),
       f"the same command after the second POST was refused: the first session is not POSTed again "
       f"(posts {refused[0]} then {refused[2]}: {refused[1]})")
    running = again("again-cut", [], down=True)
    ok((running[0], running[2]) == (2, 0) and stops(running[1], "session 1", "asked for before"),
       f"the same command while the sessions run: nothing POSTed (posts {running[0]} then {running[2]}: {running[1]})")
    none = again("again-none", ["refuse"])
    ok((none[0], none[2]) == (0, 2) and done(none[1]),
       f"the same command after the only POST was refused: both sessions are sent (posts {none[0]} then {none[2]})")
    st["down"] = True
    drive("again-older", "--sessions-at-once")
    st.pop("down")
    os.remove(stored("again-older", "creates.json"))   # a run of the code before this file
    given = operation("again-older")
    second = drive("again-older", "--sessions-at-once")
    ok(second[1] == 0 and stops(second[0], "session 1", "asked for before", "--resume its operation")
       and operation("again-older") == given,
       f"the same command in an older run's folder (no creates.json): nothing POSTed, the stored operation kept "
       f"(posts {second[1]}: {second[0]})")
    # no --project, no --bucket: the exported project and its devicerun bucket, for every call, although gcloud is set to another one;
    # nothing exported, or --resume of another project's session: refused before anything is asked
    bare = ["--device", "akita-35", "--endpoint", endpoint, "--poll-seconds", "0.05", "--bin-dir", bin_dir]
    os.symlink(os.path.join(bucket_root, "fake-bucket"), os.path.join(bucket_root, f"{PROJECT}-devicerun"))  # the fake writes under one name
    env = dict(env, FAKE_GCLOUD_PROJECT="another-project")
    gcloud_for = glog + ".for"

    def asked(argv, **given):
        """-> (exit code, what was printed, errors last, gcloud's calls with the project they were for, the paths asked of the service)."""
        n_calls, n_urls, errors = len(open(gcloud_for).read().splitlines()), len(st["urls"]), io.StringIO()
        with contextlib.redirect_stderr(errors):
            rc_, printed_ = run_driver([cells] + argv + bare, dict(env, **given))
        return rc_, printed_ + errors.getvalue(), open(gcloud_for).read().splitlines()[n_calls:], st["urls"][n_urls:]
    with patch.dict(os.environ), patch.object(run_ddp, "model_file", fake_model):
        for name in PAYING:
            os.environ.pop(name, None)
        run_ddp._TOKEN_CACHE["token"] = None
        n_posts = len(st["posts"])
        rc5, said5, calls5, urls5 = asked(["--campaign", "selftest-ddp-exported-android"], BENCH_CLOUD_PROJECT=PROJECT)
        posted5 = st["posts"][-1] if len(st["posts"]) == n_posts + 1 else {}
        rc6, _, calls6, urls6 = asked(["--campaign", "selftest-ddp-no-project-android"])
        rc7, _, calls7, urls7 = asked(["--campaign", "selftest-ddp-other-project-android", "--project", PROJECT, "--resume",
                                       "projects/another-project/locations/global/operations/operation-test-1"])
        n_posts = len(st["posts"])
        rc8, _, _, urls8 = asked(["--campaign", "selftest-ddp-not-its-project-android", "--project", "another-project", "--resume",
                                  "projects/$PROJECT/locations/global/operations/operation-test-1"])
    out5 = posted5.get("sessionConfig", {}).get("outputDirectoryConfig", {}).get("gcsOutputDirectory", {}).get("path")
    ok(rc5 in (0, 1) and out5 == f"gs://{PROJECT}-devicerun/automation/sessions" and said5.splitlines()[0]
       == "Billed to Cloud project $PROJECT (BENCH_CLOUD_PROJECT). Files go through gs://$BUCKET (the default, no bucket is named)."
       and PROJECT not in said5,
       f"BENCH_CLOUD_PROJECT alone: the first line says so, the session is POSTed to it, in gs://<project>-devicerun, and what is not "
       f"printed on a terminal names neither (rc {rc5}, {out5}, {[x for x in said5.splitlines() if PROJECT in x][:3]})")
    last5, listed5 = said5.splitlines()[-1], os.path.join(raw_root, "selftest-ddp-exported-android", "app-path-android", "FAILURES.txt")
    ok(rc5 == 1 and re.fullmatch(r"error: [1-9]\d* of [1-9]\d* runs did not end well: (.*) names them", last5) and listed5 in last5
       and os.path.isfile(listed5), f"runs that did not end well: the last line counts them and names the file that lists them ({last5!r})")
    ok(any(" storage cp " in c for c in calls5) and all(c.startswith(PROJECT + " ") and " config " not in c for c in calls5)
       and urls5 and all(u.startswith(f"/projects/{PROJECT}/") for u in urls5),
       f"gcloud set to another project: each of its {len(calls5)} calls and of the {len(urls5)} questions to the service is for the named one "
       f"({[c for c in calls5 if not c.startswith(PROJECT + ' ')]})")
    ok(rc6 == 2 and not calls6 and not urls6 and not os.path.exists(os.path.join(raw_root, "selftest-ddp-no-project-android")),
       f"no project named: exit 2 before gcloud, the service or a campaign dir ({rc6!r}, {calls6}, {urls6})")
    ok(rc8 not in (0, 2) and "Was it started in another Cloud project? Name that one with --project" in str(rc8) and len(st["posts"]) == n_posts
       and urls8, f"--resume of a stored name with another project given: the service does not know it, that is said, and no session is "
                  f"started in its place ({rc8!r}, {len(st['posts']) - n_posts} new)")
    ok(rc7 == 2 and not calls7 and not urls7, f"--resume of a session of another project: exit 2, nothing asked ({rc7!r}, {calls7}, {urls7})")
    # the witness of a changed sha: one .so, then the tool itself
    session = json.load(open(os.path.join(ddp, "session-1.json")))
    plan_s = json.load(open(os.path.join(ddp, "plan-1.json")))
    ok(all("local" not in f for j in plan_s["jobs"] for f in j["push"] + [j["wrapper"]])
       and tmp not in open(os.path.join(ddp, "plan-1.json")).read(),
       "ddp/plan-1.json (what the records are built from) carries no host path")
    job = plan_s["jobs"][0]
    jr = session["sessionReport"]["jobReports"][0]
    ex, rel = record.execution_dirs("session-test0001", jr)[0]
    for victim, want in ((PIN_LIB,
                          f"unknown (on-device {TAG} litert_lm_advanced_main with lib {PIN_LIB} unmatched"),
                         ("litert_lm_advanced_main", "unknown (on-device litert_lm_advanced_main sha unmatched")):
        copy_dir = os.path.join(tmp, f"tamper-{victim}")
        shutil.copytree(os.path.join(ddp, rel), copy_dir)
        prov_path = glob.glob(os.path.join(copy_dir, "artifacts", "**", "provenance.txt"), recursive=True)[0]
        text = open(prov_path).read()
        line = next(x for x in text.splitlines() if x.endswith(f"/{victim}"))
        write(prov_path, text.replace(line, "0" * 64 + "  " + line.split("  ", 1)[1]))
        tout = os.path.join(tmp, f"tamper-out-{victim}")
        os.makedirs(tout)
        meta = {"sessionId": "session-test0001", "jobId": jr["id"], "jobDisplayName": jr["displayName"],
                "executionId": ex["id"], "jobStartTime": jr["startTime"], "jobEndTime": jr["endTime"],
                "executionStartTime": ex["startTime"], "executionEndTime": ex["endTime"],
                "resultType": "PASSED", "ddpSessionDir": f"ddp/{rel}"}
        record.records_for_execution(job, copy_dir, tout, meta)
        got = [json.load(open(f))["engineVersion"] for f in glob.glob(os.path.join(tout, "*.json"))]
        ok(got and all(g.startswith(want) for g in got), f"provenance sha of {victim} changed -> {got[:1]}")
    # a CPU run whose raw log holds no XNNPACK cache line: "absent", and the reason in provenance.ddpMissing
    copy_dir = os.path.join(tmp, "no-cache-line")
    shutil.copytree(os.path.join(ddp, rel), copy_dir)
    run1 = glob.glob(os.path.join(copy_dir, "artifacts", "**", "run1.log"), recursive=True)[0]
    write(run1, "".join(x for x in open(run1).read().splitlines(True) if record.XNNPACK_BUILT not in x))
    tout = os.path.join(tmp, "no-cache-line-out")
    os.makedirs(tout)
    record.records_for_execution(job, copy_dir, tout, dict(meta, ddpSessionDir=f"ddp/{rel}"))
    r1 = [json.load(open(f)) for f in glob.glob(os.path.join(tout, "*_run1.json"))]
    ok(len(r1) == 1 and r1[0]["conditions"]["engineCache"] == {"xnnpackWeightCache": "absent", "gpuCache": "absent"}
       and any("run1.log has neither" in m for m in r1[0]["provenance"].get("ddpMissing", [])),
       f"a CPU run with neither XNNPACK cache line: engineCache absent / absent, the reason in provenance.ddpMissing "
       f"({[r['provenance'].get('ddpMissing') for r in r1]})")
    check_build_name(tmp, ddp, plan_s, session, recs)
    check_gpu_accelerator(tmp, ddp, plan_s, session)
    check_drafter(tmp, ddp, plan_s, session)
    check_side_build_row(tmp, ddp, plan_s, session)
    server.shutdown()
    return out


def check_gpu_accelerator(tmp, ddp, plan_s, session):
    """2026-11-03: a lab unit's LiteRT-LM GPU record names its GPU accelerator, flat build or side
    build (conditions.gpuAccelerator / gpuAcceleratorLine, parsers.litert_gpu_accelerator as run_cell):
    the GPU job's logs as pulled (the unit loaded Google's prebuilt .so) -> prebuilt-dynamic with that
    line; the same logs with the Statically linked line instead (the flat v0.19.0 build's, the 2026-11-03
    DDP sitting) -> static-source; with neither -> unknown, no line. A CPU job's records name none."""
    static = "INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered."
    accel_res = [rx for _, rx in record.parsers.GPU_ACCELERATOR_LINES]

    def records(name, backend, line=None, strip=False):
        job = next(j for j in plan_s["jobs"] if j.get("backend") == backend)
        jr = next(r for r in session["sessionReport"]["jobReports"] if r["displayName"] == job["displayName"])
        ex, rel = record.execution_dirs("session-test0001", jr)[0]
        meta = {"sessionId": "session-test0001", "jobId": jr["id"], "jobDisplayName": jr["displayName"],
                "executionId": ex["id"], "jobStartTime": jr["startTime"], "jobEndTime": jr["endTime"],
                "executionStartTime": ex["startTime"], "executionEndTime": ex["endTime"],
                "resultType": "PASSED", "ddpSessionDir": f"ddp/{rel}"}
        copy_dir = os.path.join(tmp, f"gpu-accel-{name}")
        shutil.copytree(os.path.join(ddp, rel), copy_dir)
        for log in glob.glob(os.path.join(copy_dir, "artifacts", "**", "run*.log"), recursive=True):
            text = open(log).read()
            if strip:
                text = "".join(x for x in text.splitlines(True) if not any(rx.search(x) for rx in accel_res))
            if line:
                text = text.replace("===ENGINE_OUTPUT===\n", "===ENGINE_OUTPUT===\n" + line + "\n", 1)
            write(log, text)
        out = os.path.join(tmp, f"gpu-accel-out-{name}")
        os.makedirs(out)
        record.records_for_execution(job, copy_dir, out, meta)
        return [json.load(open(f)) for f in sorted(glob.glob(os.path.join(out, "*.json")))]

    def got(recs):
        return [(r["conditions"].get("gpuAccelerator"), r["conditions"].get("gpuAcceleratorLine")) for r in recs]

    pulled = records("pulled", "gpu")
    ok(pulled and all(v == "prebuilt-dynamic" and line and "Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so)"
                      " registered" in line for v, line in got(pulled)),
       f"DDP gpu, the logs as pulled: gpuAccelerator prebuilt-dynamic with the Dynamically loaded line "
       f"({len(pulled)} records; {got(pulled)[:1]})")
    programs = [r["conditions"].get("gpuPrograms") for r in pulled]
    ok(pulled and all(p and p["state"] in ("compiled", "cache", "partly") and 0 <= p["fromCache"] <= p["graphs"] for p in programs),
       f"DDP gpu, the logs as pulled: gpuPrograms says where the GPU programs came from ({programs})")
    st = records("static", "gpu", line=static, strip=True)
    ok(st and got(st) == [("static-source", static)] * len(st),
       f"DDP gpu, the Statically linked line instead: gpuAccelerator static-source with it ({got(st)[:1]})")
    none = records("none", "gpu", strip=True)
    ok(none and got(none) == [("unknown", None)] * len(none),
       f"DDP gpu, neither line: gpuAccelerator unknown, no line ({got(none)[:1]})")
    cpu = records("cpu", "cpu")
    ok(cpu and all("gpuAccelerator" not in r["conditions"] and "gpuPrograms" not in r["conditions"] for r in cpu),
       f"DDP cpu: no gpuAccelerator ({len(cpu)} records)")


def check_drafter(tmp, ddp, plan_s, session):
    """A lab record of a row with drafter= says which half it is and what the helper model did, from the engine's own lines; a run
    whose log does not show what the row asks for is flagged."""
    job = next(j for j in plan_s["jobs"] if j.get("backend") == "gpu")
    jr = next(r for r in session["sessionReport"]["jobReports"] if r["displayName"] == job["displayName"])
    ex, rel = record.execution_dirs("session-test0001", jr)[0]
    meta = {"sessionId": "session-test0001", "jobId": jr["id"], "jobDisplayName": jr["displayName"], "executionId": ex["id"],
            "jobStartTime": jr["startTime"], "jobEndTime": jr["endTime"], "executionStartTime": ex["startTime"],
            "executionEndTime": ex["endTime"], "resultType": "PASSED", "ddpSessionDir": f"ddp/{rel}"}
    block = ("BenchmarkInfo:\n  Speculative Decoding (MTP):\n    Acceptance rate:   55.6% (40 of 72 drafted tokens)\n"
             "    Tokens per round:  2.67 (64 emitted)\n")
    did = {"where": "inside", "guessedTokens": 72, "acceptedTokens": 40, "acceptedPct": 55.6, "tokensPerRound": 2.67}
    for name, half, helped, want in (("on", "on", True, (True, did, [])), ("idle", "on", False, (True, None, ["drafter-did-not-run"])),
                                     ("off", "off", False, (False, None, [])), ("unasked", None, True, (False, did, ["drafter-ran-unasked"]))):
        copy_dir, out = os.path.join(tmp, f"drafter-{name}"), os.path.join(tmp, f"drafter-out-{name}")
        shutil.copytree(os.path.join(ddp, rel), copy_dir)
        os.makedirs(out)
        for log in glob.glob(os.path.join(copy_dir, "artifacts", "**", "run*.log"), recursive=True):
            if helped:
                write(log, open(log).read().replace("BenchmarkInfo:\n", block))
        asked = dict(job, command=job["command"].replace("--speculative_decoding=off", f"--speculative_decoding={half or 'off'}"),
                     **({"drafter": half, "arm": f"{job['arm']}-drafter-{half}"} if half else {}))
        record.records_for_execution(asked, copy_dir, out, meta)
        recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(out, "*.json")))]
        got = [(r["conditions"].get("speculativeDecoding"), r["conditions"].get("drafter"),
                [f for f in r["conditions"].get("protocolFlags", []) if f.startswith("drafter-")]) for r in recs]
        ok(got and all(g == want for g in got) and {r["runtime"] for r in recs} == {asked["arm"]} and all(
            r["conditions"].get("gpuAccelerator") for r in recs), f"DDP, {name}: {want} in every record of {asked['arm']} (got {got[:1]})")


def check_build_name(tmp, ddp, plan_s, session, flat_recs):
    """record.litert_build_name on the billed path's GPU execution: a plan-wide --engine-build whose
    pins entry stamps another tag's engine_version (v0.19.0-pregpu's shape: engine v0.19.0, Google's
    prebuilt GPU accelerator) names its build in conditions.engineBuild; a label the witness did not
    see or that is its own engineVersion does not; a CPU delegate on a GPU signature is flagged."""
    label = f"{TAG}-selftest-pregpu"
    pins = run_cell.load_pins()
    job = next(j for j in plan_s["jobs"] if j.get("backend") == "gpu")
    jr = next(r for r in session["sessionReport"]["jobReports"] if r["displayName"] == job["displayName"])
    ex, rel = record.execution_dirs("session-test0001", jr)[0]
    meta = {"sessionId": "session-test0001", "jobId": jr["id"], "jobDisplayName": jr["displayName"],
            "executionId": ex["id"], "jobStartTime": jr["startTime"], "jobEndTime": jr["endTime"],
            "executionStartTime": ex["startTime"], "executionEndTime": ex["endTime"],
            "resultType": "PASSED", "ddpSessionDir": f"ddp/{rel}"}
    stand = {n: hashlib.sha256(f"stand-in {label} {n}\n".encode()).hexdigest()
             for n in ("litert_lm_main", "litert_lm_advanced_main")}
    with_version = copy.deepcopy(pins)
    with_version["litert-lm"][label] = dict(copy.deepcopy(pins["litert-lm"][TAG]), engine_version=TAG,
                                            litert_lm_main_sha256=stand["litert_lm_main"],
                                            litert_lm_advanced_main_sha256=stand["litert_lm_advanced_main"])
    own_version = copy.deepcopy(with_version)
    own_version["litert-lm"][label].pop("engine_version")
    cpu_line = ("VERBOSE: Replacing 12 out of 12 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 1 "
                "partitions for subgraph 3 (prefill_seq_128).")
    accel = "Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered."

    def records(name, pins_doc, tool_shas, extra_line=None):
        copy_dir = os.path.join(tmp, f"build-name-{name}")
        shutil.copytree(os.path.join(ddp, rel), copy_dir)
        prov_path = glob.glob(os.path.join(copy_dir, "artifacts", "**", "provenance.txt"), recursive=True)[0]
        text = open(prov_path).read()
        for tool, sha in tool_shas.items():
            line = next(x for x in text.splitlines() if x.endswith(f"/{tool}"))
            text = text.replace(line, sha + "  " + line.split("  ", 1)[1])
        write(prov_path, text)
        if extra_line:
            for log in glob.glob(os.path.join(copy_dir, "artifacts", "**", "run*.log"), recursive=True):
                write(log, open(log).read().replace("===ENGINE_OUTPUT===\n",
                                                    "===ENGINE_OUTPUT===\n" + extra_line + "\n", 1))
        out = os.path.join(tmp, f"build-name-out-{name}")
        os.makedirs(out)
        with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(pins_doc)):
            record.records_for_execution(dict(job, engineTag=label), copy_dir, out, meta)
        return [json.load(open(f)) for f in sorted(glob.glob(os.path.join(out, "*.json")))]

    pg = records("pregpu", with_version, stand)
    ok(len(pg) == 4 and all(r["engineVersion"] == TAG and r["engineArtifact"] == stand["litert_lm_advanced_main"]
                            and r["conditions"].get("engineBuild") == label
                            and accel in r["conditions"].get("backendRegistered", [])
                            and "backendOffReason" not in r["conditions"]
                            and "backend-not-registered" not in r["conditions"].get("protocolFlags", []) for r in pg),
       f"plan-wide --engine-build {label} (entry engine_version {TAG}, the unit holds its tools): engineVersion {TAG}, "
       f"engineArtifact its advanced_main, conditions.engineBuild {label}, backendRegistered with the Dynamically "
       f"loaded line, no off-device flag ({len(pg)} records; {[r['conditions'].get('engineBuild') for r in pg][:1]})")
    unseen = records("unwitnessed", with_version, {})
    ok(len(unseen) == 4 and all(r["engineVersion"] == TAG and r["engineArtifact"] == pins["litert-lm"][TAG][
        "litert_lm_advanced_main_sha256"] and "engineBuild" not in r["conditions"]
                                and "backendRegistered" not in r["conditions"] for r in unseen),
       f"the same job when the unit holds the flat {TAG} tools (the witness never saw {label}'s): no engineBuild, "
       f"no backendRegistered ({len(unseen)} records)")
    own = records("own-version", own_version, stand)
    ok(len(own) == 4 and all(r["engineVersion"] == label and "engineBuild" not in r["conditions"] for r in own),
       f"a label that is its own engineVersion (no engine_version in its entry, as main-<sha> builds): engineVersion "
       f"{label}, no engineBuild ({len(own)} records)")
    off = records("cpu-delegate", with_version, stand, cpu_line)
    ok(len(off) == 4 and all(r["conditions"].get("engineBuild") == label
                             and r["conditions"].get("backendOffReason") == "a signature on TfLiteXNNPackDelegate"
                             and "backend-not-registered" in r["conditions"].get("protocolFlags", []) for r in off),
       f"a GPU launch of {label} whose log shows a prefill signature on TfLiteXNNPackDelegate: backendOffReason and "
       f"the backend-not-registered flag ({[r['conditions'].get('backendOffReason') for r in off][:1]})")
    ok(flat_recs and all("engineBuild" not in r["conditions"] and "backendRegistered" not in r["conditions"]
                         for r in flat_recs.values()),
       f"the billed path's flat {TAG} records carry neither engineBuild nor backendRegistered ({len(flat_recs)} records)")


def check_side_build_row(tmp, ddp, plan_s, session):
    """2026-11-03: a row's engine-build= on a lab unit (BENCH_DDP_ALL_RUNTIMES=1; run_ddp pushes the
    build to engines/<tag>/ beside the flat one, the job carries engineBuild = engineTag = the tag). With the unit's
    sha256 of engines/<tag>/'s tools and libs in provenance.txt (ddp_cell.sh reads them since r5) the witness names
    the entry's engine_version and the record the build; without them (a provenance.txt from the wrapper before r5,
    the 2026-11-03 build-pregpu sitting's) the engine stays unknown and no build is named. The text check's parser goes by
    the engine: advanced_main prints the reply, llama-cli echoes the prompt first."""
    label = f"{TAG}-selftest-side"
    pins = run_cell.load_pins()
    entry = copy.deepcopy(pins["litert-lm"][TAG])
    stand = {n: hashlib.sha256(f"stand-in {label} {n}\n".encode()).hexdigest()
             for n in ("litert_lm_main", "litert_lm_advanced_main")}
    side_pins = copy.deepcopy(pins)
    side_pins["litert-lm"][label] = dict(entry, engine_version=TAG, litert_lm_main_sha256=stand["litert_lm_main"],
                                         litert_lm_advanced_main_sha256=stand["litert_lm_advanced_main"])
    engine_dir = f"{run_cell.ENGINES_DIR}/{label}"
    unit_shas = dict(stand, **(entry.get("so_files") or {}))
    prompt = open(os.path.join(ROOT, "prompts", "text", "short-chat.txt")).read()
    reply = "On-device AI runs the model on the phone itself, so it works offline and keeps your data on the device."

    def records(name, backend, witnessed=True, llama=False, legacy=False, beside=False, look=""):
        job = next(j for j in plan_s["jobs"] if j.get("backend") == backend)
        jr = next(r for r in session["sessionReport"]["jobReports"] if r["displayName"] == job["displayName"])
        ex, rel = record.execution_dirs("session-test0001", jr)[0]
        meta = {"sessionId": "session-test0001", "jobId": jr["id"], "jobDisplayName": jr["displayName"],
                "executionId": ex["id"], "jobStartTime": jr["startTime"], "jobEndTime": jr["endTime"],
                "executionStartTime": ex["startTime"], "executionEndTime": ex["endTime"],
                "resultType": "PASSED", "ddpSessionDir": f"ddp/{rel}"}
        copy_dir = os.path.join(tmp, f"side-row-{name}")
        shutil.copytree(os.path.join(ddp, rel), copy_dir)
        if witnessed:
            prov_path = glob.glob(os.path.join(copy_dir, "artifacts", "**", "provenance.txt"), recursive=True)[0]
            extra = "".join(f"{sha}  {engine_dir}/{n}\n" for n, sha in sorted(unit_shas.items()))
            write(prov_path, open(prov_path).read().replace("sha256:\n", "sha256:\n" + extra, 1))
        side_job = dict(job, engineBuild=label, engineTag=label, env=f"LD_LIBRARY_PATH={engine_dir}",
                        command=job["command"].replace("./", f"{engine_dir}/", 1))
        if legacy:
            side_job.update(binname="litert_lm_main", command=f"{engine_dir}/litert_lm_main --backend=cpu "
                            f"--model_path={job['modelDevice']} --input_prompt_file={run_cell.DEV_DIR}/prompts/"
                            "short-chat.txt --max_output_tokens=128 --async=false")
            for log in glob.glob(os.path.join(copy_dir, "artifacts", "**", "run*.log"), recursive=True):
                write(log, open(LEGACY_SHORT_FIXTURE).read())
        if llama:
            # a llama.cpp CPU side build's chat launch: llama-cli echoes the prompt, then the reply, then its rates
            side_job.update(runtime="llama.cpp", arm="llama.cpp", backend="", binname="llama-cli",
                            engineBuild="b0000-selftest-side", engineTag="b0000-selftest-side")
            for log in glob.glob(os.path.join(copy_dir, "artifacts", "**", "run*.log"), recursive=True):
                head, _, rest = open(log).read().partition("===ENGINE_OUTPUT===\n")
                tail = rest[rest.rindex("EXIT_CODE="):]
                write(log, f"{head}{look}===ENGINE_OUTPUT===\n> {prompt}{reply}\n\n"
                           f"[ Prompt: 200.0 t/s | Generation: 20.0 t/s ]\n{tail}")
        if beside:
            side_job["cell"] = dict(job["cell"], opts=dict(job["cell"]["opts"], beside="b0000"))
        out = os.path.join(tmp, f"side-row-out-{name}")
        os.makedirs(out)
        with patch.object(run_cell, "load_pins", lambda serial=None: copy.deepcopy(side_pins)):
            side_job["returned"] = record.records_for_execution(side_job, copy_dir, out, meta)
        recs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(out, "*.json")))]
        return recs, side_job, sorted(glob.glob(os.path.join(out, "*.decoded.txt")))

    def text_flags(r):
        return [f for f in r["conditions"].get("protocolFlags", []) if f.startswith("text-")]

    chat, job, texts = records("chat", "cpu")
    ok(chat and len(texts) == len(chat) and all(open(t).read().startswith("[thought]") for t in texts)
       and all(r["engineVersion"] == TAG and r["engineArtifact"] == stand["litert_lm_advanced_main"]
               and r["conditions"].get("engineBuild") == label and not text_flags(r)
               and r["conditions"]["textCheck"]["status"] == "PASS" for r in chat),
       f"side chat: advanced_main witnessed in {label}, each run's thought text checked")
    legacy, _, texts = records("legacy", "cpu", legacy=True)
    ok(legacy and not texts and all(r["engineArtifact"] == stand["litert_lm_main"]
       and r["conditions"].get("engineBuild") == label and "textCheck" not in r["conditions"]
       and "decodedText" not in r["provenance"] and not text_flags(r)
       and r["metrics"]["generatedTokenCount"] == 256 for r in legacy),
       "saved plain-main plan: original witness and count, no advanced_main text check")
    long_, _, texts = records("1k", "gpu")
    ok(long_ and len(texts) == len(long_)
       and all(r["engineVersion"] == TAG and r["engineArtifact"] == stand["litert_lm_advanced_main"]
               and r["conditions"].get("engineBuild") == label and r["conditions"].get("textCheck")
               and r["conditions"].get("gpuAccelerator") for r in long_),
       f"a LiteRT-LM 1K row on the same build: engineVersion {TAG}, conditions.engineBuild {label}, each iteration's "
       f"text checked with its .decoded.txt, the GPU accelerator named ({len(long_)} records, {len(texts)} texts)")
    old, _, _ = records("unwitnessed", "cpu", witnessed=False)
    ok(old and all(r["engineVersion"].startswith("unknown (on-device litert_lm_advanced_main sha not in provenance.txt)")
                   and "engineBuild" not in r["conditions"] for r in old),
       f"the same chat row when provenance.txt holds no engines/{label}/ line (the wrapper before r5): engine "
       f"unknown, no engineBuild ({old[0]['engineVersion'] if old else None})")
    llama, _, texts = records("llama", "cpu", witnessed=False, llama=True)
    got = [open(t).read() for t in texts]
    ok(llama and len(texts) == len(llama) and got == [reply] * len(llama)
       and all(r["conditions"].get("textCheck") for r in llama),
       f"a llama.cpp side build's chat row: llama_cli_reply still reads its reply after the prompt's echo, text "
       f"checked ({len(llama)} records; {got[:1]})")
    own = f"CPU {run_cell.ENGINES_DIR}/b0000-selftest-side/lib/libggml-cpu-a.so"
    said, clean = {}, {}
    flat = f"CPU {run_cell.DEV_DIR}/libggml-cpu-a.so"
    for name, beside, look in (("alone", False, ""), ("beside", True, ""), ("beside-named", True, f"CPUPART {own[4:]} \n"),
                               ("foreign", True, f"CPUPART {flat[4:]} \n")):
        runs, side_job, _ = records(f"llama-{name}", "cpu", witnessed=False, llama=True, beside=beside, look=look)
        said[name] = {(*r["conditions"]["engineParts"], *(f for f in r["conditions"].get("protocolFlags", []) if f.startswith("engine-part-")))
                      for r in runs}
        clean[name] = str([one[1:] for one in side_job["returned"][0]])
    ok(said == {"alone": {()}, "beside": {("engine-part-unread",)}, "beside-named": {(own,)}, "foreign": {(flat, "engine-part-of-another-build")}}
       and len(set(clean.values())) == 1, f"a llama.cpp row beside the pinned build that names no CPU part, or another build's, carries that as a "
       f"mark and is no failed run ({said}, {clean})")


def check_engine_cache(short, long_):
    """conditions.engineCache of the billed path's records: the CPU cell's run 1 built / run 2 loaded the
    XNNPACK weight cache; the GPU cell's run 1 compiled (not-loaded) / run 2 loaded the InferenceContext."""
    got = sorted((r["runtime"], r["conditions"]["ddp"]["runIndex"], r["conditions"].get("iterationIndex"),
                  json.dumps(r["conditions"].get("engineCache"), sort_keys=True)) for _, r in short + long_)

    def cache(xnnpack, gpu):
        return json.dumps({"xnnpackWeightCache": xnnpack, "gpuCache": gpu}, sort_keys=True)
    want = sorted([("litert-lm-cpu", 1, 1, cache("built", "absent")), ("litert-lm-cpu", 2, 1, cache("loaded", "absent"))]
                  + [("litert-lm-gpu", 1, k, cache("absent", "not-loaded")) for k in (1, 2)]
                  + [("litert-lm-gpu", 2, k, cache("absent", "loaded")) for k in (1, 2)])
    ok(got == want and not any("ddpMissing" in r["provenance"] for _, r in short + long_),
       f"conditions.engineCache from the raw log: CPU run 1 built, run 2 loaded (gpuCache absent); GPU run 1 "
       f"not-loaded, run 2 loaded (xnnpack absent), both iterations of a 1K launch alike; no ddpMissing ({got})")


def check_ids(recs):
    """D13: id = uuid5(URL, edge-llm-bench/ddp/<session>/<job>/<execution>/run<i>/iter<k>), launchID the
    same without /iter<k>."""
    bad = []
    for name, r in recs.items():
        c = r["conditions"]
        d = c["ddp"]
        base = f"edge-llm-bench/ddp/{d['sessionId']}/{d['jobId']}/{d['executionId']}/run{d['runIndex']}"
        if (r["id"] != str(uuid.uuid5(uuid.NAMESPACE_URL, f"{base}/iter{c['iterationIndex']}"))
                or c["launchID"] != str(uuid.uuid5(uuid.NAMESPACE_URL, base))):
            bad.append(name)
    ids = [r["id"] for r in recs.values()]
    ok(recs and not bad and len(set(ids)) == len(ids),
       f"record id = uuid5(URL, edge-llm-bench/ddp/<session>/<job>/<execution>/run<i>/iter<k>), conditions.launchID "
       f"= the same without /iter<k>; {len(ids)} ids, all distinct (differ: {bad[:2]})")


def check_pull_scrub(campaign, bucket_sessions):
    """D12 after the pull: the lab strings gone from the campaign dir except ddp-raw/, which holds the
    logcats as pulled; ddp/scrub.json's counts."""
    ddp = os.path.join(campaign, "ddp")
    raw = os.path.join(campaign, run_ddp.RAW_DIR)
    logcats = sorted(p for p in glob.glob(os.path.join(ddp, "**", "*.txt"), recursive=True)
                     if run_ddp.LOGCAT.match(os.path.basename(p)))
    leaks = []
    for p in glob.glob(os.path.join(campaign, "**", "*"), recursive=True):
        if os.path.isfile(p) and not p.startswith(raw + os.sep):
            text = open(p, errors="replace").read()
            leaks += [(os.path.relpath(p, campaign), s) for s in list(FAKE_LAB_STRINGS) + ["FAKEDDP0001"] if s in text]
    raw_files = [p for p in glob.glob(os.path.join(raw, "**", "*.txt"), recursive=True)
                 if run_ddp.LOGCAT.match(os.path.basename(p))]
    raw_text = "".join(open(p, errors="replace").read() for p in raw_files)
    as_pulled = all(os.path.exists(os.path.join(raw, os.path.relpath(p, ddp)))
                    and open(os.path.join(raw, os.path.relpath(p, ddp)), "rb").read()
                    == open(os.path.join(bucket_sessions, os.path.relpath(p, ddp)), "rb").read() for p in logcats)
    kept = all(all(k in open(p).read() for k in FAKE_LAB_KEPT) for p in logcats)
    lines = all(open(p).read().count("\n") == open(os.path.join(raw, os.path.relpath(p, ddp))).read().count("\n")
                for p in logcats)
    ok(len(logcats) == 6 and len(raw_files) == 6 and not leaks and all(s in raw_text for s in FAKE_LAB_STRINGS)
       and as_pulled and kept and lines,
       f"after the pull: none of the {len(FAKE_LAB_STRINGS)} lab strings anywhere in the campaign dir beside "
       f"{run_ddp.RAW_DIR}/, which holds the 6 logcats (2 jobs x 2 runs + 2 executions) byte for byte as pulled; "
       f"what stays stays; line counts kept ({len(logcats)} logcats, {len(raw_files)} copies, leaks {leaks[:2]})")
    path = os.path.join(ddp, "scrub.json")
    js = json.load(open(path)) if os.path.exists(path) else {"files": {}, "total": {}}
    files = js["files"]
    per_file = sum(FAKE_LAB_COUNTS.values())
    ok(sorted(files) == sorted(os.path.relpath(p, ddp) for p in logcats)
       and all({k: e.get(k) for k in scrub.KINDS} == FAKE_LAB_COUNTS and e.get("replaced") == per_file
               and e.get("rawSha256") == run_cell.sha256_file(os.path.join(raw, f)) for f, e in files.items())
       and {k: js["total"].get(k) for k in scrub.KINDS} == {k: 6 * v for k, v in FAKE_LAB_COUNTS.items()}
       and js["total"].get("files") == 6,
       f"ddp/scrub.json: one entry per logcat with {FAKE_LAB_COUNTS} ({per_file}), rawSha256 = its {run_ddp.RAW_DIR}/ "
       f"copy, totals x 6 ({js['total']})")
    ok("results/raw/**/ddp-raw/" in open(os.path.join(ROOT, ".gitignore")).read().splitlines(),
       ".gitignore keeps every campaign's ddp-raw/ out of git, at any depth (results/raw/**/ddp-raw/)")


def snapshot(root):
    out = {}
    for p in sorted(glob.glob(os.path.join(root, "**", "*"), recursive=True)):
        if os.path.isfile(p):
            out[os.path.relpath(p, root)] = open(p, "rb").read()
    return out


def check_records_only(campaign, rc_billed):
    """--records-only on the billed path's campaign dir: no subprocess, no network, every file the same,
    the billed run's exit code (1 there: the fixture's 1K runs are not clean, FAILURES.txt)."""
    before = snapshot(campaign)
    with patch.object(subprocess, "run", side_effect=AssertionError("subprocess in --records-only")), \
            patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess in --records-only")), \
            patch.object(run_ddp.urllib.request, "urlopen", side_effect=AssertionError("network in --records-only")):
        rc, printed = run_driver(["--records-only", campaign], {})
    after = snapshot(campaign)
    line = next((json.loads(x) for x in printed.splitlines() if x.startswith('{"recordsOnly"')), {})
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    ok(rc == rc_billed and not changed and line.get("removed") == line.get("written") and line.get("records") == 6
       and not line.get("notWrittenAgain") and not line.get("newNames"),
       f"--records-only <campaign>: no subprocess, no network; the 6 records, their raw logs and decoded texts and "
       f"FAILURES.txt written again, the logcats, ddp-raw/ and scrub.json, all byte for byte as before; the billed "
       f"run's exit code (rc {rc} / {rc_billed}, changed {changed[:3]}, {line})")
    pulled = sorted(glob.glob(os.path.join(campaign, "ddp", "session-*", "")))[0].rstrip(os.sep)
    os.rename(pulled, campaign + ".away")
    before = snapshot(campaign)
    rc3, _ = run_driver(["--records-only", campaign], {})
    after = snapshot(campaign)
    os.rename(campaign + ".away", pulled)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    ok(isinstance(rc3, SystemExit) and "nothing removed" in str(rc3) and not changed,
       f"--records-only with a session's pulled folder away: stops and removes nothing "
       f"({len(changed)} of {len(before)} files changed; {rc3})")
    rc2, _ = run_driver(["--records-only", campaign, "--device", "akita-35"], {})
    ok(isinstance(rc2, SystemExit) and rc2.code == 2, f"--records-only with another argument refuses ({rc2!r})")


# ---------------------------------------------------------------- 5. summary

def check_summary(sum_root, att_out):
    print("--- 5. build_summary into a temp dir: the DDP row's device column, never the attached phone's")
    # the attached-phone FAKESELF records stand for the attached Pixel 8a (its fake getprop says FakePhone)
    for f in glob.glob(os.path.join(att_out, "*.json")):
        rec = json.load(open(f))
        rec["device"]["modelIdentifier"] = "Pixel 8a"
        json.dump(rec, open(f, "w"), indent=2)
    import build_summary
    import render_leaderboard
    import render_dashboard
    with patch.object(build_summary, "ROOT", sum_root), patch.object(build_summary, "OUT", os.path.join(sum_root, "summary")):
        os.makedirs(build_summary.OUT, exist_ok=True)
        path, _ = build_summary.build_device()
    rows = list(csv.DictReader(open(path)))
    ddp_rows = [r for r in rows if r["campaign"] == "results/raw/selftest-ddp-akita-35-android"]
    att_rows = [r for r in rows if r["campaign"] == "results/raw/selftest-attached-android"]
    ok(ddp_rows and {r["device"] for r in ddp_rows} == {"Pixel 8a (DDP akita-35)"}
       and {r["device"] for r in att_rows} == {"Pixel 8a"} and {r["platform"] for r in ddp_rows} == {"android"},
       f"device column: DDP rows 'Pixel 8a (DDP akita-35)', the attached phone's 'Pixel 8a' "
       f"({sorted({r['device'] for r in ddp_rows})}, {sorted({r['device'] for r in att_rows})})")
    tree = {}
    for r in rows:
        if r["task"] == render_leaderboard.HEADLINE_TASK and r["model_id"] == "litert-community/Qwen3-1.7B" \
                and r["runtime"] == "litert-lm-cpu" and r["campaign"] in ("results/raw/selftest-ddp-akita-35-android",
                                                                       "results/raw/selftest-attached-android"):
            tree.setdefault((r["platform"], r["device"]), []).append(r)
    arms = {k: render_leaderboard.arm_row(v) for k, v in tree.items()}
    ok(set(tree) == {("android", "Pixel 8a"), ("android", "Pixel 8a (DDP akita-35)")}
       and arms[("android", "Pixel 8a (DDP akita-35)")]["campaign"] == "results/raw/selftest-ddp-akita-35-android"
       and arms[("android", "Pixel 8a")]["campaign"] == "results/raw/selftest-attached-android",
       f"render_leaderboard: the same cell under two (platform, device) keys, one arm_row each, no pooling ({sorted(tree)})")
    sched = render_dashboard.load_schedule(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"))
    cols = [ident for ident, _ in render_dashboard.devices_for("android", sched, rows)]
    ok("Pixel 8a (DDP akita-35)" in cols and cols.index("Pixel 8a") < cols.index("Pixel 8a (DDP akita-35)"),
       f"render_dashboard.devices_for: the DDP unit is a column of its own after the schedule's phones ({cols})")


def check_latest_session(tmp, sum_root):
    print("--- 5b. render_leaderboard.latest_session on a temp summary: a cell that mixes version tags and a label "
          "keeps the newest tag's session; a label-only cell keeps timestamp order; render_dashboard the same")
    import datetime
    import render_leaderboard
    import render_dashboard
    with open(os.path.join(sum_root, "summary", "device-runs.csv")) as fh:
        fields = csv.DictReader(fh).fieldnames  # build_summary's columns (section 5's temp summary)
    model, name = "litert-community/Qwen3-1.7B", "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"
    # one cell per DDP device column; its sessions in capture order: (campaign, engine_version, day). In (a) the
    # older tag runs after the newer one (a baseline re-measured) and a label after both.
    cells = {"a": [("a-v0180", TAG, "2026-10-01"), ("a-v0170", "v0.17.0", "2026-10-02"), ("a-label", LABEL, "2026-10-03")],
             "b": [("b-label1", "main-111111111", "2026-10-01"), ("b-label2", "pr42-222222222", "2026-10-02")],
             "c": [("c-v0180", TAG, "2026-10-01"), ("c-label", LABEL, "2026-10-02")]}
    camp = lambda s: f"results/raw/selftest-latest-{s}-android"  # noqa: E731
    dev = lambda c: f"Pixel 8a (DDP selftest-{c})"  # noqa: E731
    rows = []
    for c, sessions in cells.items():
        for s, engine, day in sessions:
            for run in (1, 2):
                r = dict.fromkeys(fields, "")
                r.update(platform="android", device=dev(c), runtime="litert-lm-gpu", model_id=model, task="short-chat",
                         campaign=camp(s), timestamp=f"{day}T0{run}:00:00Z", engine_version=engine,
                         # the runner's <repo>_<file> form, as the DDP summary rows carry it
                         model_file=f"{model.replace('/', '_')}_{name}", first_ever="False", cold_run="True",
                         decode_tps="20.0")
                rows.append(r)
    path = os.path.join(tmp, "latest-session", "summary", "device-runs.csv")
    os.makedirs(os.path.dirname(path))
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    by_cell = {}
    for r in csv.DictReader(open(path)):
        by_cell.setdefault(r["device"], []).append(r)
    cells_file = os.path.join(tmp, "latest-session", "one.cells")
    write(cells_file, f"android litert-lm {model} short-chat backend=gpu file={name}\n")
    with patch.object(render_dashboard, "SUMMARY_CSV", path):
        out, _ = render_dashboard.build(cells_file, os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), 10,
                                        datetime.date(2026, 10, 16))
    dash = {rec["device"]: rec["campaign"] for rec in out}

    def picked(c):
        sess, _ = render_leaderboard.latest_session(by_cell[dev(c)])
        return sorted({r["campaign"] for r in sess}), render_leaderboard.arm_row(by_cell[dev(c)]), dash.get(dev(c))
    for c, want, why in (
            ("a", "a-v0180", f"{TAG} and v0.17.0 (captured later) and the label {LABEL} (captured last): the newest "
                             f"tag's session"),
            ("b", "b-label2", "two labels only (main-111111111, then pr42-222222222): the newest session, timestamp order"),
            ("c", "c-v0180", f"{TAG}, then the label {LABEL}: the tag's session, never the label's")):
        sess, arm, d = picked(c)
        ok(sess == [camp(want)] and arm["campaign"] == camp(want) and d == camp(want),
           f"cell {c}, {why}: latest_session, arm_row and render_dashboard.build all take {camp(want)} "
           f"({sess}, {arm['campaign']}, {d}; engine {arm['engine']})")


# ---------------------------------------------------------------- 6. scrub.py

SCRUB_TOKENS = {"ssid": "<lab-ssid>", "hash": "<hash>", "ip6": "<ip6>", "mac": "<mac>", "mac-part": "<mac-part>",
                "ip": "<ip>", "id": "<id>"}


def check_scrub(tmp):
    print("--- 6. android/ddp/scrub.py: each rule, what stays, the file form, the CLI")
    h1, h2 = FAKE_HASH_SSID, FAKE_HASH_BSSID
    cases = [  # (line, the line after the scrub, SSIDs known from the session's other logcats)
        ('I Wifi: SSID: "fake-lab-ssid-01" connected', 'I Wifi: SSID: "<lab-ssid>" connected', ()),
        ('D Wifi: getSsid():"fake-lab-ssid-01",networkId=1', 'D Wifi: getSsid():"<lab-ssid>",networkId=1', ()),
        ('D Wifi: ssid="ab" short', 'D Wifi: ssid="<lab-ssid>" short', ()),
        ("D Wifi: ssid=fake-lab-ssid-03, freq=5180", "D Wifi: ssid=<lab-ssid>, freq=5180", ()),
        ("D Scan: roam candidate fake-lab-ssid-02 rssi -61", "D Scan: roam candidate <lab-ssid> rssi -61",
         ("fake-lab-ssid-02",)),
        (f"I MobileWips: [ssid: {h1}, bssid: {h2}]", "I MobileWips: [ssid: <hash>, bssid: <hash>]", ()),
        ("I Wips: bssid=0123456789abcdef0123 seen", "I Wips: bssid=<hash> seen", ()),
        ("D Apf: prefix 2001:db8:abcd:12::/64 from fe80::200:5eff:fe00:5342%wlan0",
         "D Apf: prefix <ip6>/64 from <ip6>%wlan0", ()),
        ("D Dns: server fd12:3456:789a:1::53 port 53", "D Dns: server <ip6> port 53", ()),
        ("I Wifi: BSSID: 00:00:5e:00:53:42, MAC: 02:00:00:00:00:00", "I Wifi: BSSID: <mac>, MAC: 02:00:00:00:00:00", ()),
        ("I SemWifi: BSSID: 00:00:5e:**:**:42 zero 00:00:00:00:00:00", "I SemWifi: BSSID: <mac> zero 00:00:00:00:00:00",
         ()),
        ("I Wifi: BSSID:00:00:5E:00:53:42 joined", "I Wifi: BSSID:<mac> joined", ()),
        ("I SemWifiCoex: pBssid:00:00:5e, rssi:-50", "I SemWifiCoex: pBssid:<mac-part>, rssi:-50", ()),
        ("D Dhcp: lease 10.123.45.67/22 dns 172.20.33.44 192.168.77.88 8.8.8.8 mask 255.255.255.0",
         "D Dhcp: lease <ip>/22 dns <ip> <ip> 8.8.8.8 mask 255.255.255.0", ()),
        ("I Tel: iccid=89001012012341234012 imei: 490154203237518", "I Tel: iccid=<id> imei: <id>", ()),
        ("I Keep: SSID: <unknown ssid> lo ::1 any :: 0.0.0.0 zero 00:00:00:00:00:00 epoch 1792058400", None, ()),
        (f"I Model: sha256 {h1} bytes 12345678901", None, ()),
    ]
    bad = []
    for line, want, ssids in cases:
        want = line if want is None else want
        got, counts = scrub.scrub_text(line + "\n", ssids)
        if got != want + "\n" or counts != {k: want.count(t) for k, t in SCRUB_TOKENS.items()}:
            bad.append((line[:40], got, counts))
    ok(not bad, f"scrub_text: {len(cases)} lines, each rule (ssid quoted / ssid() / short / bare / known from the "
                f"session, hash, ip6, mac incl. star-masked, mac-part, ip, id) and what stays, counted per kind "
                f"({bad[:1]})")
    text = FAKE_LAB_LOGCAT + FAKE_LAB_RUN
    got, counts = scrub.scrub_text(text, {"fake-lab-ssid-02"})
    ok(counts == FAKE_LAB_COUNTS and got.count("\n") == text.count("\n")
       and not [s for s in FAKE_LAB_STRINGS if s in got] and all(k in got for k in FAKE_LAB_KEPT),
       f"the fake lab logcat: {counts}, line count kept, no lab string left, what stays stays")
    # the file form: the original copied once, the scrub of the original written; bytes outside UTF-8 kept
    d = os.path.join(tmp, "scrub-files")
    f1 = os.path.join(d, "a", "run1_logcat.txt")
    original = b"\xff\xfe not utf-8\n" + (FAKE_LAB_LOGCAT + FAKE_LAB_RUN).encode()
    os.makedirs(os.path.dirname(f1))
    open(f1, "wb").write(original)
    raw_dir = os.path.join(d, "raw", "a")
    c1 = scrub.scrub_file(f1, raw_dir, {"fake-lab-ssid-02"})
    after1 = open(f1, "rb").read()
    c2 = scrub.scrub_file(f1, raw_dir, {"fake-lab-ssid-02"})
    raw_copy = open(os.path.join(raw_dir, "run1_logcat.txt"), "rb").read()
    ok(c1 == c2 == FAKE_LAB_COUNTS and raw_copy == original and open(f1, "rb").read() == after1
       and after1.startswith(b"\xff\xfe not utf-8\n") and b"fake-lab-ssid-01" not in after1,
       "scrub_file: the original in the raw dir, the scrub over the file; a second scrub reads the copy: the same "
       "bytes and counts, the copy untouched; bytes outside UTF-8 kept")
    try:
        scrub.scrub_file(f1, os.path.dirname(f1))
        refused = False
    except ValueError:
        refused = True
    ok(refused and open(f1, "rb").read() == after1, "scrub_file refuses a raw dir that is the file's own directory")
    # the unit's serial (made up): the provenance line and every other place, as its sha256
    out, kept = os.path.join(d, "s", "ddp"), os.path.join(d, "s", "raw")
    prov, log = os.path.join(out, "j", "provenance.txt"), os.path.join(out, "j", "run1_logcat.txt")
    pulled = "ro.product.model: Pixel 8a\nro.serialno: FAKEHASH0001\n"
    write(prov, pulled)
    write(log, "ro.boot.serialno=FAKEHASH0001 XFAKEHASH0001\n")
    n1 = scrub.hash_serials(out, kept)
    write(log, "ro.boot.serialno=FAKEHASH0001 XFAKEHASH0001\n")  # a second scrub_file writes the logcat again
    n2 = scrub.hash_serials(out, kept)
    want = scrub.serial_sha256("FAKEHASH0001")
    ok((n1, n2) == (2, 1) and open(prov).read() == f"ro.product.model: Pixel 8a\nro.serialnoSha256: {want}\n"
       and open(log).read() == f"ro.boot.serialno={want} XFAKEHASH0001\n"
       and open(os.path.join(kept, "j", "provenance.txt")).read() == pulled,
       f"hash_serials: the provenance line renamed and hashed, the value hashed elsewhere as a whole word only, "
       f"again after a rewrite of the logcat (the pulled copy kept) ({n1}, {n2})")
    # nameless: the drivers' store form; the bucket's name holds the project's here, as the default one does
    doc = {"name": "projects/fake-proj-1/sessions/s", "out": ["gs://fake-proj-1-run/a", 3], "p": "fake-proj-1"}
    got = scrub.nameless(doc, "fake-proj-1", "gs://fake-proj-1-run/prefix")
    ok(got == {"name": "projects/$PROJECT/sessions/s", "out": ["gs://$BUCKET/a", 3], "p": "$PROJECT"}
       and scrub.nameless("projects/fake-proj-1", "fake-proj-1", None) == "projects/$PROJECT"
       and scrub.nameless("projects/$PROJECT gs://$PROJECT-devicerun", "$PROJECT", "gs://$PROJECT-devicerun")
       == "projects/$PROJECT gs://$PROJECT-devicerun",
       f"nameless: the project and the bucket replaced in a value and in a text; a dry run's placeholders stay ({got})")
    # a job that died before provenance.txt: its unit is named by its logcat alone
    out, kept = os.path.join(d, "t", "ddp"), os.path.join(d, "t", "raw")
    log, other = os.path.join(out, "j", "logcat.txt"), os.path.join(out, "j", "run1.log")
    write(log, "cmdline: androidboot.serialno=FAKEDEAD0001 end\n")
    write(other, "unit FAKEDEAD0001, ro.serialno=unknown\n")
    n = scrub.hash_serials(out, kept)
    want = scrub.serial_sha256("FAKEDEAD0001")
    ok(n == 2 and open(log).read() == f"cmdline: androidboot.serialno={want} end\n"
       and open(other).read() == f"unit {want}, ro.serialno=unknown\n",
       f"hash_serials without a provenance.txt: the unit named by the logcat's androidboot.serialno= is hashed "
       f"there and in the job's other files ({n})")
    # the CLI (./android/ddp/scrub.py --raw-dir <dir> <file>...): the route for files outside a pull
    f2 = os.path.join(d, "b", "logcat.txt")
    f3 = os.path.join(d, "b", "run2_logcat.txt")
    write(f2, FAKE_LAB_LOGCAT + FAKE_LAB_EXEC)
    write(f3, FAKE_LAB_LOGCAT + FAKE_LAB_RUN)
    cli_raw = os.path.join(d, "cli-raw")
    r = subprocess.run([sys.executable, os.path.join(HERE, "scrub.py"), "--raw-dir", cli_raw, f2, f3],
                       capture_output=True, text=True)
    lines = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{")]
    ok(r.returncode == 0 and len(lines) == 2 and all(x["counts"] == FAKE_LAB_COUNTS for x in lines)
       and os.path.exists(os.path.join(cli_raw, "logcat.txt")) and "fake-lab-ssid-02" not in open(f3).read()
       and os.access(os.path.join(HERE, "scrub.py"), os.X_OK),
       f"scrub.py --raw-dir <dir> <file> <file>: one JSON line per file with its counts, originals in the dir, the "
       f"SSID that only the execution's logcat quotes taken out of the run's too; executable "
       f"(rc {r.returncode}, {[x['counts'] for x in lines]}, {r.stderr[-200:]!r})")
    r2 = subprocess.run([sys.executable, os.path.join(HERE, "scrub.py"), "--raw-dir", cli_raw,
                         os.path.join(d, "b", "missing.txt")], capture_output=True, text=True)
    write(os.path.join(d, "c", "run1_logcat.txt"), "x\n")
    r3 = subprocess.run([sys.executable, os.path.join(HERE, "scrub.py"), "--raw-dir", cli_raw, f1,
                         os.path.join(d, "c", "run1_logcat.txt")], capture_output=True, text=True)
    ok(r2.returncode == 2 and r3.returncode == 2 and "one call per directory" in r3.stderr,
       f"the CLI refuses a missing file (rc {r2.returncode}) and two files of one name (rc {r3.returncode})")


def check_gaps(tmp):
    print("--- 1f. a missing part is not a good end; rows and options that stopped a run or did nothing")
    out = os.path.join(tmp, "gaps", "app-path-android")
    os.makedirs(out)
    plan = {"jobs": [{"displayName": "j1", "cells": [{"cellId": "row-a", "deviceId": "akita-35", "runs": 2}]}]}
    for said, reports in (("no report", []), ("a report without an execution", [{"displayName": "j1", "executionReports": []}])):
        written, notes = record.write_session(plan, {"name": "sessions/s1", "sessionReport": {"jobReports": reports}},
                                              os.path.dirname(out), out)
        ok(written == [(None, False)] * 2 and "row-a" in record.read(os.path.join(out, "FAILURES.txt"))
           and any("no execution in the session's report" in n for n in notes),
           f"a planned job with {said}: every run of its rows counts as failed and is listed ({written})")
        os.remove(os.path.join(out, "FAILURES.txt")) if os.path.exists(os.path.join(out, "FAILURES.txt")) else None
    cells = os.path.join(tmp, "gaps", "none.cells")
    write(cells, "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=none.gguf runs=2\n")
    with patch.object(run_ddp, "model_file", lambda *a, **k: {"local": cells, "bytes": 1, "sha256": "0" * 64}):
        rc, printed = run_driver([cells, "--device", "akita-35", "--project", "p", "--bucket", "gs://b",
                                  "--bin-dir", os.path.join(tmp, "gaps", "no-builds")], {"BENCH_RAW_ROOT": os.path.join(tmp, "gaps", "raw")})
    ok(rc == 2 and not os.path.exists(os.path.join(tmp, "gaps", "raw")), f"no row can run from this host: exit 2, not 0 ({rc})")
    # a newer release whose file for this phone is not entered costs its own row; a build that a row names without beside= stops the plan
    row = "android llama.cpp org/M short-chat file=m.gguf engine-build=b99999"
    for name, line in (("beside", row + " beside=b99999"), ("own", row)):
        cells = os.path.join(tmp, "gaps", f"no-entry-{name}.cells")
        write(cells, line + "\n")
        rc, printed = run_driver([cells, "--device", "caiman-35", "--project", "p", "--bucket", "gs://b", "--dry-run",
                                  "--bin-dir", os.path.join(tmp, "gaps", "no-builds")], {})
        ok((rc == 0 and '"reason": "engine-build-not-on-this-host"' in printed) if name == "beside" else "has no llama.cpp b99999 entry" in str(rc),
           f"a llama.cpp build without an entry, {name}: {rc!r}")
    work, ndk = os.path.join(tmp, "gaps", "work"), os.path.join(tmp, "gaps", "ndk")
    os.makedirs(ndk)
    r = subprocess.run(["bash", os.path.join(run_ddp.ROOT, "android", "scripts", "build_litert_lm_step.sh"), "--work", work,
                        "--ndk", ndk, "--label", "x", "--ref", "0" * 40, "--use", "KleidiAI=" + "1" * 40,
                        "--drop", "KleidiAI=" + "1" * 40], capture_output=True, text=True)
    ok(r.returncode == 2 and "--drop takes" in r.stderr and not os.path.exists(work),
       f"build_litert_lm_step.sh --drop KleidiAI, which it cannot do: refused (rc {r.returncode}: {r.stderr[-120:]!r})")

    def refused(opts):
        try:
            run_ddp.turns.groups([{"opts": opts}])
        except SystemExit as exc:
            return str(exc)
        return ""
    ok(not refused({"turns": "a", "exclude": "too-large"}) and "needs file=" in refused({"turns": "a"}).replace("every row needs", "needs"),
       "a turns= row that exclude= leaves out needs no file=; any other does")
    for name in ("endurance-android", "asr-rtf-v1", "vl-response-v1"):
        kept, skips = run_ddp.select_cells(os.path.join(run_ddp.ROOT, "matrices", f"{name}.cells"), "akita-35", None)
        bare = [c["task"] for c in kept if not c["task"].startswith("native-benchmark-")
                and not os.path.isfile(os.path.join(run_ddp.ROOT, "prompts", "text", f"{c['task']}.txt"))]
        ok(not bare and any(why == "task-without-a-text-prompt-not-wired-on-ddp" for _, why, _ in skips),
           f"{name}: a task without a text prompt is skipped with a reason, not planned ({bare[:2]})")


    cells = os.path.join(tmp, "gaps", "own-prompt.cells")
    write(cells, "android executorch org/M a-task-of-its-own file=m.pte runs=1\n")
    _, skips = run_ddp.select_cells(cells, "akita-35", None, all_runtimes=True)
    ok("task-without-a-text-prompt-not-wired-on-ddp" not in [why for _, why, _ in skips],
       f"an executorch row pushes its own prompt: a task with no file under prompts/text is not skipped for that "
       f"({[why for _, why, _ in skips]})")


def check_lab_requests():
    """The requests to the lab, in a process of its own: it replaces the clock and the network."""
    p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "test_token_refresh.py")], capture_output=True, text=True)
    ran = re.search(r"^Ran (\d+) tests", p.stderr, re.M)
    ok(p.returncode == 0 and ran is not None, f"test_token_refresh.py: rc {p.returncode}, {ran.group(0) if ran else 'no test ran'}"
       + ("" if p.returncode == 0 else p.stderr[-3000:]))


def pair_checks(tmp, bin_dir):
    check_lab_requests()
    check_pair(tmp)
    check_pair_two_launch(tmp)


def turn_checks(tmp, bin_dir):
    check_pair_builds(tmp)
    check_turns(tmp)
    check_gaps(tmp)


def lane(tmp):
    """-> (the summary's root, its results/raw, the two models' files)"""
    sum_root = os.path.join(tmp, "sumroot")
    raw_root = os.path.join(sum_root, "results", "raw")
    os.makedirs(raw_root)
    models = {}
    for name in ("Qwen3_1.7B.litertlm", "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"):
        models[name] = os.path.join(tmp, "models", name)
        write(models[name], f"weights of {name}\n")
    return sum_root, raw_root, models


def plan_checks(tmp, bin_dir):
    models = lane(tmp)[2]
    plans = check_plan(tmp, bin_dir, models)
    check_bench_dry_run(tmp, bin_dir)
    check_model_file(tmp)
    check_model_revision(tmp, bin_dir)
    check_engine_build(tmp, bin_dir, models)
    check_wrapper_strings(plans)


def wrapper_checks(tmp, bin_dir):
    check_wrapper_host_run(tmp)
    check_two_launch_llama_bench(tmp, bin_dir)
    check_warm_native(tmp)


def billed_checks(tmp, bin_dir):
    sum_root, raw_root, models = lane(tmp)
    att_out, att_short, att_long, head = attached_records(tmp, raw_root, models)
    check_billed_path(tmp, raw_root, bin_dir, models, head, att_short, att_long)
    check_summary(sum_root, att_out)
    check_latest_session(tmp, sum_root)
    check_scrub(tmp)


PARTS = {f.__name__: f for f in (pair_checks, turn_checks, plan_checks, wrapper_checks, billed_checks)}


def run_part(name, env):
    p = subprocess.run([sys.executable, os.path.abspath(__file__), name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, start_new_session=True, env=env)
    return p.returncode, p.stdout


def hash_once(pinned, hash_file):
    """run_ddp.sha256_file that reads the pinned build (126 MB) once: every plan asks for it again, and it stays as it is."""
    hashed = {}

    def sha(path):
        if not path.startswith(pinned):
            return hash_file(path)
        at = os.stat(path)
        key = (path, at.st_size, at.st_mtime_ns)
        if key not in hashed:
            hashed[key] = hash_file(path)
        return hashed[key]
    return sha


def main(argv):
    short_waits.shorten(run_ddp)       # and a wait that stays long ends this suite, it is not waited
    # no phone of these checks has a llama.cpp file of its own (android/ddp/test_two_pass_ddp.py has that case)
    run_cell.phone_settings.LLAMA_CPU.clear()
    bin_dir = os.environ.get("BENCH_ANDROID_BIN_DIR") or run_cell.ANDROID_BIN_DIR
    held = os.path.isdir(os.path.join(bin_dir, TAG))
    if argv or not held:
        tmp = tempfile.mkdtemp(prefix="ddp-selftest-")
        if held:    # the pinned LiteRT-LM build and no other, whatever this computer has: the rows of the other builds are left out
            only = os.path.join(tmp, "only-pinned")
            os.makedirs(only)
            os.symlink(os.path.join(os.path.abspath(bin_dir), TAG), os.path.join(only, TAG))
            bin_dir = only
        run_ddp.sha256_file = hash_once(os.path.join(bin_dir, TAG) + os.sep, run_ddp.sha256_file)
        for name in argv or ["pair_checks", "turn_checks"]:
            PARTS[name](tmp, bin_dir)
        if not argv:
            print(f"Pair checks: {_count[0] - len(_fails)}/{_count[0]} passed")
            print(f"FAIL: {bin_dir}/{TAG} missing — set BENCH_ANDROID_BIN_DIR to the dir that holds the pinned build")
            print(f"Remaining checks not run; temp dir: {tmp}")
            return 1
        if _fails:
            print(f"\n{len(_fails)} of {_count[0]} check(s) failed; temp dir kept: {tmp}")
            return 1
        shutil.rmtree(tmp)
        print(f"part OK ({_count[0]} checks)")
        return 0
    # each part has a temp dir and a session of its own, so they run side by side; modules are compiled once for all
    checks, red = 0, []
    with tempfile.TemporaryDirectory(prefix="ddp-selftest-compiled-") as compiled, \
            concurrent.futures.ThreadPoolExecutor(min(len(PARTS), os.cpu_count() or 1)) as pool:
        env = {**os.environ, "PYTHONPYCACHEPREFIX": compiled}
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        for name, (rc, said) in zip(PARTS, pool.map(lambda part: run_part(part, env), PARTS)):
            print(said, end="", flush=True)
            checks += sum(line.startswith(("  ok  ", "  FAIL ")) for line in said.splitlines())
            if rc or not said.endswith(" checks)\n"):
                red.append(name)
    if red:
        print(f"\nfailed: {', '.join(red)} (alone: python3 android/ddp/selftest.py {red[0]})")
        return 1
    print(f"\nddp selftest OK ({checks} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

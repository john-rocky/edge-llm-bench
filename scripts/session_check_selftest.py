#!/usr/bin/env python3
"""Device-free selftest of scripts/session_check.py (CI).

Builds synthetic campaign dirs under a temp results/raw (no git work tree there, so every file
counts as one the commit would carry), with records stamped by the pin registry as committed, a
history csv handed in with --history and no job logs, and pins the verdicts: a clean Mac
anchor + payload pair PASS; one HOLD per rule it exercises (partial, TIMEOUT, FAILURES,
LEVEL, text check, prompt tokens, an Android lab unit's off-task reply, engine stamp, account
name); one FAIL per rule (refused at admission, no SESSION.json, stopped sitting, weights, engine
binary, credential, execution-level DDP logcat); the rules: pin-drift (an iPhone LiteRT-LM
cell older than the newest release a platform's pin names, FAIL; the day before those pins' since
days, none; a stamp that is no release tag, a note) and protocol-off (a protocol cell at context
1056, prompt 1023 or decode 128 and a 1K text cell at context 672, FAIL; MLX's 2523, llama-bench
without a context and the context ladder, none; a declared context ladder's protocol cell, model id
..._ctx4096, at 4096 none, with one run at 2048 FAIL); the text screen (a Mac / iPhone cell's off-task,
looping or empty replies: text_screen.json per run by record id, a note and PASS; the file left
alone when nothing changed; --no-text-screen writes nothing and judges alike; a cell with one run
off; a dir it cannot write and a failed run without an id keep the HOLD; an allow-list line for
the screened rule finds nothing; build_summary reads the file into text_check); an allow-list
line turning a HOLD into a PASS, and a malformed one or a line for pin-drift or protocol-off exiting 2; the
payload / anchor pair with one half missing; the exit codes; llama.cpp's pin per platform since the
2026-10-19 bump (registry_pin with the Mac and iPhone blocks, the since day and the previous tag;
a Mac sitting on either side of the Mac block's day, an iPhone sitting on the iPhones' block); and
mlx-swift-lm's pin per platform (registry_pin with the Mac and iPhone blocks, each from its since day, and the
top revision before it; a Mac sitting on either side of the Mac block's day, an iPhone sitting on either side
of the iPhones' block's day, stamping either revision).

It passes whichever platform's LiteRT-LM pin lags the others (a release-triggered pass moves one
platform at a time): the generic cases carry a Mac llama.cpp cell stamped with the Mac's llama.cpp
pin (llama_pin_of, no LiteRT-LM pin read); protocol-off, the rule only LiteRT-LM cells meet, is built on LEADER, a
platform whose pin is the newest release, so its cells stamp the pin the registry holds them to and
the newest (neither engine-stamp nor pin-drift); the lab unit runs the GPU arm while the Android
pin is the newest, else the NPU side build, which no pin rule reads. Every case checks the dir's
live rules against the set it expects, and only the pin rules' own cases expect either pin rule.

The checker runs about eighty times, each in a process of its own (scripts/warm_python.py: Python and the
checker's modules are loaded once); one sitting is also checked by a plain `python3 scripts/session_check.py`,
and says the same.

  python3 scripts/session_check_selftest.py     # exit 0 = pass
"""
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
import tempfile
import uuid
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, "scripts", "session_check.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import build_summary  # noqa: E402
import warm_python  # noqa: E402


def committed(rel):
    """A registry file as the checker reads it for these dirs (outside a git work tree: the repo's
    newest commit of it, HEAD's), else the file on disk (no git)."""
    p = subprocess.run(["git", "-C", ROOT, "show", f"HEAD:{rel}"], capture_output=True, text=True)
    try:
        return json.loads(p.stdout) if p.returncode == 0 else json.load(open(os.path.join(ROOT, rel)))
    except ValueError:
        return json.load(open(os.path.join(ROOT, rel)))


LOCK = committed("environment.lock.json")
PINS = committed("android/engine-pins.json")["android_pins"]
LITERT = LOCK["arms"]["litert-lm"]
LITERT_APPLE = LITERT["default_tag"]
# the Mac's LiteRT-LM pin (arms.litert-lm.mac, for a sitting on or after its since day; the 2099 dirs
# below are), else default_tag
MAC_BLOCK = LITERT.get("mac") or {}
LITERT_MAC = MAC_BLOCK.get("tag") or LITERT_APPLE
MLX_ARM = LOCK["arms"]["mlx-swift-lm"]
# the top revision: the Mac's and the iPhones' MLX pin before their block's since day
MLX = MLX_ARM["revision"]
LLAMA_ARM = LOCK["arms"]["llama.cpp"]
LLAMA_MODEL = "unsloth/Qwen3-1.7B-GGUF/Q4_K_M"


def release(tag):
    m = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", str(tag or ""))
    return tuple(int(g or 0) for g in m.groups()) if m else None


def day_of(text):
    try:
        return datetime.date.fromisoformat(str(text))
    except ValueError:
        return None


def applies(block, day):
    """A platform block counts from its since day (session_check.block_applies); day None = the 2099
    dirs, every since day past."""
    since = day_of(block.get("since"))
    return since is None or day is None or day >= since


def pin_of(platform, day=None):
    """(LiteRT-LM pin, where) a platform's records are held to on `day` (session_check.registry_pin):
    Android's the pins file, the Mac's and the iPhones' their lock block from its since day, else
    default_tag."""
    if platform == "android":
        return PINS.get("litert-lm"), "android_pins.litert-lm"
    block = LITERT.get(platform) or {}
    if block.get("tag") and applies(block, day):
        return block["tag"], f"arms.litert-lm.{platform}.tag"
    return LITERT_APPLE, "arms.litert-lm.default_tag"


def llama_pin_of(platform, day=None):
    """(llama.cpp pin, where) a platform's records are held to on `day` (session_check.registry_pin): the
    Mac's and the iPhones' arms.llama.cpp block when it applies, else arms.llama.cpp.tag (Android: the
    pins file) from the lock's since day and previous.tag before it."""
    block = (LLAMA_ARM.get(platform) or {}) if platform in ("mac", "ios") else {}
    if block.get("tag") and applies(block, day):
        return block["tag"], f"arms.llama.cpp.{platform}.tag"
    prev = (LLAMA_ARM.get("previous") or {}).get("tag")
    if prev and not applies(LLAMA_ARM, day):
        return prev, "arms.llama.cpp.previous.tag"
    if platform == "android":
        return PINS.get("llama.cpp"), "android_pins.llama.cpp"
    return LLAMA_ARM.get("tag"), "arms.llama.cpp.tag"


# the generic cases' llama.cpp cell is a Mac cell: it stamps the Mac's llama.cpp pin on the 2099 dirs
LLAMA = llama_pin_of("mac")[0]


def mlx_pin_of(platform, day=None):
    """(mlx-swift-lm pin, where) a platform's MLX records are held to on `day` (session_check.registry_pin):
    the Mac's and the iPhones' arms.mlx-swift-lm.mac / .ios revision from that block's since day, else
    arms.mlx-swift-lm.revision. The iPhones' block can carry a placeholder since that no sitting reaches
    (it becomes the install day of the app it names), so an iPhone dir passes its own day (ios_mlx)."""
    block = (MLX_ARM.get(platform) or {}) if platform in ("mac", "ios") else {}
    if block.get("tag") and block.get("revision") and applies(block, day):
        return block["revision"], f"arms.mlx-swift-lm.{platform}.revision"
    return MLX, "arms.mlx-swift-lm.revision"


# a Mac dir's MLX cell stamps the Mac's MLX pin of the dir's day (its name's date; the 2099 dirs: every
# since day past)
MLX_MAC = mlx_pin_of("mac")[0]


def mac_mlx(name):
    return mlx_pin_of("mac", day_of(os.path.basename(name)[:10]))[0]


def ios_mlx(name):
    """The MLX pin an iPhone dir's cell stamps: the iPhones' pin of the dir's day (its name's date)."""
    return mlx_pin_of("ios", day_of(os.path.basename(name)[:10]))[0]


def newest(day=None):
    """The newest LiteRT-LM release a platform's pin names on `day` (session_check.newest_litert, what
    pin-drift compares with): default_tag, each platform block from its since day (the android block
    at the higher of its tag and the pins file's), the pins file itself when the lock has no android
    block."""
    tags = [LITERT_APPLE]
    for k in ("mac", "ios", "android"):
        b = LITERT.get(k)
        if not isinstance(b, dict):
            continue
        t = b.get("tag") or (b.get("tag_built") if k == "android" else None)
        if k == "android" and release(PINS.get("litert-lm")) and release(PINS["litert-lm"]) > (release(t) or ()):
            t = PINS["litert-lm"]
        if release(t) and applies(b, day):
            tags.append(t)
    if not isinstance(LITERT.get("android"), dict):
        tags.append(PINS.get("litert-lm"))
    return max((t for t in tags if release(t)), key=release, default=None)


# the LiteRT-LM pins (default_tag, the lock's platform blocks with their since days, the Android pins
# file) and the newest release among them: what pin-drift reads for the 2099 dirs below, every since past
PIN_BLOCKS = [(b.get("tag") or b.get("tag_built"), b.get("since")) for k, b in LITERT.items()
              if k in ("mac", "android", "ios") and isinstance(b, dict)]
IOS_BLOCK = LITERT.get("ios") or {}
NEWEST = newest()
# a stamp older than NEWEST: the iPhones' default_tag while a platform's pin is ahead of it
OLD = LITERT_APPLE if release(LITERT_APPLE) < release(NEWEST) else "v0.0.1"


def leader():
    """(platform, day, pin, why) of LEADER, where the LiteRT-LM-only cases run: the first of the Mac,
    the iPhones and the Android lab unit whose LiteRT-LM pin is the newest release on the 2099 dirs;
    when none is (default_tag ahead of every platform: an Apple pin bump before the rebuilds), the
    day before the first since day, when the Apple platforms read default_tag. Platform None when
    neither finds one."""
    def pins(day):
        return ", ".join(f"{name} {pin_of(p, day)[0]}" for p, name in
                         (("mac", "Mac"), ("ios", "iPhone"), ("android", "Android")))

    first = min((d for d in (day_of(s) for _, s in PIN_BLOCKS) if d), default=None)
    for day in [None] + ([first - datetime.timedelta(days=1)] if first else []):
        top = newest(day)
        for plat in ("mac", "ios", "android"):
            pin, where = pin_of(plat, day)
            if release(pin) and release(pin) == release(top):
                when = "the 2099 dirs" if day is None else (
                    f"{day} (on the 2099 dirs no platform's pin is the newest release, {NEWEST})")
                return plat, day, pin, (f"{plat}: its pin {where} {pin} is the newest LiteRT-LM release a "
                                        f"platform's pin names on {when}; {pins(day)}, default_tag {LITERT_APPLE}")
    return None, None, None, (f"none: no platform's LiteRT-LM pin is the newest release {NEWEST}, on the "
                              f"2099 dirs ({pins(None)}, default_tag {LITERT_APPLE}) or the day before the "
                              f"first since day")


LEADER_PLATFORM, LEADER_DAY, LEADER_TAG, LEADER_WHY = leader()
# the lab unit's LiteRT-LM arm: the GPU arm, held to the Android pin, while that pin is the newest
# release; else the NPU side build (registry_pin: its own tag), which neither pin rule reads
DDP_ARM = "litert-lm-gpu" if release(PINS.get("litert-lm")) == release(NEWEST) else "litert-lm-npu"
DDP_WHY = (f"{DDP_ARM}: android_pins.litert-lm {PINS.get('litert-lm')} is the newest release" if DDP_ARM == "litert-lm-gpu"
           else f"{DDP_ARM}, the side build: android_pins.litert-lm {PINS.get('litert-lm')} is behind the newest "
                f"{NEWEST}, so a GPU cell FAILs pin-drift")
IOS_DEVICE = {"modelIdentifier": "iPhone18,2", "systemName": "iOS", "buildConfiguration": "Release"}
ON_TASK = ("On-device AI means the model runs on your phone itself instead of a cloud server, so it "
           "works offline, answers quickly and keeps your private data local on the device. Nothing you type has to leave it.")
OFF_TASK = ("Sure! Here is a short story about a dragon who learns to bake bread in a small village "
            "near the mountains, and the baker who teaches him patience and kindness every morning. In spring they open a shop.")
# what the screen's note says of a cell whose four runs all repeat themselves or are off the question
STANDS = "4 of 4 runs; the number stands with the reason beside it, in no order"
# the pin rules: a case expects one only when it is the case's subject (clean's pin=True)
PIN_RULES = {"engine-stamp", "pin-drift"}

_fails = []
GPU_DYNAMIC_LINE = "INFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered."
GPU_STATIC_LINE = "INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered."


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def now(minutes=0):
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def mac_record(runtime, model, engine, task="short-chat", sample=ON_TASK, prompt=19, cold=False,
               minutes=0, **extra):
    rec = {"schemaVersion": 1, "id": str(uuid.uuid4()), "runtime": runtime, "engineVersion": engine,
           "model": {"id": model, "quantization": "4bit"}, "task": task, "timestamp": now(minutes),
           "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS", "buildConfiguration": "Release"},
           "parameters": {"maxTokens": 128},
           "metrics": {"decodeTokensPerSecond": 50.0, "promptTokenCount": prompt,
                       "generatedTokenCount": 128, "coldRun": cold, "initialThermalState": "nominal"},
           "outputSample": sample}
    rec.update(extra)
    return rec


def ddp_record(i, runtime, engine, model="litert-community/Qwen3-1.7B", task="short-chat", prompt=19,
               log=None):
    """Run i of a lab unit's cell: cold, its CPU clocks capped from the start, the model hashed on the
    phone, no reply stored in the record (`log`, the engine log, carries a short-chat reply)."""
    rec = {"schemaVersion": 1, "id": str(uuid.uuid4()), "runtime": runtime, "engineVersion": engine,
           "model": {"id": model}, "task": task, "timestamp": now(i),
           "device": {"modelIdentifier": "SM-S942U1", "systemName": "Android",
                      "ddp": {"deviceId": "m1q-36", "serialSha256": hashlib.sha256(b"FAKEUNIT1").hexdigest()}},
           "parameters": {"maxTokens": 128},
           "metrics": {"decodeTokensPerSecond": 20.0, "promptTokenCount": prompt, "generatedTokenCount": 24,
                       "coldRun": True, "firstEver": i == 0},
           "conditions": {"protocolFlags": ["cpu-capped", "cpu-capped-at-start"],
                          "ddp": {"sessionId": "session-fake0001", "deviceId": "m1q-36"}},
           "provenance": {"modelShaSource": "device"}}
    if runtime == "litert-lm-gpu":
        # as android/ddp/record.py writes a GPU run on Google's prebuilt accelerator
        rec["conditions"].update(gpuAccelerator="prebuilt-dynamic", gpuAcceleratorLine=GPU_DYNAMIC_LINE)
    if log:
        rec["provenance"]["rawLog"] = log
    return rec


def leader_record(i, model="litert-community/Qwen3-1.7B", task="short-chat", prompt=19):
    """Run i of a LiteRT-LM cell on LEADER, stamping its pin: a Mac or an iPhone record (litert-lm), or
    a lab unit's (litert-lm-gpu)."""
    if LEADER_PLATFORM == "android":
        return ddp_record(i, "litert-lm-gpu", LEADER_TAG, model, task, prompt)
    rec = mac_record("litert-lm", model, LEADER_TAG, task=task, prompt=prompt, cold=(i == 0), minutes=i)
    if LEADER_PLATFORM == "ios":
        rec["device"] = dict(IOS_DEVICE)
    return rec


CELL_FILES = {}     # dir -> the names of its record files
# what a pass at another context among the passes of one launch is held for besides: a launch cannot change its context, so
# that pass reads as a launch of its own, without a first pass and beside the other
MIXED = {"first-pass-counts", "launches-overlap"}


def write_jsonl(d, name, records):
    # a Mac or an iPhone runs one cell after the other: ten minutes for each file, in the order they were first written
    files = CELL_FILES.setdefault(d, [])
    if name not in files:
        files.append(name)
    late = datetime.timedelta(minutes=10 * files.index(name))
    records = [dict(r, timestamp=(datetime.datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")) + late).strftime("%Y-%m-%dT%H:%M:%SZ"))
               if late and r["device"].get("systemName") in ("macOS", "iOS") else r for r in records]
    with open(os.path.join(d, name), "w") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in records))


def jsonl_of(records):
    """The .jsonl a cell's records go in, named as the Mac runner names it: <arm>_<model>_<task>, every
    '/' and '.' an '_' (llama_cpp_unsloth_Qwen3-1_7B-GGUF_Q4_K_M_short-chat.jsonl)."""
    r = records[0]
    return re.sub(r"[/.]", "_", f"{r['runtime']}_{r['model']['id']}_{r['task']}") + ".jsonl"


def cell(runtime, model, engine, n=4, **kw):
    return [mac_record(runtime, model, engine, cold=(i == 0), minutes=i, **kw) for i in range(n)]


def session(d, phase, anchor_phase=None, **over):
    s = {"schema": "dashboard-job-session.v1", "job": "dashboard-v1", "phase": phase,
         "campaign": f"results/raw/{os.path.basename(d)}", "device_key": "m4max",
         "device_identifier": IOS_DEVICE["modelIdentifier"] if d.endswith("-ios") else "Mac16,9", "platform": "mac", "attempt": 1,
         "started": now().replace("T", " ")[:19], "ended": now(60).replace("T", " ")[:19], "admitted": True,
         "verdict": "ADMITTED" if phase == "anchor" else "COMPLETED",
         "reason": "anchor nominal, first session on this device", "runner_exit": 0,
         "anchor": {"regime": "warm", "anchors": [{"cell": "mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat",
                                                   "primary": True, "median": 50.0, "n": 3,
                                                   "reference": None}]}}
    if phase == "payload":
        s.update(anchor_phase=f"results/raw/{anchor_phase}", cells_expected=2, cells_with_records=2)
    s.update(over)
    with open(os.path.join(d, "SESSION.json"), "w") as fh:
        json.dump(s, fh, indent=1)


def campaign(raw, name):
    d = os.path.join(raw, name)
    os.makedirs(d)
    return d


def anchor_dir(raw, name):
    d = campaign(raw, name)
    session(d, "anchor")
    write_jsonl(d, "mlx-swift_mlx-community_Qwen3-0_6B-4bit_short-chat.jsonl",
                cell("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", mac_mlx(name)))
    return d


def payload_dir(raw, name, anchor, records=None, **over):
    """A Mac payload: the MLX cell and `records`, by default a llama.cpp cell (it reads no LiteRT-LM pin)."""
    d = campaign(raw, name)
    session(d, "payload", anchor, **over)
    write_jsonl(d, "mlx-swift_mlx-community_Qwen3-0_6B-4bit_short-chat.jsonl",
                cell("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", mac_mlx(name)))
    records = records or cell("llama.cpp", LLAMA_MODEL, LLAMA)
    write_jsonl(d, jsonl_of(records), records)
    return d


GEMMA = "litert-community/gemma-4-E2B-it-litert-lm"
TASK_1K = "long-context-1024-gen256"


def ios_anchor(raw, name):
    d = campaign(raw, name)
    session(d, "anchor")
    write_jsonl(d, "mlx-swift_mlx-community_Qwen3-0_6B-4bit_short-chat.jsonl",
                [dict(r, device=dict(IOS_DEVICE)) for r in cell("mlx-swift", "mlx-community/Qwen3-0.6B-4bit",
                                                                 ios_mlx(name))])
    return d


def ios_payload(raw, name, anchor, engine):
    """An iPhone sitting's payload: the MLX cell and a LiteRT-LM cell stamping `engine`."""
    d = campaign(raw, name)
    session(d, "payload", os.path.basename(anchor))
    for rt, model, eng in (("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", ios_mlx(name)),
                           ("litert-lm", "litert-community/Qwen3-1.7B", engine)):
        write_jsonl(d, f"{rt}_{model.replace('/', '_')}_short-chat.jsonl",
                    [dict(r, device=dict(IOS_DEVICE)) for r in cell(rt, model, eng)])
    return d


def headline(rec, ctx=2048, gen=256):
    """A run as a headline cell's: a 256-token budget, `gen` tokens generated and the context forced to
    `ctx` (none when ctx is None) where its runner writes it: Android's conditions.contextTokens, the
    Apple runners' metrics.contextTokensConfigured (build_summary.context_tokens_of)."""
    rec["parameters"] = dict(rec["parameters"], maxTokens=256)
    rec["metrics"]["generatedTokenCount"] = gen
    if ctx is not None and rec["device"]["systemName"] == "Android":
        rec["conditions"]["contextTokens"] = ctx
    elif ctx is not None:
        rec["metrics"]["contextTokensConfigured"] = ctx
    return rec


def protocol_record(runtime, model, engine, i, task="native-benchmark-1024x256", ctx=2048, prompt=1024, gen=256):
    """A Mac record of a headline cell (headline)."""
    return headline(mac_record(runtime, model, engine, task=task, prompt=prompt, cold=(i == 0), minutes=i), ctx, gen)


def ddp_unit(raw, name, reply=ON_TASK, cells=None):
    """A lab unit's job sitting (dashboard_job.py ddp_sitting): three DDP_ARM short-chat runs over one
    engine log whose reply is `reply` (or `cells`, lists of ddp_record runs), a run logcat, the job's
    SESSION.json."""
    unit = campaign(raw, name)
    app = os.path.join(unit, "app-path-android")
    os.makedirs(app)
    if cells is None:
        log_name = f"{DDP_ARM}_litert-community_Qwen3-1.7B_short-chat_2099-07-01T00-00-00_run1.log"
        with open(os.path.join(app, log_name), "w") as fh:
            fh.write("===ENGINE_OUTPUT===\ninput_prompt: What does on-device AI mean?\n" + reply
                     + "\nBenchmarkInfo:\n  Prefill Turn 1: Processed 19 tokens\n")
        cells = [[ddp_record(i, DDP_ARM, PINS["litert-lm"], log=log_name) for i in range(3)]]
    for i, rec in enumerate(r for c in cells for r in c):
        with open(os.path.join(app, f"run{i + 1}.json"), "w") as fh:
            json.dump(rec, fh)
    with open(os.path.join(app, "SKIPPED.txt"), "w") as fh:
        fh.write("CELL_SKIP litert-lm-cpu litert-community/Qwen3-0.6B short-chat exclude-on=s26 reason=x\n")
    os.makedirs(os.path.join(unit, "ddp", "session-fake0001", "j01"))
    with open(os.path.join(unit, "ddp", "session-fake0001", "j01", "run1_logcat.txt"), "w") as fh:
        fh.write("01-01 00:00:00 I litert: engine loaded\n")
    with open(os.path.join(unit, "SESSION.json"), "w") as fh:
        json.dump({"schema": "dashboard-job-session.v1", "job": "dashboard-v1", "phase": "payload",
                   "campaign": f"results/raw/{os.path.basename(unit)}", "device_key": "s26-ddp",
                   "device_identifier": "SM-S942U1 (DDP m1q-36)", "platform": "ddp", "attempt": 1,
                   "started": "2099-07-01 02:00:00", "ended": "2099-07-01 03:00:00", "admitted": True,
                   "verdict": "COMPLETED", "reason": "ddp lab unit: no session anchor; each run carries its "
                   "cap marks and the text check", "anchor": None, "runner_exit": 0,
                   "cells_expected": len(cells), "cells_with_records": len(cells),
                   "ddp": {"id": "m1q-36", "sessions": ["session-fake0001"], "jobs": 1, "device_minutes": 9.5}},
                  fh, indent=1)
    return unit


def leader_sitting(raw, day, tag, cells):
    """A sitting on LEADER whose payload holds `cells` (lists of leader_record runs), dated `day` (or
    LEADER_DAY) and told from that day's other sittings by `tag`: a Mac or an iPhone anchor phase and
    payload (with the MLX cell), or a lab unit's job sitting (no anchor phase). (dirs, payload)."""
    day = LEADER_DAY.isoformat() if LEADER_DAY else day
    if LEADER_PLATFORM == "android":
        unit = ddp_unit(raw, f"{day}-dashboard-v1-s26-ddp-m1q-36-{tag}-android", cells=cells)
        return [unit], unit
    dev, token, anchor = {"mac": ("m4max", "mac", anchor_dir), "ios": ("iphone18pro", "ios", ios_anchor)}[LEADER_PLATFORM]
    a = anchor(raw, f"{day}-dashboard-v1-{dev}-{tag}-anchor-{token}")
    p = campaign(raw, f"{day}-dashboard-v1-{dev}-{tag}-{token}")
    session(p, "payload", os.path.basename(a))
    mlx = cell("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", ios_mlx(day) if LEADER_PLATFORM == "ios" else mac_mlx(day))
    for c in [[dict(r, device=dict(IOS_DEVICE)) for r in mlx] if LEADER_PLATFORM == "ios" else mlx] + cells:
        write_jsonl(p, jsonl_of(c), c)
    return [a, p], p


def screen_of(d):
    p = os.path.join(d, "text_screen.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


_warm = []      # the Python every run of the checker is a fork of, made at the first one


def run(dirs, *extra, history=None, allow=None, beside_registry=None, plain=False):
    """One run of the checker -> (exit code, {dir name: its result}, what it printed); `plain`: by a Python of its own."""
    out = tempfile.mktemp(suffix=".json")
    cmd = dirs + ["--json", out, "--user", "testuser", "-q", "--allow-list", allow or os.devnull]
    if history:
        cmd += ["--history", history]
    env = dict(os.environ)
    if beside_registry is not None:
        env["SESSION_CHECK_BESIDE_PINS"] = beside_registry
    if plain:
        p = subprocess.run([sys.executable, CHECK] + cmd + list(extra), capture_output=True, text=True, env=env)
    else:
        if not _warm:
            _warm.append(warm_python.Warm(CHECK, asked_once=ROOT))
        p = _warm[0].run(cmd + list(extra), env=env)
    res = json.load(open(out)) if os.path.exists(out) else {"dirs": []}
    if os.path.exists(out):
        os.remove(out)
    return p.returncode, {r["name"]: r for r in res["dirs"]}, p.stdout + p.stderr


def rules(r, live=True):
    return {f["rule"] for f in r["findings"] if not (live and f["allowed_by"])}


def clean(r, expected, pin=False):
    """Whether a dir's live rules are no more than the case `expected`, read before its verdict counts:
    a pin rule beyond them is a fixture reading a LiteRT-LM pin it should not, and a case that is not
    about the pin rules (pin False) never expects one."""
    if not r:
        return False
    extra = (rules(r) - set(expected)) | (set() if pin else set(expected) & PIN_RULES)
    if extra & PIN_RULES:
        print(f"  stray {r['name']}: {sorted(extra & PIN_RULES)} beyond what the case expects "
              f"(LEADER {LEADER_PLATFORM}, {LEADER_TAG}; the newest release {NEWEST})")
    return not extra


def gate_unit(raw, name, model, runs, accel="field-dynamic", sha="a" * 64, minutes=0, admitted=True,
              runtime="litert-lm-gpu", engine=PINS["litert-lm"], two_pass=False):
    """A lab unit's sitting for the gate: one short-chat cell of `model`, run 1 firstEver, prefill
    `runs` (one value a run), the model sha256 `sha`, timed `minutes` from now, one engine log whose
    accelerator line is set by `accel`: field-dynamic / field-static / field-unknown = the record names
    it (the log carries the matching line or none), log-static / log-dynamic = the record names nothing
    and its log carries the line (a record written before the field), no-log = neither field nor log.
    two_pass: the records are the second passes of launches that made two (same-state-rule)."""
    log = f"{runtime}_{model.replace('/', '_')}_short-chat_{name}_run1.log"
    line = {"field-dynamic": GPU_DYNAMIC_LINE, "field-static": GPU_STATIC_LINE, "log-static": GPU_STATIC_LINE,
            "log-dynamic": GPU_DYNAMIC_LINE}.get(accel)
    recs = []
    for i, v in enumerate(runs):
        r = ddp_record(i, runtime, engine, model=model, log=None if accel == "no-log" else log)
        r["timestamp"] = now(minutes + i)
        r["model"].update(sha256=sha, file=model.split("/")[-1] + ".litertlm")
        r["metrics"]["promptTokensPerSecond"] = v
        if two_pass:
            r["conditions"].update(countedPass=2, iterationIndex=2, launchFirstEver=bool(r["metrics"].get("firstEver")))
            r["metrics"].update(coldRun=False, firstEver=False)
        r["conditions"].pop("gpuAccelerator", None)
        r["conditions"].pop("gpuAcceleratorLine", None)
        if accel.startswith("field-") and runtime == "litert-lm-gpu":
            r["conditions"].update(gpuAccelerator=accel[len("field-"):].replace("dynamic", "prebuilt-dynamic")
                                   .replace("static", "static-source"),
                                   gpuAcceleratorLine=line)
        recs.append(r)
    unit = ddp_unit(raw, name, cells=[recs])
    if accel != "no-log":
        with open(os.path.join(unit, "app-path-android", log), "w") as fh:
            fh.write("===ENGINE_OUTPUT===\n" + (line + "\n" if line else "")
                     + "input_prompt: What does on-device AI mean?\n" + ON_TASK
                     + "\nBenchmarkInfo:\n  Prefill Turn 1: Processed 19 tokens\n")
    if not admitted:
        sp = os.path.join(unit, "SESSION.json")
        doc = json.load(open(sp))
        doc.update(admitted=False, verdict="REFUSED", reason="anchor ratio out of the band")
        json.dump(doc, open(sp, "w"), indent=1)
    return unit


def marked(unit, flags, beside=False, file=None, phone=False, **conditions):
    """The unit with a flag on some of its runs ({run index: flag}); conditions go into every record. file: another
    model file. beside: the captures of a release beside the pin. phone: runs of the page's own Galaxy S26."""
    folder = os.path.join(unit, "app-path-android")
    for i, name in enumerate(sorted(f for f in os.listdir(folder) if f.endswith(".json"))):
        path = os.path.join(folder, name)
        with open(path) as fh:
            rec = json.load(fh)
        rec["conditions"].update(conditions)
        if i in flags:
            rec["conditions"]["protocolFlags"].append(flags[i])
        if file:
            rec["model"]["file"] = file
        if phone:
            del rec["device"]["ddp"]
            rec["device"]["modelIdentifier"] = "SM-S942Q"
        if beside:
            rec["engineVersion"] = "v99.0.0"
            os.remove(path)
            path = os.path.join(folder, f"{rec['runtime']}_{rec['model']['id'].replace('/', '_')}_short-chat__beside_{i}.json")
        with open(path, "w") as fh:
            json.dump(rec, fh)
    return unit


def check_mac_prefill(tmp):
    import session_check
    for arm, device, expected in (("litert-lm-npu", None, 1), ("litert-lm", None, 0), ("litert-lm-npu", IOS_DEVICE, 0)):
        rec = mac_record(arm, "fake/model", "0.21.0")
        if device:
            rec["device"] = device
        rec["model"]["sha256"] = "a" * 64
        rec["metrics"]["promptTokensPerSecond"] = 500
        check = session_check.Check(tmp, {"repos": {}, "screens": {}, "prefill_seen": []})
        with patch.object(check, "earlier_prefill", return_value=("previous", 1000, "0.20.1")):
            path = os.path.join(tmp, "run.json")
            row = session_check.device_row(path, rec, {}, campaign=f"results/raw/{check.name}")
            check.check_cell_prefill(arm, [(path, rec, session_check.as_csv_row(row))], now())
        ok(len(check.falls) == expected, f"{arm} on {rec['device']['systemName']}: only the separate Mac NPU runner records the fall")


def check_windows_prefill(tmp):
    import session_check
    sha = "a" * 64
    rec = mac_record("litert-lm-cpu", "fake/model", "v1", cold=True, device={"systemName": "Windows", "modelIdentifier": "PC"})
    rec["model"].update(sha256=sha, file="model.litertlm")
    rec["metrics"]["promptTokensPerSecond"] = 500
    path = os.path.join(tmp, "old.jsonl")
    with open(path, "w") as fh:
        for key in ("one", "two"):
            fh.write(json.dumps(dict(rec, id=key)) + "\n")
    row = session_check.as_csv_row(session_check.device_row(path, rec, {}, campaign="results/raw/current"))
    for source, column, expected in (("missing.jsonl", sha, 1), ("old.jsonl", "", 1), ("old.jsonl", "b" * 64, 0)):
        check = session_check.Check(os.path.join(tmp, "current"), {
            "repos": {}, "prefill_seen": [], "hist_cache": {}, "history": None,
            "sitting_of": lambda raw, name: name, "admission": lambda raw: {}})
        check.repo._history = [dict(row, campaign="results/raw/last-dashboard-v1-pc-windows", timestamp=now(-60),
                                    source=f"results/raw/{source}", model_sha256=column, prefill_tps="1000")]
        check.check_cell_prefill("chat", [(path, rec, row)], session_check.parse_time(now()))
        ok([fall["drop"] for fall in check.falls] == [50] * expected,
           f"Windows prefill with {source} and hash {column[:4] or 'from records'} gives {expected} fall(s)")
    text = '\n'.join(json.dumps({"id": key, "model": {"sha256": key * 64}}) for key in ("a", "b"))
    repo = session_check.Repo(tmp)
    with patch.object(session_check, "run", return_value=(0, text)):
        source = "old-from-git.jsonl"
        ok(repo.record_sha(source, tmp) is None, "different files in one log need a record key")
        ok(repo.summary_sha(dict(source=source, source_record="b"), tmp) == "b" * 64,
           "a record key selects the second hash from git")


def check_gpu_kernels(tmp):
    """gpu-kernels-builtin: llama.cpp's GPU cells, by the record's gpuKernelLibrary and the build's registry entry."""
    print("--- the kernels of llama.cpp's GPU rows")
    raw = os.path.join(tmp, "kernels", "results", "raw")
    os.makedirs(raw)
    pins = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))["llama.cpp"]
    brings = {b: "libadreno-opencl-kernels.so" in (e.get("so_files") or {}) for b, e in pins.items()}
    ok(brings["b13642-snapdragon"] and not brings["b13368-snapdragon"], "the registry: b13642's file for Snapdragon phones brings the library, b13368's does not")
    new, old, own = "b13642-snapdragon", "b13368-snapdragon", "src-0123456789ab-snapdragon"
    silent = "not known for 3 of 3 runs, the record does not say"
    cases = {  # build, the GPU the record names, gpuKernelLibrary of the three runs, runtime -> a finding, words of the note
        "loaded": (new, 840, ["loaded"] * 3, "llama.cpp-gpu", False, None),
        "missing": (new, 840, ["not loaded"] * 3, "llama.cpp-gpu", True, None),
        "one-run": (new, 850, ["loaded", "loaded", "not loaded"], "llama.cpp-gpu", True, None),
        "no-gpu-named": (new, None, ["not loaded"] * 3, "llama.cpp-gpu", True, None),
        "own-build": (own, 840, ["not loaded"] * 3, "llama.cpp-gpu", True, None),
        "older-build": (old, 840, ["not loaded"] * 3, "llama.cpp-gpu", False, "b13368-snapdragon comes without Qualcomm's library (3 runs; llama.cpp has it from b13400 on)"),
        "older-record": (new, 840, [None] * 3, "llama.cpp-gpu", False, silent),
        "older-both": (old, 840, [None] * 3, "llama.cpp-gpu", False, silent),
        "other-word": (new, 840, ["unknown"] * 3, "llama.cpp-gpu", False, silent),
        "mixed": (new, 840, [None, "not loaded", "loaded"], "llama.cpp-gpu", True, "not known for 1 of 3 runs"),
        # a run that a flag of its own leaves out is in no number, so it stops no sitting ("!": such a run)
        "one-left-out": (new, 840, ["loaded", "loaded", "not loaded!"], "llama.cpp-gpu", False, "1 of 3 runs without Qualcomm's library, which count in no number"),
        "all-left-out": (new, 840, ["not loaded!"] * 3, "llama.cpp-gpu", False, "3 of 3 runs without Qualcomm's library, which count in no number"),
        "one-counts": (new, 840, ["not loaded!", "loaded", "not loaded"], "llama.cpp-gpu", True, "1 of 3 runs without Qualcomm's library"),
        "other-gpu": (new, 830, ["not loaded"] * 3, "llama.cpp-gpu", False, None),
        "npu": (new, 840, ["not loaded"] * 3, "llama.cpp-npu", False, None),
    }
    units = {}
    for k, (build, gpu, values, runtime, *_) in cases.items():
        recs = [ddp_record(i, runtime, build, model=f"fake/{k}") for i in range(3)]
        for r, value in zip(recs, values):
            r["conditions"].update({"engineBuild": build}, **({"backendRegistered": [f"ggml_opencl: device: 'QUALCOMM Adreno(TM) {gpu} (OpenCL 3.0)'"]} if gpu else {}),
                                   **({"gpuKernelLibrary": value.rstrip("!")} if value else {}))
            if value and value.endswith("!"):
                r["conditions"]["protocolFlags"] = [*r["conditions"]["protocolFlags"], "backend-not-registered"]
        units[k] = ddp_unit(raw, f"2099-08-01-dashboard-v1-s26-ddp-m1q-36-{k}-android", cells=[recs])
    _, res, _ = run(list(units.values()))
    for k, (*_, finds, words) in cases.items():
        r = res[os.path.basename(units[k])]
        found = [f for f in r["findings"] if f["rule"] == "gpu-kernels-builtin"]
        notes = [n for n in r["notes"] if n.startswith("GPU kernels: ")]
        ok(len(found) == finds and all(f["severity"] == "FAIL" for f in found) and len(notes) == bool(words) and all(words in n for n in notes),
           f"{k}: {'a FAIL' if finds else 'no finding'}{', a note' if words else ''} ({[f['detail'] for f in found] + notes})")
    ok(all("without" not in n for n in res[os.path.basename(units["older-both"])]["notes"]), "a record without the field is not known, also on a build without the library")
    detail = next(f["detail"] for f in res[os.path.basename(units["one-run"])]["findings"] if f["rule"] == "gpu-kernels-builtin")
    ok(detail.endswith(": 1 of 3 GPU runs on built-in x1 (gpuKernelLibrary: not loaded); only Qualcomm's library counts"), f"the finding has the words of LiteRT-LM's ({detail})")


def check_gpu_gate(tmp):
    """2026-11-03: gpu-accelerator-static and prefill-drop on lab-unit sittings of their own temp
    results/raw, the committed history a csv of build_summary.device_row rows of the earlier sittings."""
    print("--- the GPU accelerator gate and the prefill line")
    raw = os.path.join(tmp, "gate", "results", "raw")
    os.makedirs(raw)
    day = "2099-08-0"
    # gpu-accelerator-static: the field, or the raw log of a record written before it
    g = {k: gate_unit(raw, f"{day}1-dashboard-v1-s26-ddp-m1q-36-g{k}-android", f"fake/g{k}", [900, 1000, 1000], accel=a)
         for k, a in (("1", "field-dynamic"), ("2", "field-static"), ("3", "field-unknown"), ("4", "log-static"),
                      ("5", "log-dynamic"), ("6", "no-log"))}
    gcpu = gate_unit(raw, f"{day}1-dashboard-v1-s26-ddp-m1q-36-gcpu-android", "fake/gcpu", [900, 1000, 1000],
                     accel="log-static", runtime="litert-lm-cpu")
    # prefill-drop: history sittings two hours before the checked ones, each case its own model id
    hist_units = [
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp1-android", "fake/p1", [500, 1000, 1000], minutes=-120, engine="v0.1.0"),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp2-android", "fake/p2", [500, 1000, 1000], minutes=-120),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp3-android", "fake/p3", [500, 1000, 1000], minutes=-120),
        # p5: an admitted sitting at 1000, then a refused one at 2000 (never the line's reference)
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp5a-android", "fake/p5", [500, 1000, 1000], minutes=-180),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp5b-android", "fake/p5", [500, 2000, 2000], minutes=-120,
                  admitted=False),
        # p6: an older admitted sitting at 2000, a newer one at 1000 (the newer is the reference)
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp6a-android", "fake/p6", [500, 2000, 2000], minutes=-180),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp6b-android", "fake/p6", [500, 1000, 1000], minutes=-120),
        # p7: a sitting after the checked one at 2000 (never a reference), one before at 1000
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp7a-android", "fake/p7", [500, 1000, 1000], minutes=-120),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp7b-android", "fake/p7", [500, 2000, 2000], minutes=120),
        # p8: exactly on the line
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp8-android", "fake/p8", [500, 1000, 1000], minutes=-120),
        # p9: a static GPU sitting that falls: both findings
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp9-android", "fake/p9", [500, 1000, 1000], minutes=-120),
        # p10: p1's history and fall on a llama.cpp cell (an anchor's arm): not read
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp10-android", "fake/p10", [500, 1000, 1000], minutes=-120,
                  accel="log-dynamic", runtime="llama.cpp"),
        # p11, p12: a firstEver run that would move the cell's median if it pooled, up and down
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp11-android", "fake/p11", [500, 1000, 1000], minutes=-120),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp12-android", "fake/p12", [500, 1000, 1000], minutes=-120),
        # p13, p14: a sitting of first passes, and one of second passes
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp13-android", "fake/p13", [500, 1000, 1000], minutes=-120),
        gate_unit(raw, f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp14-android", "fake/p14", [500, 1000, 1000], minutes=-120,
                  two_pass=True),
    ]
    p = {"1": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p1-android", "fake/p1", [400, 700, 700]),
         "2": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p2-android", "fake/p2", [400, 800, 800]),
         "3": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p3-android", "fake/p3", [400, 700, 700], sha="b" * 64),
         "5": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p5-android", "fake/p5", [400, 800, 800]),
         "6": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p6-android", "fake/p6", [400, 800, 800]),
         "7": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p7-android", "fake/p7", [400, 800, 800]),
         "8": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p8-android", "fake/p8", [400, 750, 750]),
         "9": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p9-android", "fake/p9", [400, 600, 600],
                        accel="field-static"),
         "10": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p10-android", "fake/p10", [400, 700, 700],
                         accel="log-dynamic", runtime="llama.cpp"),
         "11": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p11-android", "fake/p11", [2000, 500, 900]),
         "12": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p12-android", "fake/p12", [100, 700, 900]),
         "13": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p13-android", "fake/p13", [400, 700, 700], two_pass=True),
         "14": gate_unit(raw, f"{day}3-dashboard-v1-s26-ddp-m1q-36-p14-android", "fake/p14", [2000, 700, 700], two_pass=True)}
    # unknown-flag: rows with a number before (hu*) and what the checked sitting's runs carry; run 1 is firstEver
    unit = lambda d, k, **kw: gate_unit(raw, f"{day}{d}-dashboard-v1-s26-ddp-m1q-36-{k}-android", f"fake/{k.strip('hab')}",
                                        [1000, 1000, 1000], **kw)
    hist_units += [unit(2, f"hu{n}", minutes=-120) for n in (1, 2, 4, 5, 7, 10, 12, 13, 14, 15, 16)]
    hist_units += [unit(2, "hu11", minutes=-120, admitted=False), unit(4, "hu12b", minutes=120)]
    hist_units += [marked(unit(2, k, minutes=minutes), {}, **over) for k, minutes, over in (
        ("hu6a", -180, {}), ("hu8a", -180, {"contextTokens": 2048}), ("hu8b", -120, {"contextTokens": 4096}),
        ("hu9", -120, {"contextTokens": 4096}))]
    hist_units.append(marked(unit(2, "hu6b", minutes=-120), {1: "engine-timeout", 2: "engine-timeout"}))
    melted = {1: "engine-melted", 2: "engine-melted"}
    lost = {n: marked(unit(3, f"u{n}"), flags, **over) for n, flags, over in (
        (1, melted, {}), (2, {1: "engine-melted"}, {}), (3, melted, {}), (4, {1: "engine-timeout", 2: "engine-timeout"}, {}),
        (5, {1: "engine-melted", 2: "engine-timeout"}, {}), (6, melted, {}), (7, melted, {"file": "new.litertlm"}),
        (8, melted, {"contextTokens": 8192}), (9, melted, {}), (10, melted, {"beside": True}),
        (11, melted, {}), (12, melted, {}), (13, melted, {}))}
    hist_units.append(lost[13])     # checked again after its commit: its own rows are in the summary
    # posted together with another dir of the night, whose runs are good (15) or refused (16)
    more = [unit(3, "u15b", minutes=60), unit(3, "u16b", minutes=60, admitted=False)]
    lost.update({n: marked(unit(3, f"u{n}"), melted) for n in (15, 16, 17, 19)})
    # a lab unit's GPU runs go into the row of the phone it stands in for (17), its CPU runs into none (18)
    hist_units.append(marked(unit(2, "hu17", minutes=-120), {}, phone=True))
    hist_units.append(unit(2, "hu18", minutes=-120, runtime="litert-lm-cpu"))
    lost[18] = marked(unit(3, "u18", runtime="litert-lm-cpu"), melted)
    # the page reads no campaign run by hand
    hist_units.append(gate_unit(raw, f"{day}2-by-hand-s26-ddp-m1q-36-hu19-android", "fake/u19", [1000] * 3, minutes=-120))
    # both flags on both runs: a harmless unknown one would change nothing
    lost[14] = marked(marked(unit(3, "u14"), melted), {1: "engine-timeout", 2: "engine-timeout"})
    hist = os.path.join(tmp, "gate-history.csv")
    rows = []
    for u in hist_units:
        name = os.path.basename(u)
        for f in sorted(os.listdir(os.path.join(u, "app-path-android"))):
            if f.endswith(".json"):
                path = os.path.join(u, "app-path-android", f)
                row = build_summary.device_row(path, json.load(open(path)), {}, campaign=f"results/raw/{name}")
                rows.append(dict(row, source=f"results/raw/{name}/app-path-android/{f}"))
    with open(hist, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    # one record of a sitting carries a flag scripts/run_flags.py does not know, another a known one
    flagged = gate_unit(raw, f"{day}1-dashboard-v1-s26-ddp-m1q-36-gflag-android", "fake/gflag", [900, 1000, 1000],
                        accel="field-dynamic")
    folder = os.path.join(flagged, "app-path-android")
    for f, flag in zip(sorted(f for f in os.listdir(folder) if f.endswith(".json")), ("engine-melted", "engine-timeout")):
        with open(os.path.join(folder, f)) as fh:
            rec = json.load(fh)
        rec["conditions"]["protocolFlags"] = [flag]
        with open(os.path.join(folder, f), "w") as fh:
            json.dump(rec, fh)
    checked = list(g.values()) + [gcpu, flagged] + list(p.values()) + list(lost.values()) + more
    rc, res, out = run(checked, history=hist)
    got = {n: rules(r) for n, r in res.items()}
    r = res[os.path.basename(flagged)]
    unknown = r["unknown_flags"]
    ok(len(unknown) == 1 and "'engine-melted'" in unknown[0] and f"({r['name']}/app-path-android/" in unknown[0]
       and set(unknown) <= set(r["notes"]) and any("engine-timeout x1" in n for n in r["notes"])
       and not any("melted" in f["detail"] for f in r["findings"]),
       f"a flag no reader knows is a note that names its record, not a finding, and so is a known one ({unknown})")
    held = {n: [f for f in res[os.path.basename(d)]["findings"] if f["rule"] == "unknown-flag"] for n, d in lost.items()}
    ok(len(held[1]) == 1 and held[1][0]["severity"] == "HOLD" and res[os.path.basename(lost[1])]["verdict"] != "PASS"
       and held[1][0]["detail"] == "litert-lm-gpu fake/u1 short-chat on SM-S942Q, u1.litertlm: the row has "
                                   "20.00 tok/s and would have no number, only because scripts/run_flags.py does not know "
                                   "'engine-melted'",
       f"an unknown flag on every run of a row that had a number: a HOLD ({held[1][0]['detail'] if held[1] else None})")
    ok(all(len(held[n]) == 1 for n in (5, 9, 13, 16, 17)),
       "so too when the other run timed out, when only the recorded context moved, when the sitting is checked again after "
       f"its commit, when the night's other dir was refused, and for a phone's number a lab unit's runs replace ({[n for n in held if held[n]]})")
    ok(not any(held[n] for n in (2, 3, 4, 6, 7, 8, 10, 11, 12, 14, 15, 18, 19)) and len(res[os.path.basename(lost[2])]["unknown_flags"]) == 1,
       "no HOLD: a good run is left, in this dir or in another of the night; the page had no number (a first sitting, a last one that timed out, a refused one, "
       f"a newer sitting has the number, another file, another rung of a ladder, a lab unit's CPU arm, a campaign run by hand, a beside release), or a known flag empties it alone ({[n for n in held if held[n]]})")
    find = lambda d, rule: [f for f in res[os.path.basename(d)]["findings"] if f["rule"] == rule]
    acc = lambda d: "gpu-accelerator-static" in got.get(os.path.basename(d), set())
    ok(not acc(g["1"]) and not acc(g["5"]),
       "gpuAccelerator prebuilt-dynamic in the record, or (no field) the log's Dynamically loaded line: no "
       "gpu-accelerator-static")
    ok(all(acc(g[k]) for k in ("2", "3", "4", "6")),
       "static-source or unknown in the record, the log's Statically linked line, no field and no log: "
       f"gpu-accelerator-static ({ {k: sorted(got.get(os.path.basename(g[k]), set())) for k in ('2', '3', '4', '6')} })")
    f2, f4, f6 = (find(g[k], "gpu-accelerator-static") for k in ("2", "4", "6"))
    ok(f2 and f2[0]["severity"] == "FAIL" and "3 of 3 GPU runs on static-source x3" in f2[0]["detail"]
       and GPU_STATIC_LINE in f2[0]["detail"] and res[os.path.basename(g["2"])]["verdict"] == "FAIL",
       f"the finding is a FAIL naming the runs and the line ({f2[0]['detail'] if f2 else None})")
    ok(f4 and "3 records read from their raw log" in f4[0]["detail"] and GPU_STATIC_LINE in f4[0]["detail"],
       f"a record without the field is read from its raw log ({f4[0]['detail'] if f4 else None})")
    ok(f6 and "unknown x3" in f6[0]["detail"] and "none in the log" in f6[0]["detail"],
       f"no field and no log: unknown, no line ({f6[0]['detail'] if f6 else None})")
    ok(not acc(gcpu), "a CPU arm's run with the Statically linked line: not read (GPU arms only)")
    drop = lambda d: "prefill-drop" in got.get(os.path.basename(d), set())
    fp1 = find(p["1"], "prefill-drop")
    ok(fp1 and fp1[0]["severity"] == "HOLD" and "prefill 700.0 tok/s, 30.0 % below 1000.0 in "
       f"{day}2-dashboard-v1-s26-ddp-m1q-36-hp1-android" in fp1[0]["detail"]
       and f": {PINS['litert-lm']} now, v0.1.0 then" in fp1[0]["detail"]
       and res[os.path.basename(p["1"])]["verdict"] in ("HOLD", "FAIL"),
       f"30 % below the previous admitted sitting on the same file (firstEver run out): prefill-drop, a HOLD "
       f"({fp1[0]['detail'] if fp1 else None})")
    noted = lambda d, text: any(text in n for n in res[os.path.basename(d)]["notes"])
    ref = lambda k, h, pct: noted(p[k], f"in {day}2-dashboard-v1-s26-ddp-m1q-36-{h}-android ({pct} %)")
    ok(not drop(p["2"]) and ref("2", "hp2", "-20.0"), "20 % below: compared (a note), no prefill-drop")
    ok(not drop(p["3"]) and noted(p["3"], "file bbbbbbbbbbbb: no earlier admitted sitting on this file, not compared"),
       "another model sha256 (a new file): not compared (a note), no prefill-drop")
    ok(not drop(p["5"]) and ref("5", "hp5a", "-20.0"),
       "a newer refused sitting at 2000 is no reference: compared with the admitted one (1000), no prefill-drop")
    ok(not drop(p["6"]) and ref("6", "hp6b", "-20.0"),
       "the newest earlier admitted sitting (1000) is the reference, not an older one (2000): no prefill-drop")
    ok(not drop(p["7"]) and ref("7", "hp7a", "-20.0"),
       "a sitting after the checked one is no reference: compared with the one before (1000), no prefill-drop")
    ok(not drop(p["8"]) and ref("8", "hp8", "-25.0"),
       "exactly 25 % below: on the line, no prefill-drop (the line is 'more than')")
    ok(drop(p["9"]) and acc(p["9"]), "a static GPU sitting 40 % below: both findings")
    ok(not drop(p["10"]) and not noted(p["10"], "prefill: llama.cpp"),
       "a llama.cpp cell 30 % below (p1's history and fall on an anchor's arm): not read (LiteRT-LM arms only)")
    ok(drop(p["11"]) and ref("11", "hp11", "-30.0"),
       "a fast firstEver run (2000) stays out of the pool as the summary keeps it out: the median of 500 and 900 "
       "is 30 % below, prefill-drop (pooled it would read 900, 10 % below)")
    ok(not drop(p["12"]) and ref("12", "hp12", "-20.0"),
       "a slow firstEver run (100) stays out of the pool: the median of 700 and 900 is 20 % below, no prefill-drop "
       "(pooled it would read 700, 30 % below, a false HOLD)")
    ok(not drop(p["13"]) and noted(p["13"], "no earlier admitted sitting on this file, not compared"),
       "a sitting of second passes after one of first passes: not compared (same-state-rule)")
    ok(drop(p["14"]) and ref("14", "hp14", "-30.0"),
       "second passes against second passes, the launch that built the caches out with both of its own: 30 % below, prefill-drop")
    # an allow-list line passes each finding, named by its commit and reason
    allow = os.path.join(tmp, "allow-gate.tsv")
    with open(allow, "w") as fh:
        fh.write(f"gpu-accelerator-static\t{os.path.basename(g['2'])}\tre:^litert-lm-gpu fake/g2 short-chat \t"
                 "0123abc\ta build whose GPU number counts for this case\n")
        fh.write(f"prefill-drop\t*-p1-android\tfake/p1\t0123abc\tthe fall is the cell's real speed for this case\n")
    rc, res2, out = run([g["2"], p["1"]], history=hist, allow=allow)
    a2 = [f for f in res2[os.path.basename(g["2"])]["findings"] if f["rule"] == "gpu-accelerator-static"]
    a1 = [f for f in res2[os.path.basename(p["1"])]["findings"] if f["rule"] == "prefill-drop"]
    ok(a2 and all(f["allowed_by"] and f["allowed_by"]["commit"] == "0123abc" for f in a2)
       and "gpu-accelerator-static" not in rules(res2[os.path.basename(g["2"])]),
       "an allow-list line excuses gpu-accelerator-static (listed, allowed_by its commit)")
    ok(a1 and all(f["allowed_by"] for f in a1) and "prefill-drop" not in rules(res2[os.path.basename(p["1"])]),
       "an allow-list line excuses prefill-drop")


# two releases of one cell side by side (check_release): both newer than every pin, so neither pin rule reads them
OLDER, NEWER, THIRD = "v98.1.0", "v98.2.0", "v98.3.0"


def turns_unit(raw, name, launches, model="fake/m", pinned=OLDER, minutes=0, arm="litert-lm-gpu", own=False, prompt=1024, device=None,
               started=None):
    """A sitting of one cell on one phone, a DDP unit or (`own`) an attached one, that began `minutes` from now. `launches`, in the
    order they ran: (release, prefill) and a dict of what is not as usual: wait (minutes since the launch before, 6), ever
    (firstEver), phone, model, clock (how far below its maximum, %, each cluster's ceiling stood at the start; without it no clock
    is recorded), accel (conditions.gpuAccelerator, None = not recorded), tokens (of its prompt), ttft (ms), text (its text
    check), log (its engine log). A release other than `pinned` goes into a beside capture, under run_cell.py's file name
    (capture_stem). `device`: SESSION.json's device_key, one of its own without it; `started`: what stands there instead of the time."""
    # a prompt with fewer tokens than a long one has words did not arrive (stored_reply.no_prompt)
    unit, task = ddp_unit(raw, name, cells=[]), "long-context-1024-gen256" if prompt > 512 else "short-chat"
    with open(os.path.join(unit, "SESSION.json"), "r+") as fh:
        session = dict(json.load(fh), device_key=device or f"s26-{name}",
                       started=str(datetime.datetime(2099, 7, 1, 2) + datetime.timedelta(minutes=minutes)) if started is None else started)
        fh.seek(0)
        json.dump(session, fh)
        fh.truncate()
    at = minutes
    for i, (tag, prefill, *rest) in enumerate(launches):
        opts = rest[0] if rest else {}
        at += opts.get("wait", 6)
        mid, tokens = opts.get("model", model), opts.get("tokens", prompt)
        r = ddp_record(i, arm, tag, model=mid, task=task, prompt=tokens)
        r["timestamp"] = now(at)
        r["model"].update(sha256="a" * 64, file=mid.split("/")[-1] + ".litertlm")
        r["metrics"].update(promptTokensPerSecond=prefill, firstEver=bool(opts.get("ever")),
                            firstTokenLatencyMS=opts.get("ttft", 1000 * (tokens or 0) / prefill))
        r["conditions"]["ddp"].update(executionId=opts.get("phone", "unit-1"), jobId="job-1", runIndex=i)
        r["conditions"].update(protocolFlags=[], textCheck={"status": opts.get("text", "PASS"), "flags": []})
        if opts.get("clock"):
            r["conditions"]["cpuMaxFreqMHz"] = {f"policy{p}": {"min": 4000, "start": 4000 * (1 - d / 100), "hw": 4000}
                                                for p, d in zip((0, 6), opts["clock"])}
        if "accel" in opts:
            r["conditions"]["gpuAccelerator"] = opts["accel"]
        if own:
            del r["device"]["ddp"], r["conditions"]["ddp"]
        stem = (f"{arm}_{mid.replace('/', '_')}_{task}" + ("" if tag == pinned else f"__beside{tag}")
                + f"_2099-07-01T00-00-{i:02d}_run1")
        if opts.get("log"):
            r["provenance"]["rawLog"] = stem + ".log"
            with open(os.path.join(unit, "app-path-android", stem + ".log"), "w") as fh:
                fh.write(opts["log"] + "\n")
        with open(os.path.join(unit, "app-path-android", stem + ".json"), "w") as fh:
            json.dump(r, fh)
    return unit


def check_release(tmp):
    """2026-12-23: a newer release that is slower than the older one in turns beside it is a note (release_slower); every
    other fall stays a prefill-drop. The earlier sittings read 1000 on OLDER. Each limit has a case just inside and one just outside."""
    import session_check
    print("--- a newer release beside the older one: its own speed, or the phone's")
    raw = os.path.join(tmp, "release", "results", "raw")
    os.makedirs(raw)
    o, n, t = (lambda v, tag=tag, **kw: (tag, v, kw) for tag in (OLDER, NEWER, THIRD))
    x = lambda **kw: (OLDER, 500, dict(kw, model="fake/other"))
    first = lambda v, **kw: n(v, ever=True, **kw)
    week = lambda k, launches, **kw: turns_unit(raw, f"2099-09-0{k}-dashboard-v1-s26-{'' if kw.get('own') else 'ddp-m1q-36-'}"
                                                f"{len(os.listdir(raw))}-android", launches, **kw)
    # the earlier sittings, days before (minutes back): one cell a model id, so that every case has its own history
    day = 24 * 60
    hist_units, cases = [], {}

    def case(key, launches, before=(o(1000), o(1000), o(1000)), back=-7 * day, **kw):
        if before:
            hist_units.append(week(1, before, model=f"fake/{key}", minutes=back,
                                   **{k: v for k, v in kw.items() if k in ("arm", "own", "prompt")}))
        cases[key] = week(2, launches, model=f"fake/{key}", **kw)

    turned = lambda a, b, **kw: [o(a[0], **kw), first(b[0], **kw), n(b[1], **kw), o(a[1], **kw), o(a[2], **kw), n(b[2], **kw)]
    flat = lambda a, b, **kw: turned((a,) * 3, (b,) * 3, **kw)
    only = lambda launches, tag, **more: [(g, v, dict(kw, **more) if g == tag else kw) for g, v, kw in launches]
    well, low = (1010, 990, 1000), (690, 680, 700)
    case("slower", turned(well, low))
    case("phone", turned((700, 690, 710), (480, 470, 490)))
    case("one-round-alike", [o(1000), n(600), n(610), o(1000), o(1000), n(985)])
    case("block", [o(1010), x(), o(990), x(), o(1000), n(690), n(680), n(700)])
    case("another-cell-between", [o(1010), x(), first(690), n(680), x(), o(990), o(1000), x(), n(700)])
    case("two-phones", [o(1010), first(690), n(680, phone="unit-2"), o(990), o(1000), n(700, phone="unit-2")])
    case("two-rounds", [o(1010), n(690), n(680), o(990)])
    case("one-counted", [o(1010), first(690), first(680), o(990), o(1000), n(700)])
    case("always-second", [o(1010), first(690), o(990), n(680), o(1000), n(700)])
    case("shared-partner", [first(690), o(1010), n(680), x(), o(1000), n(700), o(990)])
    case("in-no-number", [*turned(well, low), x(), n(100, text="FAIL")])
    case("no-older", [n(690), n(680), n(700)], pinned=NEWER)
    case("older-new-too", turned(well, low), before=[o(1000, tag="v98.0.0")] * 3)
    case("own-number-fell", turned(well, low), before=[o(1000), n(1000), n(1000), o(1000), o(1000), n(1000)])
    case("pinned-fell", turned((690, 680, 700), (1000, 990, 1010)))
    case("accelerator", only(turned(well, low), NEWER, accel="static-source"))
    case("accelerator-unknown", turned(well, low, accel=None))
    # just inside and just outside: a fall at all, each round, the older one's own number (held, and named in the note), the gap
    for key, launches in {
            "fall-in": flat(1000, 745), "fall-out": flat(1000, 755),
            "round-in": [o(1000), first(874), n(690), o(1000), o(1000), n(680)],
            "round-out": [o(1000), first(876), n(690), o(1000), o(1000), n(680)],
            "older-in": flat(901, 630), "older-out": flat(899, 630), "low-in": flat(949, 660), "low-out": flat(951, 660),
            "gap-in": [o(1010), first(690, wait=30), n(680), o(990, wait=30), o(1000), n(700, wait=30)],
            "gap-out": [o(1010), first(690, wait=31), n(680), o(990, wait=31), o(1000), n(700, wait=31)],
            "half-in": flat(1000, 505), "half-out": flat(1000, 495),
            "tokens-in": only(flat(1000, 690), NEWER, tokens=1034), "tokens-out": only(flat(1000, 690), NEWER, tokens=1035)}.items():
        case(key, launches)
    # half is asked of the line beside, not of last week's number
    case("half-beside", turned((1010, 990, 1000), (480, 470, 490)), before=[o(800)] * 3)
    case("half-last-week", flat(910, 480))
    # one cell of the newer release at less than half keeps its other cells' falls: in one dir, in another one of the same phone and
    # night, not on another phone and not in another night
    for key, where, late in (("night", "phone-1", 120), ("other-phone", "phone-2", 120), ("other-night", "phone-3", 12 * 60),
                             ("near-before", "phone-4", -719), ("near-after", "phone-5", 719), ("after-a-day", "phone-6", 160)):
        case(key, turned(well, low), device=where)
        case(f"{key}-half", flat(1000, 450), device="phone-9" if key == "other-phone" else where, minutes=late)
    # a session by day, ten hours before: the night after it is one night still
    case("day", flat(1000, 990), device="phone-6", minutes=-600)
    # a neighbour whose SESSION.json names no time is passed over
    for i, no_time in enumerate(("2099-07-01", "unknown", 20990701)):
        case(f"no-time-{i}", turned(well, low), device=f"phone-7{i}")
        case(f"no-time-{i}-half", flat(1000, 450), device=f"phone-7{i}", started=no_time)
        case(f"no-time-{i}-own", turned(well, low), device=f"phone-8{i}", started=no_time)
    # half of the fastest of two older ones; half of last week's number where no older one ran beside it
    case("half-of-two", [*flat(1000, 480), x(), *(o(880, tag="v98.0.0") for _ in range(3))])
    alone = [dict(model="fake/half-c"), dict(model="fake/half-d")]
    hist_units.append(week(1, [(OLDER, 1000, m) for m in alone for _ in range(3)], minutes=-7 * day))
    cases["half-alone"] = week(2, [(g, v, dict(kw, **alone[0])) for g, v, kw in turned(well, low)] + [(NEWER, 450, alone[1])] * 3)
    # a prompt too short for a speed: its first token, more than 10 ms later in each round
    case("short", turned(well, low), prompt=19)
    case("tokens-127", turned(well, low), prompt=127)
    case("tokens-128", turned(well, low), prompt=128)
    for key, ms in (("first-token-in", 211), ("first-token-out", 210)):
        case(key, only(only(turned(well, low), NEWER, ttft=ms), OLDER, ttft=200), prompt=19)
    one_late = only(only(turned(well, low), NEWER, ttft=250), OLDER, ttft=200)
    case("first-token-once", [(g, v, dict(kw, ttft=205) if i == 5 else kw) for i, (g, v, kw) in enumerate(one_late)], prompt=19)
    case("first-token-unknown", [(g, v, dict(kw, ttft=None) if i == 5 else kw) for i, (g, v, kw) in enumerate(one_late)], prompt=19)
    case("no-length", [(g, v, dict(kw, tokens=None) if i == 5 else kw) for i, (g, v, kw) in enumerate(turned(well, low))])
    case("accelerator-mixed", [(g, v, dict(kw, accel="static-source") if i in (3, 5) else kw) for i, (g, v, kw) in enumerate(turned(well, low))])
    # a phone's CPU: the pair's clocks at the start, both clusters (cl: the older launch's, the newer one's, a round each; the
    # newer one's first launch built the engine's cache)
    def clocks(key, cl, new=(690, 680, 700, 685), **kw):
        case(key, [launch for i, (c, v) in enumerate(zip(cl, new)) for launch in (
            (o(1000, clock=c[0]), n(v, clock=c[1], ever=i == 0)) if i % 2 == 0 else (n(v, clock=c[1]), o(1000, clock=c[0])))],
             arm="litert-lm-cpu", **kw)

    free, held_down = ((0, 0), (0, 0)), ((4, 10), (4, 10))
    clocks("lab-in", [held_down, held_down, ((4, 10), (4, 12))])
    clocks("lab-out", [held_down, held_down, ((4, 10), (4, 12.2))])
    clocks("lab-other-cluster", [held_down, held_down, ((4, 10), (8, 10))])
    clocks("lab-four", [held_down, ((4, 10), (4, 14)), held_down, held_down], new=(690, 990, 680, 700))
    clocks("own-in", [free, free, ((0, 0), (5, 0))], own=True)
    clocks("own-out", [free, free, ((5.2, 0), (5.2, 0))], own=True)
    clocks("own-unrecorded", [free, free, (None, None)], own=True)
    # the engine's own log says that a launch built the cache, its record does not: on either side
    built, loaded = "XNNPack weight cache build for '/data/x'", "XNNPack weight cache loaded from '/data/x'"
    for key, side, log in (("log-newer", NEWER, built), ("log-older", OLDER, built), ("log-loaded", NEWER, loaded)):
        turns = turned(well, low, clock=(0, 0))
        case(key, [(g, v, dict(kw, log=log) if g == side and i in (2, 3) else kw) for i, (g, v, kw) in enumerate(turns)],
             arm="litert-lm-cpu", own=True)
    # a log with a NUL byte cannot be read and says nothing
    turns = turned(well, low, clock=(0, 0))
    case("log-unreadable", [(g, v, dict(kw, log="start\0 rest") if i == 2 else kw) for i, (g, v, kw) in enumerate(turns)],
         arm="litert-lm-cpu", own=True)
    # a night with both releases, then the older one on a slow phone, and the newer one as the pinned line
    both = turned(well, low)
    case("week-after", turned((690, 680, 700), (470, 480, 460)), before=both)
    case("pin-moved", [n(685), n(690), n(700)], before=both, pinned=NEWER)
    hist_units.append(week(1, [o(1000), o(1000), o(1000)], model="fake/pin-moved", minutes=-day))
    case("third", [t(695), t(690), t(700)], before=both, pinned=THIRD)
    # which one is the older one beside it: never a newer one, last week's where it ran, else the newest of the older ones
    first_tag, between = "v98.0.0", "v98.0.5"
    beside = lambda tag, other: [o(1000, tag=tag), first(690), n(680), o(1000, tag=tag), o(1000, tag=tag), n(700), x(),
                                 *(o(1000, tag=other) for _ in range(3 if other else 0))]
    case("newer-beside", beside(THIRD, None), before=[o(1000)] * 3 + [t(1000)] * 3, pinned=THIRD)
    hist_units.append(week(1, [o(1000, tag=first_tag)] * 3 + [o(1000)] * 3, model="fake/last-weeks", minutes=-7 * day, pinned=first_tag))
    case("last-weeks", beside(first_tag, OLDER), before=None, pinned=first_tag)
    hist_units.append(week(1, [o(1000)] * 3 + [o(1000, tag=between)] * 3, model="fake/newest-older", minutes=-14 * day))
    case("newest-older", beside(OLDER, between), before=[o(1000, tag=first_tag)] * 3)
    hist = os.path.join(tmp, "release-history.csv")
    rows = []
    for u in hist_units:
        name = os.path.basename(u)
        for f in sorted(f for f in os.listdir(os.path.join(u, "app-path-android")) if f.endswith(".json")):
            path = os.path.join(u, "app-path-android", f)
            row = build_summary.device_row(path, json.load(open(path)), {}, campaign=f"results/raw/{name}")
            rows.append(dict(row, source=f"results/raw/{name}/app-path-android/{f}"))
    with open(hist, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    md = os.path.join(tmp, "release.md")
    rc, res, out = run(list(cases.values()), "--markdown", md, history=hist)
    drops = {k: [f["detail"] for f in res[os.path.basename(d)]["findings"] if f["rule"] == "prefill-drop"] for k, d in cases.items()}
    slower = {k: res[os.path.basename(d)].get("release_slower", []) for k, d in cases.items()}

    def held(key, words, what, of=NEWER, times=1):
        got = drops[key]
        ok(len(got) == times and not slower[key] and f"({of})" in got[-1] and words in got[-1], f"{what}: held ({slower[key] or got})")

    def note(key, words, what, **entry):
        got = slower[key]
        ok(not drops[key] and len(got) == 1 and all(w in got[0]["detail"] for w in ([words] if isinstance(words, str) else words))
           and all(got[0].get(k) == v for k, v in entry.items()), f"{what}: a note ({got or drops[key]})")

    in_two = f"{NEWER} is slower than {OLDER} beside it in each of 2 counted rounds, and in the one that built the engine's cache"
    note("slower", ("new release slower, seen in one run: ", "31.0 % below 1000.0", in_two + ", by 30 to 32 %; ", f"{OLDER} itself reads 1000.0, "
                    "+0.0 % against its own 1000.0", ". One night so far, to be measured again"),
         "31 % slower in three turned rounds, the older one as always", measure="prompt speed", older_drop=0.0, repeat=False)
    s = slower["slower"][0] if slower["slower"] else {"detail": "", "records": []}
    ok(len(s["records"]) == 3 and all(os.path.exists(os.path.join(cases["slower"], p)) and f"__beside{NEWER}_" in p for p in s["records"])
       and s["detail"] in res[os.path.basename(cases["slower"])]["notes"] and s["detail"] in out and s["detail"] in open(md).read(),
       "the note names its records, and stands in the notes, on the screen and in the markdown")
    held("phone", "is down too, 30.0 % below its own earlier number: the phone", "both 30 % down and more, the newer one's says the phone", times=2)
    held("one-round-alike", "in 2 of 3 rounds only", "alike in one round of three")
    held("block", "2 of its 3 launches had no counted launch of the older release right beside them",
         "the older one in its rounds, the newer one in one block after them")
    held("another-cell-between", "3 of its 3 launches had no counted", "another cell between the two in every round")
    held("two-phones", "2 of its 3 launches had no counted", "two of the rounds on two phones")
    held("two-rounds", "2 rounds beside the older release, 2 of them counted: too few", "two rounds")
    held("one-counted", "3 rounds beside the older release, 1 of them counted: too few", "three rounds, one counted")
    held("always-second", "it ran after the older release in every round", "never first")
    held("shared-partner", "1 of its 3 launches had no counted", "two launches of the newer one beside one of the older")
    note("in-no-number", in_two, "a launch more whose reply failed the text check, in no number and in no round")
    held("no-older", f"{NEWER} against {OLDER}: {OLDER} did not run beside it: nothing says",
         "the pinned version moved, no older line, no earlier number of its own")
    held("older-new-too", "has no earlier number that says how the phone was", "the older one of the two is new on this phone as well")
    held("own-number-fell", "31.0 % below 1000.0", "the newer release read 1000 last week itself, as any row's fall")
    ok(" against " not in "".join(drops["own-number-fell"]), "its own fall says nothing of another release")
    held("pinned-fell", "31.0 % below 1000.0", "the older one fell, the newer one did not", of=OLDER)
    held("accelerator", f"the GPU accelerator is static-source in {NEWER} and prebuilt-dynamic in {OLDER}: the build comes before",
         "the newer one on another GPU accelerator")
    held("accelerator-unknown", f"the GPU accelerator is not recorded in {NEWER} and not recorded in {OLDER}", "no accelerator on record")
    print("    just inside and just outside of each limit")
    note("fall-in", "25.5 % below 1000.0", "25.5 % below last week")
    ok(not drops["fall-out"] and not slower["fall-out"], f"24.5 % below last week: nothing ({drops['fall-out'] or slower['fall-out']})")
    note("round-in", "by 13 to 32 %", "one round 12.6 % below its neighbour")
    held("round-out", "in 2 of 3 rounds only", "one round 12.4 % below its neighbour")
    note("older-in", "-9.9 % against its own 1000.0", "the older one 9.9 % down", repeat=True)
    held("older-out", "is down too, 10.1 % below its own", "the older one 10.1 % down")
    note("low-in", "Against it: the phone was slower too, by that 5.1 %", "the older one 5.1 % down, named", repeat=True, older_drop=5.1)
    note("low-out", "-4.9 % against", "the older one 4.9 % down", repeat=False, older_drop=4.9)
    ok("Against it" not in "".join(e["detail"] for e in slower["low-out"]), "4.9 % is not held against it")
    note("gap-in", in_two, "30 minutes between the two")
    held("gap-out", "3 of its 3 launches had no counted", "31 minutes between the two")
    note("half-in", "by 50 %", "49.5 % below the one beside it")
    held("half-out", "reads less than half of the older one", "50.5 % below the one beside it")
    note("tokens-in", in_two, "a prompt 1.0 % longer (1034 tokens for 1024)")
    held("tokens-out", f"the prompt has 1035 tokens in {NEWER} and 1024 in {OLDER}", "a prompt 1.1 % longer")
    held("half-beside", "40.0 % below 800.0", "40 % below last week's number, 52 % below the older one beside it")
    note("half-last-week", "52.0 % below 1000.0", "52 % below last week's number, 47 % below the older one beside it", repeat=True)
    held("night", "reads less than half of the older one (" + os.path.basename(cases["night-half"]) + ")",
         "another cell of the release at less than half in another dir of the phone's night")
    for key, what in (("near-before", "11 h 59 min before"), ("near-after", "11 h 59 min after"),
                      ("after-a-day", "160 minutes after, with a session ten hours before")):
        held(key, "reads less than half of the older one (" + os.path.basename(cases[key + "-half"]) + ")",
             f"another cell of the release at less than half {what}")
    for i in range(3):
        note(f"no-time-{i}", in_two, "a neighbour whose session names no time")
        note(f"no-time-{i}-own", in_two, "its own session names no time")
    held("half-of-two", "reads less than half of the older one", "less than half of the faster of two older ones")
    ok(len(drops["half-alone"]) == 2 and not slower["half-alone"] and all(any(w in d for d in drops["half-alone"]) for w in (
        "reads less than half of the older one", "did not run beside it")),
       f"another cell fell by more than half with no older one beside it: both held ({drops['half-alone']})")
    for key, what in (("other-phone", "on another phone"), ("other-night", "12 hours later")):
        note(key, in_two, f"another cell of the release at less than half {what}")
    held("short", "too few prompt tokens for a speed (19), and its first token does not come more than 10 ms later",
         "19 tokens, the first one 9 ms later")
    note("tokens-127", ("new release, first token later, seen in one run: ", f"too few prompt tokens for a speed (127); its first token comes "
                        f"later in {NEWER} than in {OLDER} beside it in each of 2 counted rounds", "by 54 to 58 ms"),
         "127 tokens have no speed", measure="first token")
    ok("slower" not in "".join(e["detail"] for e in slower["tokens-127"]), "and nothing calls it slower")
    note("tokens-128", in_two, "128 tokens have one", measure="prompt speed")
    note("first-token-in", "by 11 ms", "the first token 11 ms later in each round", measure="first token")
    held("first-token-out", "does not come more than 10 ms later", "the first token 10 ms later")
    held("first-token-once", "does not come more than 10 ms later in each round", "the first token 50 ms later in one round, 5 ms in the other")
    held("first-token-unknown", "does not come more than 10 ms later in each round", "one first token not on record")
    held("no-length", "a launch does not say how long its prompt was", "a launch without its prompt's length")
    held("accelerator-mixed", f"prebuilt-dynamic, static-source in {NEWER} and prebuilt-dynamic, static-source in {OLDER}",
         "each release on both GPU accelerators")
    note("log-unreadable", in_two, "a log that cannot be read")
    note("lab-in", in_two, "a lab phone's CPU, one pair 2 points apart at the start")
    note("own-in", in_two, "an own phone's CPU, one start 5 % down")
    for key, why, what in (
            ("lab-out", "the clocks at the start were 2.2 points apart", "a lab phone, one pair 2.2 points apart at the start"),
            ("lab-other-cluster", "the clocks at the start were 4.0 points apart", "a lab phone, one pair 4 points apart on its other cluster"),
            ("own-out", "a clock at the start was 5.2 % below its maximum", "an own phone, both launches of one pair 5.2 % down"),
            ("own-unrecorded", "the clocks at the start were not recorded", "an own phone, one pair without its clocks")):
        held(key, f"2 rounds beside the older release, 1 of them counted: too few to tell (it takes 3 and 2); 1 left out: {why}", what)
    note("lab-four", in_two + "; 1 left out: the clocks at the start were 4.0 points apart", "four pairs, the one with unlike clocks read alike")
    for heat, why in ((("nominal", "nominal"), ""), (("nominal", "fair"), "a launch did not start at the heat state nominal")):
        got = session_check.unlike_start({"platform": "ios", "runtime": "litert-lm-cpu"}, *({"metrics": {"initialThermalState": h}} for h in heat))
        ok(got == why, f"an iPhone's CPU, started at {' and '.join(heat)}: {why or 'a pair'} ({got})")
    held("log-newer", "3 rounds beside the older release, 1 of them counted", "the newer one's log says that a second launch built the cache")
    held("log-older", "3 rounds beside the older release, 1 of them counted", "the older one's log says that a launch built the cache")
    note("log-loaded", in_two, "the log says that the cache was loaded")
    ok(len(drops["week-after"]) == 2 and any(f"({OLDER})" in d and "31.0 % below 1000.0" in d for d in drops["week-after"]),
       "the week after a night with both, on a slow phone: the older line is held against its own 1000, not against the newer "
       f"one's 690 ({drops['week-after']})")
    ok(not drops["pin-moved"] and not slower["pin-moved"] and any("690.0 against 690.0" in t for t in res[
        os.path.basename(cases["pin-moved"])]["notes"]),
       "the pin moved after a night beside the older one: held against its own number of that night, not against a later one of "
       f"the older release ({drops['pin-moved']})")
    held("third", f"{THIRD} against {OLDER}", "a third release, against the pinned line of the earlier night, not against the other one's", of=THIRD)
    ok("below 1000.0" in "".join(drops["third"]), "and against its number")
    held("newer-beside", f"{OLDER} did not run beside it", "only a still newer release ran beside it")
    note("last-weeks", f"slower than {first_tag} beside it", "two older ones, last week's in turns beside it")
    note("newest-older", f"slower than {OLDER} beside it", "two older ones, neither of them last week's: the newer of the two")


def check_engine_parts(tmp):
    """engine-part: an Android llama.cpp run computes with its own build's parts, and a row beside the pinned build says so."""
    print("--- the folder an Android llama.cpp run took its parts from")
    raw, home = os.path.join(tmp, "parts", "results", "raw"), "/data/local/tmp/llmbench"
    os.makedirs(raw)
    look = lambda folder, kind="android_armv9.0_1": f"CPUPART {home}{folder}/libggml-cpu-{kind}.so \n"
    flat, own, other = look(""), look("/engines/b900/lib"), look("/engines/b900-snapdragon/lib")
    two = lambda first, second: f"===LAUNCH 1/2 prefill===\n{first}===ENGINE_OUTPUT===\n===LAUNCH 2/2 decode===\n{second}"
    said = [  # name, engineBuild, what stands above the output in the log, a record with conditions.engineParts, more
        ("own", "b900", own, True, {"beside": True}),
        ("own-two", "b900", two(own, own), True, {"beside": True}),
        ("flat", None, flat, True, {}),
        ("wrong", "b900", flat, True, {"beside": True}),
        ("wrong-first", "b900", two(flat, own), True, {}),
        ("wrong-second", "b900", two(own, flat), True, {}),
        ("wrong-both", "b900", f"{own[:-1]}{flat[8:]}", True, {}),
        ("wrong-name", "b900", other, True, {}),
        ("wrong-flat", None, own, True, {}),
        ("wrong-old", "b900", f"load_backend: loaded CPU backend from {home}/libggml-cpu-x.so\n", False, {}),
        ("wrong-nolog", "b900", None, True, {"parts": [f"CPU {home}/libggml-cpu-x.so"]}),
        ("flagged", "b900", flat, True, {"flag": "engine-part-of-another-build"}),
        ("flagged-name", "b900", look("/engines/b800/lib"), True, {"flag": "engine-part-of-another-build-b800"}),
        ("silent", "b900", "", True, {"beside": True}),
        ("silent-first", "b900", two("", own), True, {"beside": True}),
        ("silent-old", "b900", "", False, {"beside": True}),
        ("silent-alone", "b900", "", True, {}),
        ("silent-flat", None, "", True, {}),
        ("silent-short", None, "", True, {"seconds": 1.4}),
        ("silent-flat-old", None, "", False, {}),
        ("linked", "b900-snapdragon", other, True, {"arm": "llama.cpp-gpu"}),
        ("linked-wrong", "b900-snapdragon", flat, True, {"arm": "llama.cpp-gpu"}),
        ("linked-old", "b900-snapdragon", f"load_backend: loaded CPU backend from {home}/libggml-cpu-x.so\n", False,
         {"arm": "llama.cpp-gpu"}),
        ("linked-anew", "b900-snapdragon", f"load_backend: loaded CPU backend from {home}/libggml-cpu-x.so\n", True,
         {"arm": "llama.cpp-gpu"}),
        ("linked-half", "b900-snapdragon", two(f"load_backend: loaded CPU backend from {home}/libggml-cpu-x.so\n", flat), True,
         {"arm": "llama.cpp-gpu"}),
        ("silent-mixed", "b900", "", True, {"then": flat}),
        ("silent-flagged", "b900", "", True, {"beside": True, "flag": "engine-part-not-said"}),
        ("silent-one", "b900", "", True, {"beside": True, "flag": "engine-part-not-said", "then": flat}),
        ("silent-lab", "b900", "", True, {"beside": True, "flag": "engine-part-unread"}),
        ("silent-crash", "b900", "", True, {"beside": True, "flag": "engine-part-not-said", "failed": 4}),
        ("silent-exit", "b900", "", True, {"beside": True, "flag": "engine-part-not-said", "failed": 1, "last": "engine-exit-1"}),
        ("silent-lost", "b900", "", True, {"beside": True, "flag": "host-adb-failure", "failed": 3}),
        ("kinds", "b900", own, True, {"then": flat.replace("armv9.0_1", "armv8.0_1")}),
    ]
    units = {}
    for name, build, head, new, more in said:
        arm = more.get("arm", "llama.cpp")
        unit = units[name] = gate_unit(raw, f"2099-08-05-dashboard-v1-s26-ddp-m1q-36-{name}-android", f"fake/{name}", [900] * 3,
                                       runtime=arm)
        folder = os.path.join(unit, "app-path-android")
        last = max(f for f in os.listdir(folder) if f.endswith(".json"))
        for f in sorted(os.listdir(folder)):
            path = os.path.join(folder, f)
            with open(path) as fh:
                text = fh.read()
            if "failed" in more:
                with open(os.path.join(unit, "FAILURES.txt"), "w") as fh:
                    fh.write(f"{arm} fake/{name} short-chat beside=b900 rc=1\n" * more["failed"])
            if f.endswith(".log"):
                os.remove(path)
                if head is not None:
                    with open(path, "w") as fh:
                        fh.write(head + text)
                continue
            if not f.endswith(".json"):
                continue
            rec = json.loads(text)
            rec["conditions"].update(protocolFlags=[more["flag"]] if "flag" in more else [], elapsedSeconds=more.get("seconds", 5.0))
            if "last" in more and f == last:
                rec["conditions"]["protocolFlags"] = [more["last"]]
            if build:
                rec["conditions"]["engineBuild"] = build
            if new:
                rec["conditions"]["engineParts"] = more.get("parts", [])
            if "then" in more and f == min(x for x in os.listdir(folder) if x.endswith(".json")):     # a run of the pinned build in the same set of runs
                del rec["conditions"]["engineBuild"]
                rec["engineVersion"], rec["provenance"]["rawLog"] = "b700", "pinned.log"
                with open(os.path.join(folder, "pinned.log"), "w") as fh:
                    fh.write(more["then"] + "===ENGINE_OUTPUT===\n")
            if more.get("beside"):
                os.remove(path)
                path = os.path.join(folder, f"{arm}_fake_{name}_short-chat__besideb900_{f[-6:]}")
            with open(path, "w") as fh:
                json.dump(rec, fh)
    rc, res, out = run(list(units.values()))
    find = {n: [f for f in res[os.path.basename(u)]["findings"] if f["rule"] == "engine-part"] for n, u in units.items()}
    notes = {n: [t for t in res[os.path.basename(u)]["notes"] if t.startswith("engine parts: ")] for n, u in units.items()}
    held = sorted(n for n in find if find[n])
    ok(held == ["linked-half", "linked-wrong", "silent", "silent-first", "wrong", "wrong-both", "wrong-first", "wrong-flat", "wrong-name",
                "wrong-nolog", "wrong-old", "wrong-second"] and all(len(find[n]) == 1 and find[n][0]["severity"] == "FAIL" for n in held),
       "engine-part, a FAIL: a part from another build's folder, in one launch of two, beside the right one, in a folder whose "
       f"name begins like the build's, in the pinned build's run, without a log; and a beside row that names none ({held})")
    ok("3 of 3 runs, and their records do not say so: llama.cpp took its CPU part from /data/local/tmp/llmbench, which is not the folder of b900: "
       in find["wrong"][0]["detail"], f"one sentence says why ({find['wrong'][0]['detail']})")
    named = {n: len(find[n][0].get("records") or ()) for n in held}
    ok(set(named.values()) == {3}, f"the finding names the runs it is about: only they are held back ({named})")
    ok(["llama.cpp loaded a CPU library from another build in this run, so this number does not show this version" in notes["flagged"][0],
        "from another build (b800) in this run" in notes["flagged-name"][0],
        "nothing shows which CPU library llama.cpp loaded in this run, so this number may not show this version" in notes["silent-one"][0]]
       == [True] * 3 and all("runs keep their number, in no order: " in notes[n][0] for n in ("flagged", "flagged-name", "silent-one")),
       f"a run whose record says it keeps its number: a note, with the page's words ({[notes[n] for n in ('flagged', 'flagged-name', 'silent-one')]})")
    ok(sorted(n for n in notes if notes[n] and not any("keep their number" in t for t in notes[n])) == ["kinds", "linked-anew", "linked-old", "silent-mixed", "silent-old"],
       "a note: a launch of more than 2 s that does not say it, a side build's old record that does not, and the Snapdragon file's "
       f"old runs, their record written anew or not, which computed with the part they start with ({ {n: t for n, t in notes.items() if t} })")
    ok(any("with different kinds of CPU part: android_armv8.0_1 (b700), android_armv9.0_1 (" in t for t in notes["kinds"]),
       f"two builds with different kinds of CPU part on one phone: a note names both ({notes['kinds']})")
    unread = {n: res[os.path.basename(u)]["cpu_part_unread"] for n, u in units.items()}
    told = {n: [t for t in res[os.path.basename(u)]["notes"] if "named its CPU part" in t] for n, u in units.items()}
    ok(sorted(n for n in unread if unread[n]) == ["silent", "silent-alone", "silent-crash", "silent-exit", "silent-flagged", "silent-flat", "silent-lab"]
       and unread == told
       and all(len(t) == 1 and t[0].startswith("no llama.cpp launch on SM-S942U1 named its CPU part: ") and ";" not in t[0]
               for t in unread.values() if t),
       f"no launch of a phone named its part, flagged runs included: one sentence instead of a note per cell ({unread['silent-flagged']})")
    ok("nothing shows that" in unread["silent-lab"][0] and "in no order until it does" in unread["silent-flagged"][0]
       and "silent-lab" not in held, f"on a lab phone it costs a number not even its order ({unread['silent-lab']})")
    failed = {n: sum(f["rule"] == "failures" for f in res[os.path.basename(units[n])]["findings"])
              for n in ("silent-flagged", "silent-crash", "silent-exit", "silent-lost", "flagged")}
    ok(failed == {"silent-flagged": 0, "silent-crash": 4, "silent-exit": 1, "silent-lost": 3, "flagged": 0}
       and all(rules(res[os.path.basename(units[n])]) == rules(res[os.path.basename(units["own"])]) for n in ("silent-flagged", "flagged")),
       f"a marked run costs its set of runs nothing; a launch that failed for another reason is listed as before ({failed})")


def older_beside_cases(tmp, hist):
    """An older LiteRT-LM release beside the pin: a row of its own where its cells row names it, pin-drift where none does."""
    pin, older = PINS["litert-lm"], "v0.1.0"
    older_cells = os.path.join(tmp, "older-beside.cells")
    older_raw = os.path.join(tmp, "older", "results", "raw")
    os.makedirs(older_raw)
    with open(older_cells, "w") as fh:
        row = "android litert-lm fake/older short-chat backend=cpu file=a.litertlm"
        fh.write(row + "\n" + row + f" engine-build={older} beside={older}\n")
    for i, (name, stamp, expected) in enumerate(((f"__beside{older}", older, set()), ("", older, {"pin-drift", "engine-stamp"}),
                                                 (f"__beside{older}", "v0.0.9", {"pin-drift", "engine-stamp"}))):
        unit = ddp_unit(older_raw, f"2099-08-0{3 + i}-dashboard-v1-s26-ddp-m1q-36-older-android",
                        cells=[[ddp_record(n, "litert-lm-cpu", v, model="fake/older") for n in range(3)] for v in (pin, stamp)])
        app = os.path.join(unit, "app-path-android")
        for n in range(1, 7):
            os.rename(os.path.join(app, f"run{n}.json"), os.path.join(app, f"litert-lm-cpu_fake_older_short-chat{name if n > 3 else ''}_run{n}.json"))
        with open(os.path.join(unit, "SESSION.json")) as fh:
            sess = json.load(fh)
        with open(os.path.join(unit, "SESSION.json"), "w") as fh:
            json.dump(dict(sess, cells=older_cells), fh)
        rc, res, out = run([unit], history=hist)
        r = res[os.path.basename(unit)]
        ok(rules(r) & PIN_RULES == expected and (r["verdict"] == "FAIL") == bool(expected),
           f"{older} {'named beside the pin' if name else 'under the pinned row'}, its runs stamp {stamp}: {r['verdict']} ({sorted(rules(r))})")


def check_fell_launches(tmp):
    """2026-12-23: launches whose reply fell, on lab-unit sittings of their own temp results/raw; the history is
    one earlier sitting with the file's short chats at 11.8 tok/s."""
    print("--- launches whose reply fell")
    raw = os.path.join(tmp, "fell", "results", "raw")
    os.makedirs(raw)

    def sitting(name, task, speeds, minutes, model="fake/fell", runtime="llama.cpp", engine=PINS["llama.cpp"], sha="c", onchip=False):
        recs = []
        for i, v in enumerate(speeds):
            r = ddp_record(i, runtime, engine, model=model, task=task, prompt=19 if task == "short-chat" else 1024)
            r["timestamp"] = now(minutes + i)
            r["model"].update(sha256=sha * 64, file="fell.gguf")
            r["metrics"].update(decodeTokensPerSecond=v, firstEver=False)
            if onchip:
                r["conditions"].update(engineSettings={"GGML_OPENCL_FA_GMEM": "1"}, openclFaGmem=["kernel_flash_attn_gmem"])
            recs.append(r)
        return ddp_unit(raw, f"2099-09-0{name}-android", cells=[recs])

    def rows_of(unit):
        name, out = os.path.basename(unit), []
        for f in sorted(os.listdir(os.path.join(unit, "app-path-android"))):
            if f.endswith(".json"):
                path = os.path.join(unit, "app-path-android", f)
                with open(path) as fh:
                    row = build_summary.device_row(path, json.load(fh), {}, campaign=f"results/raw/{name}")
                out.append(dict(row, source=f"results/raw/{name}/app-path-android/{f}"))
        return out

    def fell_file(unit):
        path = os.path.join(unit, "reply_fell.json")
        return open(path, "rb").read() if os.path.exists(path) else None
    long_text = "long-context-1024-gen256"
    chats = sitting("1-dashboard-v1-chats", "short-chat", [11.8, 11.7, 11.9], -120)
    later = sitting("4-dashboard-v1-later", "short-chat", [400.0, 400.0, 400.0], 120, model="fake/later")
    et = sitting("1-dashboard-v1-et", "short-chat", [11.0, 11.1, 11.2], -120, model="fake/et", runtime="executorch-xnnpack")
    npu = sitting("1-dashboard-v1-npu", "short-chat", [100.0, 101.0, 99.0], -120, model="fake/npu", runtime="litert-lm-cpu", engine="v0.21.0")
    gpu = lambda name, minutes, speed, onchip: sitting(name, "short-chat", [speed, speed + .1, speed - .1], minutes, model="fake/gpu",
                                                       runtime="llama.cpp-gpu", engine="b13642-snapdragon", onchip=onchip)
    gpus = [gpu("1-dashboard-v1-gpu", -120, 100.0, True), gpu("2-dashboard-v1-gpu", 0, 25.0, False), gpu("3-dashboard-v1-gpu", 0, 25.0, True)]
    hist = os.path.join(tmp, "fell-history.csv")
    with open(hist, "w", newline="") as fh:
        rows = rows_of(chats) + rows_of(later) + rows_of(et) + rows_of(npu) + rows_of(gpus[0])
        # as a summary from before the column: the content is read from the records
        w = csv.DictWriter(fh, fieldnames=[k for k in rows[0] if k != "model_sha256"], extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    low = sitting("2-dashboard-v1-low", long_text, [0.5, 0.9, 0.7], 0)
    one = sitting("2-dashboard-v1-one", long_text, [6.0, 0.5, 6.2], 0)
    half = sitting("2-dashboard-v1-half", long_text, [6.0, 6.2, 6.1], 0)
    old = sitting("2-dashboard-v1-old", "short-chat", [14.0, 15.0, 13.0], 0, model="fake/later")
    slow = sitting("2-dashboard-v1-slow", long_text, [1.3, 1.3, 1.4], 0, model="fake/et", runtime="executorch-xnnpack")
    # whole launches at a quarter of the earlier ones: another release, an older one run again, another content under the
    # same file name; and one that did fall: the same release and content
    quarter = lambda name, **k: sitting(f"2-dashboard-v1-{name}", "short-chat", [25.0, 25.1, 24.9], 0, model="fake/npu", runtime="litert-lm-cpu", **k)
    unlike = [quarter("newer", engine="v0.22.0"), quarter("older", engine="v0.18.0"), quarter("content", engine="v0.21.0", sha="d")]
    like = quarter("like", engine="v0.21.0")
    units = [low, one, half, old, slow, *unlike, like, *gpus[1:]]
    _, res, _ = run(units, "--no-text-screen", history=hist)
    fell = lambda unit: [x["percent"] for x in res[os.path.basename(unit)]["fell"]]
    ok(fell(low) == [4, 8, 6] and not any(map(fell_file, units)),
       f"--no-text-screen: the three launches are named, no file is written ({fell(low)})")
    _, res, _ = run(units, history=hist)
    r = res[os.path.basename(low)]
    ok(fell(low) == [4, 8, 6] and fell(one) == [4] and not any(map(fell, (half, old, slow))),
       f"all of a row fell, one of a row fell, half the short chat's speed is no fall, a later sitting is no reference, "
       "another engine than llama.cpp is held to the same task only "
       f"({[fell(u) for u in units]})")
    ok(not any(map(fell, unlike)) and fell(like) == [25, 25, 25],
       f"only the same engine version and file content is a reference ({[fell(u) for u in unlike + [like]]})")
    ok([fell(u) for u in gpus[1:]] == [[], [25, 25, 25]],
       f"llama.cpp with on-chip attention is no reference for the program without it ({[fell(u) for u in gpus[1:]]})")
    ok(not any("fell" in f["rule"] for u in units for f in res[os.path.basename(u)]["findings"]),
       "a fall is no finding: it holds no sitting")
    notes = [n for n in r["notes"] if n.startswith("reply fell: ")]
    ok(len(notes) == 3 and "0.5 tok/s, 4 % of" in notes[0] and "in another task; the run counts, marked" in notes[0]
       and "measure it again on a cool phone" in notes[0],
       f"each launch has its note, with the percentage and the ask for another launch ({notes[:1]})")
    flags = [[x for x in build_summary.run_flags.row_flags(row) if x.startswith("reply-fell")] for row in rows_of(low) + rows_of(one)]
    ok(flags == [["reply-fell-4"], ["reply-fell-8"], ["reply-fell-6"], [], ["reply-fell-4"], []],
       f"the summary marks exactly the fallen launches ({flags})")
    ok(not any(build_summary.run_flags.left_out(row) for u in units for row in rows_of(u)),
       "and leaves none of them out: every run stays in its number")
    before = [fell_file(u) for u in units]
    _, res, _ = run(units, history=hist)
    ok(before == [fell_file(u) for u in units] and fell(low) == [4, 8, 6], "a second run says the same and rewrites nothing")
    for f in os.listdir(os.path.join(one, "app-path-android")):
        path = os.path.join(one, "app-path-android", f)
        if f.endswith(".json"):
            with open(path) as fh:
                rec = json.load(fh)
            rec["metrics"]["decodeTokensPerSecond"] = 6.1
            with open(path, "w") as fh:
                json.dump(rec, fh)
    run([one], history=hist)
    ok(fell_file(one) is None and fell_file(low), "no launch of a dir fell any more: its file goes")


def named_build_cases(tmp, raw, hist):
    """A phone's list whose rows name the build they run (engine-build= without beside=), next to rows that run the pin."""
    print("--- engine-stamp: a row that names its build answers for that build, the others for the pin")
    registry = committed("android/engine-pins.json")
    flat = PINS["llama.cpp"]
    # the pinned release's other file, whose name begins as the pin's does, or any other that the registry has
    own = f"{flat}-snapdragon" if f"{flat}-snapdragon" in registry["llama.cpp"] else "b13642-snapdragon"
    renamed, stamped = next((label, entry["engine_version"]) for label, entry in registry["litert-lm"].items()
                            if isinstance(entry, dict) and entry.get("engine_version", label).startswith("main@"))
    old = min((label for label in registry["litert-lm"] if release(label)), key=release)
    long, small, large = "native-benchmark-1024x256", "fake/Small-GGUF", "fake/Large-GGUF"
    anchor = f"android llama.cpp {small} short-chat anchor=1 runs=3 file=small.gguf\n"
    row = f"android llama.cpp {large} {long} file=large.gguf"
    lite = f"android litert-lm fake/Lite {long} backend=cpu context-tokens=2048 file=lite.litertlm"

    def runs(arm, model, task, *stamps, named=None):
        """Three runs of a row; named: the build it was launched on, as the runner notes it."""
        out = []
        for i, stamp in enumerate(stamps * 3 if len(stamps) == 1 else stamps):
            rec = ddp_record(i, arm, stamp, model, task, 19 if task == "short-chat" else 1024)
            rec["conditions"].update({"contextTokens": 2048} if arm.startswith("litert-lm") else {}, **({"engineBuild": named} if named else {}))
            if task != "short-chat":
                rec["metrics"]["generatedTokenCount"] = rec["parameters"]["maxTokens"] = 256
            out.append(rec)
        return out

    first = runs("llama.cpp", small, "short-chat", flat)
    build, other = f" engine-build={own}\n", "android llama.cpp fake/Other-GGUF " + long + f" engine-build={own} file=other.gguf\n"
    measured = runs("llama.cpp", large, long, own, named=own)
    gpu = f"android llama.cpp {large} {long} backend=gpu engine-build={{}} file=large.gguf\n"
    # engine-log compares the run's folder with its stamp too, by the release alone: two files of one release look the same to it
    two, log = "one session, 2 engine stamps", {"engine-log": ""}
    by_folder = {} if own.startswith(flat) else log
    # what, the list, the runs of its rows, {rule: words of its finding}, how many records the finding names (None = the whole sitting)
    cases = (("the pin's anchor beside two rows on a named build", anchor + row + build + other,
              [first, measured, runs("llama.cpp", "fake/Other-GGUF", long, own, named=own)], {}, None),
             ("one run of such a row on the pin", anchor + row + build, [first, runs("llama.cpp", large, long, own, flat, own, named=own)],
              {"engine-stamp": f"engine-build={own}: stamps {own} x2, {flat} x1", **by_folder}, 1),
             ("all its runs on the pin", anchor + row + build, [first, runs("llama.cpp", large, long, flat, named=own)],
              {"engine-stamp": f"that build's records stamp {own}", **by_folder}, 3),
             ("two stamps where no row names a build", anchor + row + "\n", [first, measured], {"engine-stamp": two}, None),
             ("a row on the named build, the anchor on another one", anchor + row + build, [runs("llama.cpp", small, "short-chat", "b1"), measured],
              {"engine-stamp": f"stamps b1 x3; registry {flat}"}, None),
             ("a build that the registry does not have", anchor + row + " engine-build=b1-snapdragon\n",
              [first, runs("llama.cpp", large, long, "b1-snapdragon", named="b1-snapdragon")], {"engine-stamp": two}, None),
             ("a build whose entry gives its records another name", lite + f" engine-build={renamed}\n",
              [runs("litert-lm-cpu", "fake/Lite", long, stamped, named=renamed)], {}, None),
             ("the same, but the records stamp the pin", lite + f" engine-build={renamed}\n",
              [runs("litert-lm-cpu", "fake/Lite", long, PINS["litert-lm"], named=renamed)], {"engine-stamp": f"records stamp {stamped}", **log}, 3),
             ("an older release by its name is still no number of the page", lite + f" engine-build={old}\n",
              [runs("litert-lm-cpu", "fake/Lite", long, old, named=old)], {"pin-drift": f"stamps {old} x3"}, None),
             ("two files of one model, one of them on a named build", row + "\n" + row.replace("large.gguf", "large-2.gguf") + build,
              [runs("llama.cpp", large, long, flat) + measured], {}, None),
             ("the same, and a run on the named build stamps the pin", row + "\n" + row.replace("large.gguf", "large-2.gguf") + build,
              [runs("llama.cpp", large, long, flat) + runs("llama.cpp", large, long, own, own, flat, named=own)],
              {"engine-stamp": f"engine-build={own}: stamps {own} x2, {flat} x1", **by_folder}, 1),
             ("runs of the pin's row on the build of the release beside it", f"{row}\n{row} beside=b13642 engine-build=b13642-snapdragon\n",
              [runs("llama.cpp", large, long, flat) + runs("llama.cpp", large, long, "b13642-snapdragon", named="b13642-snapdragon")],
              {"engine-stamp": two}, None),
             ("the GPU's own arm with two builds", gpu.format(own) + gpu.format("b11469-snapdragon").replace("large.gguf", "large-2.gguf"),
              [runs("llama.cpp-gpu", large, long, own, named=own) + runs("llama.cpp-gpu", large, long, "b11469-snapdragon", named="b11469-snapdragon")],
              {"engine-stamp": two}, None))
    units = []
    for n, (_, rows, cells, _, _) in enumerate(cases):
        units.append(ddp_unit(raw, f"2099-07-{n + 1:02d}-dashboard-v1-s26-named-android", cells=cells))
        path = os.path.join(tmp, f"named-{n}.cells")
        with open(path, "w") as fh:
            fh.write(rows)
        session = os.path.join(units[-1], "SESSION.json")
        with open(session) as fh:
            doc = json.load(fh)
        with open(session, "w") as fh:
            json.dump(dict(doc, cells=path), fh)
    rc, res, out = run(units, history=hist)
    for unit, (what, _, _, expected, named) in zip(units, cases):
        r = res[os.path.basename(unit)]
        found = {f["rule"]: f for f in r["findings"]}
        ok(clean(r, expected, pin=True) and set(found) == set(expected) and all(words in found[rule]["detail"] for rule, words in expected.items())
           and all((len(f.get("records") or ()) or None) == named for rule, f in found.items() if rule in PIN_RULES),
           f"{what}: {r['verdict']} ({[f['detail'] for rule, f in found.items() if rule in PIN_RULES] or 'no pin rule'}; {sorted(found)})")

    # a release beside the pin names its build too: its captures are its row's, and without that row they are no runs of the row that names a build
    newer = "b13642"
    theirs = runs("llama.cpp", large, long, newer, named=f"{newer}-snapdragon")
    for day, line, expected in ((20, f"{row} beside={newer} engine-build={newer}-snapdragon\n", None), (21, "", two)):
        unit = ddp_unit(raw, f"2099-07-{day}-dashboard-v1-s26-named-android", cells=[first, measured, theirs])
        app, path = os.path.join(unit, "app-path-android"), os.path.join(tmp, f"named-{day}.cells")
        for i in (7, 8, 9):
            os.rename(os.path.join(app, f"run{i}.json"), os.path.join(app, f"llama.cpp_{large.replace('/', '_')}_{long}__beside{newer}_run{i}.json"))
        with open(path, "w") as fh:
            fh.write(anchor + row + build + line)
        with open(os.path.join(unit, "SESSION.json")) as fh:
            doc = json.load(fh)
        with open(os.path.join(unit, "SESSION.json"), "w") as fh:
            json.dump(dict(doc, cells=path), fh)
        rc, res, out = run([unit], history=hist)
        said = [f["detail"] for f in res[os.path.basename(unit)]["findings"] if f["rule"] == "engine-stamp"]
        ok(len(said) == bool(expected) and all(expected in d for d in said),
           f"a release beside the pin, {'with its row' if line else 'which no row asked for'}: {said or 'no engine-stamp'}")


def named_build_note_cases(tmp, hist):
    # Use a pin with more digits than one older build, so sorting the labels would put them in the wrong order.
    top = os.path.join(tmp, "named-pins")
    raw_pins = os.path.join(top, "results", "raw")
    os.makedirs(raw_pins)
    subprocess.run(["git", "init", "-q", top], check=True)
    os.makedirs(os.path.join(top, "android"))
    pin, older, second, equal, newer, beside = "b12986", "b11469-snapdragon", "b8999", "b12986-snapdragon", "b13368", "b10903"
    registry = os.path.join(top, "android", "engine-pins.json")
    with open(registry, "w") as fh:
        json.dump({"android_pins": {"llama.cpp": pin}, "llama.cpp": {b: {} for b in (older, second, equal, newer, beside)}}, fh)
    long = "native-benchmark-1024x256"
    small = "fake/Small-GGUF"
    unpinned = [ddp_record(i, "llama.cpp", pin, small) for i in range(3)]

    def runs(model, label):
        rows = [ddp_record(i, "llama.cpp", label, model, long, 1024) for i in range(3)]
        for row in rows:
            row["conditions"]["engineBuild"] = label
            row["metrics"]["generatedTokenCount"] = row["parameters"]["maxTokens"] = 256
        return rows

    units = []
    for n, builds in enumerate(((older, older, second, equal, newer, beside), (older,), (equal, newer, beside)), 1):
        path = os.path.join(top, f"builds-{n}.cells")
        text, records = f"android llama.cpp {small} short-chat anchor=1 runs=3 file=small.gguf\n", [unpinned]
        for j, label in enumerate(builds):
            model = f"fake/Model-{j}-GGUF"
            option = f" beside={beside}" if label == beside else ""
            text += f"android llama.cpp {model} {long} file=weights.gguf engine-build={label}{option}\n"
            if label != beside:
                records.append(runs(model, label))
        text += f"mac llama.cpp fake/Mac-GGUF {long} engine-build={beside}\n"
        text += f"android litert-lm fake/Lite {long} engine-build={beside}\n"
        with open(path, "w") as fh:
            fh.write(text)
        unit = ddp_unit(raw_pins, f"2016-07-{n:02d}-dashboard-v1-s26-named-android", cells=records)
        session = os.path.join(unit, "SESSION.json")
        with open(session) as fh:
            doc = json.load(fh)
        with open(session, "w") as fh:
            json.dump(dict(doc, cells=path), fh)
        units.append(unit)
    rc, res, out = run(units, history=hist, plain=True)
    for unit, names in zip(units, ((older, second), (older,), ())):
        r = res[os.path.basename(unit)]
        notes = sorted(note for note in r["notes"] if note.startswith("llama.cpp build: "))
        want = sorted(f"llama.cpp build: names {b}, the pin is {pin}" for b in names)
        ok(rc == 0 and r["verdict"] == "PASS" and not r["findings"] and notes == want,
           f"named llama.cpp builds: {r['verdict']}, {notes}, expected {want} ({sorted(rules(r))})")

    with open(registry, "w") as fh:
        json.dump({"llama.cpp": {older: {}}}, fh)
    _, res, _ = run([units[1]], history=hist, plain=True)
    r = res.get(os.path.basename(units[1]))
    ok(r and not any(note.startswith("llama.cpp build: ") for note in r["notes"]), "named llama.cpp builds: no note without a pin")


def beside_stamp_cases(tmp, raw, hist):
    print("--- engine-stamp: a beside release has its own slot, identified by the capture")
    et_pin = LOCK["arms"]["executorch"]["tag"]
    # A synthetic release newer than the pin, registered only for these fixtures.
    beside_tag = f"v{release(et_pin)[0] + 1}.0.0"
    missing_tag = f"v{release(et_pin)[0] + 1}.0.1"
    beside_registry = os.path.join(tmp, "beside-pins.json")
    with open(beside_registry, "w") as fh:
        json.dump({"executorch": {beside_tag: {"engine_version": beside_tag}}}, fh)
    bcells = os.path.join(tmp, "beside.cells")
    with open(bcells, "w") as fh:
        row = "mac executorch m/A short-chat backend=mlx file=a.pte recipe=r"
        fh.write(row + "\n" + row + f" beside={beside_tag}\n")
    artifact = hashlib.sha256(b"a.pte|r").hexdigest()[:12]
    pinned_name = f"executorch_m_A_short-chat_mlx_{artifact}.jsonl"
    beside_name = f"executorch_m_A_short-chat_mlx_beside{beside_tag.replace('.', '_')}_{artifact}.jsonl"
    missing_name = f"executorch_m_A_short-chat_mlx_beside{missing_tag.replace('.', '_')}_{artifact}.jsonl"
    ba = anchor_dir(raw, "2099-01-10-dashboard-v1-m4max-anchor-mac")
    bp = payload_dir(raw, "2099-01-10-dashboard-v1-m4max-mac", os.path.basename(ba),
                     cells=bcells, cells_expected=3, cells_with_records=3)
    os.remove(os.path.join(bp, jsonl_of(cell("llama.cpp", LLAMA_MODEL, LLAMA))))
    for pinned_stamp, beside_stamps, expected in (
            (et_pin, [beside_tag] * 4, set()),
            (et_pin, [beside_tag + "-snapdragon"] * 4, set()),      # as a llama.cpp GPU build of the release says it
            (et_pin, [et_pin] * 4, {"engine-stamp"}),
            # the pinned build's stamp in the middle of the other's launch: two builds at work at one time
            (et_pin, [beside_tag] * 3 + [et_pin], {"engine-stamp", "launches-overlap"}),
            (beside_tag, [beside_tag] * 4, {"engine-stamp"})):
        write_jsonl(bp, pinned_name, cell("executorch-mlx", "m/A", pinned_stamp))
        twins = cell("executorch-mlx", "m/A", beside_tag)
        for rec, stamp in zip(twins, beside_stamps):
            rec["engineVersion"] = stamp
        write_jsonl(bp, beside_name, twins)
        rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
        r = res[os.path.basename(bp)]
        ok(r["verdict"] == ("HOLD" if expected else "PASS") and rules(r) == expected
           and clean(r, expected, pin=True),
           f"pinned {pinned_stamp}, beside {beside_stamps}: {r['verdict']} ({sorted(rules(r))})")

    pinned_runs = cell("executorch-mlx", "m/A", et_pin)
    pinned_runs[-1]["engineVersion"] = beside_tag
    write_jsonl(bp, pinned_name, pinned_runs)
    rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
    r = res[os.path.basename(bp)]
    ok(rc == 1 and r["verdict"] == "HOLD" and rules(r) == {"engine-stamp"}
       and any("mac executorch-mlx: one session, 2 engine stamps" in f["detail"] for f in r["findings"]),
       "the pinned capture still holds on mixed engine stamps")

    # Exercise the real registry lookup with the file absent or the runtime absent.
    # The fixture overrides only that open, without changing the checkout's registry.
    import session_check
    write_jsonl(bp, pinned_name, cell("executorch-mlx", "m/A", et_pin))
    registry = os.path.join(ROOT, "ops", "beside-pins.json")
    args = SimpleNamespace(user="testuser", allow_list=os.devnull, history=hist,
                           ledger=None, job_logs=None, text_screen=False)
    for entries in (None, {}):
        def registry_open(path, *args, **kwargs):
            if path == registry:
                if entries is None:
                    raise FileNotFoundError(path)
                return io.StringIO(json.dumps(entries))
            return open(path, *args, **kwargs)

        with patch.dict(os.environ), \
                patch.object(session_check, "open", side_effect=registry_open, create=True) as registry_mock:
            os.environ.pop("SESSION_CHECK_BESIDE_PINS", None)
            ctx = session_check.make_context(args, {os.path.basename(ba), os.path.basename(bp)})
            r = session_check.Check(bp, ctx).run().result()
        ok(any(call.args[0] == registry for call in registry_mock.call_args_list)
           and r["verdict"] == "HOLD" and rules(r) == {"engine-stamp"}
           and any("ops/beside-pins.json" in f["detail"] for f in r["findings"]),
           f"beside registry {'missing' if entries is None else 'without executorch'}: "
           f"{r['verdict']} ({sorted(rules(r))})")

    # A declared tag missing from the runtime's extra registry still holds, even with its own stamp.
    with open(bcells, "w") as fh:
        fh.write(row + "\n" + row + f" beside={missing_tag}\n")
    os.remove(os.path.join(bp, beside_name))
    write_jsonl(bp, pinned_name, cell("executorch-mlx", "m/A", et_pin))
    write_jsonl(bp, missing_name, cell("executorch-mlx", "m/A", missing_tag))
    rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
    r = res[os.path.basename(bp)]
    ok(r["verdict"] == "HOLD" and rules(r) == {"engine-stamp"}
       and any("ops/beside-pins.json" in f["detail"] for f in r["findings"]),
       f"a beside tag missing from the extra registry: {r['verdict']} ({sorted(rules(r))})")

    # A beside capture no beside row claims (here: the cells file has the pinned row only) is never
    # checked as a pinned record, even when it stamps the pin.
    with open(bcells, "w") as fh:
        fh.write(row + "\n")
    os.remove(os.path.join(bp, missing_name))
    write_jsonl(bp, beside_name, cell("executorch-mlx", "m/A", et_pin))
    rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
    r = res[os.path.basename(bp)]
    ok(r["verdict"] == "HOLD" and "engine-stamp" in rules(r)
       and any("no beside row of the cells file claims it" in f["detail"] for f in r["findings"]),
       f"a beside capture no row claims, stamping the pin: {r['verdict']} ({sorted(rules(r))})")
    os.remove(os.path.join(bp, beside_name))
    write_jsonl(bp, missing_name, cell("executorch-mlx", "m/A", missing_tag))

    # A missing cells file cannot establish which release a beside capture should stamp.
    os.remove(bcells)
    os.remove(os.path.join(bp, missing_name))
    for stamp in (beside_tag, et_pin):
        write_jsonl(bp, beside_name, cell("executorch-mlx", "m/A", stamp))
        rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
        r = res[os.path.basename(bp)]
        ok(rc == 1 and r["verdict"] == "HOLD" and rules(r) == {"engine-stamp"}
           and any("cells file was missing" in f["detail"] for f in r["findings"]),
           f"missing cells file, beside stamps {stamp}: {r['verdict']} ({sorted(rules(r))})")

    os.remove(os.path.join(bp, beside_name))
    write_jsonl(bp, pinned_name, cell("executorch-mlx", "m/A", beside_tag))
    rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
    r = res[os.path.basename(bp)]
    ok(rc == 1 and r["verdict"] == "HOLD" and rules(r) == {"engine-stamp"}
       and any("cells file was missing" in f["detail"] for f in r["findings"]),
       f"missing cells file, stamp differs from the pin: {r['verdict']} ({sorted(rules(r))})")
    write_jsonl(bp, pinned_name, cell("executorch-mlx", "m/A", et_pin))
    rc, res, out = run([ba, bp], history=hist, beside_registry=beside_registry)
    r = res[os.path.basename(bp)]
    ok(rc == 0 and r["verdict"] == "PASS" and not rules(r),
       f"missing cells file, ordinary pinned capture: {r['verdict']} ({sorted(rules(r))})")


def asked_cells_cases(tmp, raw, hist):
    print("--- what the cells file asked for reaches the check of the sitting: the context and the number of passes")
    asked = os.path.join(tmp, "asked.cells")
    with open(asked, "w") as fh:
        fh.write(f"mac llama.cpp {LLAMA_MODEL} short-chat context-tokens=2048\n")
    a = anchor_dir(raw, "2099-01-20-dashboard-v1-m4max-anchor-mac")
    p = payload_dir(raw, "2099-01-20-dashboard-v1-m4max-mac", os.path.basename(a), cells=asked)
    name = jsonl_of(cell("llama.cpp", LLAMA_MODEL, LLAMA))
    for context, passes, expected, marked in ((2048, 4, set(), []), (1536, 4, {"context-off"}, []), (2048, 2, set(), ["too-few-passes"])):
        records = cell("llama.cpp", LLAMA_MODEL, LLAMA)[:passes]
        for r in records:
            r["metrics"]["contextTokensConfigured"] = context
        write_jsonl(p, name, records)
        rc, res, out = run([a, p], history=hist)
        r = res[os.path.basename(p)]
        ok(rules(r) == expected and r["verdict"] == ("HOLD" if expected else "PASS") and [m["rule"] for m in r["marks"]] == marked,
           f"asked for 2048 and four passes, {passes} passes at {context}: {r['verdict']} ({sorted(rules(r))}, marked {marked})")


def two_tries_cases(tmp, raw, hist):
    print("--- a cell whose number would be its first pass, or two tries at once: held; with passes enough the missing mark is only said")
    a = anchor_dir(raw, "2099-01-26-dashboard-v1-m4max-anchor-mac")
    p = payload_dir(raw, "2099-01-26-dashboard-v1-m4max-mac", os.path.basename(a))
    name = jsonl_of(cell("llama.cpp", LLAMA_MODEL, LLAMA))
    unmarked = lambda n: [dict(r, metrics={**r["metrics"], "coldRun": False}) for r in cell("llama.cpp", LLAMA_MODEL, LLAMA)[:n]]  # noqa: E731
    before = lambda r: (datetime.datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))  # noqa: E731
                        - datetime.timedelta(hours=4.5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    early = [dict(r, timestamp=before(r), metrics={**r["metrics"], "decodeTokensPerSecond": 46.0}) for r in cell("llama.cpp", LLAMA_MODEL, LLAMA)]
    for what, records, held, marked in (("two passes, none marked as the first", unmarked(2), {"first-pass-counts"}, []),
                                        ("four, none marked", unmarked(4), set(), ["no-first-pass"]),
                                        ("an earlier try, 4.5 hours before", early + cell("llama.cpp", LLAMA_MODEL, LLAMA), {"sitting-time"}, [])):
        write_jsonl(p, name, records)
        rc, res, out = run([a, p], history=hist)
        r = res[os.path.basename(p)]
        ok(rules(r) == held and r["verdict"] == ("HOLD" if held else "PASS") and [m["rule"] for m in r["marks"]] == marked,
           f"{what}: {r['verdict']} ({sorted(rules(r))}, marked {[m['rule'] for m in r['marks']]})")


def another_bundle_cases(tmp, raw, hist):
    print("--- a Core AI folder with another export than the last sitting's: read from session_provenance.txt of the dirs beside it")
    line = "core-ai bundle core-ai/toy-stock-ctx2048: /x/stock_toy main=toy.aimodel main.hash={} asset_bytes=1 compiled=2026-10-08\n"
    old, new = "a" * 64, "b" * 64
    for day, key, digest, expected in ((21, "m4max", old, False), (22, "m4max", old, False), (23, "m4max", new, True),
                                       (24, "iphone18pro", "c" * 64, False), (25, "iphone18pro", new, True)):     # a phone's is compiled for its own chip
        a = anchor_dir(raw, f"2099-01-{day}-dashboard-v1-m4max-anchor-mac")
        p = payload_dir(raw, f"2099-01-{day}-dashboard-v1-m4max-mac", os.path.basename(a), records=cell("llama.cpp", LLAMA_MODEL, LLAMA))
        with open(os.path.join(p, "SESSION.json")) as fh:
            session = json.load(fh)
        with open(os.path.join(p, "SESSION.json"), "w") as fh:
            json.dump({**session, "started": f"2099-01-{day} 08:00:00", "device_key": key}, fh)
        with open(os.path.join(p, "session_provenance.txt"), "w") as fh:
            fh.write(line.format(digest))
        rc, res, out = run([a, p], history=hist)
        r = res[os.path.basename(p)]
        ok(("another-bundle" in rules(r)) == expected, f"{key}: the export {digest[:4]} on day {day}: {r['verdict']} ({sorted(rules(r))})")


def moved_cases(tmp, raw):
    print("--- a cell whose number moved: a mark where an iPhone was hot the last time, is cool now and faster, else a hold")
    import build_summary
    cool = [(v, "nominal", "nominal") for v in (39.3, 39.6, 39.7, 39.8)]
    hot = [(40.4, "nominal", "nominal"), (40.5, "nominal", "nominal"), (23.9, "nominal", "fair"), (21.3, "fair", "fair")]
    slow = [(v, "nominal", "nominal") for v in (24.1, 24.0, 23.9, 23.8)]
    for i, (what, end, before, after, held) in enumerate((
            ("hot, then cool and faster", "ios", hot, cool, False), ("cool, then hot and slower", "ios", cool, hot, True),
            ("cool both times, faster", "ios", slow, cool, True), ("hot, then cool and slower still", "ios", hot, [(v / 2, a, b) for v, a, b in slow], True),
            ("hot, then cool and faster than any pass of the hot launch", "ios", hot, [(v * 2, a, b) for v, a, b in cool], True),
            ("a Mac, hot, then cool and faster", "mac", hot, cool, True), ("a Mac, faster with another number of threads", "mac", slow, cool, None))):
        def records(passes, threads):
            made = cell("llama.cpp", LLAMA_MODEL, LLAMA)
            for r, (speed, first, last) in zip(made, passes):
                r["metrics"].update(decodeTokensPerSecond=speed, initialThermalState=first, finalThermalState=last)
                r["device"] = dict(IOS_DEVICE) if end == "ios" else r["device"]
                if held is None:        # measured in another way: neither held nor marked
                    r.setdefault("conditions", {})["cpuThreads"] = threads
            return made
        day, name = f"2099-03-{i + 10}", f"dashboard-v1-{'iphone18pro' if end == 'ios' else 'm4max'}"
        a = (ios_anchor if end == "ios" else anchor_dir)(raw, f"{day}-{name}-anchor-{end}")
        d = campaign(raw, f"{day}-{name}-{end}")
        session(d, "payload", os.path.basename(a))
        write_jsonl(d, "llama_cpp.jsonl", records(after, 8))
        # the sitting before it, as the summary has it
        old = [build_summary.device_row(os.path.join(d, "a.jsonl"), dict(r, timestamp=re.sub(r"^\d{4}", "2025", r["timestamp"])), {},
                                        campaign=f"results/raw/2025-03-01-{name}-{end}") for r in records(before, 4)]
        history = os.path.join(tmp, f"moved-{i}.csv")
        with open(history, "w", newline="") as fh:
            table = csv.DictWriter(fh, list(old[0]))
            table.writeheader()
            table.writerows(old)
        rc, res, out = run([a, d], history=history)
        r = res[os.path.basename(d)]
        marks = [m["detail"] for m in r["marks"] if m["rule"] == "cell-moved"]
        ok(("cell-moved" in rules(r)) == bool(held) and bool(marks) == (held is False) and all("where the phone was hot" in m for m in marks),
           f"{what}: {'held' if held else 'marked' if held is False else 'passed'} ({sorted(rules(r))}; {marks})")
        if held:
            ok(r["verdict"] == "HOLD" and [f.get("records") for f in r["findings"] if f["rule"] == "cell-moved"] == [["llama_cpp.jsonl"]],
               f"cell-moved names the changed cell's records ({what})")
        if marks:
            said = subprocess.run([sys.executable, CHECK, d, "--history", history, "--user", "testuser", "--allow-list", os.devnull],
                                  capture_output=True, text=True).stdout
            ok(said.count("mark cell-moved: ") == len(marks), f"the console names it too: {[ln.strip() for ln in said.splitlines() if 'mark ' in ln]}")


def phone_moved_cases(tmp):
    import build_summary
    import changed
    import sitting_facts
    # Even on a very variable row a third down always counts, a quarter need not.
    limit = sitting_facts.phone_moved(150)
    ok(limit == 50 and 25 < changed.least(limit, -25) < 40, "a wide row keeps the one-third rule")
    print("--- a phone's row that moved further than it does by itself: a mark for every engine, never a hold")
    raw = os.path.join(tmp, "phone-moved", "results", "raw")
    os.makedirs(raw)
    long = "long-context-1024-gen256"

    def unit(name, speeds, minutes=0, task="short-chat", runtime="llama.cpp", two_pass=False, sha="a" * 64, prompt=1000, **conditions):
        made = marked(gate_unit(raw, name, "fake/" + name.split("-")[6], [prompt] * 4, minutes=minutes, runtime=runtime, engine="b1", accel="log-dynamic",
                                sha=sha, two_pass=two_pass), {}, phone=True, **conditions)
        folder = os.path.join(made, "app-path-android")
        for f, speed in zip(sorted(f for f in os.listdir(folder) if f.endswith(".json")), (99.0, *speeds)):
            with open(os.path.join(folder, f)) as fh:
                rec = json.load(fh)
            rec["task"] = task
            rec["metrics"].update(decodeTokensPerSecond=speed, **(dict(promptTokenCount=1355, generatedTokenCount=256) if task == long else {}))
            rec["conditions"]["protocolFlags"] = []
            with open(os.path.join(folder, f), "w") as fh:
                json.dump(rec, fh)
        return made

    usual, fallen = (71.0, 71.5, 72.0), (42.0, 43.0, 44.0)
    cases = (("fell by 40 %", usual, fallen, {}, {}, ["reply speed 43.0, 0.60 times the 71.5"]),
             ("rose by 40 %", usual, (99.0, 100.0, 101.0), {}, {}, ["reply speed 100.0, 1.40 times the 71.5"]),
             ("rose by 12 %, more than the row does by itself, but less than 1.25 times", usual, (79.0, 80.0, 81.0), {}, {}, []),
             ("fell by 18 %, so too", usual, (58.0, 58.5, 59.0), {}, {}, []),
             ("fell by 22 %", usual, (55.0, 55.5, 56.0), {}, {}, ["reply speed 55.5, 0.78 times the 71.5"]),
             ("fell by 3 %, inside what the row does by itself", usual, (69.0, 69.2, 69.5), {}, {}, []),
             ("a run of the old sitting among the new ones", (42.5, 71.5, 72.0), fallen, {}, {}, []),
             ("two runs", usual, fallen[:2], {}, {}, []),
             ("another file of the same name", usual, fallen, {}, dict(sha="b" * 64), None),
             ("a second pass against a first one", usual, fallen, {}, dict(two_pass=True), None),
             ("another number of threads", usual, fallen, dict(cpuThreads=4), dict(cpuThreads=8), None),
             ("another engine, its prompt speed too", usual, fallen, dict(runtime="executorch-xnnpack", task=long, prompt=1000),
              dict(runtime="executorch-xnnpack", task=long, prompt=100), ["reply speed 43.0", "prompt speed 100.0, 0.10 times the 1000.0"]),
             ("the 1K text fell by a quarter, past the limit counted for its row", usual, (53.0, 54.0, 55.0), dict(task=long), dict(task=long),
              ["reply speed 54.0, 0.76 times the 71.5"]),
             ("the same, by 40 %", usual, fallen, dict(task=long), dict(task=long), ["reply speed 43.0, 0.60 times the 71.5"]),
             ("stored records that are none", usual, fallen, {}, {}, None))
    old, new = [], []
    for n, (_, before, after, then, now_, _) in enumerate(cases):
        old.append(unit(f"2099-08-02-dashboard-v1-s26-m{n}-android", before, minutes=-120, **then))
        new.append(unit(f"2099-08-03-dashboard-v1-s26-m{n}-android", after if len(after) == 3 else (*after, 0), **now_))
    history = os.path.join(tmp, "phone-moved.csv")
    rows = [dict(build_summary.device_row(path, json.load(open(path)), {}, campaign=f"results/raw/{os.path.basename(d)}"),
                 source=f"results/raw/{os.path.relpath(path, raw)}")
            for d in old for path in sorted(glob.glob(os.path.join(d, "app-path-android", "*.json")))]
    with open(history, "w", newline="") as fh:
        table = csv.DictWriter(fh, list(rows[0]))
        table.writeheader()
        table.writerows(rows)
    for path, broken in zip(sorted(glob.glob(os.path.join(old[-1], "app-path-android", "*.json"))), ("[]", "null", '{"conditions": "none"}', '{"conditions": {"launches": [null]}}')):
        with open(path, "w") as fh:
            fh.write(broken)
    rc, res, out = run(new, history=history)
    for d, (what, _, _, _, _, expected) in zip(new, cases):
        r = res[os.path.basename(d)]
        marks = [m["detail"] for m in r["marks"] if m["rule"] == "cell-moved"]
        said = any(n.startswith("cell-moved: ") and "not compared" in n for n in r["notes"])
        ok("cell-moved" not in rules(r) and len(marks) == len(expected or []) and all(e in m for e, m in zip(expected or [], marks)) and said == (expected is None),
           f"{what}: {marks or [n for n in r['notes'] if n.startswith('cell-moved: ')] or 'no mark'}")
        ok(all(("is named in any case" in m) == (float(re.search(r"by up to ([0-9.]+) %", m)[1]) > 100 / 3) for m in marks), f"{what}: the line of a third is said where it is the one")


def pins_taken_cases(tmp, hist):
    """A sitting of a checkout whose version pins moved between its evening step and its first record."""
    print("--- the pins a sitting began with (SESSION.json \"pins\"): a pin that moved after them does not judge it")
    if LITERT_MAC != NEWEST:
        print(f"  skip  the Mac's LiteRT-LM pin {LITERT_MAC} is not the newest release {NEWEST}")
        return
    top = os.path.join(tmp, "pins-checkout")
    raw = os.path.join(top, "results", "raw")
    os.makedirs(raw)
    at = lambda hours: (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)).isoformat(timespec="seconds")     # noqa: E731

    def git(*args, when=0):
        env = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_COMMITTER_DATE=at(when), GIT_AUTHOR_DATE=at(when))
        return subprocess.run(["git", "-C", top, "-c", "user.name=t", "-c", "user.email=t@localhost", *args], check=True,
                              capture_output=True, text=True, env=env).stdout.strip()

    def pinned(tag, when, branch=None):
        for rel in ("android/engine-pins.json", "environment.lock.json"):
            os.makedirs(os.path.dirname(os.path.join(top, rel)), exist_ok=True)
            with open(os.path.join(ROOT, rel)) as src, open(os.path.join(top, rel), "w") as out:
                out.write(re.sub(rf'"{re.escape(NEWEST)}"', f'"{tag}"', src.read()))
        git("add", "android", "environment.lock.json")
        git("commit", "-q", "-m", f"pins {tag}", when=when)
        return git("rev-parse", "HEAD")
    git("init", "-q", "-b", "main")
    old = pinned(NEWEST, -48)
    git("checkout", "-q", "-b", "elsewhere")
    pinned("v98.0.0", -47)
    foreign = pinned(NEWEST, -46)
    git("checkout", "-q", "main")
    pinned("v99.0.0", -4)
    evening = {"commit": old, "on_main_at": at(-6)}
    for n, (what, pins, good) in enumerate((
            ("the evening step's", evening, True), ("none noted", None, False),
            ("of a commit this branch never had", dict(evening, commit=foreign), False),
            ("taken three days before", dict(evening, on_main_at=at(-72)), False),
            ("taken after its first record", dict(evening, on_main_at=at(1)), False), ("not a time", dict(evening, on_main_at="?"), False))):
        d = payload_dir(raw, f"2099-07-0{n + 1}-dashboard-v1-m4max-mac", "none", records=cell("litert-lm", "litert-community/Qwen3-1.7B", NEWEST),
                        **({"pins": pins} if pins else {}))
        _, res, out = run([d], history=hist)
        found = rules(res[os.path.basename(d)]) & {"engine-stamp", "pin-drift"}
        ok(found == (set() if good else {"engine-stamp", "pin-drift"}), f"pins {what}: {sorted(found) or 'no pin rule'}")


def iphone_pairs(tmp, raw, hist):
    """The two pinned launches take the place of a separate anchor only for their own row."""
    from pathlib import Path
    import iphone_beside as phone
    old, tag = llama_pin_of("ios")[0], "b99999"
    model = "example/Small"
    cells = Path(tmp) / "short.cells"
    cells.write_text(f"ios llama.cpp {model} short-chat\n")
    row, = phone.rows_of(cells, "llama.cpp")
    apps = [dict(number=f"20260101.{n}", commit="a", code={}, xcode="x", sdk="s", engines={"llama.cpp": version},
                 stamps={"llama.cpp": version}, beside=None if n == 1 else f"llama.cpp={tag}") for n, version in enumerate((old, tag), 1)]
    out = Path(campaign(raw, "two-apps"))
    for n, side in enumerate(phone.BLOCKS):
        app = apps[side == "new"]
        folder = phone.folder_of(out, n) / "device-jsonl"
        folder.mkdir(parents=True)
        for i in range(4):
            record = mac_record("llama.cpp", model, app["stamps"]["llama.cpp"], cold=not i, minutes=n * 4 + i,
                                device=dict(IOS_DEVICE, appBuild=app["number"]))
            (folder / f"{n}_{i}.json").write_text(json.dumps(record))
    assert phone.close(out, *apps, [row]) == 1
    began = now()
    phone.session(out, dict(beside=apps[1]["beside"], phone="test", cells=str(cells), blocks=[dict(began=began)]), [row])
    directory = Path(raw) / phone.session_name(began[:10], "test", "llama.cpp", tag)
    def verdict():
        rc, results, log = run([str(directory)], history=hist)
        r = results[directory.name]
        return r["verdict"], rules(r)
    got = verdict()
    ok(got == ("PASS", set()), f"the four launches pass without another anchor {got}")
    path = next(directory.glob("device-jsonl/*__beside*.json"))
    original = json.loads(path.read_text())
    for key, value in (("engineVersion", old), ("id", "other"), ("device", dict(IOS_DEVICE, appBuild=apps[0]["number"]))):
        path.write_text(json.dumps(dict(original, **{key: value})))
        ok("beside-pair" in verdict()[1], f"a capture with another {key} cannot count")
    path.write_text(json.dumps(original))
    manifest = directory / "beside_pairs.json"
    good = manifest.read_text()
    changed = json.loads(good)
    changed["pairs"][0]["programs"]["new"]["engines"]["llama.cpp"] = "b123"
    manifest.write_text(json.dumps(changed))
    ok("beside-pair" in verdict()[1], "the second app must name the release the records name")
    manifest.write_text(good)
    cells.write_text("ios llama.cpp example/Other short-chat\n")
    ok("beside-pair" in verdict()[1], "the short list has to ask for this row")


def pair_cases(tmp, raw, hist):
    print("--- beside-pair: a new release's half of a two-program pair, and nothing of it in the pinned cell")
    new, model = "b999999", LLAMA_MODEL
    cells = os.path.join(tmp, "pair.cells")
    row = f"mac llama.cpp {model} short-chat"
    with open(cells, "w") as fh:
        fh.write(f"{row}\n{row} beside={new}\n")
    pinned = cell("llama.cpp", model, LLAMA)
    name = jsonl_of(pinned)[:-len(".jsonl")] + f"_beside{new}.jsonl"
    a = anchor_dir(raw, "2099-01-11-dashboard-v1-m4max-anchor-mac")
    p = payload_dir(raw, "2099-01-11-dashboard-v1-m4max-mac", os.path.basename(a), records=pinned, cells=cells)

    def judge(records, entry=None, **over):
        """The payload with this capture of the new release and this pair in its list."""
        write_jsonl(p, name, records)
        pair = {"runtime": "llama.cpp", "model": model, "task": "short-chat", "tag": new, "pinned": LLAMA, "counts": True,
                "capture": name, "changePct": {"decode": 3.0}, "launches": [
                    {"side": "old", "ids": [r["id"] for r in pinned]}, {"side": "new", "ids": [r["id"] for r in records]}], **over}
        with open(os.path.join(p, "beside_pairs.json"), "w") as fh:
            json.dump({"schema": 1, "pairs": [pair] if entry is None else entry}, fh)
        rc, res, _ = run([a, p], history=hist)
        r = res[os.path.basename(p)]
        return r["verdict"], rules(r), " | ".join(f["detail"] for f in r["findings"]), " | ".join(r["notes"])

    twin = lambda **kw: cell("llama.cpp", model, new, **kw)
    verdict, found, _, notes = judge(twin())
    ok((verdict, found) == ("PASS", set()) and f"{LLAMA} -> {new}, decode +3.0 %" in notes,
       f"a pair that counts passes, one arm with two releases in one session: {verdict} ({sorted(found)})")
    # a pair with three launches a side: every launch of the new release is in its capture, and the pair names them all
    three = [twin(), twin(), twin()]
    launches = [{"side": side, "ids": [r["id"] for r in rows]} for side, rows in (
        ("old", pinned), ("new", three[0]), ("new", three[1]), ("old", []), ("old", []), ("new", three[2]))]
    whole = [r for rows in three for r in rows]
    verdict, found, _, notes = judge(whole, launches=launches)
    ok((verdict, found) == ("PASS", set()) and f"{LLAMA} -> {new}, decode +3.0 %" in notes,
       f"a pair with three launches a side passes too: {verdict} ({sorted(found)})")
    verdict, found, detail, _ = judge(whole[:-1], launches=launches)
    ok((verdict, found) == ("HOLD", {"beside-pair"}) and "not the ones the pair was judged on" in detail,
       f"a capture that misses a run of the third launch: {verdict} ({sorted(found)})")
    for what, records, over, words in (
            ("no pair for the capture", twin(), {"entry": []}, "no pair that counts for it"),
            ("a refused pair", twin(), {"counts": False}, "no pair that counts for it"),
            ("the pinned release in the new one's capture", cell("llama.cpp", model, LLAMA), {}, f"stamp {LLAMA}, the pair {new}"),
            ("other records than the pair's", twin(), {"launches": []}, "not the ones the pair was judged on")):
        verdict, found, detail, _ = judge(records, **over)
        ok((verdict, found) == ("HOLD", {"beside-pair"}) and words in detail, f"{what}: {verdict} ({sorted(found)})")
    odd = twin()
    odd[0].setdefault("conditions", {})["protocolFlags"] = ["never-heard-of"]
    verdict, found, _, notes = judge(odd)
    ok((verdict, found) == ("PASS", set()) and "'never-heard-of' is not in TABLE" in notes,
       f"a flag of the new release that no reader knows: {verdict} ({sorted(found)}), a note")
    # what the new release answers holds nothing: the text screen names its runs, and the pinned ones pass as they are
    loop = twin()
    for r in loop:
        r["outputSample"] = "It answers on the phone itself and keeps your data private. " * 8
    verdict, found, _, notes = judge(loop)
    screen = (screen_of(p) or {"cells": {}})["cells"]
    runs = {i: rule for c in screen.values() for i, rule in c["run_rules"].items()}
    ok((verdict, found) == ("PASS", set()) and all("reply-loop" in runs.get(r["id"], []) for r in loop)
       and all(runs.get(r["id"]) == [] for r in pinned), f"a new release that loops: {verdict} ({sorted(found)}), its runs fail the text screen")
    long = twin()
    for r in long:
        r["parameters"], r["metrics"]["generatedTokenCount"] = {"maxTokens": 128}, 200
    verdict, found, _, notes = judge(long)
    ok((verdict, found) == ("PASS", set()) and "beside the pinned release: gen-budget: " in notes,
       f"a new release that answers past the budget: {verdict} ({sorted(found)}), a note")
    with open(cells, "w") as fh:
        fh.write(f"{row}\n")
    verdict, found, detail, _ = judge(twin())
    ok((verdict, found) == ("HOLD", {"beside-pair"}) and "no beside row of the cells file claims it" in detail,
       f"a capture no line asked for: {verdict} ({sorted(found)})")


def check_drafter_count(tmp):
    from session_check import Check
    path = campaign(tmp, "drafter-count")
    reply = "On-device AI can run locally on a phone and read its photos without sending them to the cloud."
    off = mac_record("litert-lm-drafter-off", GEMMA, LITERT_MAC, sample=None)
    on = mac_record("litert-lm-drafter-on", GEMMA, LITERT_MAC, sample=None,
                    conditions={"speculativeDecoding": True, "drafter": {"guessedTokens": 12, "acceptedTokens": 9}})
    for record, tokens in ((off, 31), (on, 35)):
        record["decodedText"] = reply
        record["metrics"]["generatedTokenCount"] = tokens
    for other, expected in ((reply, ["drafter-token-count"]), (reply + " It works offline.", []), (None, [])):
        if other is None:
            del on["decodedText"]
        else:
            on["decodedText"] = other
        for record in (off, on):
            write_jsonl(path, record["runtime"] + ".jsonl", [record])
        check = Check(path, {"dir_rows": {}, "screens": {}, "repos": {}})
        check.check_drafter_counts()
        ok([f["rule"] for f in check.findings] == expected, f"same replies with different token counts: {check.findings}")
        if expected:
            ok("31 tokens without the helper and 35 with it" in check.findings[0]["detail"], "the finding names both token counts")

    on["decodedText"] = reply
    for part, key in (("model", "sha256"), ("conditions", "promptVersion")):
        for record, word in ((off, "a"), (on, "b")):
            record.setdefault(part, {})[key] = word * 64
            write_jsonl(path, record["runtime"] + ".jsonl", [record])
            del record[part][key]
        check = Check(path, {"dir_rows": {}, "screens": {}, "repos": {}})
        check.check_drafter_counts()
        ok(not check.findings, f"two halves with different {key} do not form a pair")


def main():
    tmp = tempfile.mkdtemp(prefix="session-check-selftest-")
    check_mac_prefill(tmp)
    check_windows_prefill(tmp)
    check_drafter_count(tmp)
    raw = os.path.join(tmp, "results", "raw")
    os.makedirs(raw)
    from session_check import Check, load_records
    path = os.path.join(tmp, "retry", "raw", "2099-01-03-fixture-android")
    folder = os.path.join(path, "app-path-android")
    os.makedirs(folder)
    stem = "llama.cpp_fixture_model_short-chat_2099-01-03T00-0"
    with open(os.path.join(folder, "session_provenance.txt"), "w") as fh:
        fh.write("gate retry llama.cpp fixture/model short-chat verdict=HOT\n")
    for minute, suffix, state in ((1, ".json.attempt1", "serious"), (2, ".json", "nominal")):
        with open(os.path.join(folder, f"{stem}{minute}-00_run1{suffix}"), "w") as fh:
            json.dump({"id": str(minute), "runtime": "llama.cpp", "task": "short-chat", "model": {"id": "fixture/model"},
                       "device": {"systemName": "Android", "modelIdentifier": "fixture"},
                       "timestamp": f"2099-01-03T00:0{minute}:00Z", "conditions": {},
                       "metrics": {"decodeTokensPerSecond": 20, "promptTokensPerSecond": 100, "initialThermalState": state}}, fh)
    checked = Check(path, {"dir_rows": {}, "screens": {}, "repos": {}}).dir_rows(os.path.basename(path))
    ok([(r["made_again"], "began-hot" in r["run_flags"].split(",")) for r in checked] == [("first", True), ("again", False)]
       and len(load_records(path)) == 1,
       "the checker's published numbers see both attempts and mark the hot start, only the final attempt counts for progress")
    hist = os.path.join(tmp, "device-runs.csv")
    with open(hist, "w") as fh:
        fh.write("campaign,platform,engine_version,runtime,model_id,task,prompt_tokens,text_check,model_file,"
                 "prompt_version\n")
        for i in range(3):
            fh.write(f"results/raw/old-{i}-mac,mac,{LLAMA},llama.cpp,{LLAMA_MODEL},short-chat,19,,\n")
        # the same model id on another file read 9 tokens (a bundle whose template drops the user turn)
        for i in range(3):
            fh.write(f"results/raw/old-file-{i}-mac,mac,{LLAMA},llama.cpp,{LLAMA_MODEL},short-chat,9,,other-file.gguf\n")
        # the 1K task's first text (no version, the "passage above" tail) read 1338 tokens
        for i in range(3):
            fh.write(f"results/raw/old-1k-{i}-mac,mac,{LLAMA},llama.cpp,{LLAMA_MODEL},{TASK_1K},1338,,,\n")

    print(f"--- LEADER, the platform of the LiteRT-LM-only cases: {LEADER_WHY}")
    if LEADER_PLATFORM is None:
        ok(False, "no LEADER: the protocol-off cases are not built (a registry where no platform's "
                  "LiteRT-LM pin is the newest release FAILs every LiteRT-LM cell on pin-drift)")

    print("--- prompt history is keyed by the artifact file (2026-10-19: one model id, two files)")
    fa = anchor_dir(raw, "2099-01-03-dashboard-v1-m4max-anchor-mac")
    recs_new = cell("llama.cpp", LLAMA_MODEL, LLAMA)
    for r in recs_new:
        r.setdefault("model", {})["file"] = "new-file.gguf"
        r["metrics"]["harnessStamp"] = "2026-07-30-protocol-r4"
        r["provenance"] = {"runnerForm": 2}
    fp = payload_dir(raw, "2099-01-03-dashboard-v1-m4max-mac", os.path.basename(fa), records=recs_new)
    rc, res, out = run([fa, fp], history=hist)
    r = res[os.path.basename(fp)]
    ok(r["verdict"] == "PASS" and any("4 of 4 records do not say" in n and "model.sha256" in n for n in r["notes"]),
       "missing conditions in form 2 get a note and the sitting passes")
    ok("prompt-tokens" not in rules(r) and clean(r, set()),
       f"a cell on a file the history has not seen reads its own prompt count, not another file's ({sorted(rules(r))})")
    recs_old = cell("llama.cpp", LLAMA_MODEL, LLAMA)
    for r in recs_old:
        r.setdefault("model", {})["file"] = "other-file.gguf"
    fp2 = payload_dir(raw, "2099-01-04-dashboard-v1-m4max-mac", os.path.basename(anchor_dir(raw, "2099-01-04-dashboard-v1-m4max-anchor-mac")), records=recs_old)
    rc, res, out = run([os.path.join(raw, "2099-01-04-dashboard-v1-m4max-anchor-mac"), fp2], history=hist)
    r = res[os.path.basename(fp2)]
    ok("prompt-tokens" in rules(r) and clean(r, {"prompt-tokens"}),
       f"the same file's history (9 tokens) holds a 19-token cell on it ({sorted(rules(r))})")

    print("--- prompt history is keyed by the prompt version (2026-10-19: the 1K task's tail changed under its id)")

    def cell_1k(prompt, version):
        recs = [headline(r) for r in cell("llama.cpp", LLAMA_MODEL, LLAMA, task=TASK_1K, prompt=prompt)]
        for r in recs:
            if version:
                r["conditions"] = {"promptVersion": version}
        return recs
    va = anchor_dir(raw, "2099-01-05-dashboard-v1-m4max-anchor-mac")
    vp = payload_dir(raw, "2099-01-05-dashboard-v1-m4max-mac", os.path.basename(va),
                     records=cell_1k(1360, "noref-2026-10-19"))
    rc, res, out = run([va, vp], history=hist)
    r = res[os.path.basename(vp)]
    ok("prompt-tokens" not in rules(r) and "prompt-newtag" not in rules(r) and clean(r, set())
       and any("at prompt version noref-2026-10-19" in n for n in r["notes"]),
       f"the first sitting with a new prompt version reads no history (a note), not the old text's 1338 "
       f"({sorted(rules(r))})")
    ua = anchor_dir(raw, "2099-01-06-dashboard-v1-m4max-anchor-mac")
    up = payload_dir(raw, "2099-01-06-dashboard-v1-m4max-mac", os.path.basename(ua), records=cell_1k(1360, None))
    rc, res, out = run([ua, up], history=hist)
    r = res[os.path.basename(up)]
    ok("prompt-tokens" in rules(r) and clean(r, {"prompt-tokens"}),
       f"a record that names no version is held to the unversioned history (1338) ({sorted(rules(r))})")

    print("--- a week on another Mac: held to its own prompt counts, and the weekly job's Mac to its own")
    both = os.path.join(tmp, "two-macs.csv")
    shutil.copy(hist, both)
    with open(both, "a") as fh:
        for i in range(1, 10):
            fh.write(f"results/raw/2099-02-0{i}-cloud-week-m9-ultra-mac,mac,{LLAMA},llama.cpp,{LLAMA_MODEL},short-chat,20,,,\n")
    for day, table, prompt, rule, why in ((1, hist, 20, None, "its first week, a token longer than on the job's Mac"),
                                          (2, hist, 9, "prompt-newtag", "its first week, a prompt that lost its question"),
                                          (3, both, 20, None, "the count of its earlier weeks"),
                                          (4, both, 19, "prompt-tokens", "another count than in its earlier weeks")):
        week = campaign(raw, f"2099-03-0{day}-cloud-week-m9-ultra{'-r2' if day == 3 else ''}-mac")
        write_jsonl(week, "llama.jsonl", cell("llama.cpp", LLAMA_MODEL, LLAMA, prompt=prompt))
        session(week, "payload", None, device_key="cloud-week-m9-ultra", anchor=None, cells_expected=1, cells_with_records=1,
                cloud_week={"rows_without_number": []})
        r = run([week], history=table)[1][os.path.basename(week)]
        ok(r["kind"] == "job payload (own machine)" and clean(r, {rule} - {None}) and r["verdict"] == ("HOLD" if rule else "PASS"),
           f"{why}: {r['verdict']} ({r['kind']}, {sorted(rules(r))})")
    ja = anchor_dir(raw, "2099-03-05-dashboard-v1-m4max-anchor-mac")
    jp = payload_dir(raw, "2099-03-05-dashboard-v1-m4max-mac", os.path.basename(ja))
    r = run([ja, jp], history=both)[1][os.path.basename(jp)]
    ok(r["verdict"] == "PASS" and clean(r, set()), f"the job's own Mac: the other one has more rows and changes nothing ({sorted(rules(r))})")

    print("--- PASS: a clean Mac anchor + payload pair, the prompt as the history reads it")
    a = anchor_dir(raw, "2099-01-01-dashboard-v1-m4max-anchor-mac")
    p = payload_dir(raw, "2099-01-01-dashboard-v1-m4max-mac", os.path.basename(a))
    rc, res, out = run([a, p], history=hist)
    ok(rc == 0, f"exit 0 when every dir passes (got {rc})")
    for n in (os.path.basename(a), os.path.basename(p)):
        ok(res.get(n, {}).get("verdict") == "PASS" and clean(res.get(n), set()),
           f"{n}: PASS ({sorted(rules(res.get(n, {'findings': []})))})")
    ok(res[os.path.basename(p)]["samples"] and "on-device" in res[os.path.basename(p)]["samples"][0]["text"].lower(),
       "a sample per cell is listed for a person to read")

    named_build_cases(tmp, raw, hist)
    named_build_note_cases(tmp, hist)
    beside_stamp_cases(tmp, raw, hist)
    asked_cells_cases(tmp, raw, hist)
    another_bundle_cases(tmp, raw, hist)
    two_tries_cases(tmp, raw, hist)
    moved_cases(tmp, raw)
    phone_moved_cases(tmp)
    pins_taken_cases(tmp, hist)
    iphone_pairs(tmp, raw, hist)
    pair_cases(tmp, raw, hist)

    print("--- HOLD: one rule each")
    holds = {
        "partial": dict(cells_with_records=1),
        "verdict": dict(verdict="TIMEOUT", runner_exit=124),
        "prompt-tokens": dict(records=cell("llama.cpp", LLAMA_MODEL, LLAMA, prompt=8)),
        "engine-stamp": dict(records=cell("litert-lm", "litert-community/Qwen3-1.7B", "v9.9.9")),
        "gen-budget": dict(records=[dict(r, metrics=dict(r["metrics"], generatedTokenCount=579))
                                    for r in cell("llama.cpp", LLAMA_MODEL, LLAMA)]),
    }
    for i, (rule, kw) in enumerate(holds.items()):
        aa = anchor_dir(raw, f"2099-02-{i + 1:02d}-dashboard-v1-m4max-anchor-mac")
        pp = payload_dir(raw, f"2099-02-{i + 1:02d}-dashboard-v1-m4max-mac", os.path.basename(aa), **kw)
        rc, res, out = run([aa, pp], history=hist)
        r = res[os.path.basename(pp)]
        ok(r["verdict"] == "HOLD" and rule in rules(r) and clean(r, {rule}, pin=rule in PIN_RULES),
           f"{rule}: HOLD ({sorted(rules(r))})")
        ok(rc == 1, f"{rule}: exit 1")
    from session_check import Check
    model = "litert-community/Qwen3-1.7B"
    records = cell("litert-lm", model, LITERT_MAC, n=2)
    for record, stamp in zip(records, ("+litert-file-sampler", "+litert-top1")):
        record["metrics"]["harnessStamp"] = "app" + stamp
    runs = [("a.jsonl", records[0]), ("b.jsonl", records[1])]
    ok(Check.row_records(f"FAIL litert-lm {model} short-chat sampler=top1 round=1", runs) == runs[1:],
       "A failed top-1 launch cannot count the file sampler's records.")

    aa = anchor_dir(raw, "2099-03-01-dashboard-v1-m4max-anchor-mac")
    pp = payload_dir(raw, "2099-03-01-dashboard-v1-m4max-mac", os.path.basename(aa))
    with open(os.path.join(pp, "FAILURES.txt"), "w") as fh:
        fh.write("FAIL core-ai core-ai/qwen3-1.7b-gpu short-chat round=1\n")
    with open(os.path.join(pp, "FLAGGED.txt"), "w") as fh:
        fh.write("GATE_FAIL litert-lm litert-community/Qwen3-1.7B short-chat first='COLLAPSE 28' "
                 "retry='LEVEL 20' (retry kept; ⚠ downstream)\n"
                 "GATE_FAIL mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat first='SPREAD 6.4' "
                 "retry='SPREAD 5.9' (retry kept; ⚠ downstream)\n"
                 "GATE_FAIL llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat first='LEVEL 34' "
                 "retry='SPREAD 6.1' (retry kept; ⚠ downstream)\n"
                 "GATE_FAIL llama.cpp unsloth/Qwen3-4B-GGUF short-chat first='LEVEL 34' "
                 "retry='HOT light' (retry kept; ⚠ downstream)\n")
    with open(os.path.join(pp, "session_provenance.txt"), "w") as fh:
        fh.write("cwd /Users/testuser/code/edge-llm-bench\n"
                 "gate retry llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat verdict=SPREAD 6.4 (block re-run, not interleaved)\n"
                 "no gate retry llama.cpp unsloth/Qwen3-4B-GGUF short-chat verdict=LEVEL 42 (below half of its last night; the re-runs are off "
                 "for this list: its records stay as they were measured)\n")
    rc, res, out = run([aa, pp], history=hist)
    r = res[os.path.basename(pp)]
    ok({"failures", "flagged", "user-name"} <= rules(r) and r["verdict"] == "HOLD"
       and clean(r, {"failures", "flagged", "user-name"}),
       f"a FAILURES line, a LEVEL retry and the account name in a path: HOLD ({sorted(rules(r))})")
    ok(any("SPREAD" in n for n in r["notes"]) and sum(f["rule"] == "flagged" for f in r["findings"]) == 1,
       "a SPREAD retry is a note (renders ⚠), the LEVEL retry the one flagged finding")
    ok([n for n in r["notes"] if n.startswith("gate: ")] == [
        "gate: llama.cpp unsloth/Qwen3-4B-GGUF short-chat verdict=LEVEL 42 (below half of its last night; the re-runs are off for this list: "
        "its records stay as they were measured)"], "a row the gate found slow and left as it is, its re-runs being off: a note, no finding")
    ok(sum("first='LEVEL 34'" in n for n in r["notes"]) == 2,
       "a slow first capture whose second one is back at its speed, uneven or warm, is a note")

    print("--- a reply that repeats itself: its number stands, so the gate's line is a note; broken characters have none: HOLD")
    one_line = "On-device AI keeps your data private on the phone, and it works offline without the cloud. " * 10
    line = f"GATE_FAIL llama.cpp {LLAMA_MODEL} short-chat verdict='DEGENERATE 4' (the reply repeats itself — not retried, a re-run repeats it too)"
    image = "vl-describe-catcouch-gen64"       # the tables do not ask its replies for a loop, so nothing would stand beside the number
    for day, reply, said, holds in (("25", one_line, line, False), ("26", "handling" * 30, line, True),
                                    ("30", one_line, line.replace("short-chat", image), True),
                                    ("27", one_line, line.replace(LLAMA_MODEL, "fake/none"), True),
                                    ("28", one_line, line.replace("DEGENERATE 4", "LEVEL 20"), True)):
        before = anchor_dir(raw, f"2099-03-{day}-dashboard-v1-m4max-anchor-mac")
        looped = payload_dir(raw, f"2099-03-{day}-dashboard-v1-m4max-mac", os.path.basename(before),
                             records=cell("llama.cpp", LLAMA_MODEL, LLAMA, sample=reply, task=said.split()[3]))
        with open(os.path.join(looped, "FLAGGED.txt"), "w") as fh:
            fh.write(said + "\n")
        got = run([before, looped], history=hist)[1][os.path.basename(looped)]
        note = any(n.startswith("FLAGGED (the reply repeats itself; the number stands with that beside it, in no order)") for n in got["notes"])
        ok(("flagged" in rules(got), got["verdict"], note) == (holds, "HOLD" if holds else "PASS", not holds),
           f"{said.split(chr(39))[1]} on {' '.join(said.split()[2:4])}, reply {reply[:9]!r}: {'HOLD' if holds else 'a note'} ({sorted(rules(got))}, {got['verdict']})")

    print("--- records that keep the first 200 characters of a reply: one note a sitting, with each cell and its runs")
    begun = ("A phone that runs the model itself answers without a network, keeps photographs and messages at home, and costs nothing "
             "for each question. Larger models still need a data centre, because they read far more text.")[:200]
    before = anchor_dir(raw, "2099-03-29-dashboard-v1-m4max-anchor-mac")
    looped = payload_dir(raw, "2099-03-29-dashboard-v1-m4max-mac", os.path.basename(before),
                         records=cell("llama.cpp", LLAMA_MODEL, LLAMA, sample=begun))
    kept = [mac_record("llama.cpp", LLAMA_MODEL, LLAMA, task=TASK_1K, sample=begun, prompt=1123, cold=i == 0, minutes=i) for i in range(4)]
    write_jsonl(looped, jsonl_of(kept), kept)
    got = run([before, looped], history=hist)[1][os.path.basename(looped)]
    cut = [n for n in got["notes"] if "reply-not-kept-whole" in n]
    ok(len(cut) == 1 and cut[0].startswith("replies: reply-not-kept-whole, counted: ") and cut[0].count(" 4 of 4 runs") == 2,
       f"two cells whose replies are cut: one note ({cut})")

    print("--- partial: the cells whose gate re-run release_by deferred are a note, any other missing cell a HOLD")
    dfr = [{"cell": "llama.cpp m/x short-chat", "verdict": "COLLAPSE 34", "row": "android llama.cpp m/x short-chat"}]
    da = anchor_dir(raw, "2099-03-02-dashboard-v1-m4max-anchor-mac")
    dp = payload_dir(raw, "2099-03-02-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=3,
                     cells_with_records=2, gate_deferred=dfr)
    with open(os.path.join(dp, "GATE_DEFERRED.txt"), "w") as fh:
        fh.write("GATE_DEFERRED llama.cpp m/x short-chat verdict=COLLAPSE 34 ~15 min would end 08:08:13, past the "
                 "deadline 07:58:00; 3 records quarantined, not re-run: row=android llama.cpp m/x short-chat\n")
    rc, res, out = run([da, dp], history=hist)
    r = res[os.path.basename(dp)]
    ok(rc == 0 and r["verdict"] == "PASS" and "partial" not in rules(r)
       and any("the gate deferred 1 re-run at release_by" in n for n in r["notes"])
       and any(n.startswith("GATE_DEFERRED: ") for n in r["notes"]),
       f"2 of 3 cells with records, the third deferred at release_by: PASS with two notes ({sorted(rules(r))})")
    da = anchor_dir(raw, "2099-03-03-dashboard-v1-m4max-anchor-mac")
    dp = payload_dir(raw, "2099-03-03-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=3,
                     cells_with_records=1, gate_deferred=dfr)
    rc, res, out = run([da, dp], history=hist)
    r = res[os.path.basename(dp)]
    ok(rc == 1 and r["verdict"] == "HOLD" and "partial" in rules(r) and clean(r, {"partial"}),
       f"1 of 3 with records and one deferred: one more is missing, HOLD partial ({sorted(rules(r))})")
    warm = [{"cell": "llama.cpp m/x native-benchmark-3072x256", "reason": "battery-38.0C-over-36C-after-15-min"}]
    stopped = [dict(warm[0], reason=warm[0]["reason"] + "-with-1-of-3-runs-made")]     # its record is one of the `have`
    for day, have, warm, want in ((4, 1, warm, "PASS"), (5, 0, warm, "HOLD"), (6, 1, stopped, "HOLD"), (7, 2, stopped, "PASS")):
        da = anchor_dir(raw, f"2099-10-0{day}-dashboard-v1-m4max-anchor-mac")
        dp = payload_dir(raw, f"2099-10-0{day}-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=3,
                         cells_with_records=have, gate_deferred=dfr, left_out=warm)
        rc, res, out = run([da, dp], history=hist)
        r = res[os.path.basename(dp)]
        ok(r["verdict"] == want and ("partial" in rules(r)) == (want == "HOLD")
           and any("1 left out for the phone's battery" in n and "the gate deferred 1 re-run" in n and "battery-38.0C-over-36C" in n for n in r["notes"]) == (want == "PASS" and warm is not stopped),
           f"{have} of 3 with records, one deferred, one left out for the battery{', stopped after a run' if warm is stopped else ''}: {want} ({sorted(rules(r))})")

    # the battery stopped the GPU row after a run, and left out the CPU row: the first one's entry bears the runtime's name, as the second one does
    gpu = {"row": "android llama.cpp m/x native-benchmark-3072x256 backend=gpu", "cell": warm[0]["cell"], "why": "few-runs", "said": "1 of 3", "again": "once", "recorded": True}
    da = anchor_dir(raw, "2099-03-24-dashboard-v1-m4max-anchor-mac")
    dp = payload_dir(raw, "2099-03-24-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=3, cells_with_records=2, not_run=[gpu],
                     left_out=[dict(stopped[0], cell="llama.cpp-gpu m/x native-benchmark-3072x256"), {**stopped[0], "reason": "battery-38.0C-over-36C-after-15-min"}])
    rc, res, out = run([da, dp], history=hist)
    r = res[os.path.basename(dp)]
    ok(r["verdict"] == "PASS", f"the GPU row was stopped after a run, the CPU row of the same name left out: nothing is missing ({sorted(rules(r))})")

    print("--- partial: a row whose model was not on the phone did not start: a note, any other missing cell a HOLD")
    gone = [{"cell": "core-ai core-ai/q short-chat", "why": "the model bundle q is not on the phone"}]
    for day, have, deferred, want in (("21", 2, None, "PASS"), ("22", 1, None, "HOLD"), ("23", 1, dfr, "PASS")):
        da = anchor_dir(raw, f"2099-03-{day}-dashboard-v1-m4max-anchor-mac")
        dp = payload_dir(raw, f"2099-03-{day}-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=3,
                         cells_with_records=have, rows_out=gone, **({"gate_deferred": deferred} if deferred else {}))
        rc, res, out = run([da, dp], history=hist)
        r = res[os.path.basename(dp)]
        said = [n for n in r["notes"] if "1 did not start: core-ai core-ai/q short-chat: the model bundle q is not on the phone" in n]
        ok(r["verdict"] == want and ("partial" in rules(r)) == (want == "HOLD") and len(said) == (want == "PASS"),
           f"{have} of 3 with records, one row not started{', one deferred' if deferred else ''}: {want} ({sorted(rules(r))}; {said})")

    print("--- partial: one list of the rows that did not run, each counted once")
    row = {"row": "mac llama.cpp m/x short-chat", "cell": "llama.cpp m/x short-chat"}
    reasons = [{"row": f"{row['row']} n={why}", "cell": f"{row['cell']} n={why}", "why": why, "said": f"said {why}"}
               for why in ("no-model", "no-tool", "release-left-out", "gate-deferred", "a-word-of-tomorrow", "no-file")]
    for day, exp, listed, want in (("07", 7, reasons, "PASS"), ("08", 8, reasons, "HOLD"),
                                   ("12", 3, [{**row, "why": "no-tool"}, {**row, "why": "gate-deferred"}], "HOLD"),
                                   ("09", 2, [{**reasons[2], "recorded": True}], "HOLD"),
                                   ("10", 2, [{**row, "why": "no-number"}], "HOLD"), ("11", 2, [], "HOLD")):
        da = anchor_dir(raw, f"2099-03-{day}-dashboard-v1-m4max-anchor-mac")
        dp = payload_dir(raw, f"2099-03-{day}-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=exp,
                         cells_with_records=1, not_run=listed)
        rc, res, out = run([da, dp], history=hist)
        r = res[os.path.basename(dp)]
        said = next((n for n in r["notes"] if n.startswith(f"1 of {exp} cells with records: ")), "")
        ok(r["verdict"] == want and ("partial" in rules(r)) == (want == "HOLD") and bool(said) == (want == "PASS")
           and all(words in said for words in (("the gate deferred 1 re-run at release_by", "1 not run, the engine was not on the "
                                               "phone", "1 did not start: ", "1 did not start, the model file is not on this host: ", "1 of a newer release left out: ", "said release-left-out",
                                               "1 with the reason a-word-of-tomorrow, which this check does not know: ")
                                              if said else ())),
           f"1 of {exp} with records, listed: {', '.join(d['why'] for d in listed)}: {want} ({sorted(rules(r))}; {said[:200]})")

    print("--- partial: a session from before that list, where two of its lists name one row, has another row missing")
    da = anchor_dir(raw, "2099-03-13-dashboard-v1-m4max-anchor-mac")
    dp = payload_dir(raw, "2099-03-13-dashboard-v1-m4max-mac", os.path.basename(da), cells_expected=3, cells_with_records=1,
                     rows_out=[{"cell": row["cell"], "why": "not on the phone"}], gate_deferred=[{**row, "verdict": "SPREAD"}])
    rc, res, out = run([da, dp], history=hist)
    ok("partial" in rules(res[os.path.basename(dp)]), f"1 of 3 with records, one row in two lists: HOLD ({rules(res[os.path.basename(dp)])})")

    print("--- the text screen: a Mac / iPhone text cell's reply proxies per run go into text_screen.json, a note")
    # a llama.cpp cell, so the screen's cases read no LiteRT-LM pin (engine-stamp, pin-drift)
    llama = f"llama.cpp {LLAMA_MODEL} short-chat ({LLAMA})"
    mlx = f"mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat ({MLX_MAC})"
    off_recs = cell("llama.cpp", LLAMA_MODEL, LLAMA, sample=OFF_TASK)
    t1a = anchor_dir(raw, "2099-09-01-dashboard-v1-m4max-anchor-mac")
    t1p = payload_dir(raw, "2099-09-01-dashboard-v1-m4max-mac", os.path.basename(t1a), records=off_recs)
    rc, res, out = run([t1a, t1p], history=hist)
    r = res[os.path.basename(t1p)]
    s = screen_of(t1p) or {"cells": {}}
    c = s["cells"].get(llama, {})
    ok(rc == 0 and r["verdict"] == "PASS" and clean(r, set())
       and not any(f["rule"].startswith("reply-") for f in r["findings"])
       and f"screened text-fail: {llama} (reply-off-task): {STANDS}" in r["notes"],
       f"4 of 4 off-task replies on the Mac: no reply-off-task finding, the note, PASS ({sorted(rules(r))}, exit {rc})")
    ok(s.get("schema") == "text-screen.v1" and s.get("rules") == ["reply-empty", "reply-loop", "reply-off-task"]
       and set(s["cells"]) == {llama, mlx} and c.get("verdict") == "FAIL" and c.get("rules") == ["reply-off-task"]
       and (c.get("runs"), c.get("runs_off")) == (4, 4) and c.get("run_rules") == {x["id"]: ["reply-off-task"] for x in off_recs}
       and c.get("sample", "").startswith("Sure! Here is a short story") and "4 of 4 replies name none" in c.get("detail", "")
       and s["cells"][mlx]["verdict"] == "PASS" and set(map(tuple, s["cells"][mlx]["run_rules"].values())) == {()}
       and s.get("written_by", "").startswith("scripts/session_check.py ") and s.get("written_at"),
       f"text_screen.json: the cell FAIL (reply-off-task, 4 of 4, each run by its record id, a sample), the MLX "
       f"cell PASS (every run []), who wrote it and when ({sorted(s['cells'])})")
    ok(r["text_screen"] and r["text_screen"]["state"] == "written" and [x["cell"] for x in r["text_screen"]["text_fail"]] == [llama]
       and "text screen: written text_screen.json (2 cells, 1 text-fail: " in out
       and (screen_of(t1a) or {}).get("cells", {}).keys() == {mlx},
       "the result and the output line say written, with the cell; the anchor phase has its own file")
    # a hand run (no SESSION.json) with the same off-task Mac cell: HOLD not-job as before, and the
    # screen written all the same (2026-10-19: the file comparison run by hand that enters the summary)
    hand = campaign(raw, "2099-09-01-mlx-file-compare-mac")
    hand_recs = cell("llama.cpp", LLAMA_MODEL, LLAMA, sample=OFF_TASK)
    write_jsonl(hand, jsonl_of(hand_recs), hand_recs)
    rc, res, out = run([hand], history=hist)
    r = res[os.path.basename(hand)]
    sh = (screen_of(hand) or {}).get("cells", {}).get(llama, {})
    ok(r["verdict"] == "HOLD" and rules(r) == {"not-job"} and sh.get("verdict") == "FAIL"
       and (sh.get("runs"), sh.get("runs_off")) == (4, 4)
       and f"screened text-fail: {llama} (reply-off-task): {STANDS}" in r["notes"],
       f"a hand run's Mac text cell is screened too: HOLD not-job only, text_screen.json FAIL 4 of 4, the note ({sorted(rules(r))})")
    path = os.path.join(t1p, "text_screen.json")
    os.utime(path, (10 ** 9, 10 ** 9))      # a file written again in the same moment still has another time
    before = (os.stat(path).st_mtime_ns, open(path, "rb").read())
    rc, res, out = run([t1a, t1p], history=hist)
    ok(res[os.path.basename(t1p)]["text_screen"]["state"] == "unchanged"
       and (os.stat(path).st_mtime_ns, open(path, "rb").read()) == before,
       "checked again with the same records: unchanged, the file not touched (mtime and bytes)")
    again, by_hand = run([t1a, t1p], history=hist), run([t1a, t1p], history=hist, plain=True)
    ok(again == by_hand and by_hand[0] == 0 and len(by_hand[1]) == 2,
       f"`python3 scripts/session_check.py` started by itself says the same: exit code, results and text (exit {by_hand[0]})")
    with open(os.path.join(tmp, "allow-reply.tsv"), "w") as fh:
        fh.write(f"reply-off-task\t*\t{llama}\t0123abcd\tthe replies answer another question\n")
    rc, res, out = run([t1a, t1p], history=hist, allow=os.path.join(tmp, "allow-reply.tsv"))
    r = res[os.path.basename(t1p)]
    ok(r["verdict"] == "PASS" and clean(r, set()) and not rules(r, live=False) & {"reply-off-task"}
       and any(n.startswith("screened") for n in r["notes"]),
       "an allow-list line for the screened rule finds no finding to excuse (the screen marks the runs)")

    print("--- the text screen: --no-text-screen writes nothing and judges as if it were written")
    loop_recs = cell("llama.cpp", LLAMA_MODEL, LLAMA, sample="on-device AI " * 40)
    t2a = anchor_dir(raw, "2099-09-02-dashboard-v1-m4max-anchor-mac")
    t2p = payload_dir(raw, "2099-09-02-dashboard-v1-m4max-mac", os.path.basename(t2a), records=loop_recs)
    rc, res, out = run([t2a, t2p], "--no-text-screen", history=hist)
    r = res[os.path.basename(t2p)]
    ok(rc == 0 and r["verdict"] == "PASS" and clean(r, set()) and screen_of(t2p) is None and screen_of(t2a) is None
       and r["text_screen"]["state"] == "would write"
       and f"screened text-fail: {llama} (reply-loop): {STANDS} "
           f"(text_screen.json not written: --no-text-screen)" in r["notes"] and "would write text_screen.json" in out,
       f"a looping cell under --no-text-screen: no file in either dir, the note says not written, PASS "
       f"({r['text_screen']['state']}, exit {rc})")
    rc, res, out = run([t2a, t2p], history=hist)
    loop_path = os.path.join(t2p, "text_screen.json")
    before = open(loop_path, "rb").read()
    write_jsonl(t2p, jsonl_of(loop_recs),     # the file payload_dir wrote them to
                cell("llama.cpp", LLAMA_MODEL, LLAMA))
    rc, res, out = run([t2a, t2p], "--no-text-screen", history=hist)
    r = res[os.path.basename(t2p)]
    ok(r["text_screen"]["state"] == "would rewrite" and open(loop_path, "rb").read() == before and r["verdict"] == "PASS"
       and clean(r, set()),
       "records replaced after the file was written: --no-text-screen says would rewrite and leaves the file as it was")
    rc, res, out = run([t2a, t2p], history=hist)
    ok(res[os.path.basename(t2p)]["text_screen"]["state"] == "rewritten"
       and screen_of(t2p)["cells"][llama]["verdict"] == "PASS", "checked without the flag: rewritten, the cell PASS")

    print("--- the text screen: one run of four off; a dir it cannot write; a failed run without a record id")
    part = cell("llama.cpp", LLAMA_MODEL, LLAMA)
    part[2]["outputSample"] = ""
    t3a = anchor_dir(raw, "2099-09-03-dashboard-v1-m4max-anchor-mac")
    t3p = payload_dir(raw, "2099-09-03-dashboard-v1-m4max-mac", os.path.basename(t3a), records=part)
    rc, res, out = run([t3a, t3p], history=hist)
    r = res[os.path.basename(t3p)]
    c = (screen_of(t3p) or {"cells": {}})["cells"].get(llama, {})
    ok(r["verdict"] == "PASS" and clean(r, set()) and (c.get("verdict"), c.get("runs"), c.get("runs_off")) == ("FAIL", 4, 1)
       and c.get("run_rules") == {x["id"]: (["reply-empty"] if i == 2 else []) for i, x in enumerate(part)}
       and f"screened text-fail: {llama} (reply-empty): 1 of 4 runs, which the page leaves out of the cell's number" in r["notes"],
       f"one empty reply of four: the cell FAIL with 1 of 4 runs off, only that run marked, PASS ({c.get('runs_off')})")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("  skip  running as root: a read-only dir does not stop the write")
    else:
        t4a = anchor_dir(raw, "2099-09-04-dashboard-v1-m4max-anchor-mac")
        t4p = payload_dir(raw, "2099-09-04-dashboard-v1-m4max-mac", os.path.basename(t4a),
                          records=cell("llama.cpp", LLAMA_MODEL, LLAMA, sample=OFF_TASK))
        os.chmod(t4p, 0o555)
        try:
            rc, res, out = run([t4a, t4p], history=hist)
        finally:
            os.chmod(t4p, 0o755)
        r = res[os.path.basename(t4p)]
        ok(r["verdict"] == "HOLD" and rules(r) == {"reply-off-task"} and clean(r, {"reply-off-task"})
           and r["text_screen"]["state"].startswith("not written") and screen_of(t4p) is None,
           f"a dir the file cannot be written in: reply-off-task stays HOLD ({r['text_screen']['state'][:40]})")
    noid = cell("llama.cpp", LLAMA_MODEL, LLAMA, sample=OFF_TASK)
    for x in noid:
        x.pop("id")
    t5a = anchor_dir(raw, "2099-09-05-dashboard-v1-m4max-anchor-mac")
    t5p = payload_dir(raw, "2099-09-05-dashboard-v1-m4max-mac", os.path.basename(t5a), records=noid)
    rc, res, out = run([t5a, t5p], history=hist)
    r = res[os.path.basename(t5p)]
    ok(r["verdict"] == "HOLD" and rules(r) == {"reply-off-task"} and clean(r, {"reply-off-task"})
       and (screen_of(t5p) or {"cells": {}})["cells"].get(llama, {}).get("run_rules") == {},
       f"failed runs without a record id: the file names none of them, the cell keeps its HOLD ({sorted(rules(r))})")

    print("--- FAIL: one rule each")
    ra = anchor_dir(raw, "2099-04-01-dashboard-v1-m4max-anchor-mac")
    rp = payload_dir(raw, "2099-04-01-dashboard-v1-m4max-mac", os.path.basename(ra),
                     admitted=False, reason="anchor-collapse")
    nosess = campaign(raw, "2099-04-02-dashboard-v1-m4max-mac")
    nosess_recs = cell("llama.cpp", LLAMA_MODEL, LLAMA)
    write_jsonl(nosess, jsonl_of(nosess_recs), nosess_recs)
    stopped = campaign(raw, "2099-04-03-m4max-i1-stopped-0155-mac")
    sa = anchor_dir(raw, "2099-04-04-dashboard-v1-m4max-anchor-mac")
    sp = payload_dir(raw, "2099-04-04-dashboard-v1-m4max-mac", os.path.basename(sa))
    with open(os.path.join(sp, "qwen3.gguf"), "wb") as fh:
        fh.write(b"GGUF" + b"\0" * 64)
    with open(os.path.join(sp, "litert_lm_main"), "wb") as fh:
        fh.write(b"\x7fELF" + b"\0" * 64)
    with open(os.path.join(sp, "env.txt"), "w") as fh:
        fh.write("ANTHROPIC_API_KEY=" + "sk-" + "ant-" + "x" * 32 + "\n")
    ddp = campaign(raw, "2099-04-05-dashboard-v1-s26-s3-ddp-m1q-36-android")
    ex = os.path.join(ddp, "ddp", "session-1", "j01", "execution-abc")
    os.makedirs(ex)
    with open(os.path.join(ex, "logcat.txt"), "w") as fh:
        fh.write("01-01 00:00:00 I wifi: SSID: \"home-net\" 192.168.1.20\n")
    rc, res, out = run([ra, rp, nosess, stopped, sa, sp, ddp], history=hist)
    ok(res[os.path.basename(rp)]["verdict"] == "FAIL" and "not-admitted" in rules(res[os.path.basename(rp)])
       and clean(res[os.path.basename(rp)], {"not-admitted"}),
       "refused at admission: FAIL not-admitted")
    ok(res[os.path.basename(nosess)]["verdict"] == "FAIL" and "session-missing" in rules(res[os.path.basename(nosess)])
       and clean(res[os.path.basename(nosess)], {"session-missing"}),
       "a dashboard dir the job made without SESSION.json (no job logs: judged by its name): FAIL session-missing")
    ok(res[os.path.basename(stopped)]["verdict"] == "FAIL" and "stopped-sitting" in rules(res[os.path.basename(stopped)])
       and clean(res[os.path.basename(stopped)], {"stopped-sitting"}),
       "a stopped sitting's quarantine: FAIL stopped-sitting")
    big = [f["detail"] for f in res[os.path.basename(sp)]["findings"] if f["rule"] == "big-file"]
    ok(len(big) == 2 and "secret" in rules(res[os.path.basename(sp)])
       and clean(res[os.path.basename(sp)], {"big-file", "secret"}),
       f"weights (.gguf), an ELF binary and a credential: FAIL big-file x2 + secret ({len(big)})")
    r = res[os.path.basename(ddp)]
    ok(r["kind"] == "DDP" and r["verdict"] == "FAIL" and "logcat-unscrubbed" in rules(r)
       and "not-job" in rules(r) and clean(r, {"logcat-unscrubbed", "not-job"}),
       f"a DDP dir with an execution-level logcat.txt: FAIL ({sorted(rules(r))})")
    ok(rc == 1, "exit 1 with a FAIL")

    print("--- the allow-list: a line turns its finding into a PASS; a malformed one is a usage error")
    allow = os.path.join(tmp, "allow.tsv")
    name = os.path.basename(pp)
    with open(allow, "w") as fh:
        fh.write("# test\n"
                 f"failures\t{name}\tFAIL core-ai \t0123abcd\tcore-ai bundle not staged\n"
                 f"flagged\t{name}\tre:retry='LEVEL \\d+'\t0123abcd\tretaken in a cooler window\n"
                 f"user-name\t2099-03-*\t*\t0123abcd\tscrubbed in the commit\n")
    rc, res, out = run([aa, pp], history=hist, allow=allow)
    r = res[name]
    ok(r["verdict"] == "PASS" and rules(r) == set() and rules(r, live=False) == {"failures", "flagged", "user-name"},
       f"three allow-listed findings: PASS, still listed with their commit ({sorted(rules(r, live=False))})")
    ok(all((f["allowed_by"] or {}).get("commit") == "0123abcd" for f in r["findings"]), "each names the allowing commit")
    with open(allow, "w") as fh:
        fh.write("failures\tx\t*\tnot-a-hash\treason\n")
    rc, res, out = run([aa, pp], history=hist, allow=allow)
    ok(rc == 2, f"an allow-list line without a commit hash: exit 2 (got {rc})")

    print("--- the pair: payload and anchor phase go in together")
    lone = anchor_dir(raw, "2099-05-01-dashboard-v1-m4max-anchor-mac")
    orphan = payload_dir(raw, "2099-05-02-dashboard-v1-m4max-mac", "2099-05-02-dashboard-v1-m4max-anchor-mac")
    xa = anchor_dir(raw, "2099-05-03-dashboard-v1-m4max-anchor-mac")
    xp = payload_dir(raw, "2099-05-03-dashboard-v1-m4max-mac", os.path.basename(xa))
    rc, res, out = run([lone, orphan, xp], history=hist)
    ok("pair-incomplete" in rules(res[os.path.basename(lone)]) and res[os.path.basename(lone)]["verdict"] == "HOLD"
       and clean(res[os.path.basename(lone)], {"pair-incomplete"}),
       "an anchor phase no payload names: HOLD pair-incomplete")
    ok("pair-broken" in rules(res[os.path.basename(orphan)]) and res[os.path.basename(orphan)]["verdict"] == "FAIL"
       and clean(res[os.path.basename(orphan)], {"pair-broken"}),
       "a payload whose anchor phase is not on disk: FAIL pair-broken")
    ok("pair-incomplete" in rules(res[os.path.basename(xp)]) and clean(res[os.path.basename(xp)], {"pair-incomplete"}),
       "a payload checked without its (uncommitted) anchor phase: HOLD pair-incomplete")
    rc, res, out = run([xa, xp], history=hist)
    ok(rc == 0 and all(r["verdict"] == "PASS" and clean(r, set()) for r in res.values()),
       "the same two checked together: PASS")

    print(f"--- a lab unit's job sitting (DDP, SESSION.json of the job; {DDP_WHY}): the job-session rules, "
          f"no pair rules")
    unit = ddp_unit(raw, "2099-07-01-dashboard-v1-s26-ddp-m1q-36-android")
    rc, res, out = run([unit], history=hist)
    r = res[os.path.basename(unit)]
    ok(r["kind"] == "job payload (ddp)" and "not-job" not in rules(r) and r["verdict"] == "PASS" and clean(r, set())
       and rc == 0, f"kind job payload (ddp), no not-job, PASS ({r['kind']}, {sorted(rules(r))}, exit {rc})")
    print("--- a reply the runner's own check passed: the tables' rule is asked too (stored_reply.why)")
    one_line = "On-device AI keeps your data private on the phone, and it works offline without the cloud. " * 10
    replied = {}
    for day, reply, prompt, flag in (("05", ON_TASK, 19, ""), ("06", one_line, 19, "reply-repeats-itself"),
                                     ("07", "! ! !", 19, "reply-broken"), ("08", ON_TASK, 9, "reply-without-its-prompt"),
                                     ("09", OFF_TASK, 19, "reply-off-task")):
        passed = ddp_unit(raw, f"2099-07-{day}-dashboard-v1-s26-ddp-m1q-36-android", reply=reply)
        for i in range(1, 4):
            path = os.path.join(passed, "app-path-android", f"run{i}.json")
            rec = json.load(open(path))
            rec["conditions"]["textCheck"] = {"status": "PASS", "flags": []}
            rec["metrics"]["promptTokenCount"] = prompt
            with open(path, "w") as fh:
                json.dump(rec, fh)
        rc, res, out = run([passed], history=hist)
        r = res[os.path.basename(passed)]
        found = [f["detail"] for f in r["findings"] if f["rule"] == "text-fail"]
        effect = "kept out of every number" if flag in ("reply-broken", "reply-without-its-prompt") else "counted, in no order"
        holds = effect == "kept out of every number"
        ok(r["verdict"] == ("HOLD" if holds and flag else "PASS") and len(found) == bool(holds and flag)
           and (not found or f"{flag} in 3 of 3 runs" in found[0])
           and (not flag or any(n.startswith(f"replies: {flag}, {effect}: ") and n.endswith(" 3 of 3 runs") for n in r["notes"])),
           f"{flag or 'a good reply'}: {'HOLD text-fail' if found else 'PASS'}{' and a note' if flag else ''} ({r['verdict']}, {found})")
        replied[flag] = passed
    # one night with both: the lost prompt holds it, and the finding does not name the loop
    both = ddp_unit(raw, "2099-07-10-dashboard-v1-s26-ddp-m1q-36-android", reply=one_line)
    for i, prompt in ((1, 19), (2, 19), (3, 9)):
        path = os.path.join(both, "app-path-android", f"run{i}.json")
        rec = json.load(open(path))
        rec["conditions"]["textCheck"], rec["metrics"]["promptTokenCount"] = {"status": "PASS", "flags": []}, prompt
        with open(path, "w") as fh:
            json.dump(rec, fh)
    r = run([both], history=hist)[1][os.path.basename(both)]
    found = [f["detail"] for f in r["findings"] if f["rule"] == "text-fail"]
    ok(r["verdict"] == "HOLD" and len(found) == 1 and "reply-without-its-prompt in 1 of 3 runs" in found[0] and "repeats" not in found[0]
       and any(n.startswith("replies: reply-repeats-itself") and n.endswith(" 2 of 3 runs") for n in r["notes"]),
       f"two loops and a lost prompt in one cell: HOLD for the lost prompt alone, the loops a note ({r['verdict']}, {found})")

    print("--- a machine of its own: no anchor phase, and a row it left out is named")
    left = {"cell": "llama-cpu_fake_other_short-chat", "verdict": "2 SSH connections inside it", "row": "windows x"}
    for day, tag, over, verdict, why in (
            (3, "whole", {}, "PASS", "every row there"),
            (4, "left", {"cells_expected": 2, "gate_deferred": [left]}, "PASS", "a row left out with its reason"),
            (5, "short", {"cells_expected": 2}, "HOLD", "a row missing with no word on it")):
        own = campaign(raw, f"2099-07-0{day}-dashboard-v1-pc-{tag}-windows")
        recs = cell("llama.cpp", LLAMA_MODEL, LLAMA)
        for rec in recs:
            rec["device"] = {"modelIdentifier": "Test laptop", "systemName": "Windows", "buildConfiguration": "Release"}
        write_jsonl(own, "llama-cpu_fake.jsonl", recs)
        session(own, "payload", None, **{"platform": "windows", "device_key": "pc", "anchor": None, "cells_expected": 1,
                                         "cells_with_records": 1, **over})
        rc, res, out = run([own], history=hist)
        r = res[os.path.basename(own)]
        ok(r["verdict"] == verdict and r["kind"] == "job payload (own machine)"
           and (tag != "left" or "2 SSH connections" in json.dumps(r)) and any(n.startswith("the list is not here: ") for n in r["notes"]),
           f"{why}: {r['verdict']} ({r['kind']}, {sorted(rules(r))}, exit {rc})")
    with open(os.path.join(ROOT, "windows", "engine-pins.json")) as fh:
        win_tag = json.load(fh)["windows_pins"]["llama.cpp"]
    row = "windows llama.cpp unsloth/m-GGUF short-chat file=m.gguf context-tokens=2048 runs=3"
    win_cells = os.path.join(tmp, "windows-beside.cells")
    with open(win_cells, "w") as fh:
        fh.write(f"{row}\n{row} beside=b99999\n")
    for day, stamp, newer, lines, verdict, why in (
            (6, f"{win_tag}-win-cpu-x64", "b99999-win-cpu-x64", 2, "PASS", "the pinned release and another one in turn, each stamped with its asset's label"),
            (7, "b1-win-cpu-x64", "b99999-win-cpu-x64", 2, "HOLD", "the pinned row on a release windows_pins does not name"),
            (8, f"{win_tag}-win-cpu-x64", f"{win_tag}-win-cpu-x64", 2, "HOLD", "a beside row that ran the pinned release")):
        own = campaign(raw, f"2099-07-0{day}-dashboard-v1-pc-windows")
        for name, engine in (("llama.cpp_unsloth_m-GGUF_short-chat", stamp), ("llama.cpp_unsloth_m-GGUF_short-chat__besideb99999", newer)):
            recs = cell("llama.cpp", "unsloth/m-GGUF", engine)
            for rec in recs:
                rec["device"] = {"modelIdentifier": "Test laptop", "systemName": "Windows", "buildConfiguration": "Release"}
            write_jsonl(own, name + ".jsonl", recs)
        session(own, "payload", None, platform="windows", device_key="pc", anchor=None, cells=win_cells, cells_expected=lines, cells_with_records=lines)
        rc, res, out = run([own], history=hist)
        r = res[os.path.basename(own)]
        ok(r["verdict"] == verdict and rules(r) == (set() if verdict == "PASS" else {"engine-stamp"}), f"{why}: {r['verdict']} ({sorted(rules(r))}: "
           f"{[f['detail'] for f in r['findings']]})")
    off_unit = ddp_unit(raw, "2099-07-02-dashboard-v1-s26-ddp-m1q-36-android", reply=OFF_TASK)
    rc, res, out = run([off_unit], history=hist)
    r = res[os.path.basename(off_unit)]
    ok(r["verdict"] == "PASS" and not rules(r) and clean(r, set()) and any("name none of the prompt's subject terms" in n for n in r["notes"])
       and r["text_screen"] is None and not os.path.exists(os.path.join(off_unit, "text_screen.json")),
       f"an Android cell the runner did not check with an off-task reply: PASS and a note, no text screen "
       f"(the runner's check is the rule there) ({sorted(rules(r))})")
    ok(any(n.startswith("pair rules n/a") for n in r["notes"]) and any(n.startswith("cpu-cap: a lab unit")
                                                                        for n in r["notes"]),
       "the pair rules are n/a and the lab unit's caps are a note, never a verdict")
    for task, note in (("native-benchmark-1024x256", "0 past the 15 % line (pool into no number), 3 counted"),
                       ("short-chat", "3 past the 15 % line (pool into no number), 0 counted")):
        capped = ddp_unit(raw, f"2099-07-03-dashboard-v1-s26-ddp-m1q-36-{task}-android", cells=[[ddp_record(
            i, "litert-lm-cpu", PINS["litert-lm"], task=task) for i in range(3)]])
        notes = run([capped], history=hist)[1][os.path.basename(capped)]["notes"]
        ok(any(n.startswith("cpu-capped runs: " + note) for n in notes),
           f"a CPU run of {task} capped from the start is noted as the renderer pools it ({notes})")
        shutil.rmtree(capped)
    ex = os.path.join(unit, "ddp", "session-fake0001", "j01", "execution-abc")
    os.makedirs(ex)
    with open(os.path.join(ex, "logcat.txt"), "w") as fh:
        fh.write("01-01 00:00:00 I litert: engine loaded\n")
    with open(os.path.join(unit, "SESSION.json")) as fh:
        sess = json.load(fh)
    with open(os.path.join(unit, "SESSION.json"), "w") as fh:
        json.dump(dict(sess, cells_with_records=0), fh)
    rc, res, out = run([unit], history=hist)
    r = res[os.path.basename(unit)]
    ok(r["verdict"] == "FAIL" and {"logcat-unscrubbed", "partial"} <= rules(r) and clean(r, {"logcat-unscrubbed", "partial"}),
       f"its execution-level logcat.txt still FAILs, a cell without records still holds ({sorted(rules(r))})")

    print("--- the Mac's LiteRT-LM pin: arms.litert-lm.mac from its since day, default_tag before it")
    if LITERT_MAC != LITERT_APPLE and MAC_BLOCK.get("since"):
        ma = anchor_dir(raw, "2099-06-01-dashboard-v1-m4max-anchor-mac")
        mp = payload_dir(raw, "2099-06-01-dashboard-v1-m4max-mac", os.path.basename(ma),
                         records=cell("litert-lm", "litert-community/Qwen3-1.7B", LITERT_APPLE))
        rc, res, out = run([ma, mp], history=hist)
        r = res[os.path.basename(mp)]
        stamp = [f["detail"] for f in r["findings"] if f["rule"] == "engine-stamp"]
        drift = release(LITERT_APPLE) < release(NEWEST)
        ok(stamp and "arms.litert-lm.mac.tag" in stamp[0] and LITERT_MAC in stamp[0]
           and r["verdict"] == ("FAIL" if drift else "HOLD")
           and clean(r, {"engine-stamp"} | ({"pin-drift"} if drift else set()), pin=True),
           f"a Mac sitting after since stamping default_tag {LITERT_APPLE}: engine-stamp against the "
           f"Mac block's {LITERT_MAC}, " + (f"and FAIL pin-drift ({NEWEST} is newer)" if drift else
                                            "no pin-drift (default_tag is the newest release)")
           + f" ({stamp[:1]}, {sorted(rules(r))})")
        day = datetime.date.fromisoformat(MAC_BLOCK["since"]) - datetime.timedelta(days=1)
        before = day.isoformat()
        ba = anchor_dir(raw, f"{before}-dashboard-v1-m4max-anchor-mac")
        bp = payload_dir(raw, f"{before}-dashboard-v1-m4max-mac", os.path.basename(ba),
                         records=cell("litert-lm", "litert-community/Qwen3-1.7B", LITERT_APPLE))
        hist_old = os.path.join(tmp, "device-runs-old.csv")
        with open(hist_old, "w") as fh:
            fh.write("campaign,platform,engine_version,runtime,model_id,task,prompt_tokens,text_check\n")
            for i in range(3):
                fh.write(f"results/raw/old-{i}-mac,mac,{LITERT_APPLE},litert-lm,litert-community/Qwen3-1.7B,"
                         f"short-chat,19,\n")
        rc, res, out = run([ba, bp], history=hist_old)
        r = res[os.path.basename(bp)]
        ahead = release(newest(day)) > release(LITERT_APPLE)
        ok(r["verdict"] == ("FAIL" if ahead else "PASS") and "engine-stamp" not in rules(r)
           and clean(r, {"pin-drift"} if ahead else set(), pin=True),
           f"a Mac sitting the day before since ({before}) stamping default_tag {LITERT_APPLE}: no engine-stamp, "
           + (f"FAIL pin-drift ({newest(day)} pinned on another platform that day)" if ahead else
              "no pin-drift, PASS") + f" ({sorted(rules(r))})")
    else:
        print("  skip  the lock has no arms.litert-lm.mac block with another tag and a since day")

    print("--- pin-drift: a LiteRT-LM cell older than the newest release a platform's pin names that day FAILs")
    ia = ios_anchor(raw, "2099-08-01-dashboard-v1-iphone18pro-anchor-ios")
    ip = ios_payload(raw, "2099-08-01-dashboard-v1-iphone18pro-ios", ia, OLD)
    rc, res, out = run([ia, ip], history=hist)
    r = res[os.path.basename(ip)]
    drift = [f["detail"] for f in r["findings"] if f["rule"] == "pin-drift"]
    ios_pin = pin_of("ios")[0]
    also_stamp = str(OLD).lstrip("v") != str(ios_pin).lstrip("v")
    ok(r["verdict"] == "FAIL" and len(drift) == 1 and drift[0].startswith(f"ios litert-lm: stamps {OLD} x4;")
       and f": {NEWEST} (" in drift[0] and rc == 1
       and clean(r, {"pin-drift"} | ({"engine-stamp"} if also_stamp else set()), pin=True),
       f"an iPhone sitting stamping {OLD} with {NEWEST} pinned on another platform: FAIL pin-drift, one "
       f"finding per platform and arm" + (f", and engine-stamp (the iPhones' pin is {ios_pin})" if also_stamp else "")
       + f" ({drift[:1]})")
    ok(res[os.path.basename(ia)]["verdict"] == "PASS" and clean(res[os.path.basename(ia)], set()),
       "its anchor phase without a LiteRT-LM cell: PASS")
    # every other runtime's older release is a note, so that a platform without a newer release holds nothing back
    oa = anchor_dir(raw, "2099-08-03-dashboard-v1-m4max-anchor-mac")
    od = payload_dir(raw, "2099-08-03-dashboard-v1-m4max-mac", os.path.basename(oa), records=cell("llama.cpp", LLAMA_MODEL, "b8999"))
    ora = ios_anchor(raw, "2099-08-03-dashboard-v1-iphone18pro-anchor-ios")
    orp = campaign(raw, "2099-08-03-dashboard-v1-iphone18pro-ios")
    session(orp, "payload", os.path.basename(ora))
    ort = "onnxruntime-genai 0.9.0 (release ios xcframework)"
    write_jsonl(orp, "onnxruntime-genai-cpu_onnx-community_Qwen3-0_6B-ONNX_short-chat.jsonl",
                [dict(r, device=dict(IOS_DEVICE)) for r in cell("onnxruntime-genai-cpu", "onnx-community/Qwen3-0.6B-ONNX", ort)])
    rc, res, out = run([oa, od, ora, orp], history=hist)
    for d, arm, stamp in ((od, "mac llama.cpp", "b8999"), (orp, "ios onnxruntime-genai-cpu", ort)):
        r = res[os.path.basename(d)]
        said = [n for n in r["notes"] if n.startswith(f"pin-drift: {arm} stamps {stamp} x4: older than ")]
        ok(len(said) == 1 and "pin-drift" not in rules(r),
           f"{arm} stamping an older release than a platform's pin: a pin-drift note, no finding ({said[:1]})")
    ok(not any(n.startswith("pin-drift") for d in (oa, ora) for n in res[os.path.basename(d)]["notes"]),
       "a runtime at its newest pin, or one without a release number (MLX's revision): no such note")
    newer = [s for t, s in PIN_BLOCKS if release(t) and release(t) > release(OLD)]
    android_block = any(k == "android" for k in LITERT)
    if OLD == LITERT_APPLE and newer and all(newer) and (android_block or release(PINS.get("litert-lm")) <= release(OLD)):
        before = (min(datetime.date.fromisoformat(s) for s in newer) - datetime.timedelta(days=1)).isoformat()
        ba = ios_anchor(raw, f"{before}-dashboard-v1-iphone18pro-anchor-ios")
        bp = ios_payload(raw, f"{before}-dashboard-v1-iphone18pro-ios", ba, OLD)
        rc, res, out = run([ba, bp], history=hist)
        r = res[os.path.basename(bp)]
        ok("pin-drift" not in rules(r) and r["verdict"] == "PASS" and clean(r, set()),
           f"the same the day before the first since of a newer pin ({before}): no pin-drift ({sorted(rules(r))})")
    else:
        print("  skip  no platform pin newer than default_tag with a since day")
    na = anchor_dir(raw, "2099-08-02-dashboard-v1-m4max-anchor-mac")
    np_ = payload_dir(raw, "2099-08-02-dashboard-v1-m4max-mac", os.path.basename(na),
                      records=cell("litert-lm", "litert-community/Qwen3-1.7B", "main@1dadd00c"))
    rc, res, out = run([na, np_], history=hist)
    r = res[os.path.basename(np_)]
    ok("pin-drift" not in rules(r) and r["verdict"] == "HOLD" and clean(r, {"engine-stamp"}, pin=True)
       and any("main@1dadd00c: not a release tag, not compared" in n for n in r["notes"]),
       f"a stamp that is no release tag: a note, never pin-drift (engine-stamp holds it: {sorted(rules(r))})")
    older_beside_cases(tmp, hist)

    print("--- the iPhones' LiteRT-LM pin: arms.litert-lm.ios from its since day, default_tag before it")
    if IOS_BLOCK.get("tag") and IOS_BLOCK.get("since") and release(IOS_BLOCK["tag"]) == release(NEWEST) \
            and release(LITERT_APPLE) < release(NEWEST):
        since = datetime.date.fromisoformat(IOS_BLOCK["since"])
        sa = ios_anchor(raw, f"{since.isoformat()}-dashboard-v1-iphone18pro-anchor-ios")
        sp = ios_payload(raw, f"{since.isoformat()}-dashboard-v1-iphone18pro-ios", sa, IOS_BLOCK["tag"])
        rc, res, out = run([sa, sp], history=hist)
        r = res[os.path.basename(sp)]
        ok(r["verdict"] == "PASS" and not ({"engine-stamp", "pin-drift"} & rules(r)) and clean(r, set()),
           f"an iPhone sitting on the ios block's since day ({since}) stamping its {IOS_BLOCK['tag']}: no "
           f"engine-stamp, no pin-drift, PASS ({sorted(rules(r))})")
        day = since - datetime.timedelta(days=1)
        ahead = [s for t, s in PIN_BLOCKS if release(t) and release(t) > release(LITERT_APPLE) and s
                 and datetime.date.fromisoformat(s) <= day]
        if ahead:
            da = ios_anchor(raw, f"{day.isoformat()}-dashboard-v1-iphone18pro-anchor-ios")
            dp_ = ios_payload(raw, f"{day.isoformat()}-dashboard-v1-iphone18pro-ios", da, LITERT_APPLE)
            rc, res, out = run([da, dp_], history=hist)
            r = res[os.path.basename(dp_)]
            ok(r["verdict"] == "FAIL" and "engine-stamp" not in rules(r) and "pin-drift" in rules(r)
               and clean(r, {"pin-drift"}, pin=True),
               f"the day before ({day}) stamping default_tag {LITERT_APPLE}: its registry pin, no engine-stamp; "
               f"a newer pin on another platform since {min(ahead)}: FAIL pin-drift ({sorted(rules(r))})")
        else:
            print("  skip  no other platform's newer pin applies the day before the ios block's since")
    else:
        print("  skip  the lock has no arms.litert-lm.ios block at the newest release with a since day")

    print("--- DDP short-chat budget exceptions follow the tool")
    import session_check  # noqa: E402
    budget_allow = session_check.load_allow_list(os.path.join(ROOT, "ops", "session-check", "allow-list.tsv"))
    for tool, legacy in (("litert_lm_main", True), ("litert_lm_advanced_main", False)):
        rec = ddp_record(1, "litert-lm-cpu", "v0.19.0")
        rec.pop("parameters")
        rec["conditions"].update(engineCommand=f"./{tool} --backend=cpu --max_output_tokens=128", outputTokenBudget=128)
        rec["metrics"]["generatedTokenCount"] = 129
        check = session_check.Check(tmp, {"repos": {}})
        check.check_cell_text(session_check.cell_of(rec), [(os.path.join(tmp, "run.json"), rec)], "short-chat", "android")
        over = [f for f in check.findings if f["rule"] == "gen-budget"]
        ok(len(over) == 1 and bool(session_check.allowed(over[0], "2026-11-02-dashboard-v1-s26-ddp-a-android",
                                                       budget_allow)) == legacy,
           f"DDP short-chat over budget with {tool}: only plain main has the historical exception")

    print("--- llama.cpp's pin per platform: the Mac and iPhone blocks, the lock's since day, previous.tag before it")
    l_pins = {"android_pins": {"llama.cpp": "b2"}}
    l_lock = {"arms": {"llama.cpp": {"tag": "b2", "since": "2099-03-02", "previous": {"tag": "b1"}}}}
    got = [session_check.registry_pin(plat, "llama.cpp", l_pins, l_lock, datetime.date.fromisoformat(d))[0]
           for plat in ("mac", "ios", "android") for d in ("2099-03-01", "2099-03-02")]
    ok(got == ["b1", "b2"] * 3, f"registry_pin: previous.tag the day before since, the pin from since on, on the "
                                f"Mac, the iPhone and Android (android_pins) (got {got})")
    l_blocks = {"arms": {"llama.cpp": dict(l_lock["arms"]["llama.cpp"], mac={"tag": "b2", "since": "2099-03-02"},
                                           ios={"tag": "b1"})}}
    got = {plat: session_check.registry_pin(plat, "llama.cpp", l_pins, l_blocks, datetime.date(2099, 3, 2))
           for plat in ("mac", "ios", "android")}
    ok(got["mac"] == ("b2", "environment.lock.json arms.llama.cpp.mac.tag (since 2099-03-02)")
       and got["ios"] == ("b1", "environment.lock.json arms.llama.cpp.ios.tag")
       and got["android"] == ("b2", "android/engine-pins.json android_pins.llama.cpp"),
       f"registry_pin with platform blocks: the Mac reads arms.llama.cpp.mac from its since day, the iPhones "
       f"arms.llama.cpp.ios (no since: always), Android android_pins (got {got})")
    ok(session_check.registry_pin("mac", "llama.cpp", l_pins, l_blocks, datetime.date(2099, 3, 1))[0] == "b1",
       "registry_pin: the day before the Mac block's since day reads previous.tag")
    l_old = {"arms": {"llama.cpp": {"tag": "b1"}}}
    # a pin whose entry says how a record names it (ONNX Runtime: two programs, two releases): the pinned library's rows pass, and
    # rows of the library before it, whose first program is the same release, are held
    words = "genai 1.0 (aar) + runtime-android {} (Maven)".format
    o_pins = {"android_pins": {"onnxruntime-genai": "1.0-ort9.2"},
              "onnxruntime-genai": {"1.0": {"engine_version": words("9.0")}, "1.0-ort9.2": {"engine_version": words("9.2")}}}
    got = session_check.registry_pin("android", "onnxruntime-genai-cpu", o_pins, {}, None)[0]
    ok([session_check.stamp_matches(words(v), got) for v in ("9.2", "9.0")] == [True, False],
       f"a pin's entry that says how its records are stamped is compared by those words ({got})")
    ok(session_check.registry_pin("android", "llama.cpp", {"android_pins": {"llama.cpp": "b1"}}, l_old,
                                  datetime.date(2099, 3, 1))[0] == "b1"
       and session_check.registry_pin("mac", "llama.cpp", {}, l_old, datetime.date(2099, 3, 1))[0] == "b1",
       "registry_pin: a lock without since or previous reads the tag (the registry before 2026-10-19)")
    # the committed lock: Mac sittings on either side of the Mac block's day, iPhone sittings on the iPhones' block
    gguf = "unsloth/Qwen3-0.6B-GGUF/Q4_K_M"
    l_since = day_of((LLAMA_ARM.get("mac") or {}).get("since") or LLAMA_ARM.get("since"))
    l_prev = (LLAMA_ARM.get("previous") or {}).get("tag")
    if l_since and l_prev and l_prev != LLAMA:
        l_eve = l_since - datetime.timedelta(days=1)
        # the day before: the pin it replaced (previous.tag), and the Mac's pin of that day (the lock's tag
        # when the Mac block has a later since than the lock's); from since on: previous.tag and the block's
        l_cases = [(l_eve, l_prev)] + ([(l_eve, llama_pin_of("mac", l_eve)[0])]
                                       if llama_pin_of("mac", l_eve)[0] != l_prev else []) \
            + [(l_since, l_prev), (l_since, LLAMA)]
        for i, (day, stamp) in enumerate(l_cases):
            pin, where = llama_pin_of("mac", day)
            want = stamp != pin
            la = anchor_dir(raw, f"{day.isoformat()}-dashboard-v1-m4max-llama{i}-anchor-mac")
            lp = payload_dir(raw, f"{day.isoformat()}-dashboard-v1-m4max-llama{i}-mac", os.path.basename(la),
                             records=cell("llama.cpp", gguf, stamp))
            rc, res, out = run([la, lp], history=hist)
            r = res[os.path.basename(lp)]
            stamp_f = [f["detail"] for f in r["findings"] if f["rule"] == "engine-stamp"
                       and f["detail"].startswith("mac llama.cpp:")]
            ok(r["verdict"] == ("HOLD" if want else "PASS") and clean(r, {"engine-stamp"} if want else set(), pin=True)
               and (not want or f"registry {pin} (environment.lock.json {where}" in stamp_f[0]),
               f"a Mac sitting on {day} stamping {stamp}: " + (f"engine-stamp against {where} {pin}" if want else
                                                              f"PASS on {where} {pin}") + f" ({stamp_f[:1]})")
        ios_pin, ios_where = llama_pin_of("ios", l_since)
        stamps = [ios_pin] + ([LLAMA_ARM["tag"]] if LLAMA_ARM.get("tag") != ios_pin else [])
        for i, stamp in enumerate(stamps):
            want = stamp != ios_pin
            ia_ = ios_anchor(raw, f"{l_since.isoformat()}-dashboard-v1-iphone18pro-llama{i}-anchor-ios")
            ip_ = campaign(raw, f"{l_since.isoformat()}-dashboard-v1-iphone18pro-llama{i}-ios")
            session(ip_, "payload", os.path.basename(ia_))
            for rt, model, eng in (("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", ios_mlx(ip_)), ("llama.cpp", gguf, stamp)):
                c = [dict(r, device=dict(IOS_DEVICE)) for r in cell(rt, model, eng)]
                write_jsonl(ip_, jsonl_of(c), c)
            rc, res, out = run([ia_, ip_], history=hist)
            r = res[os.path.basename(ip_)]
            stamp_f = [f["detail"] for f in r["findings"] if f["rule"] == "engine-stamp"
                       and f["detail"].startswith("ios llama.cpp:")]
            ok(r["verdict"] == ("HOLD" if want else "PASS") and clean(r, {"engine-stamp"} if want else set(), pin=True)
               and (not want or f"registry {ios_pin} (environment.lock.json {ios_where}" in stamp_f[0]),
               f"an iPhone sitting on {l_since} stamping {stamp}: " + (f"engine-stamp against {ios_where} {ios_pin}"
                                                                     if want else f"PASS on {ios_where} {ios_pin}")
               + f" ({stamp_f[:1]})")
    else:
        print("  skip  the committed lock has no llama.cpp since day with a previous tag apart from the pin")

    print("--- mlx-swift-lm's pin per platform: the Mac and iPhone blocks from their since days, the top "
          "revision before them")
    m_lock = {"arms": {"mlx-swift-lm": {"revision": "r1", "mac": {"tag": "9.9.0", "revision": "r2",
                                                                  "since": "2099-03-02"}}}}
    got = [session_check.registry_pin(plat, "mlx-swift", {}, m_lock, datetime.date.fromisoformat(d))
           for plat in ("mac", "ios") for d in ("2099-03-01", "2099-03-02")]
    ok([g[0] for g in got] == ["r1", "r2", "r1", "r1"]
       and got[1][1] == "environment.lock.json arms.mlx-swift-lm.mac.revision (since 2099-03-02)"
       and got[0][1] == got[2][1] == "environment.lock.json arms.mlx-swift-lm.revision",
       f"registry_pin: the Mac reads arms.mlx-swift-lm.mac.revision from its since day and the top revision "
       f"the day before; the iPhones, without an ios block, the top revision on both days (got {got})")
    litert = {"arms": {"litert-lm": {"default_tag": "v0.16.0"}}}
    for pins, plat, want in (({"windows_litert": ["v0.19.0", "v0.21.0", "v0.9.1", "a-build"]}, "windows", "v0.21.0"),
                             ({"windows_litert": ["v0.19.0", "v0.21.0"], "windows_pins": {"litert-lm": "v0.19.0"}}, "windows", "v0.19.0"),
                             ({"windows_litert": ["v0.19.0", "v0.21.0"]}, "linux", "v0.16.0"), ({}, "windows", "v0.16.0")):
        got = {session_check.registry_pin(plat, rt, pins, litert, datetime.date(2099, 7, 6))[0] for rt in ("litert-lm", "litert-lm-cpu")}
        ok(got == {want}, f"LiteRT-LM on {plat} is held against {want}: the PC's own pin, else the newest release built for it, else the lock's ({got}, {pins})")
    ok(session_check.registry_pin("mac", "mlx-swift", {}, {"arms": {"mlx-swift-lm": {"revision": "r1"}}},
                                  datetime.date(2099, 3, 2))[0] == "r1",
       "registry_pin: a lock without the Mac block reads the top revision on the Mac (the registry before it)")
    m_both = {"arms": {"mlx-swift-lm": dict(m_lock["arms"]["mlx-swift-lm"],
                                            ios={"tag": "9.9.0", "revision": "r3", "since": "2099-03-03"})}}
    got = [session_check.registry_pin(plat, "mlx-swift", {}, m_both, datetime.date.fromisoformat(d))
           for plat in ("mac", "ios") for d in ("2099-03-02", "2099-03-03")]
    ok([g[0] for g in got] == ["r2", "r2", "r1", "r3"]
       and got[3][1] == "environment.lock.json arms.mlx-swift-lm.ios.revision (since 2099-03-03)"
       and got[2][1] == "environment.lock.json arms.mlx-swift-lm.revision",
       f"registry_pin with an ios block: the iPhones read arms.mlx-swift-lm.ios.revision from its since day and "
       f"the top revision the day before; the Mac its own block on both days (got {got})")
    # the committed lock: Mac sittings on either side of the Mac block's day, an iPhone sitting on that day
    m_since = day_of((MLX_ARM.get("mac") or {}).get("since"))
    if m_since and MLX_MAC != MLX:
        m_eve = m_since - datetime.timedelta(days=1)
        for i, (day, stamp) in enumerate(((m_eve, MLX), (m_eve, MLX_MAC), (m_since, MLX), (m_since, MLX_MAC))):
            pin, where = mlx_pin_of("mac", day)
            want = stamp != pin
            # the anchor phase stamps the day's pin (anchor_dir); the payload's MLX cell stamps `stamp`
            ma = anchor_dir(raw, f"{day.isoformat()}-dashboard-v1-m4max-mlx{i}-anchor-mac")
            mp = campaign(raw, f"{day.isoformat()}-dashboard-v1-m4max-mlx{i}-mac")
            session(mp, "payload", os.path.basename(ma))
            write_jsonl(mp, "mlx-swift_mlx-community_Qwen3-0_6B-4bit_short-chat.jsonl",
                        cell("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", stamp))
            recs = cell("llama.cpp", LLAMA_MODEL, llama_pin_of("mac", day)[0])
            write_jsonl(mp, jsonl_of(recs), recs)
            rc, res, out = run([ma, mp], history=hist)
            r = res[os.path.basename(mp)]
            stamp_f = [f["detail"] for f in r["findings"] if f["rule"] == "engine-stamp"
                       and f["detail"].startswith("mac mlx-swift:")]
            ok(r["verdict"] == ("HOLD" if want else "PASS") and clean(r, {"engine-stamp"} if want else set(), pin=True)
               and (not want or f"registry {pin} (environment.lock.json {where}" in stamp_f[0]),
               f"a Mac sitting on {day} stamping MLX {stamp[:8]}: " + (f"engine-stamp against {where} {pin[:8]}"
                                                                      if want else f"PASS on {where} {pin[:8]}")
               + f" ({[x[:120] for x in stamp_f[:1]]})")
        i_pin, i_where = mlx_pin_of("ios", m_since)
        ia_ = ios_anchor(raw, f"{m_since.isoformat()}-dashboard-v1-iphone18pro-mlx-anchor-ios")
        ip_ = campaign(raw, f"{m_since.isoformat()}-dashboard-v1-iphone18pro-mlx-ios")
        session(ip_, "payload", os.path.basename(ia_))
        for rt, model, eng in (("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", i_pin),
                               ("llama.cpp", "unsloth/Qwen3-0.6B-GGUF/Q4_K_M", llama_pin_of("ios", m_since)[0])):
            c = [dict(r, device=dict(IOS_DEVICE)) for r in cell(rt, model, eng)]
            write_jsonl(ip_, jsonl_of(c), c)
        rc, res, out = run([ia_, ip_], history=hist)
        r = res[os.path.basename(ip_)]
        ok(r["verdict"] == "PASS" and clean(r, set()),
           f"an iPhone sitting on {m_since} (the Mac block's day) stamping MLX {i_pin[:8]}: PASS on {i_where} "
           f"({sorted(rules(r))})")
    else:
        print("  skip  the committed lock has no Mac mlx-swift-lm block with a since day and its own revision")
    # the committed lock: iPhone sittings on either side of the iPhones' block's day, stamping either revision
    i_block = MLX_ARM.get("ios") or {}
    i_since, i_rev = day_of(i_block.get("since")), i_block.get("revision")
    if i_since and i_block.get("tag") and i_rev and i_rev != MLX:
        i_eve = i_since - datetime.timedelta(days=1)
        for i, (day, stamp) in enumerate(((i_eve, MLX), (i_eve, i_rev), (i_since, MLX), (i_since, i_rev))):
            pin, where = mlx_pin_of("ios", day)
            want = stamp != pin
            # the anchor phase stamps the day's pin (ios_anchor); the payload's MLX cell stamps `stamp`
            ia_ = ios_anchor(raw, f"{day.isoformat()}-dashboard-v1-iphone18pro-mlxi{i}-anchor-ios")
            ip_ = campaign(raw, f"{day.isoformat()}-dashboard-v1-iphone18pro-mlxi{i}-ios")
            session(ip_, "payload", os.path.basename(ia_))
            for rt, model, eng in (("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", stamp),
                                   ("llama.cpp", "unsloth/Qwen3-0.6B-GGUF/Q4_K_M", llama_pin_of("ios", day)[0])):
                c = [dict(r, device=dict(IOS_DEVICE)) for r in cell(rt, model, eng)]
                write_jsonl(ip_, jsonl_of(c), c)
            rc, res, out = run([ia_, ip_], history=hist)
            r = res[os.path.basename(ip_)]
            stamp_f = [f["detail"] for f in r["findings"] if f["rule"] == "engine-stamp"
                       and f["detail"].startswith("ios mlx-swift:")]
            ok(r["verdict"] == ("HOLD" if want else "PASS") and clean(r, {"engine-stamp"} if want else set(), pin=True)
               and (not want or f"registry {pin} (environment.lock.json {where}" in stamp_f[0]),
               f"an iPhone sitting on {day} stamping MLX {stamp[:8]}: " + (f"engine-stamp against {where} {pin[:8]}"
                                                                          if want else f"PASS on {where} {pin[:8]}")
               + f" ({[x[:120] for x in stamp_f[:1]]})")
    else:
        print("  skip  the committed lock has no iPhone mlx-swift-lm block with a since day and its own revision")

    arms = ("litert-lm-cpu", "litert-lm-cpu-xnnpack", "litert-lm-cpu-ynnpack")
    items = [(arm, {"runtime": arm, "model": {"id": "org/m"}, "task": session_check.PROTOCOL_CELL,
                    "conditions": {"contextTokens": 4096},
                    "metrics": {"promptTokenCount": 1024, "generatedTokenCount": 128}}) for arm in arms]
    check = session_check.Check(raw, {"repos": {}})
    for arm, rec in items:
        line = f"{arm} org/m {rec['task']} rc=1"
        ok(check.cell_records(line, items) == 1, f"FAILURES.txt matches only {arm}")
        check.check_cell_protocol(arm, [(arm, rec)], arm, rec["task"])
    ok(len(check.findings) == 3 and all(f["rule"] == "protocol-off" and "context 4096" in f["detail"]
                                       and "generated 128" in f["detail"] for f in check.findings),
       "protocol-off checks context and token counts on all three CPU arms")
    flat = [(a, dict(items[0][1], runtime=a)) for a in ("litert-lm-cpu", "litert-lm-cpu-xnnpack", "litert-lm-npu",
                                                        "executorch-xnnpack")]
    ok([check.cell_records(f"{rt} org/m {session_check.PROTOCOL_CELL} rc=1", flat)
        for rt in ("litert-lm", "executorch", "litert-lm-npu")] == [1, 1, 1],
       "a bare runtime's line counts its flat arms, never a side build's")

    print(f"--- protocol-off: a LiteRT-LM headline cell off the protocol FAILs; other arms and tasks are "
          f"not read (the LiteRT-LM cells on LEADER, {LEADER_PLATFORM})")
    if LEADER_PLATFORM:
        native = [headline(leader_record(i, GEMMA, task="native-benchmark-1024x256", prompt=prompt), ctx, gen)
                  for i, (ctx, prompt, gen) in enumerate(((2048, 1024, 256), (1056, 1024, 256),
                                                          (2048, 1023, 256), (2048, 1024, 128)))]
        text1k = [headline(leader_record(i, GEMMA, task="long-context-1024-gen256", prompt=1024), ctx=672)
                  for i in range(4)]
        dirs, po = leader_sitting(raw, "2099-08-03", "po", [native, text1k])
        rc, res, out = run(dirs, history=hist)
        r = res[os.path.basename(po)]
        off = sorted(f["detail"] for f in r["findings"] if f["rule"] == "protocol-off")
        ok(r["verdict"] == "FAIL" and clean(r, {"protocol-off"} | MIXED) and len(off) == 2
           and any("native-benchmark-1024x256" in d and "3 of 4 runs" in d and "context 1056 x1; prompt 1023 x1; "
                   "generated 128 x1" in d for d in off)
           and any("long-context-1024-gen256" in d and "4 of 4 runs" in d and "context 672 x4" in d for d in off),
           f"a protocol cell at context 1056, prompt 1023, decode 128 and a 1K text cell at context 672: FAIL "
           f"protocol-off, one finding per cell ({off})")
        qa = anchor_dir(raw, "2099-08-04-dashboard-v1-m4max-anchor-mac")
        qp = payload_dir(raw, "2099-08-04-dashboard-v1-m4max-mac", os.path.basename(qa))
        write_jsonl(qp, "mlx-swift_gemma_long-context-1024-gen256.jsonl",
                    [protocol_record("mlx-swift", "mlx-community/gemma-4-e2b-it-4bit", MLX_MAC, i,
                                     task="long-context-1024-gen256", ctx=2523) for i in range(4)])
        write_jsonl(qp, "llama.cpp_gemma_native-benchmark-1024x256.jsonl",
                    [protocol_record("llama.cpp", "unsloth/gemma-4-E2B-it-GGUF/Q4_K_M", LLAMA, i, ctx=None)
                     for i in range(4)])
        ladder = [headline(leader_record(i, GEMMA, task="long-context-2048-gen256", prompt=1024), ctx=4096)
                  for i in range(4)]
        dirs, pl = leader_sitting(raw, "2099-08-05", "pl", [ladder])
        rc, res, out = run([qa, qp] + dirs, history=hist)
        r, rl = res[os.path.basename(qp)], res[os.path.basename(pl)]
        ok(r["verdict"] == "PASS" and rl["verdict"] == "PASS" and clean(r, set()) and clean(rl, set())
           and "protocol-off" not in rules(r, live=False) | rules(rl, live=False),
           f"MLX's 1K text cell at 2523, llama-bench's protocol cell without a context, the LiteRT-LM context "
           f"ladder at 4096 and the short-chat cells: no protocol-off, PASS ({sorted(rules(r, live=False))}, "
           f"{sorted(rules(rl, live=False))})")
        # a declared context ladder of the protocol (2026-10-23, matrices/ctx-ladder-*.cells): a model id ending in
        # _ctx<N> reads the context axis as N; the prompt and decode axes stay
        lad = f"{GEMMA}_ctx4096"
        at_n = [headline(leader_record(i, lad, task="native-benchmark-1024x256", prompt=1024), 4096) for i in range(4)]
        dirs, pd = leader_sitting(raw, "2099-08-06", "pd", [at_n])
        rc, res, out = run(dirs, history=hist)
        r = res[os.path.basename(pd)]
        ok(r["verdict"] == "PASS" and clean(r, set()) and "protocol-off" not in rules(r, live=False)
           and any("declared context ladder (model id _ctx4096)" in n for n in r["notes"]),
           f"a protocol cell whose model id ends in _ctx4096, every run at context 4096: no protocol-off, a note, "
           f"PASS ({sorted(rules(r, live=False))})")
        one_off = [headline(leader_record(i, lad, task="native-benchmark-1024x256", prompt=1024), ctx)
                   for i, ctx in enumerate((4096, 4096, 2048, 4096))]
        dirs, pm = leader_sitting(raw, "2099-08-07", "pm", [one_off])
        rc, res, out = run(dirs, history=hist)
        r = res[os.path.basename(pm)]
        off = sorted(f["detail"] for f in r["findings"] if f["rule"] == "protocol-off")
        ok(r["verdict"] == "FAIL" and clean(r, {"protocol-off"} | MIXED) and len(off) == 1
           and "1 of 4 runs" in off[0] and "(context 4096, prompt 1024, generated 256)" in off[0]
           and "context 2048 x1" in off[0],
           f"the same cell with one run at context 2048: FAIL protocol-off against context 4096 ({off})")
    else:
        print("  skip  no LEADER")

    print("--- the rules take no allow-list line")
    for rule in ("pin-drift", "protocol-off"):
        with open(allow, "w") as fh:
            fh.write(f"{rule}\t2099-*\t*\t0123abcd\tthe older release is fine here\n")
        rc, res, out = run([ia, ip], history=hist, allow=allow)
        ok(rc == 2 and "never allow-listed" in out, f"an allow-list line for {rule}: exit 2 (got {rc})")

    print("--- the text screen: build_summary reads it into text_check, per run by record id")
    late = mac_record("llama.cpp", LLAMA_MODEL, LLAMA, sample=OFF_TASK, minutes=9)
    write_jsonl(t1p, jsonl_of([late]).replace(".jsonl", "_late.jsonl"), [late])
    summary_out = os.path.join(tmp, "summary")
    os.makedirs(summary_out)
    with patch.object(build_summary, "ROOT", tmp), patch.object(build_summary, "OUT", summary_out):
        csv_path, _ = build_summary.build_device()
    with open(csv_path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    got = lambda d, rt: sorted(r["text_check"] for r in rows if r["campaign"] == f"results/raw/{os.path.basename(d)}"
                                and r["runtime"] == rt)
    ok(got(t1p, "llama.cpp") == ["MARKED:reply-off-task"] * 5
       and got(t1p, "mlx-swift") == ["PASS:screen"] * 4,
       f"the off-task cell's runs MARKED:reply-off-task, a run the file does not name by its own reply, the MLX runs PASS:screen "
       f"({got(t1p, 'llama.cpp')})")
    ok(got(t3p, "llama.cpp") == ["FAIL:reply-empty", "PASS:screen", "PASS:screen", "PASS:screen"]
       and got(t2a, "mlx-swift") == ["PASS:screen"] * 4 and got(t5p, "llama.cpp") == ["MARKED:reply-off-task"] * 4
       and got(unit, DDP_ARM) == [""] * 3 and got(off_unit, DDP_ARM) == ["MARKED:reply-off-task"] * 3
       and got(replied["reply-repeats-itself"], DDP_ARM) == ["MARKED:reply-repeats-itself"] * 3
       and got(replied["reply-without-its-prompt"], DDP_ARM) == ["FAIL:reply-without-its-prompt"] * 3,
       "one run of four FAIL; where no file names a run (a dir whose records have no id, the Android dirs) its own reply decides: "
       "'' or MARKED:reply-off-task")
    ok(got(ip, "litert-lm") == ["PASS:screen"] * 4 and set((screen_of(ip) or {"cells": {}})["cells"]) == {
        f"litert-lm litert-community/Qwen3-1.7B short-chat ({OLD})",
        f"mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat ({ios_mlx(ip)})"},
       "an iPhone payload's text cells are screened alike (its FAIL on pin-drift aside): PASS:screen")

    check_gpu_gate(tmp)
    check_release(tmp)
    check_engine_parts(tmp)
    check_gpu_kernels(tmp)
    check_fell_launches(tmp)

    print("--- usage")
    rc, res, out = run([os.path.join(raw, "no-such-dir")], history=hist)
    ok(rc == 2, f"a path that is not a directory: exit 2 (got {rc})")

    for w in _warm:
        w.close()
    if _fails:
        print(f"\n{len(_fails)} failure(s); temp dir kept: {tmp}")
        return 1
    shutil.rmtree(tmp)
    print("\nselftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

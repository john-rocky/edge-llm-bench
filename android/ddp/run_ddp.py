#!/usr/bin/env python3
"""DDP backend of `bench matrix --ddp <device id>`: the cells file's Android rows as Device Run
sessions on a Developer Device Platform (DDP) lab phone (Route C: our request body, the static
wrapper android/ddp/ddp_cell.sh, the builds of android/engine-pins.json; docs/ddp-integration.md).

  CAMPAIGN=<name>-android android/ddp/run_ddp.py <cells> --device akita-35 --dry-run
  CAMPAIGN=<name>-android android/ddp/run_ddp.py <cells> --device akita-35        # billed
  android/ddp/run_ddp.py --records-only results/raw/<campaign>     # records again from the pulled output

(a) Android rows from run_campaign.parse_cells: LiteRT-LM, llama.cpp and ExecuTorch on CPU and GPU, with
    engine-build= and ynnpack=1|0 too (--litert-only or BENCH_DDP_ALL_RUNTIMES=0: the flat LiteRT-LM
    build's rows alone). Skipped with a reason (printed, SKIPPED.txt) are other runtimes, backend=npu,
    llama.cpp's OpenCL build on a phone without an Adreno GPU, a build or an ExecuTorch model that is not on
    this host, exclude= / manual=, anchor=1 (no session anchor on DDP), regime=warm on a row that is
    not a LiteRT-LM cpu / gpu native-benchmark row, exclude-on= naming the id's schedule key
    (android/ddp/devices.json -> ops/dashboard-v1/schedule.json), any exclude-on= on an id with
    no schedule key.
(b) one job per row, per two rows sharing pair=<label>, or per any number of rows sharing turns=<label>
    (turns.py: all of them in turns on one unit) = runs= runs per cell
    (two launches per llama-bench run), alternating paired cells on one
    unit, inside the attached-phone route's sampler shell (run_cell.sampler_shell, built by the wrapper).
    The two rows differ in one thing: the model file, or the engine build (engine-build=, with beside=<tag> on the
    row of the newer release). Two LiteRT-LM builds of one file read it through links of their own, so each keeps
    its own caches;
    a pair gets twice the single-cell job timeout, up to the API's three-hour limit;
    one session per <= --jobs-per-session jobs; the CPU-cap wait before each run = the id's
    cpucapWaitSeconds in devices.json (absent: the attached-phone route's run_cell.CPUCAP_WAIT, 300 s).
(c) pushes: the engine files (each checked against engine-pins.json; one tar per build for turns=),
    the model (HF cache, the Hub commit of the row's revision= when it names one; or --files: in the bucket already),
    the prompt; the wrapper is the job's binary; bucket objects are
    content-addressed under <--bucket>/automation/inputs/edge-llm-bench/. --engine-build <label>
    takes the engine files from <--bin-dir>/<label>/ and checks them against the litert-lm entry
    <label> instead (android/scripts/pins_add.py writes it) for flat LiteRT-LM rows.
    A row's engine-build= selects its own side build.
(d) request bodies (the 2026-09-17 session's shape), POSTed to --project's sessions.
(e) not with --dry-run: missing objects uploaded (gcloud storage ls / cp), one POST per session,
    the operation polled every --poll-seconds, the session read and pulled (gcloud storage cp -r)
    into <campaign>/ddp/, every pulled logcat scrubbed of the lab network's identifiers
    (android/ddp/scrub.py; the originals in <campaign>/ddp-raw/, gitignored; the counts in
    ddp/scrub.json), records written by android/ddp/record.py into app-path-android/.
--dry-run prints (a)-(d) and an estimate as JSON lines and one table, and runs no subprocess:
no gcloud, no network (the model is looked up in the local HF cache only).
--records-only <campaign dir> runs (e)'s last two steps again on what the campaign's sessions
pulled (ddp/plan-<n>.json, ddp/session-<n>.json, ddp/<session>/): no network; the records,
raw logs and decoded texts of the plans' cells are removed and written again (same ids and names).
"""
import argparse
import collections
import datetime
import glob
import hashlib
import http.client
import json
import os
import re
import string
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, HERE)
import billing  # noqa: E402
import gpu_memory  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
import before_paid_job  # noqa: E402
import measured_files  # noqa: E402  (run_cell put scripts/ on the path)
import record  # noqa: E402
import scrub  # noqa: E402
import turns  # noqa: E402

DEVICES = os.path.join(HERE, "devices.json")
WRAPPER = os.path.join(HERE, "ddp_cell.sh")
SCHEDULE = run_campaign.SCHEDULE
INPUTS = "automation/inputs/edge-llm-bench"
OUTPUT_DIR = f"{run_cell.DEV_DIR}/ddp-out"
# D12: the pulled logcats (per run and per execution), scrubbed in place; the originals under
# <campaign>/RAW_DIR/<the same path below ddp/> (.gitignore results/raw/*/ddp-raw/)
LOGCAT = re.compile(r"^(?:run[0-9]+(?:_p[12])?_logcat|logcat)\.txt$")
RAW_DIR = "ddp-raw"
# job displayName / session displayName: <= 63 bytes, ^[A-Za-z0-9][A-Za-z0-9-_ ]*$ (REST reference,
# docs/ddp-integration.md; the SDK contract's docstring prints the regex without its brackets)
NAME_MAX = 63
# an argv element the platform may split at spaces must carry nothing a shell reads specially
SAFE_COMMAND = re.compile(r"^[A-Za-z0-9_./=:,+ -]+$")
SAFE_ENV = re.compile(r"^[A-Za-z0-9_./=:,+-]+$")
# --engine-build: a litert-lm label of android/engine-pins.json as android/scripts/pins_add.py writes it
ENGINE_BUILD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# a llama.cpp release's libraries behind tools that no row runs (llama-cli and llama-bench are run)
UNUSED_LLAMA_LIB = re.compile(r"libllama-(batched-bench|completion|fit-params|perplexity|quantize)-impl\.so$")
# per-run timeout cap (D7) and the margin the wrapper keeps for logcat and the pull
RUN_TIMEOUT_CAP = 1800
JOB_TIMEOUT_CAP = 10800
PULL_MARGIN = 120
# estimate: largest local elapsed x runs x 1.5 + cooldowns + one cache build
ESTIMATE_FACTOR = 1.5
CACHE_BUILD_S = 300


def load_json(path):
    with open(path) as fh:
        return json.load(fh)


def sha256_file(path):
    return run_cell.sha256_file(path)


def label_value(text):
    """A label value in the GCP label form (lowercase, digits, - and _, <= 63 bytes): the
    2026-09-17 request wrote its runtime as litert-lm-v0-17-0-own-build."""
    return re.sub(r"[^a-z0-9_-]", "-", str(text).lower())[:NAME_MAX]


def display_name(text):
    name = re.sub(r"[^A-Za-z0-9_-]", "-", text)
    name = re.sub(r"^[^A-Za-z0-9]+", "", name)
    return name.encode()[:NAME_MAX].decode(errors="ignore") or "job"


class NotHere(Exception):
    """A row whose engine build or model file is not on this host: the row is left out with this reason."""


def device_entry(device_id):
    devices = load_json(DEVICES)
    if device_id not in devices or device_id.startswith("_"):
        phones = {}
        for key in sorted(k for k in devices if not k.startswith("_")):
            phones.setdefault(devices[key]["display"], []).append(key)
        raise SystemExit(f"--device {device_id}: not in {os.path.relpath(DEVICES, ROOT)}, which has "
                         + ", ".join(f"{name} ({', '.join(ids)})" for name, ids in sorted(phones.items())))
    entry = dict(devices[device_id])
    key = entry.get("scheduleKey")
    sched = load_json(SCHEDULE).get("devices", {}) if key else {}
    if key and key not in sched:
        raise SystemExit(f"{device_id}: scheduleKey {key!r} is not a device of "
                         f"{os.path.relpath(SCHEDULE, ROOT)}")
    entry["cpuMask"] = (sched.get(key, {}).get("cpu_mask") or "") if key else ""
    entry["identifier"] = sched.get(key, {}).get("identifier") if key else None
    # D14: the wrapper's CPU-cap wait before each run, per id (absent: the attached-phone route's)
    wait = entry.get("cpucapWaitSeconds", run_cell.CPUCAP_WAIT)
    if isinstance(wait, bool) or not isinstance(wait, int) or wait < 0:
        raise SystemExit(f"{device_id}: cpucapWaitSeconds {wait!r} in {os.path.relpath(DEVICES, ROOT)} "
                         "is not a whole number of seconds >= 0")
    entry["cpucapWait"] = wait
    entry.setdefault("speeds", turns.DEFAULT_SPEEDS)
    return entry


def validate_pairs(cells):
    """Validate the complete file, including rows that may be skipped on this device."""
    pairs = {}
    for cell in cells:
        if "pair" in cell["opts"]:
            label = cell["opts"]["pair"]
            if not label:
                raise SystemExit("pair= requires a nonempty label")
            pairs.setdefault(label, []).append(cell)
    for label, rows in pairs.items():
        if len(rows) != 2:
            raise SystemExit(f"pair={label}: expected exactly two rows, got {len(rows)}")
        a, b = rows
        if a["opts"].get("turns") != b["opts"].get("turns"):
            raise SystemExit(f"pair={label}: its rows are in two jobs, turns= differs")
        for field in ("runtime", "model_id", "task"):
            if a[field] != b[field]:
                raise SystemExit(f"pair={label}: differing {field}")
        if a["opts"].get("backend") != b["opts"].get("backend"):
            raise SystemExit(f"pair={label}: differing backend")
        for field, default, minimum in (("context-tokens", None, 1), ("runs", 3, 1),
                                        ("cooldown", run_campaign.COOLDOWN, 0)):
            raw = [c["opts"].get(field, default) for c in rows]
            try:
                values = [int(v) if v is not None else None for v in raw]
            except ValueError:
                raise SystemExit(f"pair={label}: {field} must be a whole number")
            if values[0] != values[1]:
                raise SystemExit(f"pair={label}: differing {field}")
            if values[0] is not None and values[0] < minimum:
                raise SystemExit(f"pair={label}: {field} must be >= {minimum}")
        if not all(c["opts"].get("file") for c in rows):
            raise SystemExit(f"pair={label}: both rows need file=")
        # Exactly one of prompt, file or engine build may differ.
        if two_prompts(a, b):
            continue
        if not two_builds(a, b):
            if a["opts"]["file"] == b["opts"]["file"]:
                raise SystemExit(f"pair={label}: requires two different file= values, or one file with two "
                                 "different engine-build= values")
            continue
        if a["opts"]["file"] != b["opts"]["file"]:
            raise SystemExit(f"pair={label}: the file and the engine build both differ; one of them may")
        rest = [{k: v for k, v in c["opts"].items() if k not in ("engine-build", "beside")} for c in rows]
        if rest[0] != rest[1]:
            other = sorted(k for k in set(rest[0]) | set(rest[1]) if rest[0].get(k) != rest[1].get(k))
            raise SystemExit(f"pair={label}: two builds of one file, but {', '.join(other)} differs too")
        if a["opts"].get("beside") == b["opts"].get("beside"):
            raise SystemExit(f"pair={label}: two builds of one file need beside=<tag> on the row that is not the "
                             "pinned release; without it their records carry one name")


def two_prompts(a, b):
    return (a["opts"].get("native-prompt") != b["opts"].get("native-prompt")
            and {k: v for k, v in a["opts"].items() if k != "native-prompt"}
            == {k: v for k, v in b["opts"].items() if k != "native-prompt"})


def two_builds(a, b):
    """Two rows that run different engine builds (no engine-build= = the pinned build)."""
    return a["opts"].get("engine-build") != b["opts"].get("engine-build")


def select_cells(cells_file, device_id, key, all_runtimes=False, gpu=None, phone=None):
    """-> (kept cells in file order, [(cell, reason, schedule key or None)])."""
    anchors, payload, skipped = run_campaign.parse_cells(cells_file)
    turns.groups(anchors + payload + [cell for cell, _ in skipped])
    validate_pairs(anchors + payload + [cell for cell, _ in skipped])
    skips, candidates = [], []
    wired = ("litert-lm", "llama.cpp", "executorch") if all_runtimes else ("litert-lm",)
    for cell, reason in skipped:
        skips.append((cell, "runtime-not-wired-on-ddp" if cell["runtime"] not in wired else reason, None))
    for cell in anchors + payload:
        opts = cell["opts"]
        if cell["runtime"] not in wired:
            skips.append((cell, "runtime-not-wired-on-ddp", None))
        elif opts.get("backend") == "npu" or (not all_runtimes and opts.get("engine-build")):
            skips.append((cell, "side-build-not-wired-on-ddp", None))
        elif cell["runtime"] == "llama.cpp" and opts.get("backend") == "gpu" and gpu != "adreno":
            skips.append((cell, "llama.cpp-opencl-needs-an-adreno-gpu", None))
        elif opts.get("anchor"):
            skips.append((cell, "no-session-anchor-on-ddp", None))
        elif any(word.startswith("onchip:") for word in opts.get("set", "").split("+")) or \
                run_cell.phone_settings.llama_gpu_onchip(cell["runtime"], opts.get("backend"), phone, opts.get("engine-build")):
            skips.append((cell, "The lab runner cannot verify OpenCL on-chip attention.", None))
        elif opts.get("set"):
            skips.append((cell, "settings-not-wired-on-ddp", None))
        elif opts.get("battery-max"):
            skips.append((cell, "battery-stop-not-wired-on-ddp", None))
        elif (cell["runtime"] != "executorch" and not cell["task"].startswith("native-benchmark-")   # it pushes this file
              and not os.path.isfile(os.path.join(ROOT, "prompts", "text", f"{cell['task']}.txt"))):
            skips.append((cell, "task-without-a-text-prompt-not-wired-on-ddp", None))
        elif opts.get("regime") == "warm" and not run_cell.warm_capable(
                cell["runtime"], opts.get("backend"), cell["task"]):
            skips.append((cell, "warm-regime-not-supported", None))
        else:
            candidates.append(cell)
    if key:
        _, kept, out = run_campaign.skip_on_device([], candidates, None, device_key=key)
        skips += [(cell, reason, k) for cell, k, reason in out]
    else:
        kept = [c for c in candidates if not c["opts"].get("exclude-on")]
        skips += [(c, "ddp-device-key-unknown", None) for c in candidates if c["opts"].get("exclude-on")]
    # Do not silently run just one member when a device or runtime filter removes the other.
    skipped_pairs = {c["opts"]["pair"]: (c, reason) for c, reason, _ in skips if "pair" in c["opts"]}
    for c in kept:
        label = c["opts"].get("pair")
        if label in skipped_pairs:
            skipped, reason = skipped_pairs[label]
            raise SystemExit(f"pair={label}: only one row is eligible on {device_id}.\n{skipped['row']}\n{reason}")
    return kept, skips


def engine_files(bin_dir, tag, pins, device_dir=None):
    """The 9 files of a LiteRT-LM build: path, bytes, sha256 — each equal to the pins
    entry (tool fields + so_files), else stop. A side build (device_dir) with no folder here is NotHere."""
    entry = pins.get("litert-lm", {}).get(tag)
    if not entry:
        raise SystemExit(f"android/engine-pins.json has no litert-lm {tag} entry — android/scripts/pins_add.py "
                         f"{tag} <dir>/{tag} writes it from the build's files")
    absent = [f for f in ("litert_lm_main_sha256", "litert_lm_advanced_main_sha256") if not entry.get(f)]
    if absent:
        raise SystemExit(f"android/engine-pins.json litert-lm {tag} has no {' / '.join(absent)}: not a flat build "
                         "of both tools (android/scripts/pins_add.py writes one)")
    folder = entry.get("dir") or os.path.join(bin_dir, tag)      # "dir": a price without the build's own files (cloud-week --dry-run)
    if device_dir and not os.path.isdir(folder):
        raise NotHere(f"{folder}: missing")
    want = {"litert_lm_main": entry.get("litert_lm_main_sha256"),
            "litert_lm_advanced_main": entry.get("litert_lm_advanced_main_sha256"),
            **entry.get("so_files", {})}
    files = []
    for name in ["litert_lm_main", "litert_lm_advanced_main"] + sorted(entry.get("so_files", {})):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            raise SystemExit(f"{path}: missing (BENCH_ANDROID_BIN_DIR / --bin-dir holds <tag>/<file>)")
        sha = sha256_file(path)
        if sha != want[name]:
            raise SystemExit(f"{path}: sha256 {sha} is not the pin's {want[name]} "
                             f"(android/engine-pins.json litert-lm {tag}) — nothing is pushed")
        files.append({"kind": "engine", "name": name, "local": path, "bytes": os.path.getsize(path),
                      "sha256": sha, "device": f"{device_dir or run_cell.DEV_DIR}/{name}",
                      "object": f"{INPUTS}/engines/litert-lm/{tag}/{sha}/{name}"})
    return files


def executorch_runner(cell):
    """The ExecuTorch program of a row: the one of its model family, for a native-benchmark row the forced-count one."""
    return (run_cell.parsers.native_program(cell["opts"].get("regime")) if cell["task"].startswith("native-benchmark-")
            else run_cell.parsers.executorch_runner_for(cell["opts"].get("file", "")))


def llama_tools(tag, entry, two_pass):
    """{tool: the sha256 its pin names} of a llama.cpp build's tools a job pushes; llama-server only for a text task of two
    passes (run_cell.counts_second_pass), the one job that runs it."""
    tools = {"llama-cli": entry.get("llama_cli_sha256"), "llama-bench": entry.get("llama_bench_sha256")}
    if two_pass:
        if not entry.get("llama_server_sha256"):
            raise SystemExit(f"android/engine-pins.json llama.cpp {tag}: no llama_server_sha256, and a text task runs "
                             "llama-server (android/scripts/fetch_llama_android.sh writes it)")
        tools["llama-server"] = entry["llama_server_sha256"]
    return tools


def cell_engine_files(bin_dir, cell, pins, litert_tag):
    """(engine_tag, files) for a cell across litert-lm, llama.cpp (CPU or GPU side build), and executorch."""
    rt = cell["runtime"]
    opts = cell["opts"]
    if rt == "litert-lm":
        # a row's engine-build= is its own build, pushed as a side build ({ENGINES_DIR}/<tag>,
        # flat: run_cell.SIDE_DIRS), so two LiteRT-LM builds can share a session; without it
        # the --engine-build build (else the pin) replaces the flat one
        if opts.get("engine-build"):
            tag = opts["engine-build"]
            return tag, engine_files(bin_dir, tag, pins, f"{run_cell.ENGINES_DIR}/{tag}")
        return litert_tag, engine_files(bin_dir, litert_tag, pins)
    if rt == "llama.cpp":
        two_pass = run_cell.counts_second_pass(rt, cell.get("task") or "")
        etag = opts.get("engine-build") or pins.get("android_pins", {}).get("llama.cpp")
        entry = pins.get("llama.cpp", {}).get(etag)
        if not entry:
            what = f"android/engine-pins.json has no llama.cpp {etag} entry"
            # a release has two Android files, and only those that the weekly phones run are entered: a phone that runs the other one goes
            # without the rows of that release
            raise NotHere(what) if opts.get("beside") else SystemExit(what)
        local_dir = os.path.join(bin_dir, f"llama-{etag}")
        if not os.path.isdir(local_dir):
            local_dir = os.path.join(bin_dir, etag)
        files, side = [], bool(opts.get("engine-build"))
        # fetch_llama_android.sh: on this host the Snapdragon flavor of a release has bin/ and lib/, the plain one is
        # flat. On the unit a side build always has bin/ and lib/, the pinned one is flat.
        split = os.path.isdir(os.path.join(local_dir, "bin"))
        pinned_libs = entry.get("so_files") or {}

        def add(part, name, path, sha):
            shown = f"{part}/{name}" if side else name
            files.append({"kind": "engine", "name": shown, "local": path, "bytes": os.path.getsize(path), "sha256": sha,
                          "device": f"{run_cell.ENGINES_DIR}/{etag}/{shown}" if side else f"{run_cell.DEV_DIR}/{name}",
                          "object": f"{INPUTS}/engines/llama.cpp/{etag}/{sha}/{shown}"})
        for name, want_sha in sorted(llama_tools(etag, entry, two_pass).items()):
            path = os.path.join(local_dir, "bin" if split else "", name)
            if not os.path.isfile(path):
                raise NotHere(f"{path}: missing")
            sha = sha256_file(path)
            if sha != want_sha:
                raise SystemExit(f"{path}: sha256 {sha} is not the pin's {want_sha}")
            add("bin", name, path, sha)
        libs = os.path.join(local_dir, "lib" if split else "")
        for path in sorted(glob.glob(os.path.join(libs, "*.so"))):
            name = os.path.basename(path)
            if UNUSED_LLAMA_LIB.match(name) and name not in pinned_libs:
                continue
            sha = sha256_file(path)
            if name in pinned_libs and sha != pinned_libs[name]:
                raise SystemExit(f"{path}: sha256 {sha} is not the pin's {pinned_libs[name]}")
            add("lib", name, path, sha)
            # GGML_BACKEND_DL=ON CPU builds (b10903 and later) dlopen libggml-cpu*.so from
            # get_executable_path() ({ENGINES_DIR}/<tag>/bin), not LD_LIBRARY_PATH (lib/). The Snapdragon
            # file has its CPU part linked in and starts from bin/ (run_cell.start_dir): it takes none there.
            if side and name.startswith("libggml-cpu") and not opts.get("backend") and not etag.endswith("-snapdragon"):
                files.append({**files[-1], "name": f"bin/{name}", "device": f"{run_cell.ENGINES_DIR}/{etag}/bin/{name}"})
        for name in sorted(pinned_libs):
            if not os.path.isfile(os.path.join(libs, name)):
                raise SystemExit(f"{os.path.join(libs, name)}: missing")
        return etag, files
    if rt == "executorch":
        # engine-build= on the row: that build's runner dirs (executorch-<label>[-<backend>]/)
        etag = opts.get("engine-build") or run_cell.EXECUTORCH_TAG
        runner = executorch_runner(cell)
        if not runner:
            raise SystemExit(f"executorch: no runner for {opts['file']}")
        if run_cell.counts_second_pass(rt, cell.get("task") or ""):
            runner = run_cell.parsers.EXECUTORCH_PASS_PROGRAMS[runner]
        binname = run_cell.executorch_binname(opts.get("backend"), runner, etag)
        field = f"{runner}_sha256" if opts.get("backend") == "xnnpack" else f"{runner}_{opts.get('backend')}_sha256"
        entry = pins.get("executorch", {}).get(etag) or {}
        want_sha = entry.get(field)
        path = os.path.join(bin_dir, binname)
        if not os.path.isfile(path):
            raise NotHere(f"{path}: missing")
        sha = sha256_file(path)
        if sha != want_sha:
            raise SystemExit(f"{path}: sha256 {sha} is not the pin's {want_sha}")
        return etag, [{"kind": "engine", "name": binname, "local": path, "bytes": os.path.getsize(path),
                       "sha256": sha, "device": f"{run_cell.DEV_DIR}/{binname}",
                       "object": f"{INPUTS}/engines/executorch/{etag}/{sha}/{binname}"}]
    raise SystemExit(f"unsupported runtime on ddp: {rt}")


def named_file(files, model_id, filename, revision=None):
    """A model file the run knows by name, sha256 and size alone (--files: {repo: {file: {sha256, bytes, revision}}}):
    it is in the bucket already or goes there from the Hub, so this host never holds it. None = not named there.
    revision: the Hub commit the row names; --files has to name the same one. `name` of an entry: the file's name on the
    Hub, where the row gives it another, so that two commits of one file stand side by side on a phone."""
    entry = ((files or {}).get(model_id) or {}).get(filename)
    if not entry:
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", entry.get("sha256") or "") or not isinstance(entry.get("bytes"), int):
        raise SystemExit(f"--files: {model_id} {filename}: needs sha256 (64 hex digits) and bytes")
    if revision and entry.get("revision") != revision:
        raise SystemExit(f"{model_id} {filename}: the row names the commit {revision}, --files {entry.get('revision') or 'none'}")
    return {"local": None, "bytes": entry["bytes"], "sha256": entry["sha256"],
            "hub": {"repo": model_id, "file": entry.get("name") or filename, "revision": entry.get("revision") or "main"}}


def model_file(model_id, filename, dry_run, revision=None):
    """The model's local file (the HF cache blob) and the sha256 of its bytes, which the plan and
    the bucket key carry. The blob's name is the LFS sha256 on older huggingface_hub and the xet
    hash on newer ones (2.2.0, for a file the Hub stores with Xet), so the file is hashed.
    A dry run reads the cache only (uncached = no sha, no size). The file is the one models/measured-files.json
    names, taken at the commit that has it when this host lacks it. A file with no entry there is downloaded as the
    Hub has it now, its size checked against the Hub's (run_cell.ensure_model's guard) and its hash against the
    Hub's LFS sha256 when the file has one (a poisoned or truncated cache stops the run). revision: the Hub
    commit a row names (cells revision=): the file is that commit's, whatever is measured otherwise."""
    if os.path.isabs(filename) or filename.startswith(("~", "./", "../")):
        local = os.path.realpath(os.path.expanduser(filename) if (os.path.isabs(filename) or filename.startswith("~"))
                                 else os.path.join(ROOT, filename))
        if not os.path.isfile(local):
            raise SystemExit(f"{filename}: local model file not found ({local})")
        return {"local": local, "bytes": os.path.getsize(local), "sha256": sha256_file(local)}
    for sub in ("litert", "llama.cpp"):
        cand = os.path.join(ROOT, "models", sub, filename)
        if os.path.isfile(cand):
            local = os.path.realpath(cand)
            return {"local": local, "bytes": os.path.getsize(local), "sha256": sha256_file(local)}
    found = measured_files.find(model_id, filename, revision)
    if dry_run and found.path is None:
        return {"local": None, "bytes": None, "sha256": None, "uncached": found.why}
    local = found.path if dry_run or found.want else None
    if local is None:
        try:
            from huggingface_hub import hf_hub_download
        except ImportError:  # a host without the package cannot download
            raise SystemExit(f"{model_id} {filename}: huggingface_hub is not installed (pip install huggingface_hub)")
        at = {"revision": revision or found.want["revision"]} if revision or found.want else {}
        if found.state == measured_files.CUT:
            at["force_download"] = True
        try:
            local = hf_hub_download(model_id, filename, **at)
        except Exception as exc:  # noqa: BLE001 — a failed download
            raise SystemExit(f"{model_id} {filename}: download failed: {exc}")
    local = os.path.realpath(local)
    sha = sha256_file(local)
    size = os.path.getsize(local)
    if found.want:
        if sha != found.want["sha256"]:
            raise SystemExit(f"{local}: sha256 {sha}, measured is {measured_files.describe(found.want)}")
    elif not dry_run:
        from huggingface_hub import HfApi
        info = HfApi().model_info(model_id, files_metadata=True, **({"revision": revision} if revision else {}))
        entry = next((f for f in info.siblings if f.rfilename == filename), None)
        declared = entry.size if entry else None
        if declared is not None and declared != size:
            raise SystemExit(f"{local}: {size} bytes, the Hub declares {declared} (poisoned cache?)")
        lfs = getattr(entry.lfs, "sha256", None) if entry and entry.lfs else None
        if lfs and lfs != sha:
            raise SystemExit(f"{local}: sha256 {sha}, the Hub's LFS sha256 is {lfs} (poisoned cache?)")
    return {"local": local, "bytes": size, "sha256": sha}


def local_records():
    """{an app-path-android folder of results/raw: the names of its .json files}, listed once a plan."""
    return {folder: [n for n in os.listdir(folder) if n.endswith(".json")]
            for folder in glob.glob(os.path.join(ROOT, "results", "raw", "*", "app-path-android")) if os.path.isdir(folder)}


def elapsed_basis(cell, stem, identifier, tag, expect, held=None):
    """The largest elapsedSeconds of this cell's local records at the release tag: on the schedule
    key's phone, else on any Android phone, else what the phone's speeds give (expect). tag = a version, several (the
    engine bisect's), or None for any. held: local_records(), where the caller has it. -> (seconds, basis).
    For a launch of two passes the seconds are without the rest between them, and a record of a launch
    that made one pass counts twice."""
    tags = None if tag is None else {tag} if isinstance(tag, str) else set(tag)
    tag = "any version" if tags is None else " or ".join(sorted(tags))
    two_pass = run_cell.counts_second_pass(cell["runtime"], cell["task"])
    held = local_records() if held is None else held
    opts = cell["opts"]
    ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
    stems = {stem, run_cell.capture_stem(cell["runtime"], opts.get("backend"), cell["model_id"],
                                         cell["task"], opts.get("file"), ctx, round_mode=True,
                                         ynnpack=run_campaign.ynnpack_option(opts), drafter=opts.get("drafter"),
                                         native_prompt=opts.get("native-prompt"))}
    found = []
    for s in sorted(stems):
        for path in (os.path.join(folder, n) for folder, names in held.items() for n in names if n.startswith(s + "_")):
            try:
                rec = load_json(path)
            except (OSError, ValueError):
                continue
            if (tags is not None and rec.get("engineVersion") not in tags) or (rec.get("device") or {}).get("ddp"):
                continue
            conditions = rec.get("conditions") or {}
            elapsed = conditions.get("elapsedSeconds")
            if isinstance(elapsed, (int, float)):
                if two_pass:
                    elapsed = (elapsed - (conditions.get("restBeforeSecondPassSeconds") or 0)
                               if conditions.get("regime") in ("cold", "warm") else 2 * elapsed)
                found.append(((rec.get("device") or {}).get("modelIdentifier"), elapsed))
    mine = [e for ident, e in found if identifier and ident == identifier]
    if mine:
        return max(mine), f"max of {len(mine)} local {identifier} runs at {tag}"
    if found:
        return max(e for _, e in found), f"max of {len(found)} local Android runs at {tag}"
    return round(expect, 1), f"no local run at {tag}: from planning rates (device entry or shared defaults)"


def capture_names(cells):
    """Choose each model filename and capture stem before building args and labels."""
    def stem_for(cell, filename, round_mode=False):
        opts = cell["opts"]
        ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
        return run_cell.capture_stem(cell["runtime"], opts.get("backend"), cell["model_id"], cell["task"],
                                     filename, ctx, round_mode=round_mode,
                                     ynnpack=run_campaign.ynnpack_option(opts), regime=opts.get("regime", "cold"),
                                     beside=opts.get("beside"), drafter=opts.get("drafter"), native_prompt=opts.get("native-prompt"))

    names, sets = [], {}
    for i, cell in enumerate(cells):
        raw_file = cell["opts"]["file"]
        filename = (os.path.basename(raw_file)
                    if os.path.isabs(raw_file) or raw_file.startswith(("~", "./", "../")) else raw_file)
        names.append((filename, stem_for(cell, filename)))
        for kind in ("pair", "turns"):
            if cell["opts"].get(kind):
                sets.setdefault((kind, cell["opts"][kind]), []).append(i)
    # Legacy stems can coincide for different files. Use the artifact-keyed
    # form for these members in that case, leaving other stems unchanged.
    for (kind, label), members in sets.items():
        stems = [names[i][1] for i in members]
        for i in members:
            if stems.count(names[i][1]) > 1:
                names[i] = (names[i][0], stem_for(cells[i], names[i][0], round_mode=True))
        stems = [names[i][1] for i in members]
        if len(set(stems)) < len(stems):
            raise SystemExit(f"{kind}={label}: two rows whose records would carry one name; two builds of one file "
                             "need beside=<tag> on the row that is not the pinned release")
    # Two jobs can start a launch in the same second, and the records of a plan lie in one folder.
    stems = [stem for _, stem in names]
    for i, (filename, stem) in enumerate(names):
        if stems.count(stem) > 1:
            names[i] = (filename, stem_for(cells[i], filename, round_mode=True))
    return names


def other_platforms(cells_file):
    """{platform: rows} of the rows this program does not run because they are not for Android."""
    with open(cells_file) as fh:
        words = [line.split("#", 1)[0].split() for line in fh]
    return dict(sorted(collections.Counter(w[0] for w in words if w and w[0] != "android").items()))


def plan(cells_file, device_id, campaign, args):
    """Everything up to the request bodies, with no subprocess and no network."""
    dev = device_entry(device_id)
    key = dev.get("scheduleKey")
    pins = run_cell.load_pins()
    # --engine-build <label>: a litert-lm entry other than the pin (android_pins is never changed here)
    tag = getattr(args, "engine_build", None) or pins.get("android_pins", {}).get("litert-lm")
    if not tag:
        raise SystemExit("android/engine-pins.json android_pins has no litert-lm tag")
    all_runtimes = not getattr(args, "litert_only", False) and os.environ.get("BENCH_DDP_ALL_RUNTIMES") != "0"
    kept, skips = select_cells(cells_file, device_id, key, all_runtimes=all_runtimes, gpu=dev.get("gpu"), phone=dev["identifier"])
    # which llama.cpp file and which step a CPU row gets on this phone, as on an attached one
    kept = run_cell.phone_settings.on_phone(kept, dev["identifier"], pins["android_pins"].get("llama.cpp"))
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv")) as fh:
        budgets = dict(line.strip().split("\t") for line in fh if line.strip())
    wrapper = {"kind": "wrapper", "name": "ddp_cell.sh", "local": WRAPPER, "bytes": os.path.getsize(WRAPPER),
               "sha256": sha256_file(WRAPPER)}
    wrapper["object"] = f"{INPUTS}/wrapper/{wrapper['sha256']}/ddp_cell.sh"
    jobs, models, engine_cache = [], {}, {}
    by_pair = {}
    for c in kept:
        if c["opts"].get("pair"):
            by_pair.setdefault(c["opts"]["pair"], []).append(c)
    # two builds of one file on one unit: each LiteRT-LM side build reads the model through a link of its own, so no
    # build reads or overwrites the caches of the other (run_cell.side_model_path; ddp_cell.sh --model_links=1);
    # every side build of a turns= job does
    links = {label for label, rows in by_pair.items() if two_builds(*rows)}
    held = local_records()
    for n, (cell, (filename, stem)) in enumerate(zip(kept, capture_names(kept)), 1):
        opts = cell["opts"]
        rt = cell["runtime"]
        runs = int(opts.get("runs", "3"))
        cooldown = int(opts.get("cooldown", run_campaign.COOLDOWN))
        ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
        max_tokens = int(opts["max-tokens"]) if opts.get("max-tokens") else None
        budget = int(budgets[cell["task"]]) if cell["task"] in budgets else None
        regime = opts.get("regime", "cold")
        two_pass = run_cell.counts_second_pass(rt, cell["task"])
        rest = run_cell.second_pass_rest(rt, opts.get("backend"), opts.get("engine-build") or tag) if two_pass else 0
        # a unit arrives without the engine's caches: the launch that builds them is no run of the cell, and one more takes its
        # place (as run_cell.main; not in a pair, whose arms launch in turn, nor in a turns= job, whose runs= hold that launch)
        runs += int(two_pass and not (opts.get("pair") or opts.get("turns")) and (rt == "litert-lm" or opts.get("backend") == "gpu"))
        ekey = (rt, opts.get("backend"), opts.get("engine-build"), two_pass and rt != "litert-lm",
                executorch_runner(cell) if rt == "executorch" else None)
        if ekey not in engine_cache:
            try:
                engine_cache[ekey] = cell_engine_files(args.bin_dir, cell, pins, tag)
            except NotHere as exc:
                engine_cache[ekey] = exc
        if isinstance(engine_cache[ekey], NotHere):
            print(f"{run_campaign.cell_id(cell)}: {engine_cache[ekey]}", file=sys.stderr)
            skips.append((cell, "engine-build-not-on-this-host", None))
            continue
        cell_etag, job_engines = engine_cache[ekey]
        release = pins.get(rt, {}).get(cell_etag, {}).get("engine_version", cell_etag)
        if opts.get("beside") and run_cell.stamped_release(release, opts["beside"]) != opts["beside"]:
            raise SystemExit(f"{run_campaign.cell_id(cell)}: engine-build={cell_etag} is release {release} in "
                             f"android/engine-pins.json, not beside={opts['beside']}")
        raw_file = opts["file"]
        model_dev = f"{run_cell.DEV_DIR}/models/{cell['model_id'].replace('/', '_')}_{filename}"
        prompt_dev = f"{run_cell.DEV_DIR}/prompts/{cell['task']}.txt"
        engine_dir = (f"{run_cell.ENGINES_DIR}/{opts['engine-build']}"
                      if opts.get("engine-build") and rt != "executorch" else None)
        own_link = (rt == "litert-lm" and engine_dir is not None
                    and bool(opts.get("turns") or opts.get("pair") in links))
        model_cmd = run_cell.side_model_path(engine_dir, model_dev) if own_link else model_dev
        model_cmd = run_cell.prompt_model_path(model_cmd, opts.get("native-prompt"))
        try:
            environment = run_cell.settings("android-env", run_cell, engine_dir, opts.get("backend"), rt, dev["identifier"])
            env, choices = environment.command, environment.record
        except run_cell.NoScriptSettings as exc:
            print(f"{run_campaign.cell_id(cell)}: {exc}", file=sys.stderr)
            skips.append((cell, "engine-build-without-script-settings", None))
            continue
        mask = run_cell.phone_settings.cpu_mask(rt, dev["identifier"], dev["cpuMask"])
        if mask:
            choices["taskset"] = mask
        err_file = None
        et = listed = None
        two_launch = run_cell.llama_bench_two_launch(rt, cell["task"])
        core2 = None
        if rt == "executorch":
            full, binname, sampler = run_campaign.planned_command(cell, own_link=False)
            listed = ((getattr(args, "files", None) or {}).get(cell["model_id"]) or {}).get(raw_file)
            try:
                et = (run_cell.parsers.executorch_listed(listed, raw_file, cell["task"], opts.get("recipe")) if listed else
                      run_cell.parsers.executorch_inputs(
                          run_cell.EXECUTORCH_MODEL_DIR, raw_file, cell["task"], opts.get("recipe"), ROOT))
            except (OSError, ValueError, SystemExit) as exc:
                print(f"{run_campaign.cell_id(cell)}: {exc}", file=sys.stderr)
                skips.append((cell, "executorch-model-not-on-this-host", None))
                continue
            tokenizer_dev, rendered_dev = run_cell.executorch_device_paths(model_dev, cell["task"])
            command = run_cell.settings("ddp-et", run_cell, model_dev, cell["task"], prompt_dev, binname, et,
                                        max_tokens or budget, opts.get("backend"), two_pass, warm=regime == "warm")
            core = command.command
            choices.update(command.record)
            ctx_note = ctx or "export-fixed"
            err_file = run_cell.EXECUTORCH_STDERR
        elif two_launch:
            phases = [run_cell.settings("android", run_cell, rt, opts.get("backend"), model_dev, cell["task"],
                                        prompt_dev, budget, max_tokens, ctx, engine_dir=engine_dir, bench_phase=phase)
                      for phase in ("prefill", "decode")]
            core, binname, sampler, ctx_note = phases[0].command
            core2 = phases[1].command[0]
            choices.update(run_cell.settings("phases", phases).record)
        else:
            # without a second build on the unit a row-level LiteRT-LM side build reads the flat model path
            full, binname, sampler = run_campaign.planned_command(cell, own_link=own_link,
                                                                  flat_build=tag if rt == "litert-lm" else None, record=choices)
            head = f"cd {run_cell.start_dir(env)} && {env} "
            affinity = f"taskset {run_cell.CPU_MASK} " if run_cell.CPU_MASK else ""
            if not full.startswith(head + affinity):
                raise SystemExit(f"planned_command form changed: {full!r}")
            core = full[len(head + affinity):]
            _, _, _, ctx_note = run_cell.engine_command(
                rt, opts.get("backend"), model_cmd, cell["task"],
                prompt_dev, budget, max_tokens, ctx, engine_dir=engine_dir, regime=regime, two_pass=two_pass)
        if rt == "litert-lm":
            # Both tools ship in the kit. The witness must name the one the command runs.
            tool = f"{engine_dir or run_cell.DEV_DIR}/{binname}"
            if not core.startswith(f"{engine_dir or '.'}/{binname} ") or not any(
                    f["device"] == tool for f in job_engines):
                raise SystemExit(f"{run_campaign.cell_id(cell)}: planned tool {tool} missing from command or push")
        # quotes, braces and the like cannot pass through the job's argument list: such a command goes in a file
        by_file = bool(opts.get("turns"))
        for c_cmd in (core,) + ((core2,) if core2 else ()):
            by_file = by_file or not SAFE_COMMAND.match(c_cmd) or not all(SAFE_ENV.match(t) for t in env.split())
            model_flag = f"-m {model_cmd} " if rt == "llama.cpp" else f"--model_path={model_cmd} "
            if model_flag not in c_cmd + " ":
                raise SystemExit(f"{run_campaign.cell_id(cell)}: the command's model path is not {model_cmd}")
        paired_job = bool(opts.get("pair") and not opts.get("turns"))
        launches_total = runs * (2 if two_launch else 1) * (2 if paired_job else 1)
        job_timeout = min(JOB_TIMEOUT_CAP, 2 * args.job_timeout) if paired_job else args.job_timeout
        cooldowns_total = launches_total - 1
        # The pair wrapper holds another 60 s within its budget for launch overhead.
        margin = PULL_MARGIN + (60 if paired_job else 0)
        # The wrapper starts a round only when the time left holds all its launches. One round of two launches is the whole
        # job: before it the unit unpacks and hashes what was pushed.
        margin += 300 if two_launch and runs == 1 and not paired_job else 0
        per_run = min((run_cell.PASSES * RUN_TIMEOUT_CAP + (run_cell.PASSES - 1) * rest) if two_pass else RUN_TIMEOUT_CAP,
                      (job_timeout - cooldown * cooldowns_total - margin) // launches_total)
        if per_run < 60 + rest * (run_cell.PASSES - 1) and not opts.get("turns"):
            raise SystemExit(f"{run_campaign.cell_id(cell)}: {runs} runs + cooldowns leave {per_run} s per launch "
                             f"in {'pair job timeout' if paired_job else '--job-timeout'} {job_timeout}")
        ynnpack = run_campaign.ynnpack_option(opts)
        arm = run_cell.arm_name(rt, opts.get("backend"), ynnpack, opts.get("drafter"), opts.get("native-prompt"))
        if rt == "executorch":
            def here(path, of):
                """Where a file is: on this computer, or, named by the list, on the Hub."""
                return {"local": path, "bytes": os.path.getsize(path)} if not listed else {
                    "local": None, "bytes": of["bytes"],
                    "hub": {"repo": listed["repo"], "file": of["file"], "revision": listed["revision"]}}
            model_push = {"kind": "model", "name": filename, **here(et["pte"], listed), "sha256": et["pteSha256"],
                          "device": model_dev, "object": f"{INPUTS}/models/{et['pteSha256']}/{filename}"}
            tok_name = os.path.basename(tokenizer_dev)
            tok_push = {"kind": "prompt", "name": tok_name, **here(et["tokenizer"], (listed or {}).get("tokenizer")),
                        "sha256": et["tokenizerSha256"], "device": tokenizer_dev,
                        "object": f"{INPUTS}/prompts/{et['tokenizerSha256']}/{tok_name}"}
            push = job_engines + [model_push, tok_push]
            if et["prompt"]:    # a native-benchmark row reads none
                p_dest = rendered_dev if et["runner"] == "llama_main" else prompt_dev
                p_name = os.path.basename(p_dest)
                push.append({"kind": "prompt", "name": p_name, "local": et["prompt"],
                             "bytes": os.path.getsize(et["prompt"]), "sha256": et["promptSha256"],
                             "device": p_dest, "object": f"{INPUTS}/prompts/{et['promptSha256']}/{p_name}"})
        else:
            mkey = (cell["model_id"], raw_file, opts.get("revision"))
            if mkey not in models:
                models[mkey] = (named_file(getattr(args, "files", None), *mkey)
                                or model_file(cell["model_id"], raw_file, args.dry_run,
                                              **({"revision": mkey[2]} if mkey[2] else {})))
            m = models[mkey]
            model_push = {"kind": "model", "name": filename, "local": m["local"], "bytes": m["bytes"],
                          "sha256": m["sha256"], "device": model_dev,
                          "object": f"{INPUTS}/models/{m['sha256'] or 'UNCACHED'}/{filename}",
                          **({"uncached": m["uncached"]} if m.get("uncached") else {}),
                          **({"hub": m["hub"]} if m.get("hub") else {})}
            push = job_engines + [model_push]
            if run_campaign.drafter_dev(cell):      # llama.cpp's helper model, a second file of the repository
                dkey = (cell["model_id"], opts["drafter-file"], None)
                if dkey not in models:
                    models[dkey] = named_file(getattr(args, "files", None), *dkey) or model_file(*dkey[:2], args.dry_run)
                d = models[dkey]
                push.append({"kind": "drafter", "name": opts["drafter-file"], "local": d["local"], "bytes": d["bytes"], "sha256": d["sha256"],
                             "device": run_campaign.drafter_dev(cell),
                             "object": f"{INPUTS}/models/{d['sha256'] or 'UNCACHED'}/{opts['drafter-file']}",
                             **{key: d[key] for key in ("uncached", "hub") if d.get(key)}})
            if opts.get("native-prompt") == "text" or not cell["task"].startswith("native-benchmark-"):
                prompt_local = run_cell.prompt_file(cell["task"], opts.get("native-prompt"))
                psha = sha256_file(prompt_local)
                push.append({"kind": "prompt", "name": f"{cell['task']}.txt", "local": prompt_local,
                             "bytes": os.path.getsize(prompt_local), "sha256": psha, "device": prompt_dev,
                             "object": f"{INPUTS}/prompts/{psha}/{cell['task']}.txt"})
            if two_pass and rt == "llama.cpp":
                for local, device in run_cell.two_pass_files(cell["task"], model_dev, choices).values():
                    fsha, name = sha256_file(local), os.path.basename(device)
                    push.append({"kind": "prompt", "name": name, "local": local, "bytes": os.path.getsize(local),
                                 "sha256": fsha, "device": device, "object": f"{INPUTS}/prompts/{fsha}/{name}"})
        env_args = [f"--env={env}"] if " " not in env else [f"--env={tok}" for tok in env.split()]
        err_args = [f"--err_file={err_file}"] if err_file else []
        cmd2_args = [f"--launch_cooldown={cooldown}", f"--command2={core2}"] if core2 else []
        wargs = ([f"--runs={runs}", f"--cooldown={cooldown}", f"--mask={mask or 'none'}"]
                 + env_args + err_args + (["--prompt_links=1"] if opts.get("native-prompt") == "text" else []) +
                 [f"--binname={binname}", f"--dir={run_cell.DEV_DIR}", f"--output_dir={OUTPUT_DIR}",
                  f"--timeout={per_run}", f"--thermal_wait={run_campaign.THERMAL_WAIT}",
                  f"--cpucap_wait={dev['cpucapWait']}", f"--budget={job_timeout - PULL_MARGIN}",
                  f"--cell={stem}"] + cmd2_args + [f"--command={core}"])
        labels = {"harness": "edge-llm-bench", "campaign": label_value(campaign), "cell": label_value(stem),
                  "runtime": label_value(arm), "model": label_value(cell["model_id"].replace("/", "--")),
                  "task": label_value(cell["task"]), "backend": label_value(opts.get("backend")),
                  "devicekey": label_value(key or "none"), "deviceid": label_value(device_id),
                  "engine": label_value(cell_etag)}
        expect = turns.launch_seconds(
            cell, arm, model_push["bytes"], dev["speeds"], [core, core2] if two_launch else None,
            run_cell.PASSES if two_pass else 2 if regime == "warm" or run_cell.context_prompt(rt, cell["task"], ctx) else 1)
        if opts.get("turns"):
            elapsed, basis = round(sum(expect), 1), "planning rates (device entry or shared defaults)"
        else:
            elapsed, basis = elapsed_basis(cell, stem, dev.get("identifier"), release, sum(expect), held)
        if two_pass:    # from here on with the rest between the passes, which elapsed is without
            expect = [expect[0] + rest * (run_cell.PASSES - 1)]
        if opts.get("turns"):
            per_run = turns.limit_seconds(expect)
        # Per-cell estimate; the merged pair accounts for the extra cooldown below.
        cell_cooldowns = runs * (2 if two_launch else 1) - 1
        estimate = round(elapsed * runs * ESTIMATE_FACTOR + rest * (run_cell.PASSES - 1) * runs + cooldown * cell_cooldowns + CACHE_BUILD_S)
        warm_sfx = "-warm" if regime == "warm" else ""
        jobs.append({
            "index": n, "displayName": display_name(f"j{n:02d}-{arm}-"
                                                    f"{cell['model_id'].split('/')[-1]}-{cell['task']}{warm_sfx}"
                                                    if all_runtimes else
                                                    f"j{n:02d}-{opts.get('backend')}-"
                                                    f"{cell['model_id'].split('/')[-1]}-{cell['task']}{warm_sfx}"),
            "cell": cell, "cellId": run_campaign.cell_id(cell, True), "stem": stem, "arm": arm,
            "runtime": rt, "backend": opts.get("backend"), "engineBuild": opts.get("engine-build"),
            **({"drafter": opts["drafter"]} if opts.get("drafter") else {}),
            "recipe": opts.get("recipe"), "modelId": cell["model_id"], **({"listed": listed} if listed else {}),
            "file": filename, "task": cell["task"], "contextTokens": ctx, "ctxNote": ctx_note,
            "budget": budget, "maxTokens": max_tokens,
            # the version of the pushed prompt's text (prompts/text/versions.tsv); record.py writes it
            "promptVersion": run_cell.prompt_version(cell["task"]),
            **({"nativePrompt": "text"} if opts.get("native-prompt") == "text" else {}),
            "paired": two_pass or run_cell.context_prompt(rt, cell["task"], ctx),
            **({"twoPass": True, "secondPassRest": rest, "passes": run_cell.PASSES} if two_pass else {}),
            **({"regime": regime} if regime == "warm" else {}),
            "twoLaunch": two_launch, "byFile": by_file, "expectSeconds": [round(x, 1) for x in expect],
            **({"errFile": err_file} if err_file else {}),
            "engineSettings": choices, "binname": binname, "sampler": sampler, "command": core,
            **({"command2": core2} if core2 else {}), "env": env, "mask": mask,
            "runs": runs, "cooldown": cooldown, "perRunTimeout": per_run, "cpucapWait": dev["cpucapWait"],
            "executionTimeout": job_timeout, "deviceId": device_id, "deviceKey": key,
            "engineTag": cell_etag, "args": wargs, "labels": labels, "push": push, "wrapper": wrapper,
            "modelDevice": model_dev, "promptDevice": prompt_dev,
            **({"modelLink": model_cmd} if own_link else {}),
            **({"modelRevision": opts["revision"]} if opts.get("revision") else {}),
            "estimate": {"elapsedSeconds": elapsed, "basis": basis, "jobSeconds": estimate,
                         "overTimeout": estimate > job_timeout}})
    jobs = file_jobs(merge_pairs(jobs), campaign, dev.get("clockHeld"))
    for n, j in enumerate(jobs, 1):
        j["index"] = n
        j["displayName"] = display_name(f"j{n:02d}-" + j["displayName"].split("-", 1)[1])
        for c in j.get("cells", []):
            c.update(index=n, displayName=j["displayName"])
    read_gpu_memory(jobs)
    sessions = []
    for s, first in enumerate(range(0, len(jobs), args.jobs_per_session), 1):
        chunk = jobs[first:first + args.jobs_per_session]
        name = display_name(f"elb-{campaign}-s{s}")
        for j in chunk:
            j["session"] = s
            for c in j.get("cells", []):
                c["session"] = s
        sessions.append({"index": s, "displayName": name, "jobs": chunk,
                         "request": request_body(name, chunk, args.bucket)})
    return {"device": dict(dev, deviceId=device_id), "engineTag": tag, "campaign": campaign,
            "project": getattr(args, "project", None), "bucket": args.bucket,
            "skips": skips, "otherPlatforms": other_platforms(cells_file), "jobs": jobs, "sessions": sessions, "wrapper": wrapper}


def read_gpu_memory(jobs):
    """BENCH_GPU_MEMORY=1: the wrapper reads the GPU memory of a job's rows on a GPU backend (android/bench/gpu_memory.py).
    Such a row says so in the plan, which record.py goes by."""
    for j in jobs:
        rows = [(letter, c) for letter, c in zip(string.ascii_lowercase, j.get("cells", [j]))
                if gpu_memory.wanted(c["backend"])]
        for _, c in rows:
            c["gpuMemory"] = True
        if rows:
            j["args"] = [f"--gpu_memory={','.join(letter for letter, _ in rows)}"] + j["args"]


def merge_pairs(cell_jobs):
    """Combine the ordinary cell plans in first-occurrence order before making sessions."""
    jobs, pairs = [], {}
    for cell_job in cell_jobs:
        label = cell_job["cell"]["opts"].get("pair")
        if not label or cell_job["cell"]["opts"].get("turns"):      # in turns: file_jobs
            jobs.append(cell_job)
        elif label in pairs:
            pairs[label]["cells"].append(cell_job)
        else:
            job = {**cell_job, "pair": label, "cells": [cell_job]}
            pairs[label] = job
            jobs.append(job)
    for j in pairs.values():
        label = j["pair"]
        if len(j["cells"]) != 2:
            raise SystemExit(f"pair={label}: only one of its rows can run from this host")
        a, b = j["cells"]
        if a["modelDevice"] == b["modelDevice"] and not (two_builds(a["cell"], b["cell"]) or two_prompts(a["cell"], b["cell"])):
            raise SystemExit(f"pair={label}: model files have the same device path")
        # A single destination must have a single source. Shared engines/prompts push once.
        push = {}
        for f in a["push"] + b["push"]:
            old = push.setdefault(f["device"], f)
            if old["object"] != f["object"]:
                raise SystemExit(f"pair={label}: conflicting pushes to {f['device']}")
        if len(push) > 50:
            raise SystemExit(f"pair={label}: exceeds the 50-file push limit")
        j["push"] = list(push.values())
        # Put all command arguments at the end, in the order recognized by the wrapper.
        args = [arg for arg in a["args"] if not arg.startswith(("--command=", "--command2="))]
        if any(c.get("modelLink") for c in (a, b)):
            args.append("--model_links=1")
        if b.get("nativePrompt") and not a.get("nativePrompt"):
            args.append("--prompt_links=1")
        args.extend(f"--pair_env={tok}" for tok in b["env"].split())
        args.append(f"--pair_binname={b['binname']}")
        args.extend(arg.replace("--err_file=", "--pair_err_file=", 1)
                    for arg in b["args"] if arg.startswith("--err_file="))
        if b.get("command2"):
            args.append(f"--pair_command2={b['command2']}")
        args.append(f"--pair_command={b['command']}")
        args.extend(arg for arg in a["args"] if arg.startswith(("--command2=", "--command=")))
        j["args"] = args
        j["labels"] = {**j["labels"], "pair": label_value(label)}
        j["totalLaunches"] = sum(c["runs"] * (2 if c["twoLaunch"] else 1) for c in (a, b))
        if a["twoLaunch"] and b["twoLaunch"]:
            j["pairLaunchOrder"] = "a-prefill,b-prefill,a-decode,b-decode"
        estimate = sum(c["estimate"]["jobSeconds"] for c in (a, b)) + j["cooldown"]
        j["estimate"] = {"elapsedSeconds": sum(c["estimate"]["elapsedSeconds"] for c in (a, b)),
                         "basis": " + ".join(c["estimate"]["basis"] for c in (a, b)),
                         "jobSeconds": estimate, "overTimeout": estimate > j["executionTimeout"]}
    return jobs


def file_jobs(jobs, campaign, held=None):
    """The jobs whose launches the unit reads from a pushed file (turns.py): all rows of one turns=<label> as one
    job, at the place of its first row, and every other row or pair whose command cannot be a job argument."""
    out, groups = [], {}
    for j in jobs:
        label = j["cell"]["opts"].get("turns")
        if label in groups:
            groups[label].append(j)
        elif label:
            groups[label] = [j]
            out.append(label)
        else:
            out.append(j)
    return [turns_job(groups[j], j, campaign, held) if isinstance(j, str)
            else file_job(j) if any(c["byFile"] for c in j.get("cells", [j])) else j for j in out]


def turns_job(cells, label, campaign, held=None):
    """One job from the ordinary plans of the rows of turns=<label>. held: the ceilings at which a lab holds this phone's clock down
    ("clockHeld" in devices.json; turns.held_legs), None on every other phone."""
    order = turns.held_legs(cells) if held else turns.legs([c["runs"] for c in cells], [turns.first_builds(c) for c in cells])
    clocked = [i for _, i in order if held and turns.on_cpu(cells[i])]      # the launches that wait for the clock
    waits = max(turns.CLOCK_WAIT, turns.CLOCK_WAIT_EACH * len(clocked)) if clocked else 0
    push = {}
    for f in [f for c in cells for f in c["push"]]:
        if push.setdefault(f["device"], f)["object"] != f["object"]:
            raise SystemExit(f"turns={label}: conflicting pushes to {f['device']}")
    packs, rest = turns.packs(push.values(), run_cell.DEV_DIR, INPUTS)
    launches = sum(len(cells[i]["expectSeconds"]) for _, i in order)
    seconds = round(turns.JOB_OVERHEAD_S + turns.PUSH_S_PER_GB * sum(f["bytes"] or 0 for f in packs + rest) / 1e9
                    + sum(sum(cells[i]["expectSeconds"]) + cells[i]["cooldown"] for _, i in order)
                    - cells[order[-1][1]]["cooldown"])
    timeout = min(JOB_TIMEOUT_CAP, max(600, 60 * -(-round(1.5 * seconds + turns.WAIT_TOTAL + waits + PULL_MARGIN) // 60)))
    first = cells[0]
    one = lambda key, many="several": first[key] if len({c[key] for c in cells}) == 1 else many  # noqa: E731
    job = {**first, "turns": label, "cells": cells, "push": packs + rest, "executionTimeout": timeout,
           "totalLaunches": launches, "displayName": f"j00-{label}",
           "legs": [f"{r}:{turns.LETTERS[i]}" for r, i in order],
           "labels": {**first["labels"], "cell": label_value(label), "runtime": label_value(one("arm")),
                      "model": label_value(str(one("modelId")).replace("/", "--")), "task": label_value(one("task")),
                      "backend": label_value(one("backend")), "engine": label_value(one("engineTag")),
                      "turns": label_value(label)},
           "estimate": {"elapsedSeconds": round(sum(sum(c["expectSeconds"]) for c in cells), 1),
                        "basis": "planning rates (device entry or shared defaults)", "jobSeconds": seconds,
                        **({"clockWaitSeconds": waits} if clocked else {}), "overTimeout": seconds > timeout}}
    for c in cells:
        c["executionTimeout"] = timeout
    return with_file(job, order, label, [f"--wait_total={turns.WAIT_TOTAL}"] + ([
        f"--clock_wait={turns.CLOCK_WAIT}", f"--clock_total={waits}",
        f"--clock_rows={','.join(turns.LETTERS[i] for i in sorted(set(clocked)))}",
        f"--clock_held={','.join(f'{policy[6:]}:{khz}' for policy, khz in held.items())}"] if clocked else []))


def file_job(job):
    """A row, or a pair, whose command cannot be a job argument: the same launches, read from a file."""
    cells = job.get("cells", [job])
    order = [(r, i) for r in range(1, job["runs"] + 1) for i in range(len(cells))]
    if "cells" not in job:
        job = {**job, "turns": "", "cells": [job]}
    return with_file(job, order, job["stem"], [])


def with_file(job, order, name, more):
    """The job with its launches in a pushed file and the wrapper's arguments for it."""
    links = any(c.get("modelLink") for c in job["cells"])
    text = turns.script(job["cells"], order)
    path = f"{run_cell.DEV_DIR}/turns.sh"
    push = job["push"] + [turns.text_push(text, "turns.sh", path, INPUTS)]
    if len(push) > turns.PUSH_LIMIT:
        raise SystemExit(f"{name}: {len(push)} files to push, a job takes {turns.PUSH_LIMIT}")
    args = [f"--turns={path}", f"--mask={job['mask'] or 'none'}",
            f"--dir={run_cell.DEV_DIR}", f"--output_dir={OUTPUT_DIR}", f"--thermal_wait={run_campaign.THERMAL_WAIT}",
            f"--cpucap_wait={job['cpucapWait']}", f"--budget={job['executionTimeout'] - PULL_MARGIN}",
            f"--cell={name}"] + (["--model_links=1"] if links else []) + more
    if any(c.get("nativePrompt") for c in job["cells"]):
        args.append("--prompt_links=1")
    return {**job, "push": push, "args": args}


def request_body(name, jobs, bucket):
    return {"sessionConfig": {
        "displayName": name,
        "outputDirectoryConfig": {"gcsOutputDirectory": {"path": f"{bucket}/automation/sessions"}},
        "jobConfigs": [{
            "displayName": j["displayName"],
            "action": {"androidNativeBinary": {
                "androidNativeBinary": {"gcsInputFile": {"path": f"{bucket}/{j['wrapper']['object']}"}},
                "args": j["args"],
                "executionTimeout": f"{j['executionTimeout']}s"}},
            "allocationConfig": {"deviceConfigs": [{
                "requirement": {"deviceId": j["deviceId"]},
                "actions": [
                    {"androidPushFiles": {"fileConfigs": [
                        {"sourceFile": {"gcsInputFile": {"path": f"{bucket}/{p['object']}"}},
                         "destinationPath": p["device"]} for p in j["push"]]}},
                    {"androidPullFiles": {"paths": [OUTPUT_DIR]}},
                    {"androidLogcat": {}}]}]},
            "labels": j["labels"]} for j in jobs]}}


def uploads(p):
    """Unique bucket objects of the plan (the upload candidates)."""
    out = {}
    for j in p["jobs"]:
        for f in j["push"] + [j["wrapper"]]:
            out.setdefault(f["object"], f)
    return list(out.values())


def print_plan(p):
    others = p["otherPlatforms"]
    skipped = len(p["skips"]) + sum(others.values())
    for cell, reason, key in p["skips"]:
        print(json.dumps({"skip": run_campaign.cell_id(cell), "reason": reason,
                          **({"excludeOn": key} if key else {})}))
    for name, rows in others.items():
        print(json.dumps({"skip": f"{rows} {name} row(s)", "reason": "not-an-android-row", "rows": rows}))
    for j in p["jobs"]:
        print(json.dumps({"job": j["index"], "session": j["session"], "displayName": j["displayName"],
                          "cell": j["cellId"], "stem": j["stem"], "runs": j["runs"], "cooldownSeconds": j["cooldown"],
                          **({**{k: j[k] for k in ("pair", "turns", "totalLaunches", "pairLaunchOrder", "legs") if k in j},
                              "cells": [{"cell": c["cellId"], "stem": c["stem"],
                                                           "runs": c["runs"], "file": c["file"],
                                                           "engine": c["engineTag"]}
                                                          for c in j["cells"]]} if "cells" in j else {}),
                          "executionTimeout": f"{j['executionTimeout']}s", "perRunTimeoutSeconds": j["perRunTimeout"],
                          "args": j["args"], "labels": j["labels"],
                          "push": [{k: f.get(k) for k in ("kind", "device", "bytes", "sha256", "object", "uncached")
                                    if k in f} for f in j["push"]],
                          "pushBytes": sum(f["bytes"] or 0 for f in j["push"]), "estimate": j["estimate"]}))
        if j.get("modelRevision"):
            print(json.dumps({"job": j["index"], "modelRevision": j["modelRevision"]}))
    for s in p["sessions"]:
        print(json.dumps({"session": s["index"], "displayName": s["displayName"], "jobs": len(s["jobs"]),
                          "deviceMinutes": round(sum(j["estimate"]["jobSeconds"] for j in s["jobs"]) / 60, 1),
                          "request": s["request"]}))
    up = uploads(p)
    print(json.dumps({"uploadCandidates": [{"object": f["object"], "bytes": f["bytes"]} for f in up],
                      "uploadBytes": sum(f["bytes"] or 0 for f in up),
                      "uncached": sorted({f["name"] for f in up if f.get("uncached")})}))
    print(json.dumps({"summary": {"device": p["device"]["deviceId"], "scheduleKey": p["device"].get("scheduleKey"),
                                  "engine": p["engineTag"], "campaign": p["campaign"], "jobs": len(p["jobs"]),
                                  "sessions": len(p["sessions"]), "skipped": skipped, "otherPlatforms": others,
                                  "deviceMinutes": round(sum(j["estimate"]["jobSeconds"] for j in p["jobs"]) / 60, 1),
                                  "project": p["project"], "bucket": p["bucket"],
                                  "cpucapWaitSeconds": p["device"]["cpucapWait"]}}))
    print()
    head = ("job", "s", "cell", "runs", "cool", "t/run", "exec", "est s", "push MB")
    rows = [(str(j["index"]), str(j["session"]),
             (f"pair={j['pair']} " + " + ".join(c["cellId"] for c in j["cells"]) if "pair" in j
              else f"turns={j['turns']} {len(j['cells'])} rows, {j['totalLaunches']} launches" if j.get("turns")
              else j["cellId"]),
             (f"2x{j['runs']}" if "pair" in j else "/".join(str(c["runs"]) for c in j["cells"]) if j.get("turns")
              else str(j["runs"])),
             "/".join(str(x) for x in sorted({c["cooldown"] for c in j.get("cells", [j])})),
             str(j["perRunTimeout"]), f"{j['executionTimeout']}s", str(j["estimate"]["jobSeconds"]),
             f"{sum(f['bytes'] or 0 for f in j['push']) / 1e6:.1f}") for j in p["jobs"]]
    widths = [max(len(r[i]) for r in rows + [head]) for i in range(len(head))]
    for r in [head] + rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)))
    print(f"{len(p['jobs'])} job(s) in {len(p['sessions'])} session(s) on {p['device']['deviceId']}, "
          f"{skipped} row(s) skipped"
          + (f" ({', '.join(f'{n} {name}' for name, n in others.items())}: only android rows run here)" if others else "")
          + f"; upload candidates {len(up)} object(s), "
          f"{sum(f['bytes'] or 0 for f in up):,} bytes (existence not checked)")


# ---------------------------------------------------------------- the billed path (no --dry-run)

_TOKEN_CACHE = {"token": None, "ts": 0.0, "use_adc": None, "path": None}


def _ensure_token_env():
    now, said = time.time(), []         # said: why gcloud gives no token, for the person who has to sign in
    if _TOKEN_CACHE["use_adc"] is None:
        try:
            r = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True)
        except FileNotFoundError:
            raise SystemExit("gcloud is not on this computer: https://cloud.google.com/sdk/docs/install") from None
        said += r.stderr.strip().splitlines()[:1]
        if r.returncode == 0 and r.stdout.strip():
            _TOKEN_CACHE["use_adc"] = False
            _TOKEN_CACHE["token"] = r.stdout.strip()
            _TOKEN_CACHE["ts"] = now
        else:
            _TOKEN_CACHE["use_adc"] = True
    if _TOKEN_CACHE["token"] is None or now - _TOKEN_CACHE["ts"] > 600:
        command = ["gcloud", "auth"]
        if _TOKEN_CACHE["use_adc"]:
            command.append("application-default")
        command.append("print-access-token")
        try:
            r = subprocess.run(command, capture_output=True, text=True)
            token = r.stdout.strip() if r.returncode == 0 else ""
            error = r.stderr.strip() or f"no access token returned (exit {r.returncode})"
        except OSError as exc:
            token, error = "", str(exc)
        if not token:
            message = f"{' '.join(command)} failed: {error}"
            if _TOKEN_CACHE["token"] is None:
                raise SystemExit(f"gcloud has no valid sign-in here. Run: gcloud auth login ({'; '.join([*said, error.splitlines()[0]])})")
            print(f"{message}. Using the cached token and retrying refresh on the next request.", file=sys.stderr)
        else:
            if _TOKEN_CACHE["use_adc"]:
                tpath = os.path.join(tempfile.gettempdir(), f"edge-llm-bench-adc-{os.getuid()}.tok")
                with open(os.open(tpath, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
                    fh.write(token + "\n")
                _TOKEN_CACHE["path"] = tpath
            _TOKEN_CACHE["token"] = token
            _TOKEN_CACHE["ts"] = now
    if not _TOKEN_CACHE["use_adc"]:
        return _TOKEN_CACHE["token"], None
    env = dict(os.environ)
    env["CLOUDSDK_AUTH_ACCESS_TOKEN_FILE"] = _TOKEN_CACHE["path"]
    return _TOKEN_CACHE["token"], env


def gcloud(argv, check=True):
    _, env = _ensure_token_env()
    r = subprocess.run(["gcloud"] + argv, capture_output=True, text=True, env=env)
    if check and r.returncode:
        raise SystemExit(f"gcloud {' '.join(argv)}: exit {r.returncode}: {r.stderr.strip()[-400:]}")
    return r


def access_token():
    tok, _ = _ensure_token_env()
    return tok


# the waits before the next try of a call that may be repeated: a lost connection, 429 and 5xx. Six minutes, less than the lease
# of a run of ./bench cloud-week; half an hour only for look(), this file's own looks at a lab session: it runs on in the lab, and
# a sitting that gives up before the network is back loses what it measured
RETRY_S = (5, 15, 30, 60, 120, 120)
LOOK_S = RETRY_S + (120,) * 12


def http_call(method, url, data=None, headers=None, again=None, timeout=120):
    """One call with the access token -> (http status, headers, body). A GET that gets no answer is asked again: the
    session runs on in the cloud whether anybody listens or not. Any other call is sent once, unless the caller says
    that a repeat changes nothing (again=True). again may be the waits themselves."""
    waits = list(again if isinstance(again, tuple) else RETRY_S if (method == "GET" if again is None else again) else ())
    token = access_token()
    renewed = False
    while True:
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Authorization": f"Bearer {token}", **(headers or {})})
        lost = None
        try:
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status, got, body = resp.status, dict(getattr(resp, "headers", None) or {}), resp.read()
            except urllib.error.HTTPError as exc:
                with exc:
                    status, got, body = exc.code, dict(exc.headers or {}), exc.read()
        except (OSError, http.client.HTTPException) as exc:     # urllib's URLError is an OSError; also an error's text cut short
            if not waits:
                raise
            lost = type(exc).__name__
        if waits and (lost or status in (408, 429, 500, 502, 503, 504)):
            wait = waits.pop(0)
            print(f"DDP {method}: {lost or f'HTTP {status}'}, asked again in {wait} s", file=sys.stderr)
            time.sleep(wait)
            token = access_token()
            continue
        if status != 401:
            break
        _TOKEN_CACHE["token"] = None  # never reuse a bearer rejected by the API
        if renewed:
            print(f"DDP {method}: HTTP 401 after token refresh. Stopping.", file=sys.stderr)
            break
        print(f"DDP {method}: HTTP 401. Refreshing the access token and retrying once.", file=sys.stderr)
        renewed = True
        try:
            token = access_token()
        except (SystemExit, OSError) as exc:
            print(f"DDP {method}: token refresh failed after HTTP 401: {exc}", file=sys.stderr)
            break
    return status, got, body


def rest(method, url, body=None, again=None):
    """http_call with JSON -> (http status, parsed JSON or the raw text)."""
    status, _, text = http_call(method, url, None if body is None else json.dumps(body).encode(),
                                {"Content-Type": "application/json"}, again)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text.decode(errors="replace")


def look(url):
    """What the platform says of a lab session or of the operation that makes it; without an answer asked again for half an hour."""
    return rest("GET", url, again=LOOK_S)


def write_json(path, obj):
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2)
        fh.write("\n")


def store(path, document, args):
    """write_json for a session's documents, without the account's project and bucket names."""
    write_json(path, scrub.nameless(document, args.project, args.bucket))


def ensure_uploaded(p, bucket):
    for f in uploads(p):
        url = f"{bucket}/{f['object']}"
        if gcloud(["storage", "ls", url], check=False).returncode == 0:
            print(f"in bucket: {url}")
            continue
        with tempfile.TemporaryDirectory(prefix="edge-llm-bench-") as tmp:
            local = turns.local_file(f, tmp, run_cell.DEV_DIR)
            if not local:
                raise SystemExit(f"{f['name']}: no local file to upload")
            print(f"uploading {local} ({f['bytes']:,} bytes) -> {url}", flush=True)
            for _ in range(2):
                if gcloud(["storage", "cp", local, url], check=False).returncode == 0:
                    break
                # objects are content-addressed: two runs (two pools) copying one object at once both fail
                # (2026-10-23, tokay-35 + pa3q-35); the other run's copy counts, otherwise copy once more
                if gcloud(["storage", "ls", url], check=False).returncode == 0:
                    print(f"in bucket after a failed copy: {url}")
                    break
            else:
                raise SystemExit(f"{url}: two copies failed")


def stored_plan(s):
    """The session's plan as record.py builds the records from it; host paths stay out of the campaign dir."""
    plan_s = json.loads(json.dumps({k: v for k, v in s.items() if k != "request"}))
    for j in plan_s["jobs"]:
        for c in [j] + j.get("cells", []):
            for f in c["push"] + [m for f in c["push"] for m in f.get("files", [])] + [c["wrapper"]]:
                f.pop("local", None)
    return plan_s


def sent_sessions(campaign_dir):
    """ddp/creates.json: session index -> the operation of its POST; null = asked for and no answer stored, so the
    session may exist. A session that is not in it was never asked for, or its POST was refused. None: a campaign
    dir without the file."""
    path = os.path.join(campaign_dir, "ddp", "creates.json")
    return load_json(path) if os.path.isfile(path) else None


def create_session(s, campaign_dir, args):
    """POST the session -> its operation's name. ddp/creates.json names the session before the POST goes out."""
    ddp = os.path.join(campaign_dir, "ddp")
    n = str(s["index"])
    creates = os.path.join(ddp, "creates.json")
    sent = sent_sessions(campaign_dir) or {}
    kept = os.path.isfile(os.path.join(ddp, f"operation-create-{n}.json"))  # an older run_ddp.py wrote no creates.json
    if n in sent or kept:  # by an earlier start in this folder
        how = (f"--resume its operation (ddp/operation-create-{n}.json)" if kept or sent[n] else
               "no answer is stored for it, so look for it among the project's sessions; if it is not there, delete "
               "ddp/creates.json and run the same command again")
        raise SystemExit(f"session {n}: {s['displayName']!r} was asked for before from {campaign_dir} and is billed if "
                         f"it exists: {how}, or start under another --campaign")
    made = sorted((int(k), v.replace(PROJECT_PLACEHOLDER, args.project)) for k, v in sent.items() if v)
    go_on = "" if not made else (
        f"; sessions of this run that exist and are billed: {', '.join(str(k) for k, _ in made)}, so do not run the "
        f"same command again but add --resume {made[0][1]} (ddp/operation-create-{made[0][0]}.json)")
    for job in s.get("jobs", ()):
        why = before_paid_job.ask(job["displayName"], job["executionTimeout"] / 60)
        if why:
            raise SystemExit(f"session {n}, {job['displayName']}: {why}{go_on}")
    sent[n] = None
    store(creates, sent, args)
    try:
        status, op = rest("POST", f"{args.endpoint}/projects/{args.project}/locations/global/sessions", s["request"])
    except (OSError, http.client.HTTPException) as exc:  # no answer: the session may exist
        status, op = 0, f"{type(exc).__name__}: {exc}"
    if status >= 400 or not isinstance(op, dict) or "name" not in op:
        if 400 <= status < 500 and status not in (408, 409, 499):  # refused: there is no session
            del sent[n]
            store(creates, sent, args)
        path = os.path.join(ddp, f"error-{n}.json")
        with open(path, "w") as fh:
            fh.write(scrub.nameless(op if isinstance(op, str) else json.dumps(op, indent=2), args.project, args.bucket))
        answered = f"POST answered {status}" if status else "the POST got no answer, so the session may exist"
        raise SystemExit(f"session {n}: {answered}; body in {path}{go_on}")
    store(os.path.join(ddp, f"operation-create-{n}.json"), op, args)
    sent[n] = op["name"]
    store(creates, sent, args)
    return op["name"]


def session_of(operation, campaign_dir, args):
    """-> (displayName, the jobs' displayNames or None) of the session an operation created, as the platform says."""
    status, op = look(f"{args.endpoint}/{operation}")
    if status == 401:
        store(os.path.join(campaign_dir, "ddp", "resume-error.json"), op, args)
        raise SystemExit(f"--resume {operation}: GET answered {status} (ddp/resume-error.json)")
    if status >= 400 or not isinstance(op, dict):
        raise SystemExit(f"--resume {operation}: GET answered {status}{elsewhere(status)}")
    config = (op.get("response") or {}).get("sessionConfig") or {}
    if config.get("displayName") is None:
        status, sess = look(f"{args.endpoint}/{op['metadata']['target']}")
        if status == 401:
            store(os.path.join(campaign_dir, "ddp", "resume-error.json"), sess, args)
            raise SystemExit(f"--resume {operation}: GET session answered {status} (ddp/resume-error.json)")
        config = (sess.get("sessionConfig") or {}) if isinstance(sess, dict) else {}
    jobs = config.get("jobConfigs")
    return config.get("displayName"), None if jobs is None else [j.get("displayName") for j in jobs]


def stored_operations(p, campaign_dir, args):
    """What --resume may do with each session, before anything is made: -> (operations {index: name} to poll,
    indexes never asked for, which may be POSTed). A session in neither may exist on the platform. Stops when the
    given operation, or a stored one, is not this plan's."""
    def check(s, operation):
        name, jobs = session_of(operation, campaign_dir, args)
        if name != s["displayName"] or (jobs is not None and jobs != [j["displayName"] for j in s["jobs"]]):
            raise SystemExit(f"session {s['index']}: the stored operation {operation} is of session {name!r}, not "
                             "this plan's; nothing was created")

    name, _ = session_of(args.resume, campaign_dir, args)
    given = next((s for s in p["sessions"] if s["displayName"] == name), None)
    if given is None:
        raise SystemExit(f"--resume: session {name!r} is not one this plan makes")
    check(given, args.resume)
    sent = sent_sessions(campaign_dir)
    # the file speaks for the run that made the given operation: it names that operation, or lost its answer
    ours = sent is not None and str(given["index"]) in sent and sent[str(given["index"])] in (
        None, scrub.nameless(args.resume, args.project, args.bucket))
    operations, never = {given["index"]: args.resume}, set()
    for s in p["sessions"][p["sessions"].index(given) + 1:]:
        n = s["index"]
        if ours and str(n) not in sent:
            never.add(n)
            continue
        path = os.path.join(campaign_dir, "ddp", f"operation-create-{n}.json")
        stored = sent[str(n)] if ours else load_json(path).get("name") if os.path.isfile(path) else None
        if stored:
            operations[n] = stored.replace(PROJECT_PLACEHOLDER, args.project)
            check(s, operations[n])
    return operations, never


def run_session(s, campaign_dir, args, operation=None):
    ddp = os.path.join(campaign_dir, "ddp")
    n = s["index"]
    if operation is None:
        operation = create_session(s, campaign_dir, args)
    print(f"session {n}: operation {operation}", flush=True)
    while True:
        status, op = look(f"{args.endpoint}/{operation}")
        store(os.path.join(ddp, f"operation-{n}.json"), op, args)
        if status >= 400:
            raise SystemExit(f"session {n}: GET operation answered {status} (ddp/operation-{n}.json){elsewhere(status)}")
        if op.get("done"):
            break
        print(f"session {n}: not done ({time.strftime('%H:%M:%S')})", flush=True)
        time.sleep(args.poll_seconds)
    if op.get("error"):
        raise SystemExit(f"session {n}: operation error {op['error']} (ddp/operation-{n}.json)")
    target = op["metadata"]["target"]
    status, session = look(f"{args.endpoint}/{target}")
    store(os.path.join(ddp, f"session-{n}.json"), session, args)
    if status == 401:
        raise SystemExit(f"session {n}: GET session answered {status} (ddp/session-{n}.json)")
    session_id = target.rsplit("/", 1)[-1]
    gcloud(["storage", "cp", "-r", f"{args.bucket}/automation/sessions/{session_id}", ddp])
    total = scrub_campaign(campaign_dir)
    print(f"session {n}: pulled logcats scrubbed ({total['files']} files, "
          + ", ".join(f"{k} {total[k]}" for k in scrub.KINDS) + f"; originals in {RAW_DIR}/)", flush=True)
    return session if isinstance(session, dict) and "sessionReport" in session else op.get("response", {})


def scrub_campaign(campaign_dir):
    """D12: every pulled logcat under <campaign>/ddp/ (run<i>_logcat.txt, the executions' logcat.txt)
    scrubbed in place by android/ddp/scrub.py with the SSIDs any of them names; each original kept once
    in <campaign>/ddp-raw/<the same path below ddp/> (never overwritten: a second scrub reads it, so the
    files and counts stay those of the pulled bytes); ddp/scrub.json = the counts per file.
    -> the totals (+ "files")."""
    ddp = os.path.join(campaign_dir, "ddp")
    files = sorted(p for p in glob.glob(os.path.join(ddp, "**", "*.txt"), recursive=True)
                   if LOGCAT.match(os.path.basename(p)))
    raw_dirs = {p: os.path.join(campaign_dir, RAW_DIR, os.path.relpath(os.path.dirname(p), ddp)) for p in files}
    ssids = set()
    for p in files:
        ssids |= scrub.ssid_values(scrub.original_text(p, raw_dirs[p]))
    entries, total = {}, dict.fromkeys(scrub.KINDS, 0)
    for p in files:
        counts = scrub.scrub_file(p, raw_dirs[p], ssids)
        for k in scrub.KINDS:
            total[k] += counts[k]
        entries[os.path.relpath(p, ddp)] = {**counts, "replaced": sum(counts.values()),
                                            "rawSha256": scrub.sha256_of(os.path.join(raw_dirs[p], os.path.basename(p)))}
    total.update(replaced=sum(total.values()), files=len(files))
    scrub.hash_serials(ddp, os.path.join(campaign_dir, RAW_DIR))  # the unit's serial: its sha256 only
    write_json(os.path.join(ddp, "scrub.json"), {
        "_doc": ("D12: the lab network's identifiers replaced in the pulled logcats by android/ddp/scrub.py "
                 "(kinds and their replacement: ssid <lab-ssid>, hash <hash>, ip6 <ip6>, mac <mac>, mac-part "
                 "<mac-part>, ip <ip>, id <id>); files: path below ddp/ -> replacements per kind, rawSha256 = "
                 f"sha256 of the file's bytes before the scrub, kept in {RAW_DIR}/<the same path> beside ddp/ "
                 "(gitignored, never committed). No number is read from a logcat."),
        "kinds": list(scrub.KINDS), "files": entries, "total": total})
    return total


def records_only(campaign_dir):
    """--records-only: the records of a DDP campaign dir written again from what its sessions pulled
    (ddp/plan-<n>.json, ddp/session-<n>.json or operation-<n>.json's response, ddp/<session>/), no
    network: the logcats scrubbed (scrub_campaign), then every record, raw log, decoded text and
    FAILURES.txt of the plans' cells in app-path-android/ removed and written again by record.py
    (same pull -> same ids and file names). SKIPPED.txt stays. -> exit code (1 = a run not clean)."""
    campaign_dir = os.path.abspath(campaign_dir)
    ddp = os.path.join(campaign_dir, "ddp")
    numbered = sorted((int(m.group(1)), p) for p in glob.glob(os.path.join(ddp, "plan-*.json"))
                      for m in [re.search(r"plan-([0-9]+)\.json$", p)] if m)
    if not numbered:
        raise SystemExit(f"{ddp}: no plan-<n>.json — not a DDP campaign dir")
    items = []
    for n, path in numbered:
        session = None
        if os.path.isfile(os.path.join(ddp, f"session-{n}.json")):
            session = load_json(os.path.join(ddp, f"session-{n}.json"))
        if not (isinstance(session, dict) and "sessionReport" in session):
            op_path = os.path.join(ddp, f"operation-{n}.json")
            session = (load_json(op_path).get("response") or {}) if os.path.isfile(op_path) else {}
        if "sessionReport" not in session:
            raise SystemExit(f"{ddp}: session {n} has no session report (session-{n}.json, operation-{n}.json) "
                             "— nothing removed, nothing written")
        items.append((n, load_json(path), session))
    # what is removed below is written again from these folders: all of them are here, or nothing is touched
    away = [rel for _, _, session in items for job in session["sessionReport"].get("jobReports", [])
            for ex, rel in record.execution_dirs(session.get("name", "").rsplit("/", 1)[-1], job)
            if ex.get("outputFiles") and not os.path.isdir(os.path.join(ddp, rel))]
    if away:
        raise SystemExit(f"{ddp}: the pulled folder of {len(away)} execution(s) is not here (first: {away[0]}) "
                         "— nothing removed, nothing written")
    total = scrub_campaign(campaign_dir)
    print(f"logcats scrubbed: {total['files']} files, " + ", ".join(f"{k} {total[k]}" for k in scrub.KINDS)
          + f" (ddp/scrub.json; originals in {RAW_DIR}/)")
    out_dir = os.path.join(campaign_dir, "app-path-android")
    os.makedirs(out_dir, exist_ok=True)
    stems = sorted({c["stem"] for _, s, _ in items for j in s["jobs"] for c in j.get("cells", [j])})

    def _matches_stem(name, stem):
        if not name.startswith(stem + "_"):
            return False
        # a cold stem <stem>_ also prefix-matches <stem>__warm_ captures of the warm row
        return stem.endswith("__warm") or not name[len(stem):].startswith("__warm_")

    def derived():
        return sorted(f for f in os.listdir(out_dir)
                      if f == "FAILURES.txt" or any(_matches_stem(f, stem) for stem in stems))
    old = derived()
    for f in old:
        os.remove(os.path.join(out_dir, f))
    failed = 0
    for n, s, session in items:
        written, notes = record.write_session(s, session, campaign_dir, out_dir)
        for line in notes:
            print(line)
        failed += sum(1 for _, clean in written if not clean)
    new = derived()
    print(json.dumps({"recordsOnly": os.path.relpath(campaign_dir, ROOT), "sessions": len(items),
                      "removed": len(old), "written": len(new), "records": sum(f.endswith(".json") for f in new),
                      "notWrittenAgain": sorted(set(old) - set(new)), "newNames": sorted(set(new) - set(old))}))
    return 1 if failed else 0


def run_sessions_and_get_data_rest(p, campaign_dir, args):
    """Upload inputs, submit/poll sessions, pull and scrub artifacts, then yield each session for import."""
    args.bucket = (args.bucket or "").rstrip("/")
    if not re.fullmatch(r"gs://[^/\s]+(/\S+)?", args.bucket):
        raise SystemExit(f"--bucket {args.bucket!r}: gs://<bucket>[/<prefix>]")
    if not args.project or re.search(r"[/\s]", args.project):
        raise SystemExit(f"--project {args.project!r}: a Cloud project id")
    operations, never = stored_operations(p, campaign_dir, args) if args.resume else ({}, set())
    ensure_uploaded(p, args.bucket)
    sessions = p["sessions"]
    if args.resume:  # from the resumed session on
        sessions = sessions[[s["index"] for s in sessions].index(min(operations)):]
    elif args.sessions_at_once and len(sessions) > 1:
        for s in sessions:
            operations[s["index"]] = create_session(s, campaign_dir, args)
            print(f"session {s['index']}: submitted operation {operations[s['index']]}", flush=True)
    for s in sessions:
        n = s["index"]
        if args.resume and n not in operations and n not in never:
            raise SystemExit(f"session {n}: --resume did not create it, because its operation is not stored here and it "
                             f"may already exist: look for {s['displayName']!r} among the project's sessions, and run "
                             "what is left as a new campaign")
        yield s, run_session(s, campaign_dir, args, operations.get(n))


EXECUTORS = {"rest": run_sessions_and_get_data_rest}


def register_executor(name, fn):
    """Register a custom session executor fn(p, campaign_dir, args) -> iterable of (s, session_dict)."""
    EXECUTORS[name] = fn


PROJECT_PLACEHOLDER = billing.PROJECT_PLACEHOLDER


def elsewhere(status):
    """The end of a refusal: a session is known only to the project it was started in."""
    return ". Was it started in another Cloud project? Name that one with --project" if status in (403, 404) else ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cells", nargs="?")
    ap.add_argument("--device", help="DDP catalog id (android/ddp/devices.json)")
    ap.add_argument("--campaign", help="campaign dir name (default: env CAMPAIGN, else <date>-ddp-<id>-android)")
    ap.add_argument("--dry-run", action="store_true", help="plan, request bodies and estimate; no subprocess")
    ap.add_argument("--litert-only", action="store_true",
                    help="only the rows of the flat LiteRT-LM build; BENCH_DDP_ALL_RUNTIMES=0 does the same")
    ap.add_argument("--sessions-at-once", "--all-runtimes", action="store_true", dest="sessions_at_once",
                    help="create every session before waiting for the first (--all-runtimes: the option's older name; "
                         "all runtimes run without it)")
    ap.add_argument("--files", type=load_json, metavar="JSON",
                    help="model files by name, sha256 and bytes ({repo: {file: {sha256, bytes, revision}}}): this host "
                         "does not hold them, they are in the bucket")
    ap.add_argument("--executor", default="rest", choices=sorted(EXECUTORS),
                    help="session executor registered in EXECUTORS (default: rest)")
    ap.add_argument("--jobs-per-session", type=int, default=8)
    ap.add_argument("--job-timeout", type=int, default=3600,
                    help="single-cell executionTimeout, s; pair jobs get twice this (API: 60-10800)")
    ap.add_argument("--resume", help="an operation name to poll instead of POSTing its session; a later session is POSTed only when "
                                     "this campaign dir shows it was never asked for")
    ap.add_argument("--records-only", metavar="CAMPAIGN_DIR",
                    help="records again from a campaign dir's pulled output (no network); takes nothing else")
    ap.add_argument("--bin-dir", default=run_cell.ANDROID_BIN_DIR, help="holds <tag>/<engine files>")
    ap.add_argument("--engine-build", metavar="LABEL",
                    help="the litert-lm entry of android/engine-pins.json whose files <bin-dir>/<LABEL>/ holds, "
                         "instead of android_pins' tag (android/scripts/pins_add.py writes the entry)")
    ap.add_argument("--bucket", help="gs://<bucket>[/<prefix>] for the inputs and the session outputs "
                                     "(default: $BENCH_CLOUD_BUCKET, else gs://<project>-devicerun)")
    ap.add_argument("--project", help="the Cloud project the sessions are billed to (default: $BENCH_CLOUD_PROJECT)")
    ap.add_argument("--endpoint", default="https://devicerun.googleapis.com/v1alpha")
    ap.add_argument("--poll-seconds", type=float, default=30)
    args = ap.parse_args(argv)
    if args.records_only:
        if args.cells or args.device or args.dry_run or args.resume or args.campaign or args.engine_build:
            ap.error("--records-only takes the campaign dir alone")
        return records_only(args.records_only)
    if not args.cells or not args.device:
        ap.error("a cells file and --device are required (or --records-only <campaign dir>)")
    if args.engine_build is not None and not ENGINE_BUILD.fullmatch(args.engine_build):
        ap.error(f"--engine-build {args.engine_build!r}: a pins label, ^[A-Za-z0-9][A-Za-z0-9._-]*$ "
                 "(android/scripts/pins_add.py)")
    billed = args.executor == "rest" and not args.dry_run
    try:
        pays = billing.who_pays(args, billed)
    except billing.NotNamed as why:
        print(f"error: {why}", file=sys.stderr)
        return 2
    if args.executor == "rest":     # another executor may need no Cloud project
        print(pays, flush=True)
    if billed:
        billing.hide_names(args)
    args.project = args.project or PROJECT_PLACEHOLDER
    args.bucket = args.bucket or f"gs://{args.project}-devicerun"
    if args.resume:  # a name copied from a stored operation file holds the placeholder
        args.resume = args.resume.replace(PROJECT_PLACEHOLDER, args.project)
        began = re.match(r"projects/([^/]+)/", args.resume)     # by its name, or by a number that says nothing here
        if billed and began and not began.group(1).isdigit() and began.group(1) != args.project:
            print(f"error: --resume: this session was started in Cloud project {began.group(1)}, and this run names another one. "
                  f"Add --project {began.group(1)} and the bucket of that run", file=sys.stderr)
            return 2
    if not 60 <= args.job_timeout <= JOB_TIMEOUT_CAP:
        ap.error("--job-timeout must be within the API's [1 min, 3 hours]")
    if not 1 <= args.jobs_per_session <= 8:
        ap.error("--jobs-per-session: 1..8")
    campaign = (args.campaign or os.environ.get("CAMPAIGN")
                or f"{datetime.date.today().isoformat()}-ddp-{args.device}-android")
    p = plan(args.cells, args.device, campaign, args)
    print_plan(p)
    if args.dry_run:
        if args.executor == "rest":
            before_paid_job.dry_run()
        return 0
    if not p["jobs"]:
        print(f"no row of {args.cells} can run on {args.device} from this host: nothing was started", file=sys.stderr)
        return 2
    if any(f.get("uncached") for f in uploads(p)):
        raise SystemExit("a model is not in the local HF cache")
    raw_root = os.environ.get("BENCH_RAW_ROOT") or os.path.join(ROOT, "results", "raw")
    campaign_dir = os.path.join(raw_root, campaign)
    out_dir = os.path.join(campaign_dir, "app-path-android")
    if glob.glob(os.path.join(out_dir, "*.json")) and not args.resume:
        print(f"{out_dir} already holds records — a DDP campaign starts fresh (stored-report-rule)", file=sys.stderr)
        return 2
    os.makedirs(os.path.join(campaign_dir, "ddp"), exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "SKIPPED.txt"), "a") as fh:
        for cell, reason, key in p["skips"]:
            fh.write(f"CELL_SKIP {run_campaign.cell_id(cell)} "
                     + (f"exclude-on={key} " if key else "") + f"reason={reason}\n")
    for s in p["sessions"]:
        store(os.path.join(campaign_dir, "ddp", f"plan-{s['index']}.json"), stored_plan(s), args)
        store(os.path.join(campaign_dir, "ddp", f"request-{s['index']}.json"), s["request"], args)
    executor_fn = EXECUTORS[args.executor]
    ended = []
    for s, session in executor_fn(p, campaign_dir, args):
        written, notes = record.write_session(s, session, campaign_dir, out_dir)
        for line in notes:
            print(line)
        ended += [clean for _, clean in written]
    print(f"\ncampaign dir: {campaign_dir}", flush=True)
    if all(ended):
        return 0
    print(f"error: {ended.count(False)} of {len(ended)} runs did not end well: {os.path.join(out_dir, 'FAILURES.txt')} names them", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)     # in a file too, the reason of a stop is the last line
    sys.exit(main())

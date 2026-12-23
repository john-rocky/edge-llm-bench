#!/usr/bin/env python3
"""DDP backend of `bench matrix --ddp <device id>`: the cells file's Android LiteRT-LM rows as
Device Run sessions on a Developer Device Platform (DDP) lab phone (Route C: our request body,
the static wrapper android/ddp/ddp_cell.sh, our own LiteRT-LM build; docs/ddp-integration.md).

  CAMPAIGN=<name>-android android/ddp/run_ddp.py <cells> --device akita-35 --dry-run
  CAMPAIGN=<name>-android android/ddp/run_ddp.py <cells> --device akita-35        # billed
  android/ddp/run_ddp.py --records-only results/raw/<campaign>     # records again from the pulled output

(a) Android rows from run_campaign.parse_cells. By default only litert-lm rows without
    engine-build= run. --all-runtimes or BENCH_DDP_ALL_RUNTIMES=1 admits CPU and GPU
    side builds (including LiteRT-LM CPU rows with ynnpack=1|0),
    llama.cpp and executorch. Skipped with a reason (printed, SKIPPED.txt) are unsupported
    runtimes, backend=npu, exclude= / manual=, anchor=1 (no session anchor on DDP), regime=warm on a row that is
    not a LiteRT-LM cpu / gpu native-benchmark row, exclude-on= naming the id's schedule key
    (android/ddp/devices.json -> ops/dashboard-v1/schedule.json), any exclude-on= on an id with
    no schedule key.
(b) one job per row, or per two rows sharing pair=<label> = runs= runs per cell
    (two launches per llama-bench run), alternating paired cells on one
    unit, inside the attached-phone route's sampler shell (run_cell.sampler_shell, built by the wrapper);
    a pair gets twice the single-cell job timeout, up to the API's three-hour limit;
    one session per <= --jobs-per-session jobs; the CPU-cap wait before each run = the id's
    cpucapWaitSeconds in devices.json (absent: the attached-phone route's run_cell.CPUCAP_WAIT, 300 s).
(c) pushes: the engine files (each checked against engine-pins.json),
    the model (HF cache), the prompt; the wrapper is the job's binary; bucket objects are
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
import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, HERE)
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
import measured_files  # noqa: E402  (run_cell put scripts/ on the path)
import record  # noqa: E402
import scrub  # noqa: E402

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
# per-run timeout cap (D7) and the margin the wrapper keeps for logcat and the pull
RUN_TIMEOUT_CAP = 1800
JOB_TIMEOUT_CAP = 10800
PULL_MARGIN = 120
# estimate: largest local elapsed x runs x 1.5 + cooldowns + one cache build
ESTIMATE_FACTOR = 1.5
CACHE_BUILD_S = 300
DEFAULT_ELAPSED_S = 600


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


def device_entry(device_id):
    devices = load_json(DEVICES)
    if device_id not in devices or device_id.startswith("_"):
        raise SystemExit(f"--device {device_id}: not in {os.path.relpath(DEVICES, ROOT)} "
                         f"({', '.join(sorted(k for k in devices if not k.startswith('_')))})")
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
        if not all(c["opts"].get("file") for c in rows) or a["opts"]["file"] == b["opts"]["file"]:
            raise SystemExit(f"pair={label}: requires two different file= values")


def select_cells(cells_file, device_id, key, all_runtimes=False):
    """-> (kept cells in file order, [(cell, reason, schedule key or None)])."""
    anchors, payload, skipped = run_campaign.parse_cells(cells_file)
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
        elif opts.get("anchor"):
            skips.append((cell, "no-session-anchor-on-ddp", None))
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
    labels = {c["opts"]["pair"] for c, _, _ in skips if "pair" in c["opts"]}
    for c in kept:
        if c["opts"].get("pair") in labels:
            raise SystemExit(f"pair={c['opts']['pair']}: only one row is eligible on {device_id}")
    return kept, skips


def engine_files(bin_dir, tag, pins, device_dir=None):
    """The 9 files of the flat LiteRT-LM build: path, bytes, sha256 — each equal to the pins
    entry (tool fields + so_files), else stop."""
    entry = pins.get("litert-lm", {}).get(tag)
    if not entry:
        raise SystemExit(f"android/engine-pins.json has no litert-lm {tag} entry — android/scripts/pins_add.py "
                         f"{tag} <dir>/{tag} writes it from the build's files")
    absent = [f for f in ("litert_lm_main_sha256", "litert_lm_advanced_main_sha256") if not entry.get(f)]
    if absent:
        raise SystemExit(f"android/engine-pins.json litert-lm {tag} has no {' / '.join(absent)}: not a flat build "
                         "of both tools (android/scripts/pins_add.py writes one)")
    want = {"litert_lm_main": entry.get("litert_lm_main_sha256"),
            "litert_lm_advanced_main": entry.get("litert_lm_advanced_main_sha256"),
            **entry.get("so_files", {})}
    files = []
    for name in ["litert_lm_main", "litert_lm_advanced_main"] + sorted(entry.get("so_files", {})):
        path = os.path.join(bin_dir, tag, name)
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
        etag = opts.get("engine-build") or pins.get("android_pins", {}).get("llama.cpp")
        entry = pins.get("llama.cpp", {}).get(etag)
        if not entry:
            raise SystemExit(f"android/engine-pins.json has no llama.cpp {etag} entry")
        local_dir = os.path.join(bin_dir, f"llama-{etag}")
        if not os.path.isdir(local_dir):
            local_dir = os.path.join(bin_dir, etag)
        files = []
        if opts.get("engine-build"):
            want_bins = {"llama-cli": entry.get("llama_cli_sha256"),
                         "llama-bench": entry.get("llama_bench_sha256")}
            for name, want_sha in sorted(want_bins.items()):
                path = os.path.join(local_dir, "bin", name)
                if not os.path.isfile(path):
                    raise SystemExit(f"{path}: missing")
                sha = sha256_file(path)
                if sha != want_sha:
                    raise SystemExit(f"{path}: sha256 {sha} is not the pin's {want_sha}")
                files.append({"kind": "engine", "name": f"bin/{name}", "local": path,
                              "bytes": os.path.getsize(path), "sha256": sha,
                              "device": f"{run_cell.ENGINES_DIR}/{etag}/bin/{name}",
                              "object": f"{INPUTS}/engines/llama.cpp/{etag}/{sha}/bin/{name}"})
            pinned_libs = entry.get("so_files") or {}
            for path in sorted(glob.glob(os.path.join(local_dir, "lib", "*.so"))):
                name = os.path.basename(path)
                sha = sha256_file(path)
                if name in pinned_libs and sha != pinned_libs[name]:
                    raise SystemExit(f"{path}: sha256 {sha} is not the pin's {pinned_libs[name]}")
                obj = f"{INPUTS}/engines/llama.cpp/{etag}/{sha}/lib/{name}"
                files.append({"kind": "engine", "name": f"lib/{name}", "local": path,
                              "bytes": os.path.getsize(path), "sha256": sha,
                              "device": f"{run_cell.ENGINES_DIR}/{etag}/lib/{name}",
                              "object": obj})
                # GGML_BACKEND_DL=ON CPU builds (b10903+, e.g. b12110) dlopen libggml-cpu*.so from
                # get_executable_path() ({ENGINES_DIR}/<tag>/bin), not LD_LIBRARY_PATH (lib/).
                if name.startswith("libggml-cpu") and not opts.get("backend"):
                    files.append({"kind": "engine", "name": f"bin/{name}", "local": path,
                                  "bytes": os.path.getsize(path), "sha256": sha,
                                  "device": f"{run_cell.ENGINES_DIR}/{etag}/bin/{name}",
                                  "object": obj})
            for name in sorted(pinned_libs):
                if not os.path.isfile(os.path.join(local_dir, "lib", name)):
                    raise SystemExit(f"{os.path.join(local_dir, 'lib', name)}: missing")
            return etag, files
        want_bins = {"llama-cli": entry.get("llama_cli_sha256"),
                     "llama-bench": entry.get("llama_bench_sha256")}
        for name, want_sha in sorted(want_bins.items()):
            path = os.path.join(local_dir, name)
            if not os.path.isfile(path):
                raise SystemExit(f"{path}: missing")
            sha = sha256_file(path)
            if sha != want_sha:
                raise SystemExit(f"{path}: sha256 {sha} is not the pin's {want_sha}")
            files.append({"kind": "engine", "name": name, "local": path, "bytes": os.path.getsize(path),
                          "sha256": sha, "device": f"{run_cell.DEV_DIR}/{name}",
                          "object": f"{INPUTS}/engines/llama.cpp/{etag}/{sha}/{name}"})
        for path in sorted(glob.glob(os.path.join(local_dir, "*.so"))):
            name = os.path.basename(path)
            sha = sha256_file(path)
            files.append({"kind": "engine", "name": name, "local": path, "bytes": os.path.getsize(path),
                          "sha256": sha, "device": f"{run_cell.DEV_DIR}/{name}",
                          "object": f"{INPUTS}/engines/llama.cpp/{etag}/{sha}/{name}"})
        return etag, files
    if rt == "executorch":
        # engine-build= on the row: that build's runner dirs (executorch-<label>[-<backend>]/)
        etag = opts.get("engine-build") or run_cell.EXECUTORCH_TAG
        runner = run_cell.parsers.executorch_runner_for(opts["file"])
        if not runner:
            raise SystemExit(f"executorch: no runner for {opts['file']}")
        binname = run_cell.executorch_binname(opts.get("backend"), runner, etag)
        field = f"{runner}_sha256" if opts.get("backend") == "xnnpack" else f"{runner}_{opts.get('backend')}_sha256"
        entry = pins.get("executorch", {}).get(etag) or {}
        want_sha = entry.get(field)
        path = os.path.join(bin_dir, binname)
        if not os.path.isfile(path):
            raise SystemExit(f"{path}: missing")
        sha = sha256_file(path)
        if sha != want_sha:
            raise SystemExit(f"{path}: sha256 {sha} is not the pin's {want_sha}")
        return etag, [{"kind": "engine", "name": binname, "local": path, "bytes": os.path.getsize(path),
                       "sha256": sha, "device": f"{run_cell.DEV_DIR}/{binname}",
                       "object": f"{INPUTS}/engines/executorch/{etag}/{sha}/{binname}"}]
    raise SystemExit(f"unsupported runtime on ddp: {rt}")


def model_file(model_id, filename, dry_run):
    """The model's local file (the HF cache blob) and the sha256 of its bytes, which the plan and
    the bucket key carry. The blob's name is the LFS sha256 on older huggingface_hub and the xet
    hash on newer ones (2.2.0, for a file the Hub stores with Xet), so the file is hashed.
    A dry run reads the cache only (uncached = no sha, no size). The file is the one models/measured-files.json
    names, taken at the commit that has it when this host lacks it. A file with no entry there is downloaded as the
    Hub has it now, its size checked against the Hub's (run_cell.ensure_model's guard) and its hash against the
    Hub's LFS sha256 when the file has one (a poisoned or truncated cache stops the run)."""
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
    found = measured_files.find(model_id, filename)
    if dry_run and found.path is None:
        return {"local": None, "bytes": None, "sha256": None, "uncached": found.why}
    local = found.path if dry_run or found.want else None
    if local is None:
        try:
            from huggingface_hub import hf_hub_download
        except ImportError:  # a host without the package cannot download
            raise SystemExit(f"{model_id} {filename}: huggingface_hub is not installed (pip install huggingface_hub)")
        at = {"revision": found.want["revision"]} if found.want else {}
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
        info = HfApi().model_info(model_id, files_metadata=True)
        entry = next((f for f in info.siblings if f.rfilename == filename), None)
        declared = entry.size if entry else None
        if declared is not None and declared != size:
            raise SystemExit(f"{local}: {size} bytes, the Hub declares {declared} (poisoned cache?)")
        lfs = getattr(entry.lfs, "sha256", None) if entry and entry.lfs else None
        if lfs and lfs != sha:
            raise SystemExit(f"{local}: sha256 {sha}, the Hub's LFS sha256 is {lfs} (poisoned cache?)")
    return {"local": local, "bytes": size, "sha256": sha}


def elapsed_basis(cell, stem, identifier, tag):
    """The largest elapsedSeconds of this cell's local records at the pinned tag: on the schedule
    key's phone, else on any Android phone, else DEFAULT_ELAPSED_S. -> (seconds, basis)."""
    opts = cell["opts"]
    ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
    stems = {stem, run_cell.capture_stem(cell["runtime"], opts.get("backend"), cell["model_id"],
                                         cell["task"], opts.get("file"), ctx, round_mode=True,
                                         ynnpack=run_campaign.ynnpack_option(opts))}
    found = []
    for s in sorted(stems):
        for path in glob.glob(os.path.join(ROOT, "results", "raw", "*", "app-path-android", s + "_*.json")):
            try:
                rec = load_json(path)
            except (OSError, ValueError):
                continue
            if rec.get("engineVersion") != tag or (rec.get("device") or {}).get("ddp"):
                continue
            elapsed = (rec.get("conditions") or {}).get("elapsedSeconds")
            if isinstance(elapsed, (int, float)):
                found.append(((rec.get("device") or {}).get("modelIdentifier"), elapsed))
    mine = [e for ident, e in found if identifier and ident == identifier]
    if mine:
        return max(mine), f"max of {len(mine)} local {identifier} runs at {tag}"
    if found:
        return max(e for _, e in found), f"max of {len(found)} local Android runs at {tag}"
    return DEFAULT_ELAPSED_S, f"no local run at {tag}: default {DEFAULT_ELAPSED_S} s"


def capture_names(cells):
    """Choose each model filename and capture stem before building args and labels."""
    def stem_for(cell, filename, round_mode=False):
        opts = cell["opts"]
        ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
        return run_cell.capture_stem(cell["runtime"], opts.get("backend"), cell["model_id"], cell["task"],
                                     filename, ctx, round_mode=round_mode,
                                     ynnpack=run_campaign.ynnpack_option(opts), regime=opts.get("regime", "cold"))

    names, pairs = [], {}
    for i, cell in enumerate(cells):
        raw_file = cell["opts"]["file"]
        filename = (os.path.basename(raw_file)
                    if os.path.isabs(raw_file) or raw_file.startswith(("~", "./", "../")) else raw_file)
        names.append((filename, stem_for(cell, filename)))
        if cell["opts"].get("pair"):
            pairs.setdefault(cell["opts"]["pair"], []).append(i)
    # Legacy stems can coincide for different files. Use the artifact-keyed
    # form for both members in that case, leaving other stems unchanged.
    for a, b in pairs.values():
        if names[a][1] == names[b][1]:
            for i in (a, b):
                filename = names[i][0]
                names[i] = (filename, stem_for(cells[i], filename, round_mode=True))
    return names


def plan(cells_file, device_id, campaign, args):
    """Everything up to the request bodies, with no subprocess and no network."""
    dev = device_entry(device_id)
    key = dev.get("scheduleKey")
    pins = run_cell.load_pins()
    # --engine-build <label>: a litert-lm entry other than the pin (android_pins is never changed here)
    tag = getattr(args, "engine_build", None) or pins.get("android_pins", {}).get("litert-lm")
    if not tag:
        raise SystemExit("android/engine-pins.json android_pins has no litert-lm tag")
    all_runtimes = getattr(args, "all_runtimes", False) or os.environ.get("BENCH_DDP_ALL_RUNTIMES") == "1"
    kept, skips = select_cells(cells_file, device_id, key, all_runtimes=all_runtimes)
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv")) as fh:
        budgets = dict(line.strip().split("\t") for line in fh if line.strip())
    wrapper = {"kind": "wrapper", "name": "ddp_cell.sh", "local": WRAPPER, "bytes": os.path.getsize(WRAPPER),
               "sha256": sha256_file(WRAPPER)}
    wrapper["object"] = f"{INPUTS}/wrapper/{wrapper['sha256']}/ddp_cell.sh"
    mask = dev["cpuMask"]
    jobs, models, engine_cache = [], {}, {}
    for n, (cell, (filename, stem)) in enumerate(zip(kept, capture_names(kept)), 1):
        opts = cell["opts"]
        rt = cell["runtime"]
        runs = int(opts.get("runs", "3"))
        cooldown = int(opts.get("cooldown", run_campaign.COOLDOWN))
        ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
        max_tokens = int(opts["max-tokens"]) if opts.get("max-tokens") else None
        budget = int(budgets[cell["task"]]) if cell["task"] in budgets else None
        regime = opts.get("regime", "cold")
        ekey = (rt, opts.get("backend"), opts.get("engine-build"),
                run_cell.parsers.executorch_runner_for(opts.get("file", "")) if rt == "executorch" else None)
        if ekey not in engine_cache:
            engine_cache[ekey] = cell_engine_files(args.bin_dir, cell, pins, tag)
        cell_etag, job_engines = engine_cache[ekey]
        raw_file = opts["file"]
        model_dev = f"{run_cell.DEV_DIR}/models/{cell['model_id'].replace('/', '_')}_{filename}"
        prompt_dev = f"{run_cell.DEV_DIR}/prompts/{cell['task']}.txt"
        engine_dir = (f"{run_cell.ENGINES_DIR}/{opts['engine-build']}"
                      if opts.get("engine-build") and rt != "executorch" else None)
        env = run_cell.launch_env(engine_dir, opts.get("backend"), rt)
        err_file = None
        et = None
        two_launch = run_cell.llama_bench_two_launch(rt, cell["task"])
        core2 = None
        if rt == "executorch":
            full, binname, sampler = run_campaign.planned_command(cell, own_link=False)
            et = run_cell.parsers.executorch_inputs(
                run_cell.EXECUTORCH_MODEL_DIR, raw_file, cell["task"], opts.get("recipe"), ROOT)
            tokenizer_dev, rendered_dev = run_cell.executorch_device_paths(model_dev, cell["task"])
            prompt_arg = (f"--prompt_file={rendered_dev}" if et["runner"] == "llama_main"
                          else f'--prompt="$(cat {prompt_dev})"')
            core = (f"./{binname} --model_path={model_dev} --tokenizer_path={tokenizer_dev} "
                    f"{prompt_arg} --temperature=0 --max_new_tokens={max_tokens or budget}")
            ctx_note = ctx or "export-fixed"
            err_file = run_cell.EXECUTORCH_STDERR
        elif two_launch:
            core, binname, sampler, ctx_note = run_cell.engine_command(
                rt, opts.get("backend"), model_dev, cell["task"],
                prompt_dev, budget, max_tokens, ctx, engine_dir=engine_dir, bench_phase="prefill")
            core2, _, _, _ = run_cell.engine_command(
                rt, opts.get("backend"), model_dev, cell["task"],
                prompt_dev, budget, max_tokens, ctx, engine_dir=engine_dir, bench_phase="decode")
        else:
            # own_link=False: a row-level LiteRT-LM side build reads the flat model path here (one job = one unit)
            full, binname, sampler = run_campaign.planned_command(cell, own_link=False)
            head = f"cd {run_cell.DEV_DIR} && {env} "
            affinity = f"taskset {run_cell.CPU_MASK} " if run_cell.CPU_MASK else ""
            if not full.startswith(head + affinity):
                raise SystemExit(f"planned_command form changed: {full!r}")
            core = full[len(head + affinity):]
            _, _, _, ctx_note = run_cell.engine_command(
                rt, opts.get("backend"), model_dev, cell["task"],
                prompt_dev, budget, max_tokens, ctx, engine_dir=engine_dir, regime=regime)
        if rt == "litert-lm":
            # Both tools ship in the kit. The witness must name the one the command runs.
            tool = f"{engine_dir or run_cell.DEV_DIR}/{binname}"
            if not core.startswith(f"{engine_dir or '.'}/{binname} ") or not any(
                    f["device"] == tool for f in job_engines):
                raise SystemExit(f"{run_campaign.cell_id(cell)}: planned tool {tool} missing from command or push")
        for c_cmd in (core,) + ((core2,) if core2 else ()):
            if not SAFE_COMMAND.match(c_cmd) or not all(SAFE_ENV.match(tok) for tok in env.split()):
                raise SystemExit(f"{run_campaign.cell_id(cell)}: command or env holds a character the job args "
                                 f"cannot carry ({c_cmd!r}, {env!r})")
            model_flag = f"-m {model_dev} " if rt == "llama.cpp" else f"--model_path={model_dev} "
            if model_flag not in c_cmd + " ":
                raise SystemExit(f"{run_campaign.cell_id(cell)}: the command's model path is not {model_dev}")
        paired_job = bool(opts.get("pair"))
        launches_total = runs * (2 if two_launch else 1) * (2 if paired_job else 1)
        job_timeout = min(JOB_TIMEOUT_CAP, 2 * args.job_timeout) if paired_job else args.job_timeout
        cooldowns_total = launches_total - 1
        # The pair wrapper holds another 60 s within its budget for launch overhead.
        margin = PULL_MARGIN + (60 if paired_job else 0)
        per_run = min(RUN_TIMEOUT_CAP, (job_timeout - cooldown * cooldowns_total - margin) // launches_total)
        if per_run < 60:
            raise SystemExit(f"{run_campaign.cell_id(cell)}: {runs} runs + cooldowns leave {per_run} s per launch "
                             f"in {'pair job timeout' if paired_job else '--job-timeout'} {job_timeout}")
        ynnpack = run_campaign.ynnpack_option(opts)
        arm = run_cell.arm_name(rt, opts.get("backend"), ynnpack)
        if rt == "executorch":
            model_push = {"kind": "model", "name": filename, "local": et["pte"],
                          "bytes": os.path.getsize(et["pte"]), "sha256": et["pteSha256"],
                          "device": model_dev, "object": f"{INPUTS}/models/{et['pteSha256']}/{filename}"}
            tok_name = os.path.basename(tokenizer_dev)
            tok_push = {"kind": "prompt", "name": tok_name, "local": et["tokenizer"],
                        "bytes": os.path.getsize(et["tokenizer"]), "sha256": et["tokenizerSha256"],
                        "device": tokenizer_dev,
                        "object": f"{INPUTS}/prompts/{et['tokenizerSha256']}/{tok_name}"}
            p_dest = rendered_dev if et["runner"] == "llama_main" else prompt_dev
            p_name = os.path.basename(p_dest)
            prompt_push = {"kind": "prompt", "name": p_name, "local": et["prompt"],
                           "bytes": os.path.getsize(et["prompt"]), "sha256": et["promptSha256"],
                           "device": p_dest, "object": f"{INPUTS}/prompts/{et['promptSha256']}/{p_name}"}
            push = job_engines + [model_push, tok_push, prompt_push]
        else:
            if (cell["model_id"], raw_file) not in models:
                models[(cell["model_id"], raw_file)] = model_file(cell["model_id"], raw_file, args.dry_run)
            m = models[(cell["model_id"], raw_file)]
            model_push = {"kind": "model", "name": filename, "local": m["local"], "bytes": m["bytes"],
                          "sha256": m["sha256"], "device": model_dev,
                          "object": f"{INPUTS}/models/{m['sha256'] or 'UNCACHED'}/{filename}",
                          **({"uncached": m["uncached"]} if m.get("uncached") else {})}
            push = job_engines + [model_push]
            # a native-benchmark row forces its token counts and reads no prompt file (run_cell.engine_command)
            if not cell["task"].startswith("native-benchmark-"):
                prompt_local = os.path.join(ROOT, "prompts", "text", f"{cell['task']}.txt")
                psha = sha256_file(prompt_local)
                push.append({"kind": "prompt", "name": f"{cell['task']}.txt", "local": prompt_local,
                             "bytes": os.path.getsize(prompt_local), "sha256": psha, "device": prompt_dev,
                             "object": f"{INPUTS}/prompts/{psha}/{cell['task']}.txt"})
        env_args = [f"--env={env}"] if " " not in env else [f"--env={tok}" for tok in env.split()]
        err_args = [f"--err_file={err_file}"] if err_file else []
        cmd2_args = [f"--launch_cooldown={cooldown}", f"--command2={core2}"] if core2 else []
        wargs = ([f"--runs={runs}", f"--cooldown={cooldown}", f"--mask={mask or 'none'}"]
                 + env_args + err_args +
                 [f"--binname={binname}", f"--dir={run_cell.DEV_DIR}", f"--output_dir={OUTPUT_DIR}",
                  f"--timeout={per_run}", f"--thermal_wait={run_campaign.THERMAL_WAIT}",
                  f"--cpucap_wait={dev['cpucapWait']}", f"--budget={job_timeout - PULL_MARGIN}",
                  f"--cell={stem}"] + cmd2_args + [f"--command={core}"])
        labels = {"harness": "edge-llm-bench", "campaign": label_value(campaign), "cell": label_value(stem),
                  "runtime": label_value(arm), "model": label_value(cell["model_id"].replace("/", "--")),
                  "task": label_value(cell["task"]), "backend": label_value(opts.get("backend")),
                  "devicekey": label_value(key or "none"), "deviceid": label_value(device_id),
                  "engine": label_value(cell_etag)}
        elapsed, basis = elapsed_basis(cell, stem, dev.get("identifier"), cell_etag)
        # Per-cell estimate; the merged pair accounts for the extra cooldown below.
        cell_cooldowns = runs * (2 if two_launch else 1) - 1
        estimate = round(elapsed * runs * ESTIMATE_FACTOR + cooldown * cell_cooldowns + CACHE_BUILD_S)
        warm_sfx = "-warm" if regime == "warm" else ""
        jobs.append({
            "index": n, "displayName": display_name(f"j{n:02d}-{arm}-"
                                                    f"{cell['model_id'].split('/')[-1]}-{cell['task']}{warm_sfx}"
                                                    if all_runtimes else
                                                    f"j{n:02d}-{opts.get('backend')}-"
                                                    f"{cell['model_id'].split('/')[-1]}-{cell['task']}{warm_sfx}"),
            "cell": cell, "cellId": run_campaign.cell_id(cell, True), "stem": stem, "arm": arm,
            "runtime": rt, "backend": opts.get("backend"), "engineBuild": opts.get("engine-build"),
            "recipe": opts.get("recipe"), "modelId": cell["model_id"],
            "file": filename, "task": cell["task"], "contextTokens": ctx, "ctxNote": ctx_note,
            "budget": budget, "maxTokens": max_tokens,
            # the version of the pushed prompt's text (prompts/text/versions.tsv); record.py writes it
            "promptVersion": run_cell.prompt_version(cell["task"]),
            "paired": run_cell.context_prompt(rt, cell["task"], ctx),
            **({"regime": regime} if regime == "warm" else {}),
            "twoLaunch": two_launch,
            "binname": binname, "sampler": sampler, "command": core,
            **({"command2": core2} if core2 else {}), "env": env, "mask": mask,
            "runs": runs, "cooldown": cooldown, "perRunTimeout": per_run, "cpucapWait": dev["cpucapWait"],
            "executionTimeout": job_timeout, "deviceId": device_id, "deviceKey": key,
            "engineTag": cell_etag, "args": wargs, "labels": labels, "push": push, "wrapper": wrapper,
            "modelDevice": model_dev, "promptDevice": prompt_dev,
            "estimate": {"elapsedSeconds": elapsed, "basis": basis, "jobSeconds": estimate,
                         "overTimeout": estimate > job_timeout}})
    jobs = merge_pairs(jobs)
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
            "skips": skips, "jobs": jobs, "sessions": sessions, "wrapper": wrapper}


def merge_pairs(cell_jobs):
    """Combine the ordinary cell plans in first-occurrence order before making sessions."""
    jobs, pairs = [], {}
    for cell_job in cell_jobs:
        label = cell_job["cell"]["opts"].get("pair")
        if not label:
            jobs.append(cell_job)
        elif label in pairs:
            pairs[label]["cells"].append(cell_job)
        else:
            job = {**cell_job, "pair": label, "cells": [cell_job]}
            pairs[label] = job
            jobs.append(job)
    for j in pairs.values():
        a, b = j["cells"]
        label = j["pair"]
        if a["modelDevice"] == b["modelDevice"]:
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
    for n, j in enumerate(jobs, 1):
        j["index"] = n
        j["displayName"] = display_name(f"j{n:02d}-" + j["displayName"].split("-", 1)[1])
        for c in j.get("cells", []):
            c.update(index=n, displayName=j["displayName"])
    return jobs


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
    for cell, reason, key in p["skips"]:
        print(json.dumps({"skip": run_campaign.cell_id(cell), "reason": reason,
                          **({"excludeOn": key} if key else {})}))
    for j in p["jobs"]:
        print(json.dumps({"job": j["index"], "session": j["session"], "displayName": j["displayName"],
                          "cell": j["cellId"], "stem": j["stem"], "runs": j["runs"], "cooldownSeconds": j["cooldown"],
                          **({"pair": j["pair"], "totalLaunches": j["totalLaunches"],
                              **({"pairLaunchOrder": j["pairLaunchOrder"]} if "pairLaunchOrder" in j else {}),
                              "cells": [{"cell": c["cellId"], "stem": c["stem"],
                                                           "runs": c["runs"], "file": c["file"]}
                                                          for c in j["cells"]]} if "pair" in j else {}),
                          "executionTimeout": f"{j['executionTimeout']}s", "perRunTimeoutSeconds": j["perRunTimeout"],
                          "args": j["args"], "labels": j["labels"],
                          "push": [{k: f.get(k) for k in ("kind", "device", "bytes", "sha256", "object", "uncached")
                                    if k in f} for f in j["push"]],
                          "pushBytes": sum(f["bytes"] or 0 for f in j["push"]), "estimate": j["estimate"]}))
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
                                  "sessions": len(p["sessions"]), "skipped": len(p["skips"]),
                                  "deviceMinutes": round(sum(j["estimate"]["jobSeconds"] for j in p["jobs"]) / 60, 1),
                                  "project": p["project"], "bucket": p["bucket"],
                                  "cpucapWaitSeconds": p["device"]["cpucapWait"]}}))
    print()
    head = ("job", "s", "cell", "runs", "cool", "t/run", "exec", "est s", "push MB")
    rows = [(str(j["index"]), str(j["session"]),
             (f"pair={j['pair']} " + " + ".join(c["cellId"] for c in j["cells"])
              if "pair" in j else j["cellId"]),
             (f"2x{j['runs']}" if "pair" in j else str(j["runs"])), str(j["cooldown"]),
             str(j["perRunTimeout"]), f"{j['executionTimeout']}s", str(j["estimate"]["jobSeconds"]),
             f"{sum(f['bytes'] or 0 for f in j['push']) / 1e6:.1f}") for j in p["jobs"]]
    widths = [max(len(r[i]) for r in rows + [head]) for i in range(len(head))]
    for r in [head] + rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)))
    print(f"{len(p['jobs'])} job(s) in {len(p['sessions'])} session(s) on {p['device']['deviceId']}, "
          f"{len(p['skips'])} row(s) skipped; upload candidates {len(up)} object(s), "
          f"{sum(f['bytes'] or 0 for f in up):,} bytes (existence not checked)")


# ---------------------------------------------------------------- the billed path (no --dry-run)

_TOKEN_CACHE = {"token": None, "ts": 0.0, "use_adc": None, "path": None}


def _ensure_token_env():
    now = time.time()
    if _TOKEN_CACHE["use_adc"] is None:
        r = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True)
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
                raise SystemExit(message)
            print(f"{message}. Using the cached token and retrying refresh on the next request.", file=sys.stderr)
        else:
            if _TOKEN_CACHE["use_adc"]:
                import tempfile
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


def rest(method, url, body=None):
    """-> (http status, parsed JSON or the raw text)."""
    data = json.dumps(body).encode() if body is not None else None
    token = access_token()
    for attempt in range(2):
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                text = resp.read().decode()
                status = resp.status
        except urllib.error.HTTPError as exc:
            with exc:
                text, status = exc.read().decode(errors="replace"), exc.code
        if status != 401:
            break
        _TOKEN_CACHE["token"] = None  # never reuse a bearer rejected by the API
        if attempt == 1:
            print(f"DDP {method}: HTTP 401 after token refresh. Stopping.", file=sys.stderr)
            break
        print(f"DDP {method}: HTTP 401. Refreshing the access token and retrying once.", file=sys.stderr)
        try:
            token = access_token()
        except (SystemExit, OSError) as exc:
            print(f"DDP {method}: token refresh failed after HTTP 401: {exc}", file=sys.stderr)
            break
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def write_json(path, obj):
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2)
        fh.write("\n")


def ensure_uploaded(p, bucket):
    for f in uploads(p):
        url = f"{bucket}/{f['object']}"
        if gcloud(["storage", "ls", url], check=False).returncode == 0:
            print(f"in bucket: {url}")
            continue
        if not f.get("local"):
            raise SystemExit(f"{f['name']}: no local file to upload")
        print(f"uploading {f['local']} ({f['bytes']:,} bytes) -> {url}", flush=True)
        for _ in range(2):
            if gcloud(["storage", "cp", f["local"], url], check=False).returncode == 0:
                break
            # objects are content-addressed: two runs (two pools) copying one object at once both fail
            # (2026-10-23, tokay-35 + pa3q-35); the other run's copy counts, otherwise copy once more
            if gcloud(["storage", "ls", url], check=False).returncode == 0:
                print(f"in bucket after a failed copy: {url}")
                break
        else:
            raise SystemExit(f"{url}: two copies failed")


def run_session(s, campaign_dir, args, operation=None):
    ddp = os.path.join(campaign_dir, "ddp")
    n = s["index"]
    if operation is None:
        status, op = rest("POST", f"{args.endpoint}/projects/{args.project}/locations/global/sessions",
                          s["request"])
        if status >= 400 or not isinstance(op, dict) or "name" not in op:
            path = os.path.join(ddp, f"error-{n}.json")
            with open(path, "w") as fh:
                fh.write(op if isinstance(op, str) else json.dumps(op, indent=2))
            raise SystemExit(f"session {n}: POST answered {status}; body in {path}")
        write_json(os.path.join(ddp, f"operation-create-{n}.json"), op)
        operation = op["name"]
    print(f"session {n}: operation {operation}", flush=True)
    while True:
        status, op = rest("GET", f"{args.endpoint}/{operation}")
        write_json(os.path.join(ddp, f"operation-{n}.json"), op)
        if status >= 400:
            raise SystemExit(f"session {n}: GET operation answered {status} (ddp/operation-{n}.json)")
        if op.get("done"):
            break
        print(f"session {n}: not done ({time.strftime('%H:%M:%S')})", flush=True)
        time.sleep(args.poll_seconds)
    if op.get("error"):
        raise SystemExit(f"session {n}: operation error {op['error']} (ddp/operation-{n}.json)")
    target = op["metadata"]["target"]
    status, session = rest("GET", f"{args.endpoint}/{target}")
    write_json(os.path.join(ddp, f"session-{n}.json"), session)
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
    resume_name = None
    if args.resume:
        status, op = rest("GET", f"{args.endpoint}/{args.resume}")
        if status == 401:
            write_json(os.path.join(campaign_dir, "ddp", "resume-error.json"), op)
            raise SystemExit(f"--resume {args.resume}: GET answered {status} (ddp/resume-error.json)")
        if status >= 400 or not isinstance(op, dict):
            raise SystemExit(f"--resume {args.resume}: GET answered {status}")
        resume_name = (op.get("response") or {}).get("sessionConfig", {}).get("displayName")
        if resume_name is None:
            status, sess = rest("GET", f"{args.endpoint}/{op['metadata']['target']}")
            if status == 401:
                write_json(os.path.join(campaign_dir, "ddp", "resume-error.json"), sess)
                raise SystemExit(f"--resume {args.resume}: GET session answered {status} (ddp/resume-error.json)")
            resume_name = (sess.get("sessionConfig") or {}).get("displayName") if isinstance(sess, dict) else None
        if resume_name not in {s["displayName"] for s in p["sessions"]}:
            raise SystemExit(f"--resume: session {resume_name!r} is not one this plan makes")
    ensure_uploaded(p, args.bucket)
    started = resume_name is None
    pre_ops = {}
    if args.all_runtimes and not args.resume and len(p["sessions"]) > 1:
        ddp = os.path.join(campaign_dir, "ddp")
        for s in p["sessions"]:
            n = s["index"]
            status, op = rest("POST", f"{args.endpoint}/projects/{args.project}/locations/global/sessions",
                              s["request"])
            if status >= 400 or not isinstance(op, dict) or "name" not in op:
                path = os.path.join(ddp, f"error-{n}.json")
                with open(path, "w") as fh:
                    fh.write(op if isinstance(op, str) else json.dumps(op, indent=2))
                raise SystemExit(f"session {n}: POST answered {status}; body in {path}")
            write_json(os.path.join(ddp, f"operation-create-{n}.json"), op)
            pre_ops[n] = op["name"]
            print(f"session {n}: submitted operation {op['name']}", flush=True)
    for s in p["sessions"]:
        if not started and s["displayName"] != resume_name:
            continue
        operation = (args.resume if (resume_name and s["displayName"] == resume_name)
                     else pre_ops.get(s["index"]))
        started = True
        yield s, run_session(s, campaign_dir, args, operation)


EXECUTORS = {"rest": run_sessions_and_get_data_rest}


def register_executor(name, fn):
    """Register a custom session executor fn(p, campaign_dir, args) -> iterable of (s, session_dict)."""
    EXECUTORS[name] = fn


# A dry run calls no gcloud: without --project or BENCH_DDP_PROJECT its plan shows this in their place.
PROJECT_PLACEHOLDER = "$PROJECT"


def active_gcloud_project():
    """`gcloud config get-value project`; None when none is set or gcloud is missing."""
    try:
        r = subprocess.run(["gcloud", "config", "get-value", "project"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
    except OSError:
        return None
    return r.stdout.strip() or None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cells", nargs="?")
    ap.add_argument("--device", help="DDP catalog id (android/ddp/devices.json)")
    ap.add_argument("--campaign", help="campaign dir name (default: env CAMPAIGN, else <date>-ddp-<id>-android)")
    ap.add_argument("--dry-run", action="store_true", help="plan, request bodies and estimate; no subprocess")
    ap.add_argument("--all-runtimes", action="store_true",
                    help="include CPU/GPU side builds, llama.cpp and executorch")
    ap.add_argument("--executor", default="rest", choices=sorted(EXECUTORS),
                    help="session executor registered in EXECUTORS (default: rest)")
    ap.add_argument("--jobs-per-session", type=int, default=8)
    ap.add_argument("--job-timeout", type=int, default=3600,
                    help="single-cell executionTimeout, s; pair jobs get twice this (API: 60-10800)")
    ap.add_argument("--resume", help="an operation name to poll instead of POSTing its session")
    ap.add_argument("--records-only", metavar="CAMPAIGN_DIR",
                    help="records again from a campaign dir's pulled output (no network); takes nothing else")
    ap.add_argument("--bin-dir", default=run_cell.ANDROID_BIN_DIR, help="holds <tag>/<engine files>")
    ap.add_argument("--engine-build", metavar="LABEL",
                    help="the litert-lm entry of android/engine-pins.json whose files <bin-dir>/<LABEL>/ holds, "
                         "instead of android_pins' tag (android/scripts/pins_add.py writes the entry)")
    ap.add_argument("--bucket", default=os.environ.get("BENCH_DDP_BUCKET") or None,
                    help="gs://<bucket>[/<prefix>] for the inputs and the session outputs "
                         "(default: $BENCH_DDP_BUCKET, else gs://<project>-devicerun)")
    ap.add_argument("--project", default=os.environ.get("BENCH_DDP_PROJECT") or None,
                    help="the Cloud project of the sessions (default: $BENCH_DDP_PROJECT, else gcloud's active project)")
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
    if args.project is None:
        args.project = active_gcloud_project() if args.executor == "rest" and not args.dry_run else PROJECT_PLACEHOLDER
        if args.project is None:
            ap.error("--project: none named: pass it, set BENCH_DDP_PROJECT, or `gcloud config set project <id>`")
    if args.bucket is None:
        args.bucket = f"gs://{args.project}-devicerun"
    if args.executor == "rest":
        args.bucket = args.bucket.rstrip("/")
        if not re.fullmatch(r"gs://[^/\s]+(/\S+)?", args.bucket):
            ap.error(f"--bucket {args.bucket!r}: gs://<bucket>[/<prefix>]")
        if not args.project or re.search(r"[/\s]", args.project):
            ap.error(f"--project {args.project!r}: a Cloud project id")
    if not 60 <= args.job_timeout <= JOB_TIMEOUT_CAP:
        ap.error("--job-timeout must be within the API's [1 min, 3 hours]")
    if not 1 <= args.jobs_per_session <= 8:
        ap.error("--jobs-per-session: 1..8 (lane cap, D7)")
    campaign = (args.campaign or os.environ.get("CAMPAIGN")
                or f"{datetime.date.today().isoformat()}-ddp-{args.device}-android")
    p = plan(args.cells, args.device, campaign, args)
    print_plan(p)
    if args.dry_run or not p["jobs"]:
        return 0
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
        # the plan record.py builds the records from; host paths stay out of the campaign dir
        plan_s = json.loads(json.dumps({k: v for k, v in s.items() if k != "request"}))
        for j in plan_s["jobs"]:
            for c in [j] + j.get("cells", []):
                for f in c["push"] + [c["wrapper"]]:
                    f.pop("local", None)
        write_json(os.path.join(campaign_dir, "ddp", f"plan-{s['index']}.json"), plan_s)
        write_json(os.path.join(campaign_dir, "ddp", f"request-{s['index']}.json"), s["request"])
    executor_fn = EXECUTORS[args.executor]
    failed = 0
    for s, session in executor_fn(p, campaign_dir, args):
        written, notes = record.write_session(s, session, campaign_dir, out_dir)
        for line in notes:
            print(line)
        failed += sum(1 for _, clean in written if not clean)
    print(f"\ncampaign dir: {campaign_dir}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

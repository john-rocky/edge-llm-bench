#!/usr/bin/env python3
"""Mac mlx-lm cells: Python MLX (mlx + mlx-metal + mlx-lm) in a named venv, the pinned MLX release
and a newer one beside it in the same session (docs/dashboard-cells-v1.md, "MLX in two versions").

  ~/venvs/mlx0325/bin/python scripts/mlxlm_mac.py --model-id mlx-community/gemma-4-e2b-it-4bit \\
      --revision <40-hex> --task long-context-1024-gen256 --runs 3 --output results/raw/<campaign>/<cell>.jsonl
  ~/venvs/mlx0330/bin/python scripts/mlxlm_mac.py ... --beside 0.33.0 ...

For a Mac pair with and without a helper, --package mlx-vlm uses its own registered environment.
The pair names its helper with --drafter-file OWNER/NAME and its mode with --drafter on|off.
Both halves keep the model's stop tokens and let the task set the maximum reply length.

Which environment a cell runs in is registered, never guessed: the pinned one is
environment.lock.json arms.mlx-lm.mac, a beside=<version> line's is ops/beside-pins.json "mlx-lm"
(or BENCH_EXTRA_PINS). Before anything loads, the interpreter's installed mlx, mlx-metal and
mlx-lm versions and the sha256 of the engine libraries (mlx/core, libmlx.dylib, mlx.metallib)
must equal that entry; otherwise nothing runs (exit 75, the reason on stderr). Every record
stamps engineVersion = the entry's engine_version (the MLX core release: the version a cells
line names) and all package versions in conditions.engines, so a pinned and a beside record of
one model never meet in one cell.

The measurement is mlx-lm's own `benchmark` loop: one model load, one generation that the loop calls its warm-up,
then --runs more in the same process. The first one is a whole pass of the task and has a record too (runIndex 0,
metrics.coldRun true, conditions.passState "first pass"): it says where a launch begins. Each decodes exactly the
task budget (prompts/text/budgets.tsv) with the stop tokens emptied, greedy, prefill step 2048.
The prompt is the task's text (prompts/text/<task>.txt) as one user turn under the model
folder's own chat template. promptTokensPerSecond (= prefillTokensPerSecond) / decodeTokensPerSecond are
mlx-lm's prompt_tps / generation_tps; memoryPeakAllocatedMB is mx.get_peak_memory() (reset per run) / 1e6.
For mlx-lm and mlx-vlm, a child reads the process's phys_footprint every 100 ms from the prompt to the last token
and reports the peak and median for that pass and the peak since launch in MiB.
firstTokenLatencyMS is read by our own clock, as in the test app (BenchmarkRunner.swift): from handing the question over,
before the chat template and the tokenizer, to the first text of the reply.

The model is a local folder: --file <folder>, or the Hugging Face cache snapshot of --revision
(HF_HUB_CACHE, else HF_HOME/hub, else ~/.cache/huggingface/hub). Nothing is downloaded
(HF_HUB_OFFLINE=1); a folder that is not staged exits 75 before anything loads.

No record names the home folder or another program of the Mac (record_line): the folder stands as ~, a model of the
Hugging Face cache as <repository>/<commit>, and the programs busy beside a run as one sum.

Exit: 0 = every run ok, 1 = a run failed (its record stays), 75 = not staged or not the
registered environment (nothing ran), 2 = usage. --print-python prints the registered
interpreter of the pinned or --beside environment (stdlib only; the Mac runner asks it).
"""
from engine_settings import MLX_SDPA_STAMP, settings
import argparse
import datetime as dt
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import time
import uuid

from bench_common import JAPANESE_TASK, TEXT_KINDS, atomic_write, drafter_text_task
import drafters
from mac_footprint import FootprintSampler
import measured_files
import program_names
from validate_cells import MLXLM_TASKS, TEXT_BUDGETS

REPO = Path(__file__).resolve().parents[1]
# With the new clock, firstTokenLatencyMS is a time of this program, read as the test app reads it; before, it was the package's own prompt time
STAMP = "mlx-lm-mac-v2-first-text"
RUNTIME = "mlx-lm"
VLM = "mlx-vlm"
VLM_STAMP = "mlx-vlm-mac-v1-first-text"
VLM_DEFINITIONS = "mlx_vlm.stream_generate reports prompt_tps and generation_tps on its last response"
VLM_MEMORY_BASIS = "mlx_vlm.stream_generate peak_memory in GB, with the allocator high-water reset before the run"
TASKS = tuple(task for task in TEXT_BUDGETS if task in MLXLM_TASKS)
PACKAGES = ("mlx", "mlx-metal", "mlx-lm")
# the engine build: every entry hashes these (relative to the folder holding the mlx package)
LIBRARIES = ("mlx/core.cpython-314-darwin.so", "mlx/lib/libmlx.dylib", "mlx/lib/mlx.metallib")
PREFILL_STEP = 2048
EXIT_NOT_STAGED = 75
HF_REVISION = re.compile(r"^[0-9a-f]{40}$")
MEMORY_BASIS = "mx.get_peak_memory() after mx.reset_peak_memory() before the run, / 1e6 (MLX allocator high-water)"
FOOTPRINT_BASIS = ("Child samples the engine process's phys_footprint (proc_pid_rusage RUSAGE_INFO_V4) every 100 ms "
                   "from prompt to last token. memoryPeakDuringDecodeMB is the highest of memorySampleCount reads, "
                   "memoryMedianMB their median, omitting the first and last if there are at least three reads. memoryLifetimePeakMB is ri_lifetime_max_phys_footprint since launch. "
                   "All three in MiB (bytes / 2^20).")
DEFINITIONS = ("mlx_lm.stream_generate's last response: prompt_tps = prompt tokens / prefill seconds, "
               "generation_tps = generated tokens / decode seconds (mlx_lm benchmark's figures)")


class NotStaged(Exception):
    """The cell cannot run as registered: nothing loads, the runner logs SKIPPED with this reason."""


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_entry(lock_path, pins_path, beside, package=RUNTIME):
    """The registered environment of the cell -> (entry dict, pinned engine_version). The pinned
    one is environment.lock.json arms.mlx-lm.mac; a beside version's is the "mlx-lm" section of
    the extra registry. That registry only adds labels: one equal to the pin is refused."""
    lock = json.loads(Path(lock_path).read_text())
    try:
        pinned = lock["arms"][package]["mac"]
    except KeyError:
        raise NotStaged(f"{lock_path}: no arms.{package}.mac entry")
    if not beside:
        return pinned, pinned["engine_version"]
    if beside == pinned["engine_version"]:
        raise NotStaged(f"beside={beside} is the pinned version (a beside line names a newer release)")
    extra = json.loads(Path(pins_path).read_text())
    entry = (extra.get(package) or {}).get(beside)
    if not isinstance(entry, dict):
        raise NotStaged(f"beside={beside} is not registered in {pins_path} ({package})")
    if entry.get("engine_version", beside) != beside:
        raise NotStaged(f"{pins_path} {package} {beside}: engine_version {entry.get('engine_version')!r} differs")
    return entry, pinned["engine_version"]


def registered_python(entry, beside, package=RUNTIME):
    """The venv interpreter of an entry; MLXLM_PYTHON (pinned) or MLXLM_PYTHON_<version, dots as
    underscores> (beside) names another one. The instrument checks it either way."""
    key = ("MLXVLM_PYTHON" if package == VLM else "MLXLM_PYTHON") + (("_" + beside.replace(".", "_")) if beside else "")
    if os.environ.get(key):
        return os.environ[key]
    return str(Path(os.path.expanduser(entry["venv"])) / "bin" / "python")


def installed_versions(names):
    out = {}
    for name in names:
        try:
            out[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            out[name] = None
    return out


def site_root():
    """The folder holding the mlx package (the base of the registry's library paths), found
    without importing mlx.core."""
    spec = importlib.util.find_spec("mlx")
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(list(spec.submodule_search_locations)[0]).parent


def imported_from_distribution(module, dist):
    """Is the code `import <module>` would load the one the checked distribution installed (not a
    copy earlier on sys.path, e.g. a PYTHONPATH checkout)? Compared by the module's folder."""
    spec = importlib.util.find_spec(module)
    if spec is None or not spec.origin:
        return False
    try:
        installed = Path(importlib.metadata.distribution(dist).locate_file(module.split(".")[0]))
    except importlib.metadata.PackageNotFoundError:
        return False
    # mlx_lm/__init__.py lies in mlx_lm/, mlx/core.<ext> in mlx/: the top package's folder either way
    return Path(spec.origin).parent.resolve() == installed.resolve()


def check_environment(entry, package=RUNTIME):
    """Installed packages and engine libraries against the entry -> (versions, libraries) or NotStaged.
    Every registered package version, the MLX core release named by engine_version, all of LIBRARIES
    with their sha256, and the imported code's origin must match; nothing is assumed."""
    want = entry.get("packages") or {}
    required = PACKAGES + ((VLM, "transformers") if package == VLM else ())
    have = installed_versions(dict.fromkeys((*required, "transformers", *want)))
    version = entry.get("engine_version")
    if package == VLM and want.get(VLM) != version:
        raise NotStaged(f"registry entry {version!r}: mlx-vlm must match engine_version")
    core_version = want.get("mlx") if package == VLM else version
    if want.get("mlx") != core_version or want.get("mlx-metal") != core_version:
        raise NotStaged(f"registry entry {version!r}: its mlx / mlx-metal versions "
                        f"({want.get('mlx')} / {want.get('mlx-metal')}) "
                        + ("must match each other" if package == VLM else "are not its engine_version"))
    wrong = [f"{name} {have[name]} (registered {want.get(name)})"
             for name in dict.fromkeys((*required, *want)) if name not in want or have[name] != want[name]]
    if wrong:
        raise NotStaged(f"not the registered environment ({sys.executable}): " + ", ".join(wrong))
    imports = [("mlx.core", "mlx"), ("mlx_lm", "mlx-lm")]
    if package == VLM:
        imports.append(("mlx_vlm", VLM))
    for module, dist in imports:
        if not imported_from_distribution(module, dist):
            raise NotStaged(f"`import {module}` does not load the installed {dist} {have[dist]} "
                            "(another copy earlier on sys.path, e.g. PYTHONPATH)")
    libraries = entry.get("engine_libraries") or {}
    missing = [rel for rel in LIBRARIES if rel not in libraries]
    if missing:
        raise NotStaged(f"the registry entry does not hash {', '.join(missing)} (nothing to check that build against)")
    root = site_root()
    libs = {}
    for rel, spec in sorted(libraries.items()):
        path = root / rel if root else None
        if path is None or not path.is_file():
            raise NotStaged(f"engine library {rel} missing under {root}")
        got = sha256(path)
        if got != spec["sha256"]:
            raise NotStaged(f"engine library {rel} sha256 {got[:16]}... is not the registered {spec['sha256'][:16]}...")
        libs[rel] = got
    return have, libs


def hub_cache():
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def model_folder(model_id, file, revision, *, tokenizer=True):
    """The local MLX folder of the cell, or NotStaged. Never downloads."""
    if file and revision:
        raise NotStaged("file= and revision= name two folders: give one")
    if file:
        folder = Path(os.path.expanduser(file))
    elif revision:
        if not HF_REVISION.match(revision):
            raise NotStaged(f"revision={revision!r} is not a 40-hex commit")
        folder = Path(measured_files.find_folder(model_id, revision, str(hub_cache())))
    else:
        raise NotStaged("an MLX cell names its folder: file=<local folder> or revision=<40-hex HF commit>")
    if not (folder / "config.json").is_file():
        raise NotStaged(f"model folder not staged: {folder} (no config.json)")
    weights = sorted(p for p in folder.iterdir() if p.name.endswith(".safetensors") and p.is_file())
    if not weights:
        raise NotStaged(f"model folder not staged: {folder} (no *.safetensors)")
    if tokenizer and not any((folder / n).is_file() for n in ("tokenizer.json", "tokenizer.model", "tokenizer_config.json")):
        raise NotStaged(f"model folder not staged: {folder} (no tokenizer)")
    return folder, weights


def helper_folder(args):
    entry = drafters.load_table().get(VLM, {}).get(args.model_id, {}).get(args.drafter_file, {})
    if entry.get("where") != "beside":
        raise NotStaged(f"{args.drafter_file} is not a helper for {args.model_id} in models/drafters.json")
    revision = entry.get("revision")
    if not revision:
        raise NotStaged(f"no revision for {args.drafter_file} in models/drafters.json")
    folder, _ = model_folder(args.drafter_file, None, revision, tokenizer=False)
    sha = measured_files.folder_key(folder, math.inf)
    if not sha or sha != entry.get("sha256", sha):
        raise NotStaged(f"{folder} is not {args.drafter_file} at {revision}")
    named = {"where": "beside", "repo": args.drafter_file, "revision": revision, "sha256": sha}
    if entry.get("blockSize"):
        named["blockSize"] = entry["blockSize"]
    return folder, named


def helper_stats(rounds, accepted, guessed):
    """What the helper did in one pass, by mlx-vlm's own counters (None = no round). A round gives the guesses that were right and one token of the model itself."""
    return dict(guessedTokens=guessed or 0, acceptedTokens=accepted or 0, acceptedPct=round(100 * accepted / guessed, 1) if guessed else 0,
                tokensPerRound=round(1 + accepted / rounds, 2) if rounds else 0)


def quantization_label(config):
    """The recipe from config.json (quant-per-arm-rule: visible in every row)."""
    q = config.get("quantization") or config.get("quantization_config")
    if not isinstance(q, dict):
        return "mlx-unquantized (" + str(config.get("torch_dtype") or config.get("dtype") or "dtype unstated") + ")"
    parts = [f"mlx-{q.get('mode', 'affine')}", f"{q.get('bits', '?')}bit", f"g{q.get('group_size', '?')}"]
    mixed = sorted(k for k, v in q.items() if isinstance(v, dict))
    if mixed:
        parts.append(f"+{len(mixed)}-layer-overrides")
    return "-".join(parts)


def task_text(task):
    return (REPO / "prompts" / "text" / f"{task}.txt").read_text(encoding="utf-8")


def task_budget(task):
    return TEXT_BUDGETS[task]


def prompt_version(task):
    versions = dict(line.split("\t") for line in (REPO / "prompts" / "text" / "versions.tsv").read_text().splitlines()
                    if line.strip())
    return versions.get(task)


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def host_snapshot():
    """Load and the CPU speed limit (pmset), as scripts/executorch_mac.py reads them; never assumed idle."""
    m = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", sh(["pmset", "-g", "therm"]))
    limit = int(m.group(1)) if m else None
    snap = {"loadAverage": list(os.getloadavg()), "cpuSpeedLimit": limit,
            "thermal": "nominal" if (limit is None or limit >= 100) else f"throttled(cpu_speed_limit={limit})"}
    try:
        sys.path.insert(0, str(REPO / "scripts"))
        from mac_host_busy import busy_others
        snap["others"] = busy_others()
    except Exception:  # an optional reading: its absence is recorded as None
        snap["others"] = None
    return snap


def host_look():
    """{conditions key: what it says} of the machine just before the first pass of this process (mac_host_busy.py)."""
    try:
        from mac_host_busy import before_launch, gpu_before_launch
        return {"hostLoad": before_launch(), "hostGpu": gpu_before_launch()}
    except Exception:  # noqa: BLE001 - an optional reading, as host_snapshot's list of programs
        return {}


def host_beside(first=None, pid=None):
    """One end of a pass: the whole machine, the engine, and the other programs on the GPU. With the first end:
    {conditions key: what other programs used in between}. The GPU's read takes a moment, so it is the outer one at both ends."""
    try:
        from mac_host_busy import between, gpu_between, gpu_moment, moment, own_seconds
        if first is None:
            gpu = gpu_moment()
        if pid:
            from mac_rusage import cpu_seconds, pid_rusage
            usage = pid_rusage(pid)
            seconds = cpu_seconds(usage) if usage else None
        else:
            seconds = own_seconds()
        if first is None:
            return gpu, moment(seconds)
        now = moment(seconds)
        return {"hostLoad": between(first[1], now), "hostGpu": gpu_between(first[0], gpu_moment())}
    except Exception:  # noqa: BLE001 - as above
        return None if first is None else {}


def device_info():
    mem = sh(["sysctl", "-n", "hw.memsize"])
    return {"systemName": "macOS", "modelIdentifier": sh(["sysctl", "-n", "hw.model"]),
            "chip": sh(["sysctl", "-n", "machdep.cpu.brand_string"]),
            "systemVersion": f"Version {sh(['sw_vers', '-productVersion'])} (Build {sh(['sw_vers', '-buildVersion'])})",
            "physicalMemoryMB": int(mem) // (1024 * 1024) if mem.isdigit() else None,
            "batteryState": "unknown"}


def text_check(text, task, package):
    try:
        sys.path.insert(0, str(REPO / "android" / "bench"))
        import parsers
        return dict(parsers.text_integrity(text, check_topic=task not in TEXT_KINDS, japanese=task == JAPANESE_TASK),
                    method=f"{package} decoded text + parsers.text_integrity; full text retained")
    except ImportError:
        return {"ok": None, "flags": [], "method": "android/bench/parsers.py not importable: not checked"}


def build_record(args, ctx, index, res, text, first_stop, wall, before, after):
    budget = ctx["budget"]
    threshold = ctx.get("engineSettings", {}).get("MLX_SDPA_D512_MIN_KL")
    vlm = args.package == VLM
    stamp = (VLM_STAMP if vlm else STAMP) + (MLX_SDPA_STAMP + threshold if threshold is not None else "")
    flags = []
    if res["generation_tokens"] > budget or (not vlm and res["generation_tokens"] != budget):
        flags.append(f"generated-{res['generation_tokens']}-of-{budget}")
    for key in ("prompt_tps", "generation_tps", "peak_memory_bytes"):
        value = res[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            flags.append(f"counter-{key}-not-positive-finite")
            res = dict(res, **{key: None})
    # our own clock, as the test app's: the first text, counted from the question, and the tokens after it over the time from there to the last one
    first_s, reply_s, later = res.get("first_text_s"), res.get("reply_s") or 0, res.get("tokens_after_first_text") or 0
    # promptTokensPerSecond is the name every reader of a record takes the prompt speed from (build_summary.py)
    metrics = {"promptTokensPerSecond": res["prompt_tps"], "prefillTokensPerSecond": res["prompt_tps"],
               "decodeTokensPerSecond": res["generation_tps"],
               "promptTokenCount": res["prompt_tokens"], "generatedTokenCount": res["generation_tokens"],
               "firstTokenLatencyMS": 1000.0 * first_s if first_s else None,
               "decodeTokensPerSecondWallClock": later / reply_s if reply_s > 0 and later else None,
               "memoryPeakAllocatedMB": res["peak_memory_bytes"] / 1e6 if res["peak_memory_bytes"] else None}
    basis = f"memoryPeakAllocatedMB (decimal MB) from {VLM_MEMORY_BASIS if vlm else MEMORY_BASIS}. {FOOTPRINT_BASIS}"
    conditions = {"firstTokenClock": "call to first text", "gpuAccelerator": "MLX Metal", "mlxPackageRoot": ctx["mlx_root"],
                  "sampler": "greedy (mlx_lm stream_generate default sampler, temperature 0)"}
    if vlm:
        metrics["stopReason"] = res.get("finish_reason")
        conditions.update(sampler="greedy (mlx_vlm stream_generate, temperature 0)", stopTokensIgnored=False,
                          thinking=False, speculativeDecoding=args.drafter == "on",
                          drafter={**ctx["helper"], **res.get("drafter", {})})
    else:
        conditions.update(stopTokensIgnored=True, firstStopIndex=first_stop, prefillStepSize=PREFILL_STEP)
    if not vlm and ctx["chat_template"] == "jinja":
        told = told_to_think(args.model_id)     # None: nothing is passed, the template's own default decides, as the schema names it
        conditions["thinking"] = "template-default" if told is None else told
    return pass_record(args, ctx, index, res, text, wall, before, after, metrics, flags, conditions, stamp, basis)


def pass_record(args, ctx, index, res, text, wall, before, after, metrics, flags, specific, stamp, basis):
    """The same pass, host readings, text check and provenance for the Mac tools outside the app."""
    first, budget = index == 0, ctx["budget"]
    verdict = text_check(text, args.task, args.package) if text is not None else {}
    flags = list(verdict.get("flags") or []) + flags
    metrics.update(coldRun=first, harnessStamp=stamp, initialThermalState=before["thermal"], finalThermalState=after["thermal"])
    if res.get("footprint_error"):
        basis += f" Process memory unavailable: {res['footprint_error']}."
    metrics.update(res.get("footprint", {}))
    metrics = {k: v for k, v in metrics.items() if v is not None}
    conditions = {**specific, "warm": not first, "regime": "cold" if first else "warm", "warmupGenerations": 0, "runIndex": index,
                  "memoryBasis": basis,
                  "passState": "first pass" if first else "after a full pass",
                  "maxOutputTokens": budget,
                  "engines": ctx["engines"], "engineLibraries": ctx["libraries"],
                  "pythonExecutable": sys.executable, "pythonVersion": platform.python_version(),
                  "versionSlot": "beside" if getattr(args, "beside", "") else "pinned", "pinnedVersion": ctx["pinned_version"],
                  "thermalInitial": before["thermal"], "thermalFinal": after["thermal"],
                  "loadAverage": before["loadAverage"][0], "loadAverages": before["loadAverage"],
                  "cpuSpeedLimit": before["cpuSpeedLimit"], "launchWallSeconds": round(wall, 3),
                  "modelLoadSeconds": ctx["load_seconds"]}
    if text is not None:
        conditions.update(chatTemplate=ctx["chat_template"], textCheck=verdict,
                          textOutputSHA256=hashlib.sha256(text.encode()).hexdigest())
    if "engineSettings" in ctx:
        conditions["engineSettings"] = ctx["engineSettings"]
    if before.get("others") is not None:
        conditions["busyOthers"] = before["others"]
    if ctx["prompt_version"]:
        conditions["promptVersion"] = ctx["prompt_version"]
    if flags:
        conditions["protocolFlags"] = flags
    rel = (lambda p: os.path.relpath(p, REPO) if str(p).startswith(str(REPO)) else str(p))
    model = {"id": args.model_id, "quantization": ctx["quantization"], "file": str(ctx["folder"])}
    if getattr(args, "revision", None):
        model["hfRevision"] = args.revision
    model.update(ctx.get("model", {}))
    return {"schemaVersion": 1, "id": str(uuid.uuid4()),
            "timestamp": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "runtime": f"{args.package}-drafter-{args.drafter}" if args.drafter else args.package, "engineVersion": ctx["engine_version"],
            "engineArtifact": ctx["artifact"],
            "model": model, "task": args.task, "device": ctx["device"], "conditions": conditions,
            "metrics": metrics, "harnessStamp": stamp,
            **({"decodedText": text, "outputSample": text[:4000]} if text is not None else {}),
            "provenance": {"harness": ctx["harness"], "rawLog": rel(ctx["log"]), "campaign": rel(args.campaign_dir),
                           "command": shlex.join([sys.executable] + sys.argv),
                           "definitions": ctx["definitions"],
                           "memoryBasis": ctx["memory_basis"], "modelFolder": str(ctx["folder"]),
                           "modelWeights": ctx["weights"], "hostBefore": before, "hostAfter": after,
                           **({"modelShaSource": "host"} if model.get("sha256") else {})},
            "status": "ok" if not flags and metrics.get("decodeTokensPerSecond") else "failed"}


def validate(rec):
    try:
        from jsonschema import Draft7Validator, FormatChecker
    except ImportError:
        return "jsonschema not importable: record written without schema validation"
    schema = json.loads((REPO / "schema" / "result.v1.json").read_text())
    Draft7Validator(schema, format_checker=FormatChecker()).validate(rec)
    return None


def without_home(value, homes=None):
    """Hide the run's and the account's home folders except in the model's own words."""
    if homes is None:
        paths = {Path.home()}
        try:
            import pwd
            paths.add(Path(pwd.getpwuid(os.getuid()).pw_dir))
        except (ImportError, KeyError, OSError):  # Windows or no account entry
            pass
        homes = sorted({str(p) for path in paths for p in (path, path.resolve()) if p != p.parent}, key=len, reverse=True)
    if isinstance(value, dict):
        return {k: v if k in ("decodedText", "outputSample") else without_home(v, homes) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [without_home(v, homes) for v in value]
    if isinstance(value, str):
        for home in homes:
            value = re.sub(re.escape(home) + r"(?=[/\s\"'`,:;!?)\]}>]|\.(?:\s|$)|$)", "~", value)
    return value


def sum_only(others):
    """The programs busy beside a run ("name:NN%" each) as one sum: a record tells how much, not which. None: nobody looked,
    or an entry has another form, so nobody can say."""
    shares = [re.search(r":([\d.]+)%$", str(x)) for x in others or []]
    if not all(shares):
        return None
    return [f"other programs:{round(sum(float(m[1]) for m in shares), 1):g}%"] if others else others


def record_line(rec):
    """Validate and redact a pass before it goes into the capture."""
    model, cond, prov = dict(rec["model"]), dict(rec["conditions"]), dict(rec["provenance"])
    parts = Path(prov["modelFolder"]).parts
    if len(parts) > 2 and parts[-3].startswith("models--") and parts[-2] == "snapshots":      # of the Hugging Face cache, wherever it lies
        model["hfRepoId"] = parts[-3].removeprefix("models--").replace("--", "/")
        model["file"] = f"{model['hfRepoId']}/{parts[-1]}"
    elif len(parts) == 3 and parts[0] != os.sep and re.fullmatch(r"[0-9a-f]{40}", parts[-1]):      # <repository>/<commit> already
        model["hfRepoId"], model["file"] = "/".join(parts[:2]), prov["modelFolder"]
    else:
        model["file"] = parts[-1]
    prov["modelFolder"] = model["file"]
    if "busyOthers" in cond:
        cond["busyOthers"] = sum_only(cond["busyOthers"])
    for when in ("hostBefore", "hostAfter"):
        prov[when] = {**prov[when], "others": sum_only(prov[when].get("others"))}
    # the ~ stays outside the quotes, so that a shell opens it
    command = " ".join("~/" + shlex.quote(w[2:]) if w.startswith("~/") else shlex.quote(w) for w in map(without_home, shlex.split(prov["command"])))
    rec = without_home({**rec, "model": model, "conditions": cond, "provenance": {**prov, "command": command}})
    note = validate(rec)
    if note:
        rec["provenance"]["schemaCheck"] = note
    return json.dumps(rec, ensure_ascii=False, allow_nan=False) + "\n"


def append_launch(output, lines):
    """Publish all passes together. A stop leaves any earlier rounds intact."""
    with atomic_write(output, encoding="utf-8") as stream:
        if output.exists():
            stream.write(output.read_text(encoding="utf-8"))
        stream.writelines(lines)


def write_record(rec, output):
    append_launch(output, [record_line(rec)])


def told_to_think(model_id):
    """What the Mac app tells the template of a model (RunConditions.familyThinking). None: nothing."""
    name = model_id.lower()
    if "minicpm5" in name:
        return True
    return False if "qwen3.5" in name or "ornith-1.5" in name else None


def prepare_prompt(tokenizer, text, plan=None, thinking=None):
    """One user turn under the folder's chat template (mlx-lm's tokenizer wrapper over the HF
    tokenizer) -> (ids, "jinja" | "bare"). The template's own BOS stays; no second one is added."""
    if getattr(tokenizer, "chat_template", None):
        chat = settings("mlx-template", thinking)
        if plan is not None:
            plan.record.update(chat.record)
        # mlx-lm's wrapper passes enable_thinking=True for every model that can think when nothing is said, so the tokenizer inside it is asked
        inner = tokenizer if getattr(tokenizer, "_chat_template", None) else getattr(tokenizer, "_tokenizer", tokenizer)
        rendered = inner.apply_chat_template([{"role": "user", "content": text}], **chat.template)
        return tokenizer.encode(rendered, **chat.encode), "jinja"
    return tokenizer.encode(text), "bare"


def run(args, entry, pinned_version, versions, libraries, folder, weights, plan, helper):
    budget = plan.options["max_tokens"]
    import mlx.core as mx
    vlm = args.package == VLM
    if vlm:
        from mlx_vlm import load, stream_generate
    else:
        from mlx_lm import load, stream_generate

    # the allocator high-water: top-level in current MLX, under mx.metal in older releases
    reset_peak = getattr(mx, "reset_peak_memory", None) or mx.metal.reset_peak_memory
    get_peak = getattr(mx, "get_peak_memory", None) or mx.metal.get_peak_memory
    log_path = args.output.with_suffix(".log")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    config = json.loads((folder / "config.json").read_text())
    t0 = time.perf_counter()
    model, frontend = load(str(folder))
    drafter = None
    if vlm:
        tokenizer = getattr(frontend, "tokenizer", frontend)
        if args.drafter == "on":
            from mlx_vlm.speculative.common import speculative_stats_since, speculative_stats_snapshot
            from mlx_vlm.speculative.drafters import load_drafter, validate_drafter_compatibility

            path, info = helper
            try:
                drafter, kind = load_drafter(str(path))
                validate_drafter_compatibility(model, drafter, kind)
            except ValueError as exc:
                raise NotStaged(f"{info['repo']} is incompatible with {args.model_id}: {exc}") from exc
            plan = settings("mlx-vlm", budget, args.model_id, drafter, kind, info.get("blockSize"))
    load_seconds = round(time.perf_counter() - t0, 3)
    question = task_text(args.task)
    if vlm:
        chat_template, prompt_count, eos = "jinja", None, set()
    else:
        tokenizer = frontend
        thinking = told_to_think(args.model_id)
        prompt, chat_template = prepare_prompt(tokenizer, question, plan, thinking)
        prompt_count, eos = len(prompt), set(tokenizer.eos_token_ids)
        tokenizer._eos_token_ids = set(plan.record["_eos_token_ids"])  # mlx-lm measures the whole budget

    def generate():
        """One pass from the question through the reply. Time the first text and the end."""
        if vlm:
            prompt = tokenizer.apply_chat_template([{"role": "user", "content": question}], **plan.template)
        else:
            prompt = prepare_prompt(tokenizer, question, thinking=thinking)[0]
        parts, last, at_first, first_at, last_at = [], None, None, None, None
        for last in stream_generate(model, frontend, prompt, **plan.options):
            last_at = time.perf_counter()
            parts.append(last.text if vlm else last.token)
            if first_at is None and last.text:
                first_at, at_first = last_at, last.generation_tokens if vlm else len(parts)
        if last is None:
            raise RuntimeError("stream_generate gave no response")
        return last, parts, at_first, first_at, last_at

    ctx = {"engineSettings": plan.record, "budget": budget, "engine_version": entry["engine_version"], "pinned_version": pinned_version,
           "engines": dict(versions, python=platform.python_version()), "libraries": libraries,
           "mlx_root": str(site_root()),
           "model": {"sha256": sha} if (sha := measured_files.folder_key(folder)) else {},
           "folder": folder, "weights": [{"name": p.name, "bytes": p.stat().st_size} for p in weights],
           "quantization": quantization_label(config), "chat_template": chat_template,
           "prompt_version": prompt_version(args.task), "device": device_info(), "log": log_path,
           "load_seconds": load_seconds, "helper": helper[1] if helper else None}
    versions = ctx["engines"]
    packages = " + ".join(f"{name} {versions[name]}" for name in (*PACKAGES, VLM) if name in versions)
    artifact = f"{packages} (libmlx.dylib sha256:{ctx['libraries'].get('mlx/lib/libmlx.dylib', '?')})"
    ctx.update(artifact=artifact, harness="scripts/mlxlm_mac.py", definitions=VLM_DEFINITIONS if vlm else DEFINITIONS,
               memory_basis=VLM_MEMORY_BASIS if vlm else MEMORY_BASIS)

    def prepare():
        return speculative_stats_snapshot(drafter) if drafter else None

    def finish(answer, counted, tic):
        last, parts, at_first, first_at, last_at = answer
        peak = last.peak_memory * 1e9 if vlm else get_peak()
        res = {"prompt_tps": last.prompt_tps, "generation_tps": last.generation_tps,
               "prompt_tokens": getattr(last, "prompt_tokens", prompt_count),
               "generation_tokens": last.generation_tokens, "peak_memory_bytes": peak}
        if vlm:
            res.update(finish_reason=last.finish_reason, drafter=helper_stats(*(speculative_stats_since(drafter, counted) if drafter else (0, 0, 0))))
            text, first_stop, count = "".join(parts), None, last.generation_tokens
        else:
            first_stop = next((j for j, t in enumerate(parts) if t in eos), None)
            text, count = tokenizer.decode(parts), len(parts)
        if first_at is not None:
            res.update(first_text_s=first_at - tic, reply_s=last_at - first_at, tokens_after_first_text=count - at_first)
        return res, text, first_stop

    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"{dt.datetime.now().isoformat()} {args.package} {entry['engine_version']} {args.model_id} {args.task} "
                  f"prompt_tokens={prompt_count} budget={budget} load_s={load_seconds} eos={sorted(eos)}\n")
        return passes(args, ctx, log, generate, finish, build_record, prompt_count, prepare, reset_peak)


def passes(args, ctx, log, generate, finish, record, prompt_count=None, prepare=lambda: None, reset=lambda: None, pid=None, first_in_runs=False):
    """One first pass, then the counted passes. Keep a failed pass and stop that launch."""
    lines = []

    def failed_run(index, what, error, before, tic):
        """A run that raised stays in the capture as a failed record (failed-runs-stay)."""
        wall = time.perf_counter() - tic
        sampler.end()
        res = {"prompt_tps": None, "generation_tps": None, "prompt_tokens": prompt_count, "generation_tokens": 0,
               "peak_memory_bytes": None, "footprint_error": sampler.error or "pass did not finish"}
        rec = record(args, ctx, index, res, "", None, wall, before, host_snapshot())
        rec["conditions"].setdefault("protocolFlags", []).append(f"{what}: {type(error).__name__}: {error}"[:500])
        # what the run did before it raised is unknown: no token count, no rate
        for key in ("generatedTokenCount", "decodeTokensPerSecondWallClock"):
            rec["metrics"].pop(key, None)
        rec["status"] = "failed"
        lines.append(record_line(rec))
        return without_home(f"Trial {index}: FAILED ({what}: {type(error).__name__}: {error})")

    with FootprintSampler(pid) as sampler:
        look = host_look()
        failed = False
        for index in range(args.runs if first_in_runs else args.runs + 1):      # 0 = the first pass of the launch
            if index > 1 and args.pause:
                time.sleep(args.pause)
            before = host_snapshot()
            reset()
            began = host_beside(pid=pid)
            counted = prepare()
            sampler.begin()
            tic = time.perf_counter()
            try:
                answer = generate()
            except Exception as e:  # noqa: BLE001 - the run stays as failed; the later runs are not attempted
                line = failed_run(index, "run raised" if index else "first pass raised", e, before, tic)
                print(line, flush=True)
                log.write(line + "\n")
                failed = True
                break
            wall = time.perf_counter() - tic
            footprint = sampler.end()
            beside = host_beside(began, pid) if began else {}
            after = host_snapshot()
            res, text, first_stop = finish(answer, counted, tic)
            res.update(footprint=footprint, footprint_error=sampler.error)
            peak = res.get("peak_memory_bytes")
            rec = record(args, ctx, index, res, text, first_stop, wall, before, after)
            for key in ("hostLoad", "hostGpu"):
                if read := {**(look.get(key) or {}), **({"pass": beside[key]} if beside.get(key) else {})}:
                    rec["conditions"][key] = read
            lines.append(record_line(rec))
            metrics = rec["metrics"]
            line = (f"Trial {index}: prompt_tps={metrics.get('promptTokensPerSecond')}, generation_tps={metrics.get('decodeTokensPerSecond')}, "
                    f"peak_memory_MB={peak / 1e6 if isinstance(peak, (int, float)) else peak}, first_text_s={res.get('first_text_s')}, total_time={wall:.3f}, "
                    f"generation_tokens={metrics.get('generatedTokenCount')}, first_stop={first_stop}, status={rec['status']}")
            print(line, flush=True)
            log.write(line + "\n")
            failed = failed or rec["status"] != "ok"
    append_launch(args.output, lines)
    return 1 if failed else 0


def pass_arguments(ap, runs, modes=("on", "off")):
    ap.add_argument("--model-id")
    ap.add_argument("--task")
    ap.add_argument("--drafter", choices=modes)
    ap.add_argument("--drafter-file", help="the registered helper file or repository")
    ap.add_argument("--runs", type=int, default=runs)
    ap.add_argument("--pause", type=float, default=0, help="seconds between timed runs")
    ap.add_argument("--output", type=Path)
    ap.add_argument("--campaign-dir", type=Path)
    ap.add_argument("--dry-run", action="store_true", help="check the environment and the folder, load nothing")


def pass_output(args):
    args.output = args.output.resolve()
    args.campaign_dir = (args.campaign_dir or args.output.parent).resolve()
    program_names.log_beside(args.campaign_dir)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    pass_arguments(ap, 3)
    ap.add_argument("--file", help="a local MLX folder (absolute or ~)")
    ap.add_argument("--revision", help="the 40-hex HF commit whose cache snapshot is the folder")
    ap.add_argument("--package", choices=(RUNTIME, VLM), default=RUNTIME)
    ap.add_argument("--beside", default="", help="a newer MLX release registered beside the pin (ops/beside-pins.json)")
    ap.add_argument("--lock", type=Path, default=REPO / "environment.lock.json")
    ap.add_argument("--beside-pins", type=Path,
                    default=Path(os.environ.get("BENCH_EXTRA_PINS") or REPO / "ops" / "beside-pins.json"))
    ap.add_argument("--print-python", action="store_true", help="print the registered interpreter and exit")
    args = ap.parse_args(argv)
    vlm = args.package == VLM
    if vlm and args.beside:
        ap.error("--beside is for mlx-lm")
    if not vlm and (args.drafter or args.drafter_file):
        ap.error("--drafter and --drafter-file require --package mlx-vlm")
    try:
        entry, pinned_version = load_entry(args.lock, args.beside_pins, args.beside, args.package)
    except NotStaged as e:
        print(f"NOT STAGED {args.package} {args.beside or 'pinned'}: {e}", file=sys.stderr)
        return EXIT_NOT_STAGED
    if args.print_python:
        print(registered_python(entry, args.beside, args.package))
        return 0
    if not (args.model_id and args.task and args.output):
        ap.error("--model-id, --task and --output are required")
    if vlm:
        if not (args.drafter and args.drafter_file and args.revision) or args.file:
            ap.error("mlx-vlm needs --drafter, --drafter-file and --revision")
        if not drafter_text_task(args.task) or not (REPO / "prompts" / "text" / f"{args.task}.txt").is_file():
            ap.error("mlx-vlm needs a text task with a prompt file")
        if args.task not in TEXT_BUDGETS:
            ap.error(f"no output budget for {args.task}")
    elif args.task not in TASKS:
        ap.error(f"--task must be one of {', '.join(TASKS)}")
    if args.runs < 1 or args.pause < 0:
        ap.error("runs must be positive, pause nonnegative")
    pass_output(args)
    budget = task_budget(args.task)
    plan = settings("mlx-vlm", budget, args.model_id) if vlm else settings("mlx", budget, PREFILL_STEP, model_id=args.model_id)
    os.environ.update(plan.env)  # even checking the distribution can import the parent package
    try:
        versions, libraries = check_environment(entry, args.package)
        folder, weights = model_folder(args.model_id, args.file, args.revision)
        helper = helper_folder(args) if vlm else None
        if not args.dry_run:
            return run(args, entry, pinned_version, versions, libraries, folder, weights, plan, helper)
    except NotStaged as e:
        print(f"NOT STAGED {args.package} {entry['engine_version']} {args.model_id} {args.task}: {without_home(str(e))}", file=sys.stderr)
        return EXIT_NOT_STAGED
    attention = "MLX_SDPA_D512_MIN_KL"
    setting = f" {attention}={plan.env[attention]}" if attention in plan.env else ""
    print(f"DRY-RUN {args.package} {entry['engine_version']} ({'beside' if args.beside else 'pinned'}) {args.model_id} "
          f"{args.task} runs=1+{args.runs} budget={task_budget(args.task)} folder={folder} "
          f"python={sys.executable} mlx={versions['mlx']} mlx-metal={versions['mlx-metal']} "
          f"mlx-lm={versions['mlx-lm']}{setting}" + (f" mlx-vlm={versions[VLM]} helper={helper[0]}" if helper else "") + f" -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

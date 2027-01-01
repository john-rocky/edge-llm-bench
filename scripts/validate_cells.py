#!/usr/bin/env python3
"""Validate matrix cell files (matrices/*.cells). Grammar: matrices/README.md.

  python3 scripts/validate_cells.py matrices/*.cells
  python3 scripts/validate_cells.py --require-anchor matrices/release-regression-litert.cells
  python3 scripts/validate_cells.py --catalog catalog.json matrices/apple-warm-matrix.cells
  python3 scripts/validate_cells.py --check-rungs b a c g k
  python3 scripts/validate_cells.py --check-forms

--catalog: output of `yardstick list --json`; model ids are checked against it (and against
BENCH_EXTRA_CATALOG's ids, when that env names an extra catalog file)
(cells with local=1 or platform=android are exempt — android ids are HF repos
resolved by the android driver, not ModelCatalog entries).
exclude-on=<device key>[,<key>…]:<reason> keys are checked against the devices
of ops/dashboard-v1/schedule.json (--schedule), read only when a row has one.
Exit 1 on any error; warnings don't fail.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from functools import partial
from itertools import groupby
from pathlib import Path

from bench_common import DRAFTER_MODES, HELPER_PROGRAMS, HELPER_QUESTIONS, METAL_FLAG, TEXT_KINDS, drafter_text_task, plain_arm


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")
MODELS_PATH = os.path.join(ROOT, "models", "tracked-models.json")
SIZES_PATH = os.path.join(ROOT, "scripts", "testdata", "phone-week.json")
EXCEPTIONS_PATH = os.path.join(ROOT, "models", "phone-size-exceptions.json")
OVER_LIMIT = "file-over-this-device-limit-models-tracked-models-json"
# exclude= and exclude-on= with one of these reasons stop new runs alone: the last number stays in the tables
KEEPS_LAST_NUMBER = (OVER_LIMIT, "core-ai-bundle-not-on-the-iphone", "a-faster-public-file-runs-on-this-phone", "another-public-file-of-this-model-runs-here")
PLATFORMS = {"ios", "mac", "android", "windows", "linux"}
RUNTIMES = {"mlx-swift", "llama.cpp", "coreml-llm", "litert-lm", "executorch",
            "anemll", "apple-fm", "core-ai", "cactus",
            # the LiteRT runtime itself (ai-edge-litert CompiledModel) driven by a
            # model's public host-side pipeline — the tts-rtf-* instrument in v1
            "litert",
            # Mirai's uzu engine through its Python SDK (Mac only; docs/uzu-arm-v1.md)
            "uzu",
            # ONNX Runtime GenAI on a published GenAI folder (docs/ortgenai-arm-v1.md):
            # scripts/ortgenai_mac.py on the Mac, android/bench/run_cell.py on Android
            "onnxruntime-genai",
            # Python MLX (mlx + mlx-metal + mlx-lm) in a registered venv, the pinned release and a
            # newer one beside it (Mac only; scripts/mlxlm_mac.py, docs/dashboard-cells-v1.md)
            "mlx-lm", "mlx-vlm", "litert-lm-python"}
# Some stand-alone drivers ship only scripts. They still know the basic ExecuTorch tasks.
EXECUTORCH_TASKS = {"short-chat", "long-context-1024-gen256"}
BUDGET_FILE = Path(ROOT, "prompts/text/budgets.tsv")
TEXT_BUDGETS = {
    task: int(budget)
    for task, budget in (line.split() for line in BUDGET_FILE.read_text(encoding="utf-8").splitlines()
                         if line.strip() and not line.startswith("#"))
} if BUDGET_FILE.exists() else {}
MLXLM_TASKS = {task for task in TEXT_BUDGETS if task == "short-chat" or re.fullmatch(r"long-context-\d+-gen256", task)}
TASKS = EXECUTORCH_TASKS | MLXLM_TASKS | {"long-context-512", "long-context-1024", "long-context",
         # the 2048 blocks with a tail that calls them filler (scripts/gen_task_prompts.py
         # NOREF_TAIL; the Swift catalog has it since 2026-10-17)
         "long-context-2048-gen256-noref",
         "long-context-3k",
         "long-context-8k", "long-context-32k", "cactus-parity", "sustained",
         "energy", "quality", "lifecycle",
         # ASR real-time factor over a pinned utterance set (docs/asr-rtf-v1.md;
         # scripts/asr_rtf_mac.py TASK_SETS names the set behind each id).
         "asr-rtf-librispeech-82s",
         # Vision-language response time over a pinned image + prompt (docs/vl-response-v1.md;
         # scripts/vl_response_mac.py TASK_SETS) and TTS real-time factor over a pinned text
         # (docs/tts-rtf-v1.md; scripts/tts_rtf_mac.py TASK_SETS).
         "vl-describe-catcouch-gen64", "tts-rtf-libri1272-2sent", *TEXT_KINDS}
# the Mac runtimes whose beside= lines bench_matrix_mac.sh runs by a package of its own: rows like any other, which a
# session has to bring
MAC_BESIDE_RUNTIMES = ("executorch", "mlx-lm")
# those it runs by a second yardstick, as a pair with the pinned line above them (scripts/mac_beside.py). A pair can be
# refused, so no session and no rung ever waits for one: these rows count in no "have we measured everything"
MAC_BESIDE_PROGRAMS = ("litert-lm", "llama.cpp", "mlx-swift")
MAC_BESIDE_TASKS = ("native-benchmark-", "short-chat", "long-context-")
MAC_BESIDE_TAGS = {"litert-lm": re.compile(r"^v\d"), "llama.cpp": re.compile(r"^b\d"), "mlx-swift": re.compile(r"^\d")}
ASR_TASK = re.compile(r"^asr-rtf-")
VL_TASK = re.compile(r"^vl-")
TTS_TASK = re.compile(r"^tts-rtf-")
# graph sets a tts-rtf-* android row can name with recipe= (docs/tts-rtf-v1.md)
TTS_RECIPES = {"mtp-folded-int8-codec-split"}
NATIVE_TASK = re.compile(r"^native-benchmark-\d+x\d+$")
# endurance-chat-<N>m — multi-turn endurance sessions (methodology/endurance.md);
# duration is part of the task id, like the long-context sweep variants.
ENDURANCE_TASK = re.compile(r"^endurance-chat-\d+m$")
# b13368-snapdragon: llama.cpp's build for the GPU, as its records name it; own-: a build that is no release
# engine-build= of a mac litert-lm GPU row: LiteRT-LM's library built from that release's source with the Metal backend
METAL_BUILD = re.compile(r"v\d+(\.\d+)+-metal")
BESIDE_TAG = re.compile(r"^(v?\d+(\.\d+)+|b\d+(-snapdragon)?|own-[a-z0-9][a-z0-9._-]*)$")


# set=: settings of an engine other than the ones that the lists run it with, for a trial of them (scripts/form_trial.py): names and
# whole numbers, "threads:6" or "threads:6+ubatch:512". Each setting has a launch word and a range of numbers.
SETTINGS = {("android", "llama.cpp"): {"threads": ("-t {}", 1, 16), "ubatch": ("-ub {}", 1, 8192), "checkpoints": ("--ctx-checkpoints {}", 0, 1024),
                                      "onchip": ("{}", 0, 1)},
            ("android", "executorch"): {"threads": ("--cpu_threads={}", 1, 16)}}


def settings_of(platform, runtime, task, text, backend=None):
    """The launch words that set=<text> asks for, keyed by setting name."""
    known, out = SETTINGS.get((platform, runtime), {}), {}
    for part in text.split("+"):
        m = re.fullmatch(r"([a-z]+):(\d{1,5})", part)
        if m and m[1] == "onchip" and (platform, runtime, backend) != ("android", "llama.cpp", "gpu"):
            raise ValueError(f"set={text}: onchip is for an android llama.cpp row with backend=gpu only")
        if not m or m[1] not in known or m[1] in out:
            raise ValueError(f"set={text}: {part!r} is no setting of a {platform} {runtime} row (it takes {', '.join(known) or 'none'}, each once, as name:number)")
        flag, low, high = known[m[1]]
        if not low <= int(m[2]) <= high:
            raise ValueError(f"set={text}: {m[1]} is a number from {low} to {high}")
        out[m[1]] = flag.format(int(m[2]))
    if task.startswith("native-benchmark-") and (runtime == "executorch" or "checkpoints" in out) or ENDURANCE_TASK.match(task):
        raise ValueError(f"set={text}: the tool of {task} has no such flag")
    return out


def android_phone_settings():
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    try:
        import phone_settings
    finally:
        sys.path.pop(0)
    return phone_settings


def beside_builds(runtime, backend, tag):
    """The engine-build= labels an Android row with beside=<tag> can name: the side build of that release, and on the
    GPU of LiteRT-LM its GPU build <tag>-pregpu too, the kind the pinned GPU rows run. llama.cpp's Snapdragon file
    <tag>-snapdragon: on the CPU too, the kind a phone's rows may run (android/phone-settings.json), and on the GPU alone,
    for the plain file runs on the CPU only. TAG can be that file's own name: the weekly run on cloud phones asks for a release by it.
    android/bench/run_cell.py checks that the build's entry in android/engine-pins.json names the release."""
    if runtime == "llama.cpp" and backend in ("gpu", None):
        linked = tag if tag.endswith("-snapdragon") else f"{tag}-snapdragon"
        return (linked,) if backend or linked == tag else (tag, linked)
    return (tag, f"{tag}-pregpu") if (runtime, backend) == ("litert-lm", "gpu") else (tag,)


# drafter=on and drafter=off: one text row twice, with and without a small helper model that guesses the next tokens for the large one
# to check (speculative decoding). What each engine has in the version the lists run, by its own source and help text:
#   litert-lm v0.21.0           --speculative_decoding=on, SpeculativeDecodingConfig in the Swift package; the helper lies in the model's file
#   llama.cpp b13368            llama-cli --spec-type draft-mtp, with -md <file> where the helper is a file of its own
#   mlx-swift-lm 3.33.0         generate(..., mtpDrafter:) with an MLXLLM helper repository
# and the others, with why a row cannot have it:
NO_DRAFTER = {
    ("ios", "llama.cpp"): "the app has no such loop and the Mac measures llama.cpp's helpers through llama-server",
    "mlx-lm": "mlx-lm 0.32.2 takes a second whole model (--draft-model) and leaves out the helpers that come with a model",
    "executorch": "ExecuTorch v1.6.0 has such a loop in examples of its own (DFlash helpers), not in the runners these rows use",
    "onnxruntime-genai": "onnxruntime-genai 0.17 takes a helper that the model's folder names (model.draft) or holds (MtpGenerator), and these rows run the model alone",
    "core-ai": "coreai-models bd3c539 has no such loop; later versions have one (swift/Sources/CoreAILanguageModels/SpeculativeDecoding)"}
DRAFTER_SINCE = {"litert-lm": ((0, 19), r"(\d+)\.(\d+)"), "llama.cpp": ((13368,), r"\bb(\d+)")}


def drafter_build(runtime, build):
    """Does an engine build take the words of drafter=? The pinned build (None) does; another by the release its label names."""
    since, tag = DRAFTER_SINCE.get(runtime, ((), None))
    release = re.search(tag, build or "") if tag else None
    return bool(tag) and (not build or bool(release) and tuple(map(int, release.groups())) >= since)


def drafter_build_error(rt, build):
    if not drafter_build(rt, build):
        return f"drafter=: engine-build={build} is older than the engine's words for it, or names no release"
    return ""


def windows_gguf(mid, opts, table=None):
    """The target repository and file, and the helper's settings. The PC stores files by name."""
    import drafters
    repo, _, stem = mid.rpartition("/")
    if "/" not in repo:
        repo, stem = mid, ""
    file = opts.get("file") or (stem and stem.removesuffix(".gguf") + ".gguf")
    table = drafters.load_table() if table is None else table
    entries = table.get("llama.cpp", {}).get(repo, {})
    own = opts.get("drafter-file")
    if not own:
        return repo, file, entries.get(file, {})
    if own not in entries:
        found = [name for name in entries if name.split("/")[-1] == own]
        if len(found) == 1:
            own, = found
    return repo, file, drafters.gguf_helper(repo, own, table, file)


def drafter_files(runtime, repo, where, table=None):
    """The files of a repository that hold a helper model "inside" the model's own file, or that are one "beside" it
    (models/drafters.json, written by scripts/drafters.py from the files' headers)."""
    if table is None:
        import drafters     # here: a list without such a row is checked without it
        table = drafters.load_table()
    return sorted(name for name, entry in table.get(runtime, {}).get(repo, {}).items() if entry["where"] == where)


def catalog_file(model_id):
    """The model file the Mac program loads for a catalog id: a Mac row names none."""
    with open(Path(__file__).resolve().parent.parent / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift", encoding="utf-8") as fh:
        entry = re.search(rf'id: "{re.escape(model_id)}",.*?primaryFile: "([^"]+)"', fh.read(), re.S)
    return entry and entry[1]


def drafter_error(plat, rt, mid, task, opts, mac_week=None, drafter_table=None):
    """Why a row with drafter= (or drafter-file=) cannot run, "" = it can."""
    if "drafter" not in opts:
        if rt == "mlx-vlm":
            return "mlx-vlm needs drafter=on|off on both halves"
        if "drafter-file" in opts:
            return "drafter-file= goes with drafter=on|off"
        if plat == "mac" and rt == "llama.cpp" and mid.count("/") == 2:
            import drafters
            repo, _, stem = mid.rpartition("/")
            if (repo, stem.removesuffix(".gguf") + ".gguf") in drafters.inside_models():
                try:
                    drafters.mac_gguf(mid)
                except ValueError:
                    return f"{mid} is listed only for a drafter=off and drafter=on pair"
        return ""
    if rt == "litert-lm-python" and plat == "mac":
        rt = "litert-lm"     # the same embedded helpers and pair rules
    if opts["drafter"] == "adaptive" and rt != "litert-lm":
        return f"drafter=adaptive is for LiteRT-LM only; {rt} cannot switch the helper model on and off as it runs"
    supported = ((plat == "mac" and rt in HELPER_PROGRAMS) or (plat == "ios" and rt in ("litert-lm", "mlx-swift"))
                 or rt in ("litert-lm", "llama.cpp") and (plat == "android" or plat == "windows" and opts.get("backend") != "npu"))
    if (why := NO_DRAFTER.get((plat, rt)) or NO_DRAFTER.get(rt)) or not supported:
        return f"drafter= on {plat} {rt}: {why or 'no runner here passes it on'}"
    if not drafter_text_task(task):
        return "drafter= needs a real text: the forced token counts say nothing of a guess, and LiteRT-LM refuses them with it"
    if plat == "mac" and rt in ("llama.cpp", "mlx-vlm"):
        if task not in TEXT_BUDGETS:
            return f"drafter= on Mac {rt} needs a task with a line in prompts/text/budgets.tsv, {task} has none"
        if not Path(ROOT, "prompts/text", task + ".txt").is_file():
            return f"drafter= on Mac {rt} needs the missing question file prompts/text/{task}.txt"
    files = drafter_files if drafter_table is None else partial(drafter_files, table=drafter_table)
    own = opts.get("drafter-file")
    if opts.get("anchor") == "1":
        return "drafter= needs both halves as measured rows; an anchor runs once"
    if rt in ("mlx-swift", "mlx-vlm"):
        if not own:
            return f"drafter= on {'iPhone' if plat == 'ios' else 'Mac'} MLX needs drafter-file=OWNER/NAME on both halves"
        if own not in files(rt, mid, "beside"):
            return f"drafter-file={own}: not a helper model in models/drafters.json (python3 scripts/drafters.py add {rt} {mid} {own})"
        return ""
    build = opts.get("engine-build") or (opts.get("beside") if plat == "windows" else None)
    if why := drafter_build_error(rt, build):
        return why
    if rt == "litert-lm" and own:
        return "drafter-file= is for llama.cpp: LiteRT-LM's helper model lies in the model's own file"
    if rt == "llama.cpp" and plat == "mac":
        import drafters
        if opts.get("beside") or opts.get("backend") or opts.get("file"):
            return "Mac llama.cpp drafter= runs the pinned llama-server on the GPU with the listed file, without beside=, backend= or file="
        try:
            if mac_week is None:
                drafters.mac_pair(mid, own, drafter_table)
            elif own:
                drafters.gguf_helper("/".join(mid.split("/")[:2]), own, drafter_table)
            elif "llama.cpp " + mid not in mac_week:
                # read_list checks these files against the model list at the same commit.
                return f"{mid} has no helper inside by this week's models/drafters.json"
        except ValueError as exc:
            return str(exc)
        return ""
    if plat == "android" and rt == "llama.cpp":
        import drafters
        table = drafters.load_table() if drafter_table is None else drafter_table
        entry = table.get(rt, {}).get(mid, {}).get(own or opts.get("file"), {})
        if "/" in (own or "") or entry.get("specType", "draft-mtp") != "draft-mtp" or "draftMax" in entry:
            return "on a phone llama.cpp takes only draft-mtp from the same repository, with its default number of guesses"
    if plat == "mac" and mac_week is not None:
        return "" if opts.get("exclude") or mid in mac_week else "drafter=: this file holds no helper model by models/drafters.json"
    file, repo = opts.get("file"), mid
    if plat == "windows" and rt == "llama.cpp":
        try:
            repo, file, helper = windows_gguf(mid, opts, drafter_table)
        except ValueError as exc:
            return str(exc)
        if file and (own or helper.get("where") == "inside"):
            return ""
    if plat == "mac":       # its row names the file with the model: an id of the Mac program, else OWNER/NAME/<file> (model_list.catalog_id)
        owner, name, rest = (mid.split("/", 2) + ["", ""])[:3]
        repo, file = f"{owner}/{name}", file or catalog_file(mid) or (rest and rest.removesuffix(".litertlm") + ".litertlm")
    beside = files(rt, repo, "beside")
    if not file:
        return "drafter= needs file=: which model file it is says whether it holds a helper model"
    if own and own not in beside:
        return f"drafter-file={own}: not a helper model in models/drafters.json (python3 scripts/drafters.py add {rt} {repo} {own})"
    if not own and file not in files(rt, repo, "inside"):
        return (f"drafter=: {file} holds no helper model by models/drafters.json"
                + (f"; name the one beside it: drafter-file={beside[0]}" if beside else f" (python3 scripts/drafters.py add {rt} {repo} {file} reads it)"))
    return ""


def stamped_release(version, tag):
    """The engineVersion a row with beside=<tag> stamps when its build is `version`: the release itself for that release's
    Snapdragon file too (conditions.engineBuild names the file), any other build's own name."""
    return tag if version == f"{tag}-snapdragon" else version


def is_release(engine_version, tag):
    """Whether ENGINE_VERSION, as a record has it, is release TAG: its name, or that of llama.cpp's Snapdragon build of it,
    whose records say <tag>-snapdragon."""
    return engine_version in (tag, f"{tag}-snapdragon")


# context-was: the context-tokens= a row had before; the tables show its older numbers under it until the first number
# with the new one is in (render_dashboard.context_of). No runner reads it.
CONTEXT_WAS = "context-was"
PAIR_MARKS = frozenset(("beside", CONTEXT_WAS))
INT_KEYS = {"runs", "context-tokens", CONTEXT_WAS, "max-tokens", "cooldown", "cool-wait",
            # llama.cpp's plain Android file on the CPU: -ub, the prompt tokens of one step (android/bench/run_cell.py
            # ubatch_problem). Not part of the cell's identity: one list measures a cell in one form
            "ubatch", "battery-max", "threads", "threads-prompt", "cpu-threads"}
FLAG_KEYS = {"anchor", "manual", "local", "first"}        # value must be 1
STR_KEYS = {"exclude", "exclude-on", "file", "backend", "recipe", "thinking", "engine-counters",
            "engine-build", "revision", "drafter", "drafter-file", "sampler", "forms",
            # a competitor's release newer than the bench's pin, shown beside the pinned row: the cell's slot is
            # "<arm> <tag>" and takes only records stamped engineVersion=<tag>; the standing cell of the same arm
            # and model leaves those records out (docs/dashboard-cells-v1.md, "A newer release beside the pinned row")
            "beside",
            "set",      # SETTINGS
            # DDP only: two rows with one pair=<label> (an old and a new file of one model, or one file on two engine
            # builds) run as one lab job on one unit, launches alternating, so their timing compares
            # (android/ddp/run_ddp.py; other routes run the rows as usual); with turns= as two rows of that job
            "pair",
            # rows that share turns=<label> are launched in turns. Mac: neighbouring rows of one task, forwards and then
            # backwards (A B C, C B A; scripts/bench_matrix_mac.sh). DDP: all rows of the label, whatever their runtime,
            # backend, build or file, run as one lab job on one unit, launch by launch in turns (android/ddp/turns.py)
            "turns",
            # litert-lm on Mac / iPhone: where a task run stops at its output budget — engine (the
            # default: the engine's maxOutputTokens, counters over exactly the budget, as the Android
            # CLI's --max_output_tokens rows) or drain (the legacy path: the app caps and drains)
            "output-cap",
            # a windows litert-lm backend=gpu row's GPU when it is not the one the engine takes by itself
            # (arm litert-lm-gpu-<adapter>; scripts/run_windows_matrix.py ADAPTERS)
            "adapter",
            # regime=warm: an android / windows litert-lm native-benchmark-<P>x<D> row on cpu / gpu measured after a
            # warmup iteration in the same process (android/bench/run_cell.py --regime warm,
            # --num_iterations=2, the record from iteration 2); cold = the default, every row before it
            "regime",
            # engine=package: a windows litert-lm row on cpu / gpu runs Google's own wheel, not the program built by
            # windows/build_litert_lm.ps1 (scripts/windows_package.py); same arm, a capture file of its own
            "engine"}
OUTPUT_CAPS = {"engine", "drain"}
REGIMES = {"cold", "warm"}
ENGINES = {"package"}
# adapter=igpu: the integrated GPU, reached through Windows' per-app graphics preference GpuPreference=1;
# on the tool's exe: LiteRT-LM's WebGPU path picks the discrete GPU by a power preference and no flag of the
# tool moves it (windows/README.md "Two GPUs")
ADAPTERS = {"igpu"}
BACKENDS = {"cpu", "gpu", "npu"}
# the yardstick and iPhone LiteRT-LM backends and the asr / vl instruments
CPU_GPU = {"cpu", "gpu"}
# an Android llama.cpp row: no backend= = the CPU arm `llama.cpp` (the pinned official CPU
# build, or with engine-build= another CPU build, e.g. one built from source, as a side
# build); backend=npu|gpu = a side build's Hexagon / Adreno OpenCL device, named by
# engine-build=<engine-pins.json key> (docs/dashboard-cells-v1.md "NPU and Android GPU rows")
ANDROID_LLAMA_BACKENDS = {"npu", "gpu"}
# an executorch row's backend= (arm executorch-<backend>, docs/executorch-arm-v1.md): the
# ExecuTorch delegate the runner build carries, per platform runner (android/bench/run_cell.py,
# scripts/executorch_mac.py)
EXECUTORCH_BACKENDS = {"android": {"xnnpack", "vulkan", "qnn"}, "mac": {"xnnpack", "mlx", "metal", "coreml"}}
# an iPhone executorch row: the app built from ios/BenchmarkApp/project-executorch.yml, the
# ExecuTorch SwiftPM runtime with the XNNPACK delegate only (docs/executorch-arm-v1.md "iPhone")
EXECUTORCH_BACKENDS["ios"] = {"xnnpack", "mlx"}
# runtimes whose backend= values are not BACKENDS: the ORT GenAI arm names its execution
# provider (cpu = the CPU EP; webgpu = the WebGPU plugin EP, Mac only); the Core AI stock arm
# names the Neural Engine its engine is pinned to (arm core-ai-ane, docs/coreai-arm-v1.md)
BACKENDS_OF = {"onnxruntime-genai": {"cpu", "webgpu"}, "core-ai": {"ane"}}
# per (platform, runtime) on top of those: a windows llama.cpp row's cuda, the CUDA release asset
# (arm llama.cpp-cuda; scripts/run_windows_matrix.py)
BACKENDS_OF_PLATFORM = {("windows", "llama.cpp"): BACKENDS | {"cuda"}}
# the Core AI stock arm's catalog ids: Apple's own exports on the stock path (bundle folders
# stock_*, CoreAIRuntime.bundleSpec), the export's KV allocation in the id
COREAI_STOCK_ID = re.compile(r"^core-ai/.+-stock-ctx(\d+|default)(?:-[a-z0-9]+)?$")
# onnxruntime-genai: the backends each platform has a published route for (the Android AAR
# and the iOS XCFramework are CPU-only), and the tasks of v1
ORTGENAI_BACKENDS = {"mac": {"cpu", "webgpu"}, "android": {"cpu"}, "ios": {"cpu"}}
ORTGENAI_TASKS = {"short-chat", "long-context-1024-gen256"}
HF_REVISION = re.compile(r"^[0-9a-f]{40}$")
LOCK_PATH = os.path.join(ROOT, "environment.lock.json")
BESIDE_PINS_PATH = os.path.join(ROOT, "ops", "beside-pins.json")


def litert_python_error(mid, task, file, revision):
    """The Mac Python driver opens one file in one local Hub snapshot."""
    if not re.fullmatch(r"[\w-][\w.-]*/[\w-][\w.-]*", mid):
        return "needs OWNER/REPO"
    if not re.fullmatch(r"[\w-][\w.+-]*\.litertlm", file or ""):
        return "needs file=NAME.litertlm"
    if not HF_REVISION.fullmatch(revision or ""):
        return "needs revision=<40-hex HF commit>"
    if task not in TEXT_BUDGETS and not re.fullmatch(r"native-benchmark-[1-9]\d*x[1-9]\d*", task):
        return "needs a text task with a budget or native-benchmark-<P>x<D>"


def mlxlm_versions(lock_path=LOCK_PATH, pins_path=BESIDE_PINS_PATH):
    """(the pinned MLX release of the mlx-lm arm, the releases registered beside it); None and an
    empty set for a registry that has none."""
    try:
        with open(lock_path) as fh:
            pinned = json.load(fh)["arms"]["mlx-lm"]["mac"]["engine_version"]
    except (OSError, ValueError, KeyError, TypeError):
        pinned = None
    try:
        with open(pins_path) as fh:
            beside = set((json.load(fh).get("mlx-lm") or {}).keys())
    except (OSError, ValueError, AttributeError):
        beside = set()
    return pinned, beside
# schedule.json device platform -> cells-file platform token
SCHEDULE_PLATFORM = {"iphone": "ios"}


def parse_exclude_on(value):
    """exclude-on=<device key>[,<key>…]:<reason>[;<device key>[,<key>…]:<reason>…] -> {key: reason}: the row
    stays in the file and runs on every other device; on the devices named by their
    ops/dashboard-v1/schedule.json key the Android runner skips it and the
    dashboards show the reason (docs/dashboard-cells-v1.md). Raises ValueError."""
    out = {}
    for group in re.split(r";(?=[\w,-]*:)", value):
        keys, sep, reason = group.partition(":")
        names = keys.split(",")
        if not sep or not reason or not all(names):
            raise ValueError(f"exclude-on={value!r} (want <device key>[,<key>…]:<reason>, more of them after a ;)")
        if len(set(names)) != len(names) or out.keys() & set(names):
            raise ValueError(f"exclude-on={value!r} names a device twice")
        out.update({k: reason for k in names})
    return out


def load_schedule_devices(path=DEFAULT_SCHEDULE):
    """schedule.json devices ({key: entry}); {} when the file is absent."""
    if not os.path.exists(path):
        return {}
    with open(path) as fh:
        return json.load(fh).get("devices", {})


def phone_limits(path=MODELS_PATH):
    """{device key: bytes}: the model file size limit this bench sets for each phone (models/tracked-models.json devices.<key>.max_file_bytes)."""
    with open(path, encoding="utf-8") as fh:
        return {k: d["max_file_bytes"] for k, d in json.load(fh)["devices"].items() if d["platform"] == "android"}


def size_exceptions(path=None):
    """The model files above a phone's limit that this phone runs all the same, by name (models/phone-size-exceptions.json); [] without
    the file. Raises ValueError on a line that is not whole."""
    path = path or EXCEPTIONS_PATH
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        rows = json.load(fh)["files"]
    for r in rows:
        if not (set(r) == {"phone", "engine", "place", "file", "bytes", "sha256", "allowed"} and r["engine"] in ("llama.cpp", "litert-lm")
                and r["place"] in ("cpu", "gpu", "npu") and type(r["bytes"]) is int and re.fullmatch(r"[0-9a-f]{64}", str(r["sha256"]))
                and re.fullmatch(r"\d{4}-\d\d-\d\d", str(r["allowed"]))):
            raise ValueError(f"{os.path.relpath(path, ROOT)}: a line is not whole: {r}")
    return rows


def let_through(rows, phone, engine, place, file, size, sha=None):
    """The line of size_exceptions() for this file (<repo>/<file>) in this place on this phone, None without one. No place = the CPU, as in
    a llama.cpp row. Without `sha` the bytes stand for the content: the runner compares the sha256 (named_on_phone)."""
    return next((r for r in rows if (r["phone"], r["engine"], r["place"], r["file"], r["bytes"]) == (phone, engine, place or "cpu", file, size)
                 and sha in (None, r["sha256"])), None)


def named_on_phone(rows, identifier, engine, place, file, size, sha, limits=None, schedule_path=DEFAULT_SCHEDULE):
    """What the runner prints before the first launch of a file above the limit that a line of size_exceptions() names on this phone
    (`identifier` = its ro.product.model); None when no line names it there. A phone the schedule does not know starts as without the
    lines, with a sentence that says what nobody checked. Raises ValueError when the copy on a phone of a line has another content."""
    if not rows:
        return None
    limits = phone_limits() if limits is None else limits
    keys = {k for k, d in load_schedule_devices(schedule_path).items() if d.get("identifier") == identifier}
    here = [r for r in rows if (r["engine"], r["place"], r["file"]) == (engine, place or "cpu", file)]
    if here and not keys:       # somebody else's phone: its limit is not known, and the lines are not about it
        return (f"{identifier} is not in {os.path.relpath(DEFAULT_SCHEDULE, ROOT)}: how large a model file it can load is not known, and the content of "
                f"{file} was not compared with {os.path.relpath(EXCEPTIONS_PATH, ROOT)}")
    named = [r for r in here if r["phone"] in keys and size > limits[r["phone"]]]
    if not named:
        return None
    r = named[0]
    if (r["bytes"], r["sha256"]) != (size, sha):
        raise ValueError(f"{file} on this phone has {size:,} bytes, sha256 {sha[:12]}: models/phone-size-exceptions.json lets through {r['bytes']:,} bytes, {r['sha256'][:12]}")
    return f"let through by name: {file}, {size:,} bytes, sha256 {sha[:12]}, {engine} on the {r['place'].upper()}: above the limit of {r['phone']} ({limits[r['phone']]:,}); since {r['allowed']}"


def phone_sizes():
    """{name on the phone: bytes} of the model files the lists name."""
    with open(SIZES_PATH, encoding="utf-8") as fh:
        return json.load(fh)["sizes"]


def file_bytes(mid, name, sizes):
    """The size of a row's model file, a folder's files together, from {name on the phone: bytes}; None when it is not there."""
    whole = f"{mid.replace('/', '_')}_{name}"
    folder = f"{mid.replace('/', '_')}_{os.path.basename(name)}/"
    if whole in sizes:
        return sizes[whole]
    inside = [n for k, n in sizes.items() if k.startswith((whole + "/", folder))]
    alike = [n for k, n in sizes.items() if k.endswith("_" + os.path.basename(name))]
    return sum(inside) or (max(alike) if alike else None)


def over_limit(name, size, key, limits):
    """Why a phone does not get a model file of this size, in words, "" when it may: the limit is this bench's own, set for safety; the phone may
    well load a larger file. One question for the lists of the schedule (limit_errors), for a list a job writes, and for
    the runner before it starts a row (android/bench/run_cell.py over_limit)."""
    if key not in limits:
        return f"no limit for {key} in models/tracked-models.json"
    return "" if size <= limits[key] else (f"{name} has {size:,} bytes, above the size limit this bench sets for {key} "
                                           f"({limits[key]:,}, models/tracked-models.json)")


def limit_errors(path, schedule_path=DEFAULT_SCHEDULE, limits=None, sizes=None, named=None):
    """A row of a list the weekly job runs on a phone, whose model file is larger than that phone's limit: the phone can go down
    with it. Such a row stays off that phone by exclude-on=, except where the file is let through by name (size_exceptions). A file no list of the schedule names has no phone to check."""
    if not (os.path.exists(schedule_path) and os.path.exists(MODELS_PATH)):     # a copy of this script beside a few lists only
        return []
    with open(schedule_path, encoding="utf-8") as fh:
        schedule = json.load(fh)
    here = os.path.join("matrices", os.path.basename(path))
    limits = phone_limits() if limits is None else limits
    changed = (schedule.get("for_now") or {}).get("devices") or {}
    phones = [k for k in limits if any(isinstance(e, dict) and e.get("cells") == here for d in (schedule["devices"].get(k) or {}, changed.get(k) or {}, (changed.get(k) or {}).get("week") or {})
                                       for part in ("split", "extra_cells", "first") for e in d.get(part) or [])]
    if not phones:
        return []
    if sizes is None:
        sizes = phone_sizes()
    errors = []
    named = size_exceptions() if named is None else named
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            words = line.split("#", 1)[0].split()
            opts = dict(w.partition("=")[::2] for w in words[4:])
            if words[:1] != ["android"] or "file" not in opts or "exclude" in opts:
                continue
            size = file_bytes(words[2], opts["file"], sizes)
            off = parse_exclude_on(opts["exclude-on"]) if "exclude-on" in opts else {}
            for k in phones:
                if k in off:
                    continue
                if size is None:
                    errors.append(f"{path}:{n}: no size of {opts['file']} in {os.path.relpath(SIZES_PATH, ROOT)}: add it")
                    break
                why = over_limit(opts["file"], size, k, limits)
                if why and not let_through(named, k, words[1], opts.get("backend"), f"{words[2]}/{opts['file']}", size):
                    errors.append(f"{path}:{n}: {why}: exclude-on={k}:{OVER_LIMIT}")
    return errors


def sampler_of(row):
    """The LiteRT-LM sampler named by a summary row or an Apple device record, or '' when unknown."""
    stamp = row.get("harness_stamp") or (row.get("metrics") or {}).get("harnessStamp") or ""
    if "+litert-top1" in stamp:
        return "top1"
    if "+litert-file-sampler" in stamp:
        return "file"
    # MediaPipeRuntime.nativeHarnessSuffix adds only the top1 override to the forced task's stamp.
    if "+litert-one-engine" in stamp and row.get("task", "").startswith("native-benchmark-"):
        if ((row.get("conditions") or {}).get("sampler") or "").startswith("model file") or any(
                word.startswith("sampler=model file") for word in (row.get("run_settings") or "").split("; ")):
            return "file"
    return ""


def without_mac_build(name, version, artifact):
    """The name before the runner added the program's own Metal build, if the record confirms it."""
    if name.startswith("litert-lm_") and version and METAL_FLAG.search(str(artifact or "")):
        ending = "_" + str(version).replace(".", "_") + "-metal.jsonl"
        if name.endswith(ending):
            return name.removesuffix(ending) + ".jsonl"
    return name


def mac_capture_name(rt, mid, task, opts):
    """The capture name assigned by bench_matrix_mac.sh's mac_cells and run_cell."""
    if rt == "litert-lm" and opts.get("backend") == "npu":
        rt = "litert-lm-npu"
    stem = f"{rt}_{mid}_{task}".replace("/", "_").replace(".", "_")
    if opts.get("backend"):
        stem += "_" + opts["backend"]
    if opts.get("ynnpack") == "1":
        stem += "_ynnpack"
    if opts.get("sampler"):
        stem += "_sampler-" + opts["sampler"]
    if opts.get("native-prompt") == "text":
        stem += "_prompt-text"
    if opts.get("drafter"):
        stem += "_drafter-" + opts["drafter"]
    if opts.get("context-tokens"):
        stem += "_ctx" + opts["context-tokens"]
    if opts.get("start"):
        stem += "_start" + opts["start"]
    if opts.get("beside"):
        stem += "_beside" + opts["beside"].replace(".", "_")
    if opts.get("engine-build"):
        stem += "_" + opts["engine-build"].replace(".", "_")
    if rt == "executorch":
        artifact = f"{opts.get('file', '')}|{opts.get('recipe', '')}"
    elif rt == "uzu":
        artifact = f"{opts.get('file', '')}|{opts.get('recipe', '')}|{opts.get('thinking', 'model-default')}"
    elif rt in ("litert-lm-npu", "litert-lm-python", "onnxruntime-genai", "mlx-lm", "mlx-vlm"):
        artifact = f"{opts.get('file', '')}|{opts.get('revision', '')}"
        if rt == "mlx-vlm":
            artifact += f"|{opts['drafter-file']}"
    else:
        artifact = None
    if artifact is not None:
        stem += "_" + hashlib.sha256(artifact.encode()).hexdigest()[:12]
    return stem + ".jsonl"


def cell_key(plat, rt, mid, task, opts):
    """The identity of a cell: two lines of one file with the same key are a duplicate cell."""
    # context-tokens is part of the cell identity: the Mac runner keys the
    # capture file on it, so one cell at two allocations is two cells; so is a
    # windows GPU row's adapter= (another arm, another capture file)
    key = (plat, rt, mid, task, opts.get("backend", ""),
            opts.get("context-tokens", ""), opts.get("file", ""), opts.get("recipe", ""),
            opts.get("thinking", "model-default") if rt == "uzu" else "",
            opts.get("ynnpack", ""), opts.get("adapter", ""),
            # the release's library and the Metal build of its source are two arms of one model file on a Mac
            opts.get("engine-build", "") if plat == "mac" else "",
            # a warm row and a cold row of one cell are two cells (run_cell.capture_stem)
            opts.get("regime", "cold"),
            # the two halves of a pair with and without a helper model, and the row without the word (run_cell.arm_name)
            opts.get("drafter", ""),
            # the maker's package and our own build of one release are two cells of one arm
            opts.get("engine", ""),
            # a beside= line is another slot of the same cell (the newer release's records)
            opts.get("beside", ""),
            # a thread count that was asked for (another arm)
            opts.get("cpu-threads", ""))
    if rt == "litert-lm-python":
        key += (opts.get("revision", ""),)
    return key + tuple(opts[k] for k in ("sampler", "set") if k in opts) + (("native-prompt=text",) if opts.get("native-prompt") == "text" else ())


# the processors of the bench's Windows PC (Core Ultra 9 386H, no second thread on any of its cores)
WINDOWS_CPU_THREADS = 16


def row_threads(plat, rt, opts):
    """What is wrong with threads= and threads-prompt= of a row, in words. They say how many CPU threads the row's engine runs
    with, and the row stays the engine's own cell (cpu-threads=<N> makes another one, for a trial): the record names the number,
    and so does its harnessStamp. threads= is the count of the reply, and of the prompt too where threads-prompt= is not there;
    LiteRT-LM has one count for both."""
    got = {k: opts[k] for k in ("threads", "threads-prompt") if k in opts}
    if not got:
        return []
    out = []
    backend = opts.get("backend")
    if plat == "mac":
        if rt != "executorch" or backend != "xnnpack":
            out.append("threads= is only allowed on Mac ExecuTorch rows with backend=xnnpack.")
    elif plat != "windows" or not (rt == "llama.cpp" and not backend or rt == "litert-lm" and backend == "cpu"):
        out.append("threads= is an option of the windows CPU rows of litert-lm and llama.cpp")
    if "threads-prompt" in got and (plat != "windows" or rt != "llama.cpp" or "threads" not in got):
        out.append("threads-prompt= goes with threads= on a Windows llama.cpp CPU row.")
    if "cpu-threads" in opts:
        out.append("threads= and cpu-threads= are two ways to say one thing")
    limit = 32 if plat == "mac" else WINDOWS_CPU_THREADS
    for k, v in got.items():
        try:
            count = int(v) if str(v).isdecimal() else 0
        except ValueError:
            count = 0
        if not 1 <= count <= limit:
            out.append(f"{k}={v}: the count must be a whole number from 1 to {limit}.")
    return out


def parse_line(line):
    """-> (platform, runtime, model_id, task, opts_dict) or raises ValueError."""
    parts = line.split()
    if len(parts) < 4:
        raise ValueError(f"need at least 4 columns, got {len(parts)}")
    plat, rt, mid, task = parts[:4]
    opts = {}
    for kv in parts[4:]:
        if "=" not in kv:
            raise ValueError(f"option {kv!r} is not key=value")
        k, v = kv.split("=", 1)
        if k in opts:
            raise ValueError(f"duplicate option {k!r}")
        if k == "backend" and rt == "executorch":
            # executorch names its delegate (validate_file checks it per platform)
            if not v:
                raise ValueError("backend= needs a value")
            opts[k] = v
            continue
        if k == "native-prompt":
            if plat not in ("mac", "ios", "android", "windows", "linux", "linux-cpu") or rt != "litert-lm" or not NATIVE_TASK.fullmatch(task) or v != "text":
                raise ValueError("native-prompt=text needs a LiteRT-LM native benchmark")
        elif k == "mlx-native-step":
            if plat not in ("mac", "ios") or rt != "mlx-swift" or not NATIVE_TASK.fullmatch(task):
                raise ValueError("mlx-native-step= needs a Mac or iPhone mlx-swift native benchmark")
            if v != "package" and not (re.fullmatch(r"[1-9][0-9]{0,3}", v) and int(v) <= 1023):
                raise ValueError(f"mlx-native-step={v!r} (want package or 1 to 1023)")
        elif k == "start" and plat in ("mac", "ios"):
            if not v.isdigit() or int(v) < 1:
                raise ValueError(f"start={v!r} must be a positive number")
        elif k == "passes" and plat == "windows":
            if v not in ("4", "5"):
                raise ValueError("Windows passes must be 4 or 5")
        elif k in INT_KEYS:
            if not v.isdigit() and not (plat == "mac" and k in ("threads", "threads-prompt")):
                raise ValueError(f"{k}={v!r} is not an integer")
        elif k == "ynnpack" and plat == "android":
            if v not in ("1", "0"):
                raise ValueError(f"ynnpack={v!r} (want 1|0)")
        elif k in FLAG_KEYS or k == "ynnpack":
            if v != "1":
                raise ValueError(f"{k}={v!r} (flags take only =1)")
        elif k in STR_KEYS:
            if not v:
                raise ValueError(f"{k}= needs a value")
            allowed = BACKENDS_OF_PLATFORM.get((plat, rt)) or BACKENDS_OF.get(rt, BACKENDS)
            if k == "backend" and v not in allowed:
                raise ValueError(f"backend={v!r} (want {'|'.join(sorted(allowed))})")
            if k == "exclude-on":
                parse_exclude_on(v)
            if k == "output-cap" and v not in OUTPUT_CAPS:
                raise ValueError(f"output-cap={v!r} (want {'|'.join(sorted(OUTPUT_CAPS))})")
            if k == "adapter" and v not in ADAPTERS:
                raise ValueError(f"adapter={v!r} (want {'|'.join(sorted(ADAPTERS))})")
            if k == "regime" and v not in REGIMES:
                raise ValueError(f"regime={v!r} (want {'|'.join(sorted(REGIMES))})")
            if k == "sampler" and v not in ("file", "top1"):
                raise ValueError(f"sampler={v!r} (want file|top1)")
            if k == "drafter" and v not in DRAFTER_MODES:
                raise ValueError(f"drafter={v!r} (want on|off|adaptive)")
            if k == "engine" and v not in ENGINES:
                raise ValueError(f"engine={v!r} (want {'|'.join(sorted(ENGINES))})")
            if k == "forms" and not re.fullmatch(r"[a-z0-9][a-z0-9._+-]*", v):
                raise ValueError(f"forms={v!r} (want a word for the trial: webgpu-and-metal)")
            if k == "beside" and not BESIDE_TAG.match(v):
                raise ValueError(f"beside={v!r} (want a release tag: v1.6.0, b13368)")
        else:
            raise ValueError(f"unknown option key {k!r}")
        opts[k] = v
    if "sampler" in opts:
        if (plat not in ("mac", "ios") or rt != "litert-lm" or opts.get("backend", "gpu") not in CPU_GPU
                or not (task.startswith(("short-chat", "long-context")) or NATIVE_TASK.match(task))):
            raise ValueError("sampler= needs a Mac or iPhone LiteRT-LM text or native benchmark row on the CPU or GPU")
        if "drafter" in opts and opts["sampler"] != "top1":
            raise ValueError("drafter= always takes the most likely token, so sampler=file cannot run")
    if plat == "windows" and rt == "llama.cpp" and "drafter" in opts and opts.get("backend") == "cpu":
        del opts["backend"]  # The Windows CPU arm is the bare runtime.
    return plat, rt, mid, task, opts


MODEL_SIZE = re.compile(r"([a-z]+(?:[\d.]+|-\d)?)-(e?\d+(?:\.\d+)?[bm])(?![a-z0-9])")


def rest_errors(rests):
    """The rest between passes of the ios CPU text rows of one file, (where, model id, seconds or 0) each: all rows rest or
    none does, and every engine's row of one model (family and size as the id has them) rests for the same time."""
    out, by_model = [], {}
    for where, mid, seconds in rests:
        if bool(seconds) != bool(rests[0][2]):
            out.append(f"{where}: cool-wait= on some of the ios CPU text rows only ({rests[0][0]} "
                       f"{'has' if rests[0][2] else 'has none'}): one engine would rest and the other not")
        m = MODEL_SIZE.search(mid.lower())
        first, want = by_model.setdefault(m.groups() if m else mid, (where, seconds))
        if seconds and want and seconds != want:
            out.append(f"{where}: cool-wait={seconds}, but {first} has {want} for the same model")
    return out


def twin_of(line, options):
    """LINE with OPTIONS in place of its own. A beside line has no context history of its own."""
    for key, value in options.items():
        line, there = re.subn(rf"(?<!\S){re.escape(key)}=\S+", lambda _: f"{key}={value}", line)
        if not there:
            line += f" {key}={value}"
    row, mark, comment = line.partition("#")
    if re.search(r"(?<!\S)beside=", row):
        row = re.sub(rf"\s+{CONTEXT_WAS}=\S+", "", row)
    return row + mark + comment


def same_line(opts):
    """The options that must agree between the two releases of a Mac row."""
    return {k: v for k, v in opts.items() if k not in PAIR_MARKS and k != "anchor"}


def mlx_programs():
    """The mlx-swift releases ops/beside-pins.json names a Mac program for. The others can come as published programs."""
    try:
        with open(BESIDE_PINS_PATH, encoding="utf-8") as fh:
            return set(json.load(fh).get("mlx-swift", {}))
    except (OSError, ValueError):
        return set()


def mac_pair_errors(rt, mid, task, opts, above):
    """What is wrong with a mac beside= line of a yardstick runtime, given the mac line above it."""
    out = []
    if above is None or above[:3] != (rt, mid, task) or "beside" in above[3] or same_line(above[3]) != same_line(opts):
        out.append("a mac beside= line of litert-lm, llama.cpp and mlx-swift comes right after its pinned line, with the "
                   "same options: the two run in turns as one pair (scripts/mac_beside.py)")
    if not task.startswith(MAC_BESIDE_TASKS):
        out.append(f"beside= pairs on the Mac are for native-benchmark-, short-chat and long-context- tasks (got {task!r})")
    if not MAC_BESIDE_TAGS[rt].match(opts["beside"]):
        out.append(f"beside={opts['beside']} is no release of {rt} (v0.21.0 LiteRT-LM, b13368 llama.cpp, 0.33.0 MLX Swift)")
    if opts.get("anchor") or opts.get("backend") == "npu" or "ynnpack" in opts:
        out.append("a mac beside= line is no anchor, and no NPU or YNNPACK row (the released programs have neither)")
    return out


def iphone_drafter_args(rt, opts):
    """The app's arguments for a helper row, including its warm-up."""
    mode = opts.get("drafter")
    if not mode:
        return ()
    if rt == "mlx-swift":
        return "--mlx-drafter", mode, "--mlx-drafter-model", opts["drafter-file"]
    return "--litert-drafter", mode


def drafter_pair(plat, arm, mid, task, opts):
    """What must be the same on the two halves of a pair."""
    rt = plain_arm(arm)
    ignored = ("drafter",) if plat == "windows" or plat in ("mac", "ios") and rt != "litert-lm" else ("drafter", "drafter-file")
    return plat, rt, mid, task, tuple(sorted((k, v) for k, v in opts.items() if k not in ignored))


def iphone_turns(rows):
    """Attached phones alternate sampler, drafter and prompt pairs.
    Other turns labels schedule lab jobs, which may span several tasks.
    """
    modes, keys = {}, []
    for rt, mid, task, opts in rows:
        key = (opts.get("turns"), rt, mid, task, opts.get("backend"), opts.get("context-tokens"))
        modes.setdefault(key, set()).add(opts.get("native-prompt"))
        keys.append((key, opts))
    for key, opts in keys:
        yield opts.get("turns") if opts.get("sampler") or opts.get("drafter") or len(modes[key]) > 1 else None


def one_token(rt, mid, task, opts):
    """What the weekly lists say of a row that has LiteRT-LM read one repeated token with a mixture of experts (model_list.asks_one_token), else "". A copy of
    this file can run alone, without the list of models; then nobody knows."""
    if rt != "litert-lm" or not NATIVE_TASK.match(task) or "native-prompt" in opts:
        return ""
    try:        # model_list and its own modules read files of models/, some when they are loaded and some when they are asked
        import model_list
        return model_list.ONE_TOKEN if model_list.asks_one_token(rt, mid, task, opts) else ""
    except (ImportError, FileNotFoundError):
        return ""


def drafter_pairs(halves, errors):
    paired_kinds = set()
    for (_, _, _, task, _), found in halves.items():
        if len(found) == 2 and "off" in found:
            paired_kinds.add(task)
        elif len(found) == 1:
            half, where = next(iter(found.items()))
            need = "on (or drafter=adaptive on LiteRT-LM)" if half == "off" else "off"
            errors.append(f"{where}: drafter={half} stands alone: the same row with drafter={need} belongs into this file")
        elif len(found) == 3:
            errors.append(f"{found['adaptive']}: all three drafter= modes are listed; pair off with either on or adaptive")
        else:
            errors.append(f"{found['adaptive']}: a pair needs drafter=off with either on or adaptive")
    return paired_kinds


def validate_file(path, catalog=None, require_anchor=False, schedule_path=DEFAULT_SCHEDULE, *, mac_week=None, drafter_table=None, fragment=False):
    errors, warnings = [], []
    devices = None  # schedule.json devices, read at the first exclude-on= row
    seen = {}
    mac_line = None  # (runtime, model, task, options) of the mac line above, for a pair's second line
    anchors_by_platform = set()
    platforms_in_file = set()
    rests = []  # (where, model id, cool-wait) of the ios CPU text rows
    captures = {}
    halves = {}  # {(a row without its drafter=, its other options): {mode: where}}
    plain_kinds = []
    plain_mac = {}
    apple_rows = {"mac": [], "ios": []}  # line number and row in launch order
    with open(path) as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            where = f"{path}:{lineno}"
            try:
                plat, rt, mid, task, opts = parse_line(line)
            except ValueError as e:
                errors.append(f"{where}: {e}")
                continue
            if plat not in PLATFORMS:
                errors.append(f"{where}: unknown platform {plat!r}")
            if rt not in RUNTIMES:
                errors.append(f"{where}: unknown runtime {rt!r}")
            # cool-wait=<s>: the iPhone app's pause (longer while the phone is warm; scripts/bench_matrix_iphone.sh), before
            # every pass of a protocol row (--native-cool-wait) or between the passes of a CPU text row (--cool-wait).
            # Back to back, a CPU row falls from pass to pass on every engine, the thermal state still nominal, so the CPU
            # text rows of one file rest alike (rest_errors).
            cpu_text = plat == "ios" and not NATIVE_TASK.match(task) and (
                opts.get("backend") == "cpu" or rt in ("executorch", "onnxruntime-genai"))
            if cpu_text:
                rests.append((where, mid, int(opts.get("cool-wait", 0))))
            if said := one_token(rt, mid, task, opts):
                warnings.append(f"{where}: {said}")       # a warning: an earlier list runs again as it was, and its numbers say so
            if "cool-wait" in opts and not cpu_text and not (
                    plat == "ios" and rt in ("litert-lm", "mlx-swift", "llama.cpp") and NATIVE_TASK.match(task)):
                errors.append(f"{where}: cool-wait= is for ios CPU text rows and for ios litert-lm / mlx-swift / "
                              "llama.cpp native-benchmark rows only")
            elif "cool-wait" in opts and int(opts["cool-wait"]) < 1:
                errors.append(f"{where}: cool-wait must be positive")
            if "battery-max" in opts and (plat != "android" or opts.get("anchor") or any(
                    t.match(task) for t in (ASR_TASK, VL_TASK, TTS_TASK, ENDURANCE_TASK))):
                errors.append(f"{where}: battery-max= is for android rows of android/bench/run_campaign.py (no anchor=1, "
                              "no speech, picture or endurance task)")
            elif "battery-max" in opts and not 25 <= int(opts["battery-max"]) <= 45:
                errors.append(f"{where}: battery-max={opts['battery-max']} is not between 25 and 45 (degrees C)")
            if CONTEXT_WAS in opts and ("beside" in opts or not int(opts[CONTEXT_WAS])
                                        or int(opts.get("context-tokens", "0")) in (0, int(opts[CONTEXT_WAS]))):
                errors.append(f"{where}: context-was=<the row's context before> needs another context-tokens= beside it, "
                              "on a row without beside=")
            if rt == "uzu":
                if plat != "mac":
                    errors.append(f"{where}: uzu v1 is Mac-only")
                if task not in {"short-chat", "long-context-2048-gen256"}:
                    errors.append(f"{where}: unsupported uzu task {task!r}")
                if int(opts.get("runs", "1")) < 1 or ("context-tokens" in opts and int(opts["context-tokens"]) < 1):
                    errors.append(f"{where}: uzu runs/context-tokens must be positive")
                if task == "long-context-2048-gen256" and not int(opts.get("context-tokens", "0")):
                    errors.append(f"{where}: uzu long-context needs a positive context-tokens allocation")
                if not opts.get("recipe") or opts["recipe"].lower() in {"int4", "4bit", "4-bit"}:
                    errors.append(f"{where}: uzu needs recipe=<converter-or-publisher-recipe>, not a bare bit width")
                if mid.startswith("own-export/") and not opts.get("file"):
                    errors.append(f"{where}: uzu own export needs file=<export-directory>")
                if opts.get("thinking", "model-default") not in {"off", "model-default"}:
                    errors.append(f"{where}: uzu thinking= must be off|model-default")
            elif rt == "executorch":
                if plat not in EXECUTORCH_BACKENDS:
                    errors.append(f"{where}: executorch v1 rows are android / mac (android/bench/run_cell.py, "
                                  "scripts/executorch_mac.py)")
                elif opts.get("backend") not in EXECUTORCH_BACKENDS[plat]:
                    errors.append(f"{where}: executorch needs backend=<"
                                  f"{'|'.join(sorted(EXECUTORCH_BACKENDS[plat]))}> on {plat} (arm identity)")
                if NATIVE_TASK.match(task):
                    # et_native_bench over llama_main's runner components (android/bench/run_cell.py):
                    # token ids in one prefill call, decode that ignores EOS; Qwen 3 exports, Android
                    if plat != "android":
                        errors.append(f"{where}: an executorch {task} row runs on android only "
                                      "(et_native_bench through android/bench/run_cell.py)")
                    elif not re.search(r"qwen3(?:[._]5)?[-_]", opts.get("file", "").lower()):
                        errors.append(f"{where}: an executorch {task} row runs et_native_bench over "
                                      "llama_main's components: Qwen 3 exports only")
                elif task not in EXECUTORCH_TASKS:
                    errors.append(f"{where}: unsupported executorch task {task!r}")
                if opts.get("local") != "1" or not opts.get("file", "").endswith(".pte"):
                    errors.append(f"{where}: executorch runs an own export: local=1 file=<name>.pte "
                                  "(under ET_MODEL_DIR)")
                if not opts.get("recipe") or opts["recipe"].lower() in {"int4", "4bit", "4-bit", "8da4w"}:
                    errors.append(f"{where}: executorch needs recipe=<alias> (parsers.EXECUTORCH_RECIPES), "
                                  "not a bare bit width")
                # the KV allocation is fixed at export: the model id states it, a context-tokens=
                # names the same number, and the 1K task's rows name it as the other arms' do
                exported = re.search(r"-ctx(\d+)$", mid)
                if not exported:
                    errors.append(f"{where}: executorch model id must end in -ctx<N> (the export's allocation)")
                elif "context-tokens" in opts and opts["context-tokens"] != exported.group(1):
                    errors.append(f"{where}: context-tokens={opts['context-tokens']} but the export "
                                  f"allocates {exported.group(1)} (model id)")
                if task == "long-context-1024-gen256" and "context-tokens" not in opts:
                    errors.append(f"{where}: executorch long-context-1024-gen256 needs context-tokens=<the "
                                  "export's allocation>")
                if "max-tokens" in opts:
                    errors.append(f"{where}: executorch takes the task budget (prompts/text/budgets.tsv), "
                                  "not max-tokens=")
                if plat == "mac" and not opts.get("exclude") and int(opts.get("runs", "4")) < 2:
                    errors.append(f"{where}: a mac executorch row needs runs>=2 (run 1 cold, the rest "
                                  "warm: the Mac headline is warm)")
            elif "recipe" in opts and not (TTS_TASK.match(task) and plat == "android"):
                errors.append(f"{where}: recipe= currently belongs to uzu cells and android "
                              "tts-rtf-* rows only")
            # an iPhone executorch row: the app records the cell's context-tokens= as the run's
            # KV allocation (BenchmarkRunner contextTokensConfigured; without it, its own
            # estimate), so every row names the export's; run 1 is cold, runs 2..N warm in the
            # same app process
            if plat == "ios" and rt == "executorch":
                if "context-tokens" not in opts:
                    errors.append(f"{where}: an ios executorch row needs context-tokens=<the export's "
                                  "allocation> on every task (the app records the cell's value)")
                if not opts.get("exclude") and int(opts.get("runs", "4")) < 2:
                    errors.append(f"{where}: an ios executorch row needs runs>=2 (run 1 cold, the rest warm)")
            if rt != "uzu" and "thinking" in opts:
                errors.append(f"{where}: thinking= currently belongs to uzu cells only")
            mac_npu = plat == "mac" and rt == "litert-lm" and opts.get("backend") == "npu"
            if mac_npu:
                # Only the pinned CoreAI file has this recipe and KV allocation.
                import litertlm_npu_mac as npu
                if mid != npu.MODEL or task not in (npu.SHORT, npu.TEXT, npu.NATIVE):
                    errors.append(f"{where}: Mac LiteRT-LM NPU needs {npu.MODEL} and {npu.SHORT}, {npu.TEXT} or {npu.NATIVE}")
                for key, want in (("context-tokens", str(npu.CONTEXT)), ("file", npu.FILE), ("revision", npu.REVISION)):
                    if opts.get(key) != want:
                        errors.append(f"{where}: Mac LiteRT-LM NPU needs {key}={want}")
                if int(opts.get("runs", "1")) < 1 or "output-cap" in opts or "engine-counters" in opts:
                    errors.append(f"{where}: Mac LiteRT-LM NPU needs positive runs and uses fixed engine counters and cap")
            elif rt == "onnxruntime-genai":
                # Every budget is explicit (docs/ortgenai-arm-v1.md): the backend is arm
                # identity, file= is the GenAI folder in the repo, revision= its HF commit
                # (one per repo: the three onnx-community Qwen3 repos have three), and
                # context-tokens= the max_length the KV cache is allocated for. An excluded
                # row (no published folder) keeps backend= and context-tokens= only.
                if plat not in ORTGENAI_BACKENDS:
                    errors.append(f"{where}: onnxruntime-genai runs on mac / android / ios")
                elif opts.get("backend") not in ORTGENAI_BACKENDS[plat]:
                    errors.append(f"{where}: onnxruntime-genai on {plat} needs backend="
                                  f"{'|'.join(sorted(ORTGENAI_BACKENDS[plat]))} (arm identity)")
                # a native-benchmark-<P>x<D> row runs the engine's own model_benchmark (forced counts,
                # token ids, no text) on Android only (android/bench/run_cell.py engine_command)
                if NATIVE_TASK.match(task):
                    if plat != "android":
                        errors.append(f"{where}: an onnxruntime-genai native-benchmark row runs on android only "
                                      "(model_benchmark through android/bench/run_cell.py)")
                elif task not in ORTGENAI_TASKS:
                    errors.append(f"{where}: onnxruntime-genai v1 tasks are {', '.join(sorted(ORTGENAI_TASKS))} "
                                  "or native-benchmark-<P>x<D> (android)")
                if not int(opts.get("context-tokens", "0")):
                    errors.append(f"{where}: onnxruntime-genai needs context-tokens=<max_length> "
                                  "(the KV allocation; past_present_share_buffer allocates it up front)")
                if not opts.get("exclude"):
                    local = opts.get("file", "").startswith(("/", "~"))
                    if not opts.get("file"):
                        errors.append(f"{where}: onnxruntime-genai needs file=<GenAI folder in the repo> "
                                      "(quant-per-arm-rule: the recipe travels with the row)")
                    if not local and not HF_REVISION.match(opts.get("revision", "")):
                        errors.append(f"{where}: onnxruntime-genai needs revision=<the 40-hex HF commit of the repo>")
            elif rt == "litert-lm-python":
                if plat != "mac":
                    errors.append(f"{where}: {rt} is Mac-only")
                if why := litert_python_error(mid, task, opts.get("file"), opts.get("revision")):
                    errors.append(f"{where}: {rt} {why}")
                if int(opts.get("runs", "1")) < 1 or int(opts.get("context-tokens", "1")) < 1:
                    errors.append(f"{where}: {rt} runs and context-tokens must be positive")
                for key in ("beside", "recipe", "output-cap", "engine-counters", "local"):
                    if key in opts:
                        errors.append(f"{where}: {rt} takes no {key}=")
            elif rt in ("mlx-lm", "mlx-vlm"):
                # One local MLX folder per row (file=, absolute or ~) or the HF cache snapshot of one
                # commit (revision=): the instrument never downloads. The version is the registry's:
                # the pin, or beside=<a release ops/beside-pins.json registers under mlx-lm>.
                if plat != "mac":
                    errors.append(f"{where}: {rt} is Mac-only (scripts/mlxlm_mac.py)")
                if rt == "mlx-lm" and task not in MLXLM_TASKS:
                    errors.append(f"{where}: mlx-lm v1 tasks are {', '.join(sorted(MLXLM_TASKS))} (got {task!r})")
                if not opts.get("exclude"):
                    has_file, has_rev = bool(opts.get("file")), bool(opts.get("revision"))
                    if rt == "mlx-vlm" and (has_file or not has_rev):
                        errors.append(f"{where}: mlx-vlm needs revision=<the 40-hex HF commit of the repo>")
                    elif has_file == has_rev:
                        errors.append(f"{where}: mlx-lm needs exactly one of file=<local MLX folder> or "
                                      "revision=<the 40-hex HF commit of the repo>")
                    elif has_file and not opts["file"].startswith(("/", "~")):
                        errors.append(f"{where}: mlx-lm file= is a local folder path (absolute or ~)")
                    elif has_rev and not HF_REVISION.match(opts["revision"]):
                        errors.append(f"{where}: {rt} revision= must be a 40-hex HF commit")
                for key in ("backend", "context-tokens", "max-tokens", "output-cap", "engine-build", "recipe"):
                    if key in opts:
                        errors.append(f"{where}: {rt} takes no {key}= (one GPU backend, the task budget, "
                                      "the folder's own allocation)")
                if int(opts.get("runs", "1")) < 1:
                    errors.append(f"{where}: {rt} runs must be positive")
                if rt == "mlx-vlm" and opts.get("beside"):
                    errors.append(f"{where}: mlx-vlm takes no beside= (one registered environment)")
                elif opts.get("beside"):
                    pinned, registered = mlxlm_versions()
                    if opts["beside"] == pinned:
                        errors.append(f"{where}: beside={opts['beside']} is the pinned mlx-lm release "
                                      "(environment.lock.json arms.mlx-lm.mac)")
                    elif opts["beside"] not in registered:
                        errors.append(f"{where}: beside={opts['beside']} is not an mlx-lm release in "
                                      f"ops/beside-pins.json (registered: {', '.join(sorted(registered)) or 'none'})")
            elif "revision" in opts and plat != "linux":
                if plat != "android" or rt not in ("litert-lm", "llama.cpp"):
                    errors.append(f"{where}: revision= is for onnxruntime-genai, mlx-lm, Mac LiteRT-LM NPU and Android LiteRT-LM "
                                  "or llama.cpp, or linux cells only")
                elif not opts.get("file") or not HF_REVISION.match(opts["revision"]):
                    errors.append(f"{where}: revision= on Android needs file= and a 40-hex HF commit")
            if rt == "core-ai":
                # The stock arm (docs/coreai-arm-v1.md): Apple's own exports on the stock path stamp
                # core-ai-ane (CoreAIRuntime.recordRuntimeLabel), so backend=ane names the arm and
                # goes with a stock id both ways (a stock row without it would never meet its
                # records); the export fixes the KV allocation (the id's ctx); the app's
                # --coreai-native-benchmark measures the stock path only. Rows without backend= are
                # the own-export arm (v2), unchanged.
                stock = COREAI_STOCK_ID.match(mid)
                if opts.get("backend") and plat not in ("mac", "ios"):
                    errors.append(f"{where}: core-ai backend=ane is a mac / ios row (the Core AI stock arm)")
                if bool(stock) != (opts.get("backend") == "ane"):
                    errors.append(f"{where}: core-ai backend=ane and a stock id (core-ai/<model>-stock-ctx<N>) "
                                  "go together (the stock path stamps core-ai-ane; an own export stamps core-ai)")
                if (stock and stock.group(1).isdigit() and "context-tokens" in opts
                        and opts["context-tokens"] != stock.group(1)):
                    errors.append(f"{where}: context-tokens={opts['context-tokens']} but the export "
                                  f"allocates {stock.group(1)} (model id)")
                if NATIVE_TASK.match(task) and plat == "ios" and not stock:
                    errors.append(f"{where}: an ios core-ai native-benchmark row needs a stock id (the app's "
                                  "--coreai-native-benchmark measures Apple's export on the stock path only)")
            if (task not in TASKS and not NATIVE_TASK.match(task)
                    and not ENDURANCE_TASK.match(task)):
                errors.append(f"{where}: unknown task {task!r}")
            if ENDURANCE_TASK.match(task) and rt != "litert-lm":
                errors.append(f"{where}: endurance-chat is litert-lm-only "
                              "(needs a persistent conversation + per-turn "
                              "engine counters; methodology/endurance.md)")
            if ENDURANCE_TASK.match(task) and opts.get("runs", "1") != "1":
                errors.append(f"{where}: endurance cells take runs=1 — one "
                              "session per cell; sessions are never pooled")
            if "ynnpack" in opts and (ASR_TASK.match(task) or VL_TASK.match(task)):
                errors.append(f"{where}: asr-rtf-* and vl-* runners do not support ynnpack=")
            if ASR_TASK.match(task):
                # v1 instrument = LiteRT-LM's own ASR CLI on the Mac; the litert
                # backend is arm identity (litert-lm-cpu / -gpu never pool) and
                # file= names the artifact (the recipe is stated per row).
                if rt != "litert-lm" or plat not in ("mac", "android", "ios"):
                    errors.append(f"{where}: asr-rtf-* is a mac / android / ios litert-lm cell in v1 "
                                  "(scripts/asr_rtf_mac.py, scripts/asr_rtf_android.py, "
                                  "scripts/asr_rtf_iphone.py; docs/asr-rtf-v1.md)")
                if opts.get("backend") not in CPU_GPU:
                    errors.append(f"{where}: asr-rtf-* needs backend=cpu|gpu (arm identity)")
                if not opts.get("file"):
                    errors.append(f"{where}: asr-rtf-* needs file=<artifact> "
                                  "(quant-per-arm-rule: the recipe travels with the row)")
            if VL_TASK.match(task):
                # v1 instrument = LiteRT-LM's own CLI on the Mac and, built for
                # android_arm64, on a phone; backend is arm identity, file= names
                # the .litertlm (recipe per row).
                if rt != "litert-lm" or plat not in ("mac", "android"):
                    errors.append(f"{where}: vl-* is a mac / android litert-lm cell in v1 "
                                  "(scripts/vl_response_mac.py, scripts/vl_response_android.py; "
                                  "docs/vl-response-v1.md)")
                if opts.get("backend") not in CPU_GPU:
                    errors.append(f"{where}: vl-* needs backend=cpu|gpu (arm identity)")
                if not opts.get("file"):
                    errors.append(f"{where}: vl-* needs file=<artifact.litertlm>")
            if TTS_TASK.match(task):
                # v1 instrument = the model's public LiteRT reference pipeline on the
                # CPU (runtime `litert`): the Python sample on the Mac, the sample's
                # own Android app on a phone; file= names the talker recipe.
                if rt != "litert" or plat not in ("mac", "android"):
                    errors.append(f"{where}: tts-rtf-* is a mac / android `litert` cell in v1 "
                                  "(scripts/tts_rtf_mac.py, scripts/tts_rtf_android.py; docs/tts-rtf-v1.md)")
                if not opts.get("file"):
                    errors.append(f"{where}: tts-rtf-* needs file=<talker artifact> "
                                  "(quant-per-arm-rule: the recipe travels with the row)")
                # the graph set beside the talker: absent = the sample's default set;
                # the fast graphs are the one other set the Android app can select
                # (scripts/tts_rtf_android.py RECIPES; docs/tts-rtf-v1.md)
                if "recipe" in opts and opts["recipe"] not in TTS_RECIPES:
                    errors.append(f"{where}: tts-rtf-* recipe= must be one of {sorted(TTS_RECIPES)} "
                                  "(omit it for the sample's default graph set)")
            if task == "energy" and opts.get("manual") != "1":
                errors.append(f"{where}: energy task requires manual=1 "
                              "(unplug discipline is a human step)")
            if opts.get("backend") and not (
                    plat in ("android", "windows", "linux")
                    or (plat in ("mac", "ios") and rt in ("litert-lm", "onnxruntime-genai", "core-ai"))
                    or (plat == "mac" and rt == "llama.cpp" and opts["backend"] == "cpu")
                    or (plat == "ios" and rt == "llama.cpp" and opts["backend"] in CPU_GPU)
                    or rt == "executorch"):
                errors.append(f"{where}: backend= is for android / windows cells and mac / ios "
                              "litert-lm, onnxruntime-genai and core-ai cells, plus executorch, mac llama.cpp rows (backend=cpu) and "
                              "ios llama.cpp rows (backend=cpu|gpu)")
            if plat == "windows":
                if rt not in ("litert-lm", "llama.cpp"):
                    errors.append(f"{where}: windows v1 rows are litert-lm or llama.cpp "
                                  "(scripts/run_windows_matrix.py)")
                elif rt == "litert-lm" and opts.get("backend") not in CPU_GPU | {"npu"}:
                    errors.append(f"{where}: windows litert-lm needs backend=cpu|gpu|npu (arm identity)")
                elif rt == "llama.cpp" and opts.get("backend") not in (None, "gpu", "cuda"):
                    errors.append(f"{where}: windows llama.cpp takes no backend= (CPU), backend=gpu (the Vulkan "
                                  "asset) or backend=cuda (the CUDA asset)")
                if opts.get("adapter") and not (rt == "litert-lm" and opts.get("backend") == "gpu"):
                    errors.append(f"{where}: adapter= names the GPU of a windows litert-lm backend=gpu row only "
                                  "(the Vulkan and CUDA llama.cpp rows pick their device by their own means)")
                if (ENDURANCE_TASK.match(task) or ASR_TASK.match(task)
                        or VL_TASK.match(task) or TTS_TASK.match(task)):
                    errors.append(f"{where}: windows v1 supports prompt tasks and native-benchmark-<P>x<D> only")
                if NATIVE_TASK.match(task) and opts.get("backend") == "npu":
                    errors.append(f"{where}: a windows native-benchmark row runs on the CPU or a GPU "
                                  "(the NPU bundle has no such form in scripts/run_windows_matrix.py)")
                if NATIVE_TASK.match(task) and rt == "llama.cpp" and opts.get("context-tokens"):
                    errors.append(f"{where}: no context-tokens= on a windows llama.cpp native-benchmark row "
                                  "(llama-bench sizes its own context: prompt + generated + depth)")
                if rt == "litert-lm" and opts.get("backend") == "npu":
                    # a compiled NPU bundle's cache length is fixed at export, and the bundle is per SoC
                    if opts.get("context-tokens"):
                        errors.append(f"{where}: windows litert-lm backend=npu runs on the bundle's own KV cache: "
                                      "no context-tokens= (an AOT bundle's cache is fixed at export)")
                    if not opts.get("file"):
                        errors.append(f"{where}: windows litert-lm backend=npu needs file=<the bundle of this SoC> "
                                      "(quant-per-arm-rule: the recipe travels with the row)")
                elif (not opts.get("exclude") and opts.get("manual") != "1" and not int(opts.get("context-tokens", "0"))
                        and not (rt == "llama.cpp" and NATIVE_TASK.match(task))):
                    errors.append(f"{where}: windows rows need context-tokens=<allocation>")
            if "cpu-threads" in opts and not ((plat == "linux" or plat == "windows" and rt == "litert-lm" and opts.get("backend") == "cpu")
                                              and opts["cpu-threads"].isdigit() and int(opts["cpu-threads"]) > 0):
                errors.append(f"{where}: cpu-threads=<N, 1 or more> is an option of windows litert-lm backend=cpu rows "
                              "(--num_cpu_threads of the tool) and of linux rows")
            if plat == "linux":
                # scripts/run_linux_week.py: CPU rows only, the file named with the Hub commit it is taken from
                if rt not in ("litert-lm", "llama.cpp"):
                    errors.append(f"{where}: linux rows are litert-lm or llama.cpp (scripts/run_linux_week.py)")
                elif opts.get("backend") != ("cpu" if rt == "litert-lm" else None):
                    errors.append(f"{where}: linux rows run on the CPU: litert-lm with backend=cpu, llama.cpp without backend=")
                if task != "short-chat" and task != "native-benchmark-1024x256":
                    errors.append(f"{where}: linux v1 supports short-chat and native-benchmark-1024x256 only")
                if not opts.get("file"):
                    errors.append(f"{where}: linux rows need file= (quant-per-arm-rule: the recipe travels with the row)")
                if not opts.get("exclude") and not HF_REVISION.match(opts.get("revision", "")):
                    errors.append(f"{where}: linux rows need revision=<the 40-hex HF commit the file is taken from>")
                if opts.get("beside") and rt in ("litert-lm", "llama.cpp"):
                    import linux_engines
                    try:
                        linux_engines.beside(rt, opts["beside"])
                    except ValueError as e:
                        errors.append(f"{where}: beside={opts['beside']}: {e}")
            errors += [f"{where}: {why}" for why in row_threads(plat, rt, opts)]
            if opts.get("engine") and not (plat == "windows" and rt == "litert-lm" and opts.get("backend") in CPU_GPU):
                errors.append(f"{where}: engine=package is a windows litert-lm backend=cpu|gpu row's word only "
                              "(scripts/windows_package.py)")
            elif opts.get("engine") and NATIVE_TASK.match(task) and opts.get("regime") != "warm":
                errors.append(f"{where}: a native-benchmark row with engine=package needs regime=warm "
                              "(its launches make several passes in one process)")
            if opts.get("adapter") and plat != "windows":
                errors.append(f"{where}: adapter= is a windows litert-lm backend=gpu row's word only "
                              "(scripts/run_windows_matrix.py ADAPTERS)")
            if plat == "android" and rt == "litert-lm" and not opts.get("backend"):
                errors.append(f"{where}: android litert-lm needs backend=cpu|gpu "
                              "(arm identity; run_cell refuses it — the anchors.cells "
                              "android litert row shipped without one and had never "
                              "actually run until the S26 first session hit it)")
            # backend=npu: the Android arms llama.cpp-npu (a side build's Hexagon HTP) and
            # litert-lm-npu (the Qualcomm dispatch), the Windows arm litert-lm-npu (the Intel
            # OpenVINO dispatch), and the Mac Python arm (Apple CoreAI dispatch)
            if opts.get("backend") == "npu" and not (
                    (plat == "android" and rt in ("llama.cpp", "litert-lm"))
                    or (plat in ("mac", "windows") and rt == "litert-lm")):
                errors.append(f"{where}: backend=npu is an android llama.cpp / litert-lm or a mac / windows "
                              "litert-lm row only")
            # a beside=<tag> row on Android runs a side build of that release (run_cell refuses otherwise); the
            # Mac runner takes executorch rows and skips the rest
            if opts.get("beside") and plat == "android" and opts.get("engine-build") not in beside_builds(
                    rt, opts.get("backend"), opts["beside"]):
                errors.append(f"{where}: android beside=<tag> needs engine-build=<tag> with the same label, or <tag>-pregpu on a litert-lm "
                              "backend=gpu row, <tag>-snapdragon on a llama.cpp CPU or backend=gpu row (the side builds of that release, "
                              "android/engine-pins.json)")
            if plat == "mac":
                if opts.get("beside") and rt in MAC_BESIDE_PROGRAMS:
                    errors.extend(f"{where}: {text}" for text in mac_pair_errors(rt, mid, task, opts, mac_line))
                    if rt == "mlx-swift" and opts["beside"] not in mlx_programs():
                        # a warning: the runner reads this list too, and only this line stays out (scripts/mac_beside.py)
                        warnings.append(f"{where}: beside={opts['beside']} is no mlx-swift release in ops/beside-pins.json "
                                        f"(registered: {', '.join(sorted(mlx_programs())) or 'none'}), so this line does not "
                                        "run: scripts/build_mac_beside.py builds its Mac program and registers it")
                mac_line = (rt, mid, task, opts)
            if "set" in opts:
                try:
                    settings = settings_of(plat, rt, task, opts["set"], opts.get("backend"))
                    if "onchip" in settings:
                        problem = android_phone_settings().onchip_problem(settings, opts.get("engine-build"), opts.get("beside"))
                        if problem:
                            errors.append(f"{where}: {problem}")
                except ValueError as e:
                    errors.append(f"{where}: {e}")
                if os.path.basename(path).startswith("dashboard-"):
                    errors.append(f"{where}: set= is for a trial only")
            if opts.get("beside") and plat == "ios":
                errors.append(f"{where}: an ios row takes no beside=: the phone holds one app, and the runner would measure its "
                              "version under the other's name (scripts/iphone_beside.py runs two apps from a list without beside=)")
            if opts.get("beside") and ENDURANCE_TASK.match(task):
                errors.append(f"{where}: beside= takes no endurance task (its driver runs the flat pinned build)")
            if "ubatch" in opts and (plat != "android" or rt != "llama.cpp" or opts.get("backend")
                                     or opts.get("engine-build", "").endswith("-snapdragon") or int(opts["ubatch"]) < 1):
                errors.append(f"{where}: ubatch=<n> is for an android llama.cpp row on the CPU with the plain release file "
                              "(no backend=, no Snapdragon build)")
            if plat == "android" and rt == "llama.cpp":
                if opts.get("backend") and opts["backend"] not in ANDROID_LLAMA_BACKENDS:
                    errors.append(f"{where}: android llama.cpp takes backend=npu|gpu (a side build's "
                                  "device); a row without backend= is the CPU arm `llama.cpp`")
                if opts.get("backend") and not opts.get("engine-build"):
                    errors.append(f"{where}: android llama.cpp backend=npu|gpu and engine-build=<tag> "
                                  "go together (the pinned flat build is CPU-only; engine-build= "
                                  "alone is a CPU side build of the arm `llama.cpp`)")
            # an android litert-lm row on the NPU (arm litert-lm-npu) runs a side build: a
            # LiteRT-LM runtime with the Qualcomm dispatch libraries, named by engine-build=
            # (docs/dashboard-cells-v1.md "LiteRT-LM on the NPU"); cpu / gpu run the pinned build,
            # or with engine-build= a LiteRT-LM build other than the pin (android/README.md
            # "Side builds"), and ynnpack=1|0 overrides the CPU build's default
            if plat == "android" and rt == "litert-lm":
                if opts.get("backend") == "npu" and not opts.get("engine-build"):
                    errors.append(f"{where}: android litert-lm backend=npu and engine-build=<tag> go "
                                  "together (the NPU runs a LiteRT-LM side build with the Qualcomm "
                                  "dispatch libraries)")
                if "ynnpack" in opts and not (opts.get("backend") == "cpu" and opts.get("engine-build")
                                              and not ENDURANCE_TASK.match(task)):
                    errors.append(f"{where}: ynnpack={opts['ynnpack']} is a backend=cpu row on a side build "
                                  "(engine-build=<tag>)")
                if (opts.get("backend") == "npu" and not opts.get("exclude")
                        and (opts.get("context-tokens") or ENDURANCE_TASK.match(task))):
                    errors.append(f"{where}: android litert-lm backend=npu runs on the bundle's own KV "
                                  "cache: no context-tokens= (an AOT bundle's cache is fixed at "
                                  "export), no endurance- task (not wired; android/bench/run_cell.py "
                                  "refuses them); a native-benchmark- task runs (the counts it forces "
                                  "are checked against the engine's BenchmarkInfo)")
            # regime= is read by the Android runner (run_campaign.py -> run_cell.py --regime) and the Windows one
            # (run_windows_matrix.py, by run_cell.engine_command); warm is the one in-process warmup form they
            # have, run_cell.warm_capable's rows (run_cell.py refuses the others before a device call)
            if opts.get("regime") and plat not in ("android", "windows"):
                errors.append(f"{where}: regime= is read by the Android runner (android/bench/run_cell.py "
                              "--regime) and the Windows one (scripts/run_windows_matrix.py) only")
            elif opts.get("regime") == "warm" and not (
                    NATIVE_TASK.match(task) and (rt == "litert-lm" and opts.get("backend") in ("cpu", "gpu")
                                                 or plat == "android" and (rt == "onnxruntime-genai" or
                                                    rt == "executorch" and opts.get("backend") == "xnnpack"))):
                errors.append(f"{where}: regime=warm is an android litert-lm native-benchmark-<P>x<D> row, or a "
                              "windows one, on backend=cpu|gpu (advanced_main --num_iterations=2), or an android "
                              "onnxruntime-genai (model_benchmark -w 1) or executorch xnnpack row (et_native_warm --warmup); "
                              "llama-bench is warm by itself, the NPU build has "
                              "no such form")
            # executorch: the build label names the runner dirs (executorch-<label>[-<backend>]/)
            # mac litert-lm: v0.21.0-metal = the library built from that release's source with the Metal backend; the runner measures the
            # row only with a program that has it (scripts/mac_program.py litert_build), and its records are the arm litert-lm-metal
            metal = plat == "mac" and rt == "litert-lm" and METAL_BUILD.fullmatch(opts.get("engine-build", ""))
            if metal and (opts.get("backend", "gpu") != "gpu" or "ynnpack" in opts or "beside" in opts
                          or task.startswith(("asr-", "vl-", "tts-"))):
                errors.append(f"{where}: engine-build={opts['engine-build']} is a Mac GPU row of a text or protocol task, "
                              "without ynnpack= and beside=")
            if opts.get("engine-build") and not metal and not (
                    plat == "android" and rt in ("llama.cpp", "litert-lm", "executorch")):
                errors.append(f"{where}: engine-build= is read for android llama.cpp, litert-lm and "
                              "executorch rows only (android/bench/run_cell.py --engine-build); "
                              "a mac litert-lm GPU row takes <release>-metal")
            if opts.get("ynnpack") and not (plat == "android" and rt == "litert-lm"):
                # mac: a litert-lm backend=cpu row (bench_matrix_mac.sh -> yardstick
                # --litert-ynnpack on; a yardstick built with YS_SWIFT_CONDITIONS=LITERTLM_YNNPACK
                # against a LiteRT-LM with --define=litert_enable_ynnpack=true)
                # ios: the same, through the DDP app (run_ddp_ios_lm.py --app-arg=--litert-ynnpack
                # --app-arg=on; the LiteRT-LM lab build compiled with LITERTLM_YNNPACK)
                # windows: litert_lm_advanced_main_windows.exe --enable_ynnpack=true
                if not (plat in ("mac", "ios", "windows") and rt == "litert-lm" and opts.get("backend") == "cpu"):
                    errors.append(f"{where}: ynnpack= is read for android litert-lm rows and mac / ios / windows "
                                  "litert-lm backend=cpu rows only (android/bench/run_cell.py "
                                  "--ynnpack, yardstick --litert-ynnpack)")
            if (why := drafter_error(plat, rt, mid, task, opts, mac_week, drafter_table)):
                errors.append(f"{where}: {why}")
            elif not fragment and not opts.get("exclude") and opts.get("manual") != "1":
                if "drafter" in opts:
                    if plat == "mac":
                        name = mac_capture_name(rt, mid, task, opts)
                        first, model = captures.setdefault(name, (where, mid))
                        if first != where:
                            errors.append(f"{where}: {mid} and {first}: {model} share the capture {name}")
                    halves.setdefault(drafter_pair(plat, rt, mid, task, opts), {})[opts["drafter"]] = where
                elif task in HELPER_QUESTIONS:
                    key = (rt, mid) if plat == "mac" and (rt in HELPER_PROGRAMS or rt == "litert-lm-python") and opts.get("anchor") != "1" else None
                    if key:
                        plain_mac.setdefault(key, set()).add(task)
                    if task in TEXT_KINDS:
                        plain_kinds.append((task, where, key))
            if task in TEXT_KINDS and opts.get("max-tokens", "256") != "256":
                errors.append(f"{where}: {task} has a fixed reply budget of 256 tokens")
            if opts.get("max-tokens") and plat == "mac":
                errors.append(f"{where}: the Mac CLI has no --max-tokens flag "
                              "(BenchmarkRunner.Configuration carries no budget "
                              "override) — encode the budget in the task id "
                              "(e.g. long-context-1024-gen256)")
            key = cell_key(plat, rt, mid, task, opts), int(opts.get("start", 1))
            if key in seen:
                errors.append(f"{where}: duplicate cell (first at line {seen[key]})")
            else:
                seen[key] = lineno
            platforms_in_file.add(plat)
            if opts.get("anchor") == "1":
                anchors_by_platform.add(plat)
                if opts.get("exclude") or opts.get("manual"):
                    errors.append(f"{where}: an anchor cell cannot be "
                                  "excluded/manual")
            if "first" in opts and (plat != "android" or opts.get("anchor") == "1"):
                errors.append(f"{where}: first=1 is an option of android payload rows (android/bench/run_campaign.py round_order)")
            if plat in apple_rows and not opts.get("exclude") and opts.get("manual") != "1":
                apple_rows[plat].append((lineno, (rt, mid, task, opts)))
            if "exclude-on" in opts:
                if plat != "android":
                    errors.append(f"{where}: exclude-on= is read by the Android runner only "
                                  "(android/bench/run_campaign.py); the Mac and iPhone "
                                  "runners would run the row on every device")
                if opts.get("exclude"):
                    errors.append(f"{where}: exclude= already excludes the row on every "
                                  "device; exclude-on= beside it is ambiguous")
                if opts.get("anchor") == "1":
                    errors.append(f"{where}: an anchor cell cannot be excluded on a device "
                                  "(that device's sittings need their session anchor)")
                if devices is None:
                    devices = load_schedule_devices(schedule_path)
                for key in parse_exclude_on(opts["exclude-on"]):
                    dev = devices.get(key)
                    if dev is None:
                        shown = os.path.abspath(schedule_path)
                        if shown.startswith(ROOT + os.sep):
                            shown = os.path.relpath(shown, ROOT)
                        errors.append(f"{where}: exclude-on device key {key!r} is not in "
                                      f"{shown} (keys: {', '.join(sorted(devices)) or 'none'})")
                    elif SCHEDULE_PLATFORM.get(dev.get("platform"), dev.get("platform")) != plat:
                        errors.append(f"{where}: exclude-on device {key!r} is a "
                                      f"{dev.get('platform')} device; the row is {plat}")
            # uzu and the Mac Python package drivers resolve HF ids themselves (no
            # yardstick catalog); iPhone onnxruntime-genai rows are app catalog entries
            if (catalog is not None and plat not in ("android", "windows", "linux") and rt not in ("uzu", "mlx-lm", "mlx-vlm", "litert-lm-python")
                    and not (plat == "mac" and rt == "llama.cpp" and opts.get("drafter"))
                    and not mac_npu and not (plat == "mac" and rt == "onnxruntime-genai")
                    and opts.get("local") != "1" and opts.get("exclude") is None):
                if mid not in catalog.get(rt, []):
                    errors.append(f"{where}: model id {mid!r} not in the "
                                  f"{rt} catalog (side-loaded? add local=1)")
    paired_kinds = drafter_pairs(halves, errors)
    # A Mac program without a helper can run the full set on its own (drafters.py rows --plain).
    errors.extend(f"{where}: {task} needs drafter= or a pair for the same task in this file"
                  for task, where, key in plain_kinds if task not in paired_kinds and plain_mac.get(key) != HELPER_QUESTIONS.keys())
    errors.extend(rest_errors(rests))
    for plat, listed in apple_rows.items():
        rows = [row for _, row in listed]
        labels = iphone_turns(rows) if plat == "ios" else (opts.get("turns") for *_, opts in rows)
        launches = []
        for (n, (_, _, task, opts)), label in zip(listed, labels):
            if label and opts.get("anchor") == "1":
                errors.append(f"{path}:{n}: the anchor cell runs once, first: no turns=")
            launches.append((n, label, task))
        blocks = [(label, list(rows)) for label, rows in groupby(launches, key=lambda r: r[1]) if label]
        for label in dict.fromkeys(label for label, _ in blocks):
            mine = [rows for other, rows in blocks if other == label]
            where = f"{path}:{mine[0][0][0]}"
            if len(mine) > 1:
                errors.append(f"{where}: the {plat} rows of turns={label} do not stand next to each other")
            elif len(mine[0]) < 2:
                errors.append(f"{where}: turns={label} stands on one {plat} row only: in turns with what?")
            elif len({task for _, _, task in mine[0]}) > 1:
                errors.append(f"{where}: the {plat} rows of turns={label} are not of one task")
    if require_anchor:
        for plat in sorted(platforms_in_file - anchors_by_platform):
            errors.append(f"{path}: no anchor=1 cell for platform {plat!r} "
                          "(regression matrices need one per platform)")
    return errors, warnings


FORM_REASON = re.compile(r"^# runs (\S+(?: \S+)*) instead of (\S+): \S")
PINNED = "the pinned build"      # what a row runs that names no build


ON_PURPOSE = {"exclude", "anchor", "beside", "pair"}      # the words of a row that needs no reason for its form (check_forms)


def form_of_row(x, row, version):
    """What a list row runs in place of a `fastest` line of the table: a model file, a build label or PINNED; None where it runs that form or a list cannot
    tell. version: the release behind the row, None where no registry names one. A list tells the file, the model, the task and, for
    the engines whose labels say which of a release's builds it is (PIN_KINDS), the build; what else a line asks for only a record can say."""
    import fastest_forms
    plat, rt, mid, task, opts = row
    label = opts.get("engine-build")
    whole = rt in PIN_KINDS or " + " in (version or "")      # "onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android 1.30.0 (Maven)" is what a record has too
    told = {"model_file": opts.get("file", ""), "model_id": mid, "task": task, **({"engine_version": version} if version and whole else {})}
    missed = [[c for c in group if c[0] in told and (c[2] in told[c[0]].lower()) != c[1]] for group in x["shows"]]
    if missed and all(missed):
        file = all(any(column == "model_file" for column, _, _ in group) for group in missed)
        return told["model_file"] if file and told["model_file"] else label or PINNED
    return (label or PINNED) if version and fastest_forms.older(version, x["release"]) else None


def check_forms(root=ROOT, schedule_path=DEFAULT_SCHEDULE):
    """The rows of the lists that run which run another build or file than the fastest public form of their runtime for that device and processor
    (methodology/fastest-forms.tsv) -> (errors, one a list, build or file and form; warnings; what all rows run, form_count). A list may keep them with a line
    `# runs <build, file or "the pinned build"> instead of <id>: <why>`, where <id> is the form's first column. A row that says by itself that it is
    there for a comparison (beside=, pair=), a session's anchor, and a row that a `kept` line of the table covers need none. The first two are not counted
    either."""
    import fastest_forms as forms
    import render_dashboard
    import render_leaderboard
    table = forms.table(os.path.join(root, forms.TABLE))
    read = lambda *parts: json.loads(Path(root, *parts).read_text(encoding="utf-8"))  # noqa: E731
    pins, lock, windows = read("android", "engine-pins.json"), read("environment.lock.json"), read("windows", "engine-pins.json")
    with open(schedule_path, encoding="utf-8") as fh:
        schedule = json.load(fh)
    phone_settings = android_phone_settings()
    phones = {dev.get("display"): dev.get("identifier") for dev in schedule["devices"].values()}
    planned = [*schedule.get("devices", {}).items(), *schedule.get("for_now", {}).get("devices", {}).items()]
    errors, warnings, rows = [], [], {}
    for name in lists_that_run(schedule_path, root) if table else ():
        # the phones that the schedule runs the list on; a list that it does not name may run on every one
        here = {key: schedule["devices"].get(key, {}).get("display") for key, dev in planned if f'"{name}"' in json.dumps(dev)}
        lines = (Path(root) / name).read_text(encoding="utf-8").splitlines()
        reasons, used, other = {(m[1], m[2]) for line in lines if (m := FORM_REASON.match(line))}, set(), Counter()
        for line in filter(None, (line.split("#", 1)[0].strip() for line in lines)):
            plat, rt, mid, task, opts = row = parse_line(line)
            if ON_PURPOSE & set(opts) or forms.OTHER_WORK.match(task):
                continue
            arm = render_dashboard.arm_of(plat, rt, opts)
            devices = {display for key, display in here.items() if key not in parse_exclude_on(opts["exclude-on"])} if "exclude-on" in opts else set(here.values())
            near = [x for x in table if forms.place_of(x) == (plat, render_leaderboard.place(plat, arm), rt)]
            mine = [x for x in near if x["devices"] is None or not here or devices & set(x["devices"])]
            version = opts.get("engine-build") or forms.pinned(plat, rt, pins, lock, windows, pins["android_pins"])
            if plat == "windows" and rt == "llama.cpp":
                import run_windows_matrix
                version = run_windows_matrix.pinned_label(windows[rt], opts.get("backend", ""), windows["windows_pins"][rt])
            if plat == "android" and rt not in PIN_KINDS:
                version = pins.get(rt, {}).get(version, {}).get("engine_version") or version
            def other_form(x):
                if plat == "android" and rt == "llama.cpp" and x["devices"] and not task.startswith("endurance-"):
                    for display in x["devices"]:
                        if here and display not in devices:
                            continue
                        own = phone_settings.row_options(rt, opts, phones.get(display), version)
                        runs = form_of_row(x, row, own.get("engine-build", version))
                        if runs:
                            return runs
                    return None
                return form_of_row(x, row, version)

            # a generated list has the reasons for all phones, also for one that does not run it
            used |= reasons & {(form_of_row(x, row, version), x["id"]) for x in near if x["status"] == "fastest" and x not in mine}
            seen = {"model_file": opts.get("file", ""), "model_id": mid, "task": task, "runtime": arm, "engine_version": version or ""}
            found = [(runs, x) for x in mine if x["status"] == "fastest" and (runs := other_form(x))]
            rows[line] = rows.get(line) or found and (rt, render_leaderboard.place(plat, arm)) or None      # a row of a whole list stands in its part too
            if any(x["status"] == "kept" and forms.fits(x["shows"], seen) for x in mine):
                continue
            for runs, x in found:
                if (runs, x["id"]) in reasons:
                    used.add((runs, x["id"]))
                else:
                    other[rt, runs, x["id"], x["form"]] += 1
        errors += [f"{name}: {n} {rt} row{'' if n == 1 else 's'} run{'s' if n == 1 else ''} {runs}, and the fastest public form is {form} ({id} in {forms.TABLE}): move "
                   f"the row{'' if n == 1 else 's'} to it, or write into the list why not: # runs {runs} instead of {id}: ..."
                   for (rt, runs, id, form), n in sorted(other.items())]
        warnings += [f"{name}: no row needs this line any more: # runs {runs} instead of {id}: ..." for runs, id in sorted(reasons - used)]
    return errors, warnings, Counter(rows.values())


def form_count(count, lists):
    """The last line of --check-forms: how many rows of the lists run another form than the fastest public one, with a reason or without."""
    behind = {where: n for where, n in count.items() if where}
    said = "; ".join(f"{n} {rt} on the {processor}" for (rt, processor), n in sorted(behind.items(), key=lambda kv: (-kv[1], kv[0])))
    return (f"{sum(behind.values())} of {sum(count.values())} different rows in {lists} lists run another form than the fastest public one that is known"
            + (f": {said}." if said else "."))


def load_catalog(path):
    """yardstick list --json -> {runtime: [model ids]}, plus the ids of BENCH_EXTRA_CATALOG (the
    extra catalog ModelCatalog.swift appends at load, {runtime: [ModelInfo]}): a yardstick that read
    it lists them already, one that did not would refuse the rows the extra catalog is for."""
    data = json.load(open(path))
    cat = {}
    for rt, models in data.get("models", data).items():
        cat[rt] = [m["id"] if isinstance(m, dict) else m for m in models]
    extra = os.environ.get("BENCH_EXTRA_CATALOG")
    if extra:
        with open(extra) as fh:
            for rt, models in json.load(fh).items():
                if not rt.startswith("_"):
                    ids = cat.setdefault(rt, [])
                    ids += [m["id"] for m in models if m["id"] not in ids]
    return cat


def canonical_cell_line(plat, rt, mid, task, opts):
    return " ".join((plat, rt, mid, task, *(f"{k}={v}" for k, v in sorted(opts.items()))))


def measured_mac_rows_from_lines(lines, source, pairs=False):
    """The Mac payload rows a session has to bring, including the release option of supported beside rows; with `pairs`
    also the second lines of the two-program pairs."""
    rows = Counter()
    for lineno, raw in enumerate(lines, 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            plat, rt, mid, task, opts = parse_line(line)
        except ValueError as e:
            raise ValueError(f"{source}:{lineno}: {e}") from e
        if plat != "mac" or opts.get("anchor") == "1" or opts.get("exclude") or opts.get("manual") == "1":
            continue
        # exclude-on= is Android-only. The Mac runs those rows on every device.
        # bench_matrix_mac.sh runs a beside row of the yardstick as a pair, which no session has to bring.
        if "beside" in opts and rt not in MAC_BESIDE_RUNTIMES + (MAC_BESIDE_PROGRAMS if pairs else ()):
            continue
        rows[canonical_cell_line(plat, rt, mid, task, opts)] += 1
    return rows


def measured_mac_rows(path, pairs=False):
    with open(path) as fh:
        return measured_mac_rows_from_lines(fh, path, pairs)


def check_rungs(tags, schedule_path=DEFAULT_SCHEDULE, root=ROOT):
    """Check that each selected Mac part's rungs partition its measured payload rows."""
    errors = []
    found = set()
    for key, dev in load_schedule_devices(schedule_path).items():
        if dev.get("platform") != "mac":
            continue
        for part in dev.get("parts", []):
            tag = part["tag"]
            if (tags and tag not in tags) or (not tags and "rungs" not in part):
                continue
            found.add(tag)
            where = f"{key} part {tag}"
            if "rungs" not in part:
                errors.append(f"{where}: no rungs list")
                continue
            paths = part["rungs"]
            if len(paths) != len(set(paths)):
                errors.append(f"{where}: rung file listed more than once")
            try:
                expected = measured_mac_rows(Path(root) / part["cells"], pairs=True)
                actual = Counter()
                for path in paths:
                    actual.update(measured_mac_rows(Path(root) / path, pairs=True))
            except (OSError, ValueError) as e:
                errors.append(f"{where}: {e}")
                continue
            for row, count in (expected - actual).items():
                errors.append(f"{where}: missing {count} x {row}")
            for row, count in (actual - expected).items():
                errors.append(f"{where}: extra {count} x {row}")
    errors.extend(f"no Mac part {tag!r} in {schedule_path}" for tag in sorted(set(tags) - found))
    if not found and not tags:
        errors.append(f"no Mac parts with rungs in {schedule_path}")
    return errors


# the whole plans that scheduled lists of the Galaxy S26 are parts of
PLAN_LISTS = ("matrices/dashboard-npu-v1-android-s26.cells", "matrices/dashboard-npu-protocol1024-v1-android-s26.cells")
PIN_KINDS = {"litert-lm": ("", "-pregpu"), "llama.cpp": ("", "-snapdragon")}   # the builds android/engine-pins.json has of a release
RELEASE_BUILD = re.compile(r"^(?:b\d+|v\d+(?:\.\d+)+)(-pregpu|-snapdragon)?$")
STAYS = re.compile(r"^# engine-build (\S+) stays: \S")


def lists_named(schedule):
    """The cells files that the text of a schedule names, as paths under the checkout."""
    return set(re.findall(r'"(matrices/[^"\s]+\.cells)"', schedule))


def lists_that_run(schedule_path=DEFAULT_SCHEDULE, root=ROOT):
    """The cells files that the recurring job and ./bench cloud-week run, and PLAN_LISTS, as paths under the checkout."""
    from cloud_week import settings
    with open(schedule_path, encoding="utf-8") as fh:
        names = lists_named(fh.read())
    names |= {*settings.LISTS.values(), *settings.FIRST_LISTS.values(), *PLAN_LISTS}
    return sorted(name for name in names if (Path(root) / name).is_file())


def check_builds(root=ROOT, schedule_path=DEFAULT_SCHEDULE, write=False):
    """The Android rows of the lists that run whose engine-build= is not a build of the pinned release -> errors, one a list
    and build. A list may keep one with a line `# engine-build <label> stays: <why>`; a row with beside= shows another
    release on purpose. `write`: move the rows to the pinned release's build of the same kind instead."""
    pins = json.loads((Path(root) / "android" / "engine-pins.json").read_text(encoding="utf-8"))
    errors = []
    for name in lists_that_run(schedule_path, root):
        path = Path(root) / name
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        stays, old = {m[1] for line in lines if (m := STAYS.match(line))}, Counter()
        for i, line in enumerate(lines):
            words = line.split("#", 1)[0].split()
            if len(words) < 4 or words[0] != "android" or words[1] not in PIN_KINDS:
                continue
            opts = dict(w.split("=", 1) for w in words[4:] if "=" in w)
            build, pin = opts.get("engine-build"), pins["android_pins"][words[1]]
            if build is None or "beside" in opts or build in stays or build in [pin + kind for kind in PIN_KINDS[words[1]]]:
                continue
            release = RELEASE_BUILD.match(build)   # None: a build of our own, which no release replaces by itself
            kind = (release[1] or "") if release else ""
            if write and release and pin + kind in pins[words[1]]:
                lines[i] = re.sub(rf" engine-build={re.escape(build)}(?!\S)", f" engine-build={pin + kind}", line)
            else:
                old[words[1], build, pin + kind] += 1
        if write:
            path.write_text("".join(lines), encoding="utf-8")
        errors += [f"{name}: {n} {runtime} rows name the build {build}, and the pin is {pin}: run scripts/validate_cells.py "
                   f"--check-builds --write, or write into the list why it stays: # engine-build {build} stays: ..."
                   for (runtime, build, pin), n in sorted(old.items())]
    return errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--check-rungs", action="store_true",
                    help="check the measured partition of the given Mac schedule part tags (default: all with rungs)")
    ap.add_argument("--check-builds", action="store_true",
                    help="every list that runs names builds of the pinned releases (android/engine-pins.json), or says why not")
    ap.add_argument("--write", action="store_true", help="with --check-builds: move the rows to the pinned builds")
    ap.add_argument("--check-forms", action="store_true",
                    help="every list that runs has the fastest public form of each runtime (methodology/fastest-forms.tsv), or says why not")
    ap.add_argument("--catalog", help="yardstick list --json output")
    ap.add_argument("--require-anchor", action="store_true")
    ap.add_argument("--schedule", default=DEFAULT_SCHEDULE,
                    help="device registry for exclude-on= keys (default: %(default)s)")
    args = ap.parse_args()
    if args.check_rungs:
        errors = check_rungs(args.files, args.schedule)
        for e in errors:
            print(f"ERROR {e}")
        if not errors:
            print(f"OK Mac rungs: {', '.join(args.files) or 'all scheduled parts with rungs'}")
        return bool(errors)
    if args.check_builds:
        errors = check_builds(schedule_path=args.schedule, write=args.write)
        for e in errors:
            print(f"ERROR {e}")
        if not errors:
            print(f"OK builds of {len(lists_that_run(args.schedule))} lists")
        return bool(errors)
    if args.check_forms:
        errors, warnings, count = check_forms(schedule_path=args.schedule)
        for w in warnings:
            print(f"WARN {w}")
        for e in errors:
            print(f"ERROR {e}")
        if not count:
            print("ERROR nothing was checked: methodology/fastest-forms.tsv is not here, or it names no form")
            return True
        lists = len(lists_that_run(args.schedule))
        if not errors:
            print(f"OK forms of {lists} lists")
        print(form_count(count, lists))
        return bool(errors)
    if not args.files:
        ap.error("provide cells files, --check-rungs, --check-builds or --check-forms")
    catalog = load_catalog(args.catalog) if args.catalog else None
    # The Mac week checks the whole list first, then gives the runner one row (and its release twin) at a time, so half of a pair with and
    # without a helper model stands alone there. BENCH_LIST_LAID says so for every list, also for one of somebody's own.
    one_row = os.environ.get("BENCH_LIST_LAID") == "1"
    week = os.environ.get("BENCH_WEEK_MAC_DRAFTERS")
    helpers = json.loads(Path(week).read_text()) if week else None
    failed = False
    for path in args.files:
        errors, warnings = validate_file(path, catalog, args.require_anchor, args.schedule, mac_week=helpers, fragment=one_row)
        errors += limit_errors(path, args.schedule)
        for w in warnings:
            print(f"WARN {w}")
        for e in errors:
            print(f"ERROR {e}")
            failed = True
        if not errors:
            print(f"OK {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

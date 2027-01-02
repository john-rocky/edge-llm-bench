"""Shared display tables for the result renderers (RESULTS.md and
LEADERBOARD.md must not drift on naming).

LOGICAL_MODELS: different runtimes pull weights from different HF orgs, so the
same logical model ends up under several string IDs; entries map a
case-insensitive substring of model.id to a canonical display name. Order
matters — first hit wins, so more specific patterns come first (see the OptiQ
and CQ4 comments: builds that must not pool stay distinct).
"""
import datetime as _datetime
import re as _re

DEVICE_DISPLAY = {
    "m4max": "Mac M4 Max",
    "m3air": "MacBook Air M3",
    "m4air": "MacBook Air M4",
    "m1pro": "MacBook Pro M1",
    "m2pro": "MacBook Pro M2",
    "m3pro": "MacBook Pro M3",
    "m4pro": "MacBook Pro M4",
    "m2max": "MacBook Pro M2 Max",
    "m3max": "MacBook Pro M3 Max",
    "iphone15pro": "iPhone 15 Pro",
    "iphone16pro": "iPhone 16 Pro",
    "iphone17pro": "iPhone 17 Pro",
    "iphone17promax": "iPhone 17 Pro Max",
    "iphone17air": "iPhone 17 Air",
    "ipadprom4": "iPad Pro M4",
    # modelIdentifier keys (campaign-shaped records carry the identifier, not a label)
    "Mac16,9": "Mac Studio (M4 Max)",
    "Mac17,14": "Mac Studio (M5 Max)",
    "iPhone17,1": "iPhone 16 Pro",
    "iPhone18,1": "iPhone 17 Pro",
    "iPhone19,2": "iPhone 18 Pro",
    "SM-S942Q": "Galaxy S26",
    "SM-S942U1": "Galaxy S26",
    "Pixel 11 Pro": "Pixel 11 Pro",
    "SM-S942U1 (DDP m1q-36)": "Galaxy S26 (DDP m1q-36)",
}


LOGICAL_MODELS: list[tuple[str, str]] = [
    # Gemma 4
    ("gemma-4-26b-a4b", "Gemma 4 26B-A4B (MoE)"),
    ("gemma-4-31b",     "Gemma 4 31B"),
    # OptiQ before the generic e2b pattern: MLX has two 4-bit builds of E2B in the table
    # (quality-best QAT OptiQ vs speed-best PTQ) and they must not pool in the pivots.
    ("gemma-4-e2b-it-qat-optiq", "Gemma 4 E2B (QAT OptiQ)"),
    # The PTQ builds and the E4B OptiQ build too: since 2026-10-19 the dashboard has both
    # MLX rows of each model (docs/dashboard-cells-v1.md "MLX Gemma 4 file (2026-10-19)"),
    # each named by its class; a PTQ row on the generic name would read as "Gemma 4 E2B".
    ("gemma-4-e2b-it-4bit",      "Gemma 4 E2B (PTQ 4bit)"),
    ("gemma-4-e4b-it-qat-optiq", "Gemma 4 E4B (QAT OptiQ)"),
    ("gemma-4-e4b-it-4bit",      "Gemma 4 E4B (PTQ 4bit)"),
    # Cactus ships two CQ4 lineages of E2B (same repo, different files) that must not
    # pool either: the pre-07-09 "uncalibrated" (the row: GSM8K 87.0) vs the shipped
    # default "calibrated" (footnote: GSM8K 3.0). Uncal pattern first — it contains cq4.
    ("gemma-4-e2b-it-cq4-uncal", "Gemma 4 E2B (CQ4 uncalibrated)"),
    ("gemma-4-e2b-it-cq4",       "Gemma 4 E2B (CQ4 shipped default)"),
    ("gemma-4-e2b",     "Gemma 4 E2B"),
    ("gemma-4-e4b",     "Gemma 4 E4B"),
    ("gemma4-e2b",      "Gemma 4 E2B"),
    ("gemma4-e4b",      "Gemma 4 E4B"),
    # Gemma 3
    ("gemma-3-270m",    "Gemma 3 270M"),
    ("gemma-3-1b",      "Gemma 3 1B"),
    # Qwen 4 / 3.8 / 3.5
    ("qwen4-35b-a3b",   "Qwen 4 35B-A3B (MoE)"),
    ("qwen3.8-27b",     "Qwen 3.8 27B"),
    ("qwen3.5-35b-a3b", "Qwen 3.5 35B-A3B (MoE)"),
    ("qwen3.5-27b",     "Qwen 3.5 27B"),
    ("qwen3.5-9b",      "Qwen 3.5 9B"),
    ("qwen3.5-2b",      "Qwen 3.5 2B"),
    ("qwen3.5-0.8b",    "Qwen 3.5 0.8B"),
    # Qwen 3
    ("qwen3-4b",        "Qwen 3 4B"),
    ("qwen3-1.7b",      "Qwen 3 1.7B"),
    ("qwen3-0.6b",      "Qwen 3 0.6B"),
    # Qwen 2.5
    ("qwen2.5-0.5b",    "Qwen 2.5 0.5B"),
    ("qwen2.5-1.5b",    "Qwen 2.5 1.5B"),
    ("qwen2.5-3b",      "Qwen 2.5 3B"),
    ("qwen2.5-7b",      "Qwen 2.5 7B"),
    # LFM / Llama / others
    # MiniCPM5: litert-community / mlx-community / openbmb (GGUF, MLX) / core-ai ids
    ("minicpm5-2b",     "MiniCPM5 2B"),
    ("minicpm5-1b",     "MiniCPM5 1B"),
    ("lfm3-1.7b",       "LFM3 1.7B"),
    ("lfm-3-1.7b",      "LFM3 1.7B"),
    ("lfm2.5-350m",     "LFM 2.5 350M"),
    ("lfm-2.5-350m",    "LFM 2.5 350M"),
    ("llama-3.2-1b",    "Llama 3.2 1B"),
    ("llama-3.3-1b",    "Llama 3.3 1B"),
    ("llama-3.3-3b",    "Llama 3.3 3B"),
    ("smollm3-3b",      "SmolLM 3B"),
]


# The CPU threads an engine takes where nothing gives it a number, by the engine's version. LiteRT-LM:
# runtime/executor/llm_executor_settings.cc, LlmExecutorSettings::CreateDefault, read at each tag listed here.
LITERT_CPU_THREADS = {"v0.21.0": 4}


def ortgenai_threads(processors: int) -> int:
    """ONNX Runtime GenAI's intra-op threads where the model folder's genai_config.json names none
    (src/models/model.cpp of v0.17.0 and v0.17.1): half of the processors, at most 16."""
    return min(max(1, processors // 2), 16)


JAPANESE_TASK = "short-chat-japanese-gen256"
TEXT_KINDS = {
    "short-chat-from-text-gen256": "Fourteen questions about a given text",
    "short-chat-code-gen256": "A Python module for lending books",
    "short-chat-sums-gen256": "Ten word problems",
    JAPANESE_TASK: "An explanation in Japanese",
}
HELPER_PROGRAMS = {"litert-lm": "LiteRT-LM", "mlx-swift": "MLX", "mlx-vlm": "mlx-vlm", "llama.cpp": "llama.cpp"}
HELPER_QUESTIONS = {
    "short-chat": "A short explanation in English",
    "long-context-1024-gen256": "Twenty-five examples of what on-device AI can do",
    **TEXT_KINDS,
}


def drafter_text_task(task):
    return task == "short-chat" or task.startswith("long-context-") or task in TEXT_KINDS


DRAFTER_MODES = ("on", "off", "adaptive")
ADAPTIVE_WORDS = "with a helper model, switched by the program"
# The suffix keeps each half of a pair apart from the plain row.
_DRAFTER = _re.compile(r"-drafter-(on|off|adaptive)(?=-metal(?: |$)| |$)")


def helper_gave_up(draft: dict) -> bool:
    """True when the program went on without its helper. MLX Swift also gives a reason when only the state for a next turn was lost,
    after the last token: that reply had its helper to the end."""
    reason = str(draft.get("passthroughReason") or "")
    return bool(reason) and not reason.endswith("continuation discarded")


def drafter_of(arm):
    """The mode for the arm of such a half, None for every other arm."""
    half = _DRAFTER.search((arm or "").removesuffix("-prompt-text"))
    return half and half[1]


def plain_arm(arm):
    """An arm without these words: the engine and the processor it ran on."""
    return _DRAFTER.sub("", (arm or "").removesuffix("-prompt-text"))


def arm_of_record(record):
    """The arm of a record. One that says a helper model guessed ahead never goes by the plain arm's name, whatever program wrote it."""
    arm = record.get("runtime")
    helped = (record.get("conditions") or {}).get("speculativeDecoding") is True
    return f"{arm}-drafter-on" if helped and arm and not drafter_of(arm) else arm


def tilde(path: str) -> str:
    """A path as a published record may carry it: this account's home directory as ~."""
    home = _os.path.expanduser("~") + _os.sep
    return "~/" + path[len(home):] if path.startswith(home) else path


# Stored numbers known to read wrong, with the reason: said beside every table that shows them, until they are measured again.
KNOWN_WRONG_HEAD = "Stored numbers known to read wrong until they are measured again:"
KNOWN_WRONG = (
    "Too high: the memory of LiteRT-LM v0.21.0's GPU runs on the Mac Studio, rows of 2026-12-20 to 12-22. Our Mac runner deletes "
    "the GPU weight cache after every launch, so every launch builds it again, which takes more memory; speed is not touched. With "
    "the cache kept the same files need: LFM3 1.7B (mixed_int4_gpu_ekv2048) short chat 715 to 718 MB, not 990, 1K text 774 to 792, "
    "not 1,048; Qwen3.5 0.8B (mixed48_h1024) short chat 569 to 576, not 721, 1K text 642 to 651, not 786; Qwen3 0.6B "
    "(dynamic_wi4b32_afp32) short chat 582 to 618, not 676. The total (`mem_total_median_mb`) is off by more: 3,712 MB for the "
    "short chat of LFM3 1.7B, 2,147 to 2,150 with the cache kept. The other LiteRT-LM GPU rows of this Mac since 2026-12-19, "
    "15:00 UTC, built the cache too (in the native-benchmark tests only the first pass did), and so did those of that day from "
    "09:25 to 09:41 UTC, LFM3 1.7B (mixed_int4_ekv2048) and LFM3 VL 2B (int4 and int4_gpu_composite) among them, but not LFM3 "
    "1.7B's mixed_int4_gpu_ekv2048. Of the older rows some did and some did not, so compare the memory of two rows only when "
    "both did or neither (methodology/memory.md).",
)
KNOWN_WRONG_AT = (("Mac16,9", "GPU"),)


def other_pass(bench_pass) -> str:
    """same-pass-rule: what the rates of a llama-bench row are when they are not the repetitions that count, from
    the words of its bench_pass (android/bench/parsers.py llama_bench_rate): "mean of repetitions", "first
    repetition only" or, on a computer, "one repetition only"; "" when they are, and on a row of any other tool."""
    words = bench_pass or ""
    return ("mean of repetitions" if "mean" in words else "first repetition only" if "first of" in words
            else "one repetition only" if "only" in words else "")      # a computer's launch with too few for the middle one of three


def logical_model(model_id: str) -> str:
    """Canonical display name for a model, collapsing per-runtime HF IDs."""
    needle = model_id.lower()
    for pat, name in LOGICAL_MODELS:
        if pat in needle:
            return name
    return model_id


def engine_of(arm: str) -> str:
    """The engine of an arm or a runtime, whatever it runs on: "litert-lm" for litert-lm-gpu and litert-lm-cpu-xnnpack."""
    arm = _re.sub(r"-threads[0-9]+$", "", without_metal(plain_arm(arm)).split(" ")[0])
    return _re.sub(r"(-(cpu|gpu|igpu|npu|ane|cuda|vulkan|webgpu|mlx|xnnpack|ynnpack))+$", "", arm)
# LiteRT-LM on a Mac comes in two libraries of one release. The released package's runs its GPU work on WebGPU; a library built from the
# release's source with --//runtime/executor:gpu_accelerator=metal runs it on Metal. The program writes the same runtime and the same
# engineVersion for both, and engineArtifact holds the words of the program's engine-pins.json, where the flags of a build stand
# (ios/BenchmarkApp/scripts/release/make_variant.py). In the tables the build is an arm of its own, so that neither ever stands for the other.
# That the package runs on WebGPU is read of the releases up to v0.21.0: look again before a row of the build of a later one (build_words).
MIDDLE = "middle"       # mem_way: the memory of a run is the middle of its reads after the load; "" = its peak
METAL_FLAG = _re.compile(r"\bgpu_accelerator=metal\b")
METAL_ARM = "litert-lm-metal"


def without_metal(arm: str) -> str:
    """The arm of the released library that runs the same model files as an arm of the Metal build; any other arm as it is."""
    return arm.removesuffix("-metal") if (arm or "").startswith("litert-lm") else arm


def build_words(arm: str) -> str:
    """What a row of the Metal build says of its engine beside the version, "" for every other arm."""
    arm = (arm or "").split(" ")[0]
    if arm == METAL_ARM:
        return "Metal build of the release's source (the released package runs on WebGPU, which uses Metal underneath)"
    return "build of the release's source" if arm != without_metal(arm) else ""


def in_cells(rows, all_sessions=False):
    """The runs that may fill a cell or move a table: none of a set that compares two forms of a runtime (build_summary.two_forms_of),
    and none of a session that does not count. all_sessions: with the runs of those sessions, for a program that says why a number is gone."""
    return [r for r in (rows if all_sessions else of_sessions_that_count(rows)) if not r.get("beside")]


def of_sessions_that_count(rows):
    """The runs without those of a session whose SESSION.json says "admitted": false (the column session_rejected)."""
    return [r for r in rows if not r.get("session_rejected")]


def engine_words(arm: str, engine: str) -> str:
    """The engine column of a row: the version, and which build of it ran where that is not the released one."""
    return ", ".join(filter(None, (engine, build_words(arm))))


def runtime_display(runtime: str) -> str:
    return {
        "mlx-swift": "mlx-swift",
        "llama.cpp": "llama.cpp",
        "coreml-llm": "coreml-llm",
        "executorch": "executorch",
        "anemll": "anemll",
        "litert-lm": "litert-lm",
        "litert-lm-python": "LiteRT-LM (Python)",
        "apple-fm": "apple-fm",
        "core-ai": "core-ai",
        # ONNX Runtime GenAI: the backend is part of the arm (docs/ortgenai-arm-v1.md)
        "onnxruntime-genai": "onnxruntime-genai",
        "onnxruntime-genai-cpu": "onnxruntime-genai-cpu",
        "onnxruntime-genai-webgpu": "onnxruntime-genai-webgpu",
    }.get(runtime, runtime)


# ---------------------------------------------------------------- atomic writes
#
# Two sittings may finish at the same moment (the job's lock is per device
# since 2026-09-08), and each regenerates results/summary/* and the dashboard.
# Every such derived file is written to a temp file in its directory and
# renamed into place, so a reader never sees a half-written file; the last
# writer wins, and since each rebuilds from raw the result is the same.

import contextlib as _contextlib
import contextvars as _contextvars
import errno as _errno
import tempfile as _tempfile
import time as _time


# The PC queue checks for a hold between retries. Its WSL worker sees POSIX errors.
file_check = _contextvars.ContextVar("file_check", default=None)


def file_busy(exc):
    return (getattr(exc, "winerror", None) in (5, 32, 33)
            or file_check.get() is not None and
            (isinstance(exc, PermissionError) or getattr(exc, "errno", None) == _errno.EBUSY))


def retry_file(operation, *args, **kwargs):
    """Retry only the failed step. In particular never replay an append."""
    for attempt in range(31):
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            if attempt == 30 or not file_busy(exc):
                raise
            _time.sleep(.1)
            if check := file_check.get():
                check()


@_contextlib.contextmanager
def atomic_write(path, mode="w", **kwargs):
    """`with atomic_write(p) as fh:` — fh is a temp file beside p; on a clean
    exit it replaces p in one rename, on an exception it is removed."""
    d = _os.path.dirname(_os.path.abspath(path)) or "."
    fd, tmp = _tempfile.mkstemp(prefix="." + _os.path.basename(path) + ".", dir=d)
    _os.close(fd)
    try:
        with open(tmp, mode, **kwargs) as fh:
            yield fh
        retry_file(_os.replace, tmp, path)
    except BaseException:
        try:
            retry_file(_os.unlink, tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- bandwidth utilization
#
# bw util % = decode tok/s x artifact bytes / the device's memory-bandwidth
# ceiling. Decode of a dense LLM streams (roughly) the whole weight set once per
# token, so this is the share of the device's memory bandwidth the arm turns
# into tokens — a recipe-normalized reading: a 4-bit artifact and an 8-bit one
# of the same model are different byte counts, and the column shows that
# instead of hiding it in tok/s. Two registries, both cited:
#   devices/memory-bandwidth.json  ceiling per device.modelIdentifier (vendor
#                                  figure, a derivation from a vendor clock, a
#                                  marked estimate, or null = n/a)
#   models/artifact-bytes.json     bytes of the artifact each arm loads
#                                  (HF file sizes at a revision, or a local
#                                  bundle's weight file; scripts/artifact_bytes.py)
# Artifact bytes are an UPPER bound on the bytes streamed per token (embedding
# tables are gathered, not streamed; a .litertlm carries its tokenizer), so the
# figure is a comparable proxy, not a measured bus counter.

import functools as _functools
import json as _json
import os as _os
import subprocess as _subprocess
import sys as _sys

_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
BANDWIDTH_JSON = _os.path.join(_ROOT, "devices", "memory-bandwidth.json")
ARTIFACT_BYTES_JSON = _os.path.join(_ROOT, "models", "artifact-bytes.json")


def left_out_records(root, *under):
    """The committed files of results/raw, or of the folders and files `under`, that this clone keeps off the disk, as repo
    paths. The small clone of the README and of docs/cloud-week.md is a sparse checkout without results/raw, that of
    the workflow cloud-week.yml one without results. Empty in a full clone and outside git."""
    try:
        listed = _subprocess.run(["git", "-C", str(root), "--literal-pathspecs", "ls-files", "-t", "-z", "--", *(under or ("results/raw",))],
                                 stdout=_subprocess.PIPE, stderr=_subprocess.DEVNULL)
    except OSError:
        return set()
    if listed.returncode:
        return set()
    return {_os.fsdecode(entry[2:]) for entry in listed.stdout.split(b"\0") if entry.startswith(b"S ")}


# What a command that needs every record says in such a clone.
GET_ALL_RECORDS = "run `git sparse-checkout disable` first (it downloads every record; they take about 1 GB of disk space)"


def get_records(paths):
    """What a command that needs only these records says there: their folders by name, or all when they are many. A file
    beside results/raw, as results/summary/device-runs.csv, comes with its folder."""
    parts = [str(p).split("/") for p in paths]
    folders = sorted({tuple(p[:3] if p[:2] == ["results", "raw"] else p[:2]) for p in parts})
    if not folders or len(folders) > 3 or any(len(f) < 2 or f == ("results", "raw") for f in folders):
        return GET_ALL_RECORDS
    return "run `git sparse-checkout add " + " ".join(f"'/{'/'.join(f)}/'" for f in folders) + "` first"


def left_out_here(*paths, root=_ROOT):
    """Why files or folders of this repository are not on the disk, when it is that this clone leaves them out: their names
    and the command that gets them. None when that is not the reason."""
    absent = {_os.path.relpath(_os.path.abspath(p), root).replace(_os.sep, "/") for p in paths if not _os.path.exists(p)}
    absent = sorted(x for x in absent if x.split("/")[0] != "..")
    left = left_out_records(root, *absent) if absent else ()
    absent = [x for x in absent if any(r == x or r.startswith(x + "/") for r in left)]
    return f"this clone leaves out {' and '.join(absent)}: {get_records(absent)}" if absent else None


LOAD_READ = "whole machine"


def load_read(read):
    """A look before the launch and a log of the passes both count from the list of programs."""
    return LOAD_READ if read == LOAD_READ else "programs"


OTHER_PROGRAMS_TSV = _os.path.join(_ROOT, "devices", "other-programs.tsv")


@_functools.lru_cache(maxsize=4)
def _other_programs(path):
    with open(path, encoding="utf-8") as fh:
        rows = [line.rstrip("\n").split("\t") for line in fh if line.strip() and not line.startswith("#")]
    return {(platform, place, reading): float(cores) for platform, place, cores, *_, reading in rows[1:]}


def cores_beside(platform, place, read=""):
    """How many processor cores other programs may keep busy beside a launch before it says so (OTHER_PROGRAMS_TSV): by the reading.
    The check before a run goes by the list of programs. place: "CPU", "GPU", "NPU" or "integrated GPU". A platform without a line of its own, a phone for one, has that of the
    Mac: nothing was measured there. A launch is kept either way, with what ran beside it."""
    lines = _other_programs(OTHER_PROGRAMS_TSV)
    where = place.split(" ")[-1]
    if (platform, where) == ("mac", "CPU"):
        return lines[platform, where, load_read(read)]
    return lines.get((platform, where, "programs"), lines["mac", where, "programs"])


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return _json.load(fh)
    except (OSError, ValueError):
        return {}


def another_chip(record):
    """Is a record from a device of one of our models with another chip? Apple sells one Mac model with two ("Mac16,9": 16 processor
    cores and 40 GPU cores, or 14 and 32), and of the chip a record holds the number of processor cores alone."""
    device = record.get("device") or {}
    ours = _load_json(BANDWIDTH_JSON).get("devices", {}).get(device.get("modelIdentifier"), {}).get("cpu_cores")
    return bool(ours and device.get("processorCount") and ours != device["processorCount"])


def bandwidth_ceiling(device_identifier: str, arm: str = ""):
    """-> (gbps, basis, source) for a record's device.modelIdentifier, or
    (None, basis, source) when the registry says nothing citable exists.
    arm: which memory of a device with two (a laptop's graphics card has its
    own); an arm that such a device's entry does not place has no ceiling."""
    d = _load_json(BANDWIDTH_JSON).get("devices", {}).get(device_identifier) or {}
    for memory in (d, d.get("own_memory") or {}):
        if memory and (not arm or "arms" not in memory or arm in memory["arms"]):
            return memory.get("gbps"), memory.get("basis", ""), memory.get("source", "")
    return None, "unregistered", ""


def bandwidth_beside(device_identifier: str):
    """What the tables say beside a device's ceiling, as sentences: what our own
    program read from the memory, and the ceiling of a second memory."""
    d = _load_json(BANDWIDTH_JSON).get("devices", {}).get(device_identifier) or {}
    said, read, own = [], d.get("read_test"), d.get("own_memory")
    if read:
        said.append(f"Read by our own program on {read['date']}, best of {read['windows']} windows: {read['gbps']:g} GB/s with "
                    f"{read['threads']} threads (mean {read['mean_gbps']:g}). `bw` is not counted from it.")
    if own:
        said.append(f"The {own['of']} has its own memory, and `bw` of its rows is counted from that: {own['gbps']:g} GB/s ({own['basis']}).")
    return said


def file_is(model_file: str, files) -> bool:
    """A row's model file is one of `files`: its basename ends with one of them (the
    Android runner's device path prefixes the model id, `litert-community_Qwen3-0.6B_<file>`;
    android/bench/run_cell.py guess_quant matches the same way)."""
    base = _os.path.basename(model_file or "")
    return bool(base) and any(base.endswith(f) for f in files or [])


def _artifact_matches(model_file, model_id, files):
    """Match a registry file, a runner-prefixed filename, or a registered model directory."""
    path = model_file.replace("\\", "/").rstrip("/")
    base = _os.path.basename(path)
    prefix = model_id.replace("/", "_") + "_"
    for name in files:
        # a GGUF in a folder of its repository (Qwen3.8-27B/x.gguf) is recorded by its file name alone
        if path == name or path.endswith("/" + name) or base == prefix + name \
                or (name.endswith(".gguf") and path == name.rsplit("/", 1)[-1]):
            return True
    # ONNX Runtime's matrix selects the directory containing the ONNX and external data.
    # The summary keeps just the last directory name. Require the same parent for every component.
    if files and path and "/" not in path and any(name.endswith("/model.onnx") for name in files):
        folder = _os.path.dirname(files[0])
        if path == _os.path.basename(folder):
            path = folder
    return bool(files and path) and all(name.startswith(path + "/") for name in files)


@_functools.lru_cache(maxsize=4)
def _artifacts_of(path, changed, size):
    registry, found = _load_json(path), {}
    for e in registry.get("artifacts", []):
        found.setdefault((e.get("arm"), e.get("model_id")), []).append(e)
    return registry, found


def _artifacts(arm, model_id):
    """ARTIFACT_BYTES_JSON, and its entries for an engine and a model in the file's order. Read once for each state of the file: the orders ask some 25,000 times, and a summary 16,000 times."""
    try:
        state = _os.stat(ARTIFACT_BYTES_JSON)
    except OSError:
        return {}, []
    registry, found = _artifacts_of(ARTIFACT_BYTES_JSON, state.st_mtime_ns, state.st_size)
    return registry, found.get((arm, model_id), [])


def artifact_entry(arm: str, model_id: str, platform: str = "",
                   model_file: str = "", captured: str = "", *, device: str = "",
                   session_file: str = "", sha256: str = "", file_bytes=None):
    """The registry entry for (arm, model id), or None. `arm` is the
    device-runs.csv runtime string (Android LiteRT carries its backend:
    litert-lm-cpu / litert-lm-gpu). An entry with a `platform` wins over a
    platform-less one for that platform. When a file is supplied, both dated
    and undated entries must identify that artifact.

    An entry with `since` (a UTC date) is one content of a Hub file that was
    replaced in place under the same name (litert-community/Qwen3-0.6B, -1.7B,
    -4B: 2026-09-21 and 2026-10-31): it applies to a row whose model file
    (model_file: the row's model_file or the cell's file=) is one of its
    `files` and whose capture date (captured: YYYY-MM-DD, UTC, the session's
    date) is on or after `since`; the latest such entry wins over every
    entry without `since`. A dated entry may also require a `device`.
    `session_file` supplies the recorded filename for that dated lookup when
    the cell has no file=. Undated entries still use only `model_file`.

    `sha256`: the content that ran, where the records have it. It decides alone:
    the entry with that `sha256`, else the registry's `contents` of that file, else
    None, whatever the file is called and whenever it ran. Without it, a row of a
    file that the Hub has `replaced` by its day has None too, unless an entry with
    `since` covers it: its name does not say which content it ran.

    `file_bytes`: the file's size on the device's disk, for a record that holds no sha256: it says in the same way which
    content ran, and None where the registry knows no content of this size."""
    arm = without_metal(plain_arm(arm))
    best, dated, named = None, None, []
    registry, entries = _artifacts(arm, model_id)
    for e in entries:
        plat = e.get("platform") or ""
        if plat and plat != platform:
            continue
        since = e.get("since") or ""
        files = e.get("resolved_files") or e.get("files") or []
        match_file = model_file or (session_file if since else "")
        if match_file and not _artifact_matches(match_file, model_id, files):
            continue
        named.append(e)
        if since:
            if (match_file and captured and captured[:10] >= since
                    and (not e.get("device") or e["device"] == device)
                    and (dated is None or since > dated["since"])):
                dated = e
            continue
        if best is None or (plat and not (best.get("platform") or "")):
            best = e
    if sha256 and any(e.get("sha256") for e in named):
        same = [e for e in named if e.get("sha256") == sha256]
        if same:
            return next((e for e in same if e.get("platform")), same[0])
        return next(({**named[0], **c} for c in registry.get("contents", [])
                     if c["sha256"] == sha256 and c["files"] == named[0]["files"]), None)
    if file_bytes and not sha256 and any(e.get("sha256") for e in named):
        same = [e for e in named if e.get("bytes") == file_bytes]
        if same:
            return next((e for e in same if e.get("platform")), same[0])
        return next(({**named[0], **c} for c in registry.get("contents", []) if c.get("bytes") == file_bytes and c["files"] == named[0]["files"]), None)
    first = (dated or best or {}).get("files")
    if any(r["model_id"] == model_id and [r["file"]] == first and captured[:10] >= r["on"] > (dated or {}).get("since", "")
           for r in registry.get("replaced", [])):
        return None
    if dated is not None:
        return dated
    # A llama.cpp side build on another device (llama.cpp-npu / llama.cpp-gpu, the
    # Android NPU / GPU rows since 2026-10-07) loads the same GGUF the CPU arm's row
    # registers (cells file= is the same file), so its bytes are that entry's.
    if best is None and arm.startswith("llama.cpp-"):
        return artifact_entry("llama.cpp", model_id, platform, model_file, captured,
                              device=device, session_file=session_file, sha256=sha256, file_bytes=file_bytes)
    # A CPU row with a set number of threads (litert-lm-cpu-threads8) runs the file of the plain CPU row
    if best is None and _re.fullmatch(r"litert-lm-cpu-threads[0-9]+", arm):
        return artifact_entry("litert-lm-cpu", model_id, platform, model_file, captured,
                              device=device, session_file=session_file, sha256=sha256, file_bytes=file_bytes)
    return best


def size_by_sha256(sha256):
    """The bytes of the model file with exactly this content ("sizes" in models/artifact-bytes.json), for records that do not say
    how large their file is; None = not listed. The size alone: how much of the file a step reads is not known, so no bandwidth."""
    return (_artifacts("", "")[0].get("sizes", {}).get(sha256) or {}).get("bytes")


def artifact_bytes(arm: str, model_id: str, platform: str = "",
                   model_file: str = "", captured: str = ""):
    """Bytes a decode step reads for this cell: the entry's `streamed_bytes`
    (artifact minus per-token-gathered tables, scripts/artifact_streamed_bytes.py)
    when present, else the whole artifact's `bytes`; None = not registered,
    or a mixture of experts, whose steps read an unknown part of it.
    model_file / captured: artifact_entry."""
    return _step_bytes(artifact_entry(arm, model_id, platform, model_file, captured))


def _step_bytes(entry):
    return (entry.get("streamed_bytes") or entry.get("bytes")) if entry and not entry.get("experts") else None


def bandwidth_utilization(decode_tps, arm: str, model_id: str,
                          device_identifier: str, platform: str = "",
                          model_file: str = "", captured: str = "", *, session_file: str = "",
                          sha256: str = "", file_bytes=None):
    """-> dict(pct, bytes, artifact_bytes, streamed, gbps, basis) or None when
    any input is missing or the model is a mixture of experts. pct = decode_tps * bytes / (gbps * 1e9) * 100, with
    bytes = the per-token figure (streamed_bytes if registered, else the
    artifact). model_file / captured / session_file / sha256 / file_bytes: artifact_entry."""
    if not decode_tps or drafter_of(arm) in ("on", "adaptive"):
        return None
    e = artifact_entry(arm, model_id, platform, model_file, captured,
                       device=device_identifier if arm.startswith("litert-lm") else "",
                       session_file=session_file, sha256=sha256, file_bytes=file_bytes)
    gbps, basis, _ = bandwidth_ceiling(device_identifier, arm)
    nbytes = _step_bytes(e)
    if not nbytes or not gbps:
        return None
    return {"pct": decode_tps * nbytes / (gbps * 1e9) * 100.0,
            "bytes": nbytes, "artifact_bytes": e.get("bytes"),
            "streamed": bool(e.get("streamed_bytes")),
            "gbps": gbps, "basis": basis}


def share_of_rows(decode_tps, arm: str, model_id: str, device_identifier: str, platform: str, model_file: str,
                  captured: str, sha256: str = "", listed_file: str = "", file_bytes=None):
    """bandwidth_utilization for the runs of one cell, asked by what their records say: the one lookup of the
    leaderboard, the dashboard and the week's page. model_file / captured / sha256 / file_bytes: the records'; listed_file: the
    list's file=, for a record that names none."""
    named = model_file or listed_file
    session = model_file if platform in ("mac", "ios") and arm.startswith("litert-lm") else ""
    return bandwidth_utilization(decode_tps, arm, model_id, device_identifier, platform, named, captured,
                                 session_file=session, sha256=sha256, file_bytes=file_bytes)


def fmt_bw(u, estimate_mark: str = "~") -> str:
    """'12.3%' — prefixed with `estimate_mark` when the ceiling is not a vendor
    figure (estimate / derived), so a reader never mistakes it for one."""
    if not u:
        return "—"
    mark = "" if u["basis"] == "vendor" else estimate_mark
    return f"{mark}{u['pct']:.1f}%"


# litert-community/Qwen3-{0.6B,1.7B,4B}: on 2026-10-31 (UTC; Hub commits 2670e142, ebb4eef4, 965e091f,
# 04:49-05:08) the Hub replaced three files in place, under the same names, with GPU-composite exports
# (the cards since: "a new LiteRT Torch export ... GPU composite ops"). android/bench/run_cell.py labels a
# file by its name, so the Android rows captured since carry the replaced files' labels (first: the Galaxy S26
# sitting of 2026-11-01 UTC).
# The records' model sha256 (read 2026-11-03): every Android LiteRT-LM row of these files captured before
# 2026-10-31 holds an earlier content, every row since the new one. The Windows rows of these files (first: the
# sittings of 2026-11-06 UTC, whose model files' sha256 on the PC were read equal to the Hub's before them) run the
# same litert-lm-cpu / litert-lm-gpu arms on the new content (and litert-lm-gpu-igpu, the GPU arm on the PC's integrated
# GPU, from 2026-11-07), and scripts/run_windows_matrix.py labels them by the same file names. -> (model id, file, first UTC date, labels the rows carry, the label of the content they ran: the
# recipe as the Hub card states it)
QWEN3_06B_APPLE_DYNAMIC_INT4 = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32"
REPLACED_FILE_LABELS = (
    ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-10-31",
     ("INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)",),
     "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export; Hub file of 2026-10-31)"),
    ("litert-community/Qwen3-1.7B", "Qwen3_1.7B.litertlm", "2026-10-31",
     ("INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; CPU-recipe file)",),
     "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; GPU-composite export; Hub file of 2026-10-31)"),
    ("litert-community/Qwen3-4B", "qwen3_4b_mixed_int4.litertlm", "2026-10-31",
     ("INT4 (mixed, blockwise gs32)",),
     "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export; Hub file of 2026-10-31)"),
    # The Mac16,9 records since 2026-10-31 carry Hub revisions bd472017, 8768ea43 and 8d42ab5f.
    # All resolve to bf1aba9ce8d96312…, the Hub file iPhone19,2 ran on 2026-12-01 UTC.
    (QWEN3_06B_APPLE_DYNAMIC_INT4, "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-10-31",
     ("INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)",),
     "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export; Hub file of 2026-10-31)"),
)


# (words of a label as older records carry them, the words that replaced them). A record is never changed, so the summary
# and every page read its label through current_label: old and new rows of one file show one label.
REWORDED_LABELS = (
    # gemma-4-E2B-it_coreai_4k.litertlm: its decoder is not compiled and its weight types can be read (2026-12-23)
    ("compiled Neural Engine decoder (weight types unreadable), prefer_activation_type fp16, embedding INT2, per-layer embedding INT4",
     "INT4 (int4 in the large decoder matrices and the output head, int8 in the per-layer projections, 16-bit scales; "
     "prefer_activation_type fp16, embedding INT2, per-layer embedding INT4)"),
    # the date, the Hub revision and the sha256 say which file it is
    (", external weights; Hub file of", "; Hub file of"),
    (", local candidate", ", not on the Hub"),
    # afp32 in a LiteRT-LM file's name is what a CPU computes in. On a GPU the engine takes FP16 unless a setting or the file
    # asks for more; its log says "System's default activation type for Text decoder is fp16". These two exports ask for it
    *((f"FP32 act; GPU-composite export 2026-11-05 {commit}, Hub file's metadata, fp32 declared",
       f"activations FP32; GPU-composite export 2026-11-05 {commit}, Hub file's metadata, fp32 declared")
      for commit in ("main 54b7962", "65aafa4")),
    ("FP32 act;", "activations FP32, FP16 on a GPU;"),
    ("FP32 act)", "activations FP32, FP16 on a GPU)"),
)


def current_label(quant):
    """A record's quantization label in the words used now (REWORDED_LABELS); any other label, and none, as it is."""
    for old, new in REWORDED_LABELS:
        quant = quant and quant.replace(old, new)
    return quant


_RELEASE_NAME = _re.compile(r"v?(\d+(?:\.\d+)+)$|b(\d+)(?:-snapdragon|-win-(?:cpu|vulkan|cuda-[\d.]+)-x64)?$")


def release_name(version):
    """The match of a release name (v0.21.0, b13368, b11469-snapdragon) with its numbers, None for a label or a hash."""
    return _RELEASE_NAME.match(version) if isinstance(version, str) else None


def released(version):
    """Whether a version is that of a release: v0.21.0, b13368, b11469-snapdragon, or in ONNX Runtime GenAI's words "0.17.0 (release aar)"."""
    return release_name(version) is not None or "(release " in str(version)


def build_day(version, note):
    """The day in the note of a build that is no release: the one after "built", else the first. A full time (2026-10-13T14:10:14-07:00) is
    that of a commit."""
    if not isinstance(note, str) or released(version):
        return None
    day = r"(\d{4}-\d{2}-\d{2})(?!\d|T\d{2}:\d{2}:\d{2}[-+])"
    found = _re.search(r"\bbuilt (?:on )?" + day, note) or _re.search(r"(?<!\d)" + day, note)
    try:
        return _datetime.date.fromisoformat(found[1]).isoformat() if found else None
    except ValueError:
        return None


def release_of_stamp(platform, stamp):
    """The release tag of a record's engine stamp: a Windows llama.cpp record names the release's asset
    (b13368-win-cpu-x64), every other stamp is the tag already."""
    return (stamp or "").split("-win-")[0] if platform == "windows" else stamp or ""


def corrected_quant(runtime: str, model_id: str, quant: str, row=None) -> tuple[str, bool]:
    """Apply the audited in-place quantization-label correction (quant-label-rule):
    Gemma 4 E2B and E4B .litertlm bundles are the wNa8o8 mobile schema, not uniform
    int4 — early rows recorded "INT4 (QAT)" before the 2026-07-17 audit corrected
    the label for the SAME artifact. Scope is deliberately narrow (the litert-lm
    arms — litert-lm, litert-lm-cpu, litert-lm-gpu, which run the same
    .litertlm bundle — + those two models only); other labels render as recorded.
    The larger Gemma 4 files are 4 bits in every weight group (12B:
    models/file-bits.json); until 2026-12-23 the 12B rendered as wNa8o8 too.
    Until 2026-10-06 only the bare `litert-lm` arm was corrected, so the Mac
    litert-lm-cpu Gemma 4 long-context rows rendered "INT4 (QAT)" beside the
    GPU arm's wNa8o8. row (a device-runs.csv row: platform, device, model_file,
    timestamp) scopes REPLACED_FILE_LABELS; without it that correction is not
    applied. Returns (label, corrected?); a label in its current words alone (current_label) counts as not corrected.
    """
    runtime = without_metal(runtime)
    quant = current_label(quant)
    if (runtime.startswith("litert-lm") and quant == "INT4 (QAT)"
            and any(name in model_id.lower() for name in ("gemma-4-e2b", "gemma-4-e4b"))):
        return "wNa8o8 (int2/int4/int8 + int8 activations, QAT)", True
    if row is not None:
        captured = (row.get("timestamp") or "")[:10]
        apple_int4 = model_id == QWEN3_06B_APPLE_DYNAMIC_INT4
        if apple_int4:
            in_scope = (row.get("platform") == "ios" and row.get("device") == "iPhone19,2"
                        and runtime in ("litert-lm", "litert-lm-cpu") and captured >= "2026-12-01") or (
                            row.get("platform") == "mac" and row.get("device") == "Mac16,9"
                            and runtime == "litert-lm")
        else:
            in_scope = (row.get("platform") in ("android", "windows")
                        # an arm with a thread count of its own (cells cpu-threads=<N>) runs the same file
                        and plain_arm(runtime).split("-threads")[0] in (
                            "litert-lm-cpu", "litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack", "litert-lm-gpu",
                            "litert-lm-gpu-igpu"))
        if in_scope:
            for mid, fname, since, carried, label in REPLACED_FILE_LABELS:
                if (model_id == mid and captured >= since
                        and file_is(row.get("model_file"), [fname])
                        and (quant in carried or (not apple_int4 and (not quant or quant.startswith("unrecorded"))))):
                    return label, True
    # Android Qwen3-4B LiteRT records written before 2026-10-06 carry no label:
    # android/bench/run_cell.py's label table lacked qwen3_4b_mixed_int4.litertlm
    # (the only file those cells run) while the Mac catalog labels the same file
    # "INT4 (mixed, blockwise gs32)". Same artifact, audited label, in-place.
    if (runtime.startswith("litert-lm") and model_id == "litert-community/Qwen3-4B"
            and (not quant or quant.startswith("unrecorded"))):
        return "INT4 (mixed, blockwise gs32)", True
    return quant, False


# The dashboard job's Mac yardstick built 2026-09-18 (.build/dd-mac until the 2026-10-19 06:10 switch) loaded the
# LiteRT-LM v0.16.0 dylib (142,807,744 B, sha256 ae31a93f…) while, from 2026-10-12 on, its LiteRT-LM records stamped
# engineVersion v0.18.0 out of the source tree's pins file (BENCH_ENGINE_PINS_FILE, written 2026-10-07 by another build's
# pre-build stamp). The records stay as written (the audit trail of the stamp defect, environment.lock.json
# arms.litert-lm.mac.previous.note); the summary reads what ran. Scope: these campaigns, the Mac, the litert-lm arms.
FALSE_STAMP_MAC_LITERT_CAMPAIGNS = {
    "2026-10-12-dashboard-v1-m4max-anchor-mac", "2026-10-12-dashboard-v1-m4max-mac",
    "2026-10-16-dashboard-v1-m4max-anchor-mac", "2026-10-16-dashboard-v1-m4max-r2-anchor-mac",
    "2026-10-16-dashboard-v1-m4max-r2-mac",
    "2026-10-19-dashboard-v1-m4max-anchor-mac", "2026-10-19-dashboard-v1-m4max-mac",
}


def corrected_engine(campaign: str, platform: str, runtime: str, stamped: str) -> tuple[str, bool]:
    """The engine a Mac LiteRT-LM row of a false-stamped campaign ran on (v0.16.0), else the stamp as
    recorded. Returns (engine_version, corrected?)."""
    name = (campaign or "").rstrip("/").split("/")[-1]
    if (platform == "mac" and (runtime or "").startswith("litert-lm") and stamped == "v0.18.0"
            and name in FALSE_STAMP_MAC_LITERT_CAMPAIGNS):
        return "v0.16.0", True
    return stamped, False


import statistics as _statistics  # noqa: E402

# cold-warm-split, 2026-12-23: a text launch of four passes or more gives the middle one of these, for the prompt speed, the
# reply speed and the first token each, and a pass after them counts in no number. The fifth says one thing: whether the launch
# was still getting faster (LATER_GAIN; past RISE_LIMIT the cell says so, render_leaderboard.arm_row).
MIDDLE_PASSES = ("2", "3", "4")
PASS_METRICS = ("prefill_tps", "decode_tps", "ttft_ms")
LATER_GAIN = "later_pass_gain"
COUNTED_PASSES = "counted_passes"
RISE_LIMIT = 1.05
# the campaign of a phone's night that holds two versions of one runtime against each other (docs/dashboard-recurring-job-v1.md, section 20);
# group 1: it was a new version's first night, or a block on the day it came
VERSION_NIGHT = _re.compile(r"-dashboard-v1-.+-repeat(-first|-day)?(-r\d+)?(-anchor)?-(android|ios|windows)$")


TEXT_PROMPT = "+text-prompt"


def text_prompt(row):
    """Read the prompt from either a raw record or a summary row."""
    stamp = row.get("harness_stamp") or (row.get("metrics") or {}).get("harnessStamp") or ""
    return (row.get("native_prompt") == "text" or row.get("native-prompt") == "text"
            or (row.get("conditions") or {}).get("nativePrompt") == "text"
            or TEXT_PROMPT in stamp or (row.get("runtime") or "").endswith("-prompt-text"))


def prompt_of_record(row):
    """Optional component of a record key, matching prompt_key for a list row."""
    return ("native-prompt=text",) if text_prompt(row) else ()


def matches_prompt(opts, row):
    return (opts.get("native-prompt") == "text") == text_prompt(row)


def prompt_key(opts):
    """Append to existing cell keys without changing any default key."""
    return ("native-prompt=text",) if opts.get("native-prompt") == "text" else ()


def launch_rows(rows, counted=None):
    """The rows a number reads, of summary rows of which each is one pass of a launch: the one place that puts the passes of a
    launch together. The first pass stays (the cold number), and one more row stands for the launch (_middle_row).

    A launch that names its last pass (counted_pass: Windows text tasks since 2026-12-23, and a phone's of LiteRT-LM and llama.cpp,
    whose passes are a file each) has two or three passes and gives the last one, or four and more and gives the middle of passes 2 to 4; where one of the three is missing, nothing. Its passes share
    their file and its start time. A launch that starts in the same second as the one before it (a stand-in's; an engine
    takes longer) begins where a pass number comes again.

    Every other row is its own run and stays as it is, unless `counted` is given: those of the rows that pool into a number.
    Then only they come back, and the other launches are put together too, each to the middle of those of its passes 2 to 4
    that count (_places). Rows in, rows out, in their order; the result goes through unchanged a second time."""
    out, launches = [], {}
    for r in rows:
        last, n = str(r.get("counted_pass") or ""), str(r.get("launch_pass") or "")
        if not last:
            out.append((None, r))
            continue
        key = (r.get("source"), r.get("timestamp"), text_prompt(r))
        if key not in launches or n in launches[key]:
            launches[key] = {}
            out.append((last, launches[key]))
        launches[key][n] = r
    flat = []
    for last, x in out:
        if last is None:
            flat.append(x)
            continue
        passes = [x.get(n) for n in MIDDLE_PASSES]
        row = x.get(last) if int(last) < 4 else None if None in passes else _middle_row(
            passes, x.get("5"), first=x.get("1"))
        flat += [r for r in (x.get("1"), row) if r is not None]
    if counted is None:
        return flat
    counted, out = {id(r) for r in counted}, []
    for began, passes in _places(flat):
        first, middle, fifth = ([r for n, r in passes if id(r) in counted and lo <= n <= hi] for lo, hi in ((0, 1), (2, 4), (5, 5)))
        if len(middle) > 1 or middle and fifth:
            cold = next((r for n, r in passes if n == 1), None)
            middle = [_middle_row(middle, *fifth or [None], False, began, cold)]
        out += first + middle
    return out


def _alone(r):
    """Was the program started for this one pass? ExecuTorch on the Mac, but for a launch of several passes (executorch_mac.PASSES_STAMP)."""
    # A numbered comparison start groups the four runs even when each has its own process.
    return (r.get("platform") == "mac" and (r.get("runtime") or "").startswith("executorch")
            and not r.get("compare_start") and not several_passes(r))


def several_passes(r):
    """Is the row a pass of a launch of several, of ExecuTorch on the Mac? Its memory is one reading of the whole launch."""
    return (r.get("platform") == "mac" and (r.get("runtime") or "").startswith("executorch")
            and "passes" in (r.get("harness_stamp") or "").split("+")[1:])


def in_order(r):
    """The key that sorts rows by time, a first pass before the others of its second. In a Mac JSONL file the passes are appended in
    order. The next launch can start in the same second as the previous one's last pass. Sorting cold passes first would move that pass."""
    appended = r.get("platform") == "mac" and str(r.get("source") or "").endswith((".jsonl", ".jsonl.attempt1"))
    return r.get("timestamp") or "", not appended and r.get("cold_run") != "True"


def _places(rows):
    """[(when a launch began, [(which pass of it, row)])] for rows that do not name their pass, in the order of time. A PC gives all passes
    of a launch its start time; on a Mac, an iPhone and Linux the first pass, a cold one, begins a launch. (0, row) = a run that
    stands for itself: a launch's row; on Android, where the phone rests before the one pass that counts; ExecuTorch on the Mac, where
    its program is started for every run (_alone)."""
    out, began, prompt = [], None, None
    for r in sorted(rows, key=in_order):
        plat, when, cold = r.get("platform"), r.get("timestamp") or "", r.get("cold_run") == "True"
        if (r.get("counted_pass") or COUNTED_PASSES in r or plat not in ("mac", "ios", "linux", "windows")
                or _alone(r)):
            out.append((when, [(0, r)]))
            began = None
            continue
        if began is None or (when != began if plat == "windows" else cold) or text_prompt(r) != prompt:
            began, prompt = when, text_prompt(r)
            out.append((when, []))
        passes = out[-1][1]
        # a launch whose first pass is not there begins with its second
        passes.append((passes[-1][0] + 1 if passes else 1 if cold else 2, r))
    return out


def without_short_launches(rows):
    """The rows of one session without its launches of two or three passes, where it has one of four or more; else all of them. For the
    Mac and the iPhone, whose records do not name their pass. A session there begins with an anchor row of three passes, the measure of
    how far the device drifts from session to session. It is the same runtime, model and task as one of the rows to come, and would give
    that runtime alone a launch more. The passes made count, valid or not; a launch of one pass is in no median of later passes. A launch
    with a pass that ended badly stays, whatever its length: one of four that dies in its third looks like the anchor, and the row has to
    say that a run failed."""
    from run_flags import ended
    if not rows or rows[0].get("platform") not in ("mac", "ios"):
        return rows
    launches = [(passes[-1][0], passes) for _, passes in _places(rows)]
    if max(made for made, _ in launches) < 4:
        return rows
    short = {id(r) for made, passes in launches if made in (2, 3) and not any(ended(r) for _, r in passes) for _, r in passes}
    return [r for r in rows if id(r) not in short]


SLOWED = .9     # a counted pass under this share of the pass right before it in the same launch: the device slowed down


def slowed_down(rows, counted, metric, least_ms=0):
    """Did the device slow down within its launches? -> (how much speed a counted pass kept from the preceding pass or, on Linux and Windows, from the first or the first counted one, the middle one of the
    launches; the best pass of each launch; the last counted pass of each, or the launch's number where that is lower), the last two as (middle, lowest, highest) in multiples of the number's
    own speed. None = it held its speed (SLOWED), or no counted pass has one before it.

    rows: every pass of the number's session, each as it was recorded; counted: the rows a number reads (launch_rows). The passes of a launch are those with one
    start time, and on a Mac, an iPhone and Linux those from one cold pass to the next. llama-bench has its repetitions in one row (decode_tps_before, and on a
    computer decode_tps_counted, prefill_tps_counted).
    ExecuTorch on the Mac starts its program for every pass. A time to the first token is read as a speed; it has to be `least_ms` longer besides."""
    launches, began, mine = [], None, {id(p) for r in counted for p in (r.get(COUNTED_PASSES) or [r])}

    def place(r):
        n = str(r.get("launch_pass") or "")
        return r.get("timestamp") or "", int(n) if n.isdigit() else 0, r.get("cold_run") != "True"
    for r in sorted((p for r in rows for p in (r.get(COUNTED_PASSES) or [r])), key=place):
        when, cold = r.get("timestamp") or "", r.get("cold_run") == "True"
        alone = _alone(r)
        if began is None or alone or cold or r.get("platform") in ("android", "windows") and when != began:
            launches.append([])
        began = when
        if metric == "decode_tps" and float(r.get("decode_tps_before") or 0):
            launches[-1].append((float(r["decode_tps_before"]), False))
        several = str(r.get(f"{metric}_counted") or "").split()
        if several:     # llama-bench on a computer: each of the repetitions whose middle one is the launch's number
            launches[-1] += [(float(v), id(r) in mine) for v in several]
            continue
        value = float(r.get(metric) or 0)
        launches[-1].append((1000 / value if metric == "ttft_ms" else value, id(r) in mine) if value else (0, False))
    computer = any(row.get("platform") in ("linux", "windows") for row in rows)
    # On Linux even a smaller loss matters when the counted passes of every start are slower one after the other. The first pass is slow for reasons of its own.
    gradual = any(row.get("platform") == "linux" for row in rows) and metric != "ttft_ms"
    falls, best, last, numbers = [], [], [], []
    for passes in launches:
        used = [v for v, counts in passes if counts]
        if not used:
            continue
        pairs = [(before, now) for (before, _), (now, counts) in zip(passes, passes[1:]) if counts and before]
        gradual = gradual and len(used) > 2 and all(now < before for before, now in zip(used, used[1:])) and used[-1] <= .97 * used[0]
        # Small steps can add up to a tenth by the last counted pass.
        if computer:
            pairs += [(before, used[-1]) for before in (passes[0][0], used[0]) if before]
        if pairs:
            falls.append(min(now / before if metric != "ttft_ms" or 1000 / now - 1000 / before > least_ms else 1 for before, now in pairs))
        best.append(max(used + [before for before, _ in pairs]))
        numbers.append(_statistics.median(used))
        last.append(min(used[-1], numbers[-1]))     # a phone that recovered on its last pass: the number itself is the lower end
    fall = _statistics.median(falls) if falls else 1
    if not best or (not gradual and (fall > SLOWED or fall == SLOWED and not computer)):
        return None
    number = _statistics.median(numbers)
    return (fall, *(tuple(f(speeds) / number for f in (_statistics.median, min, max)) for speeds in (best, last)))


def _middle_row(passes, fifth, whole=True, began=None, first=None):
    """One row for the counted passes of a launch.

    Each of PASS_METRICS is the middle one of theirs; empty where a pass lacks it, if the launch has to be `whole`. What is wrong with
    one of them is wrong with the row, because a middle of two is another number: their run flags together, the first failed
    text check, the first thermal state that is not nominal. Everything else is the last one's. COUNTED_PASSES: the passes, for
    their number and how far they lie apart. LATER_GAIN: how much faster the fifth pass was than that middle, {metric: factor},
    above 1 = faster (for the first token: shorter)."""
    row = dict(passes[-1], counted_pass="", launch_pass="2-4")
    row["timestamp"] = began or row.get("timestamp")
    row["run_flags"] = ",".join(dict.fromkeys(f for r in passes for f in (r.get("run_flags") or "").split(",") if f))
    row["text_check"] = next((r["text_check"] for r in passes if (r.get("text_check") or "").startswith("FAIL")),
                             passes[-1].get("text_check") or "")
    row["thermal_initial"] = next((r["thermal_initial"] for r in passes if r.get("thermal_initial") not in (None, "", "nominal")),
                                  passes[-1].get("thermal_initial") or "")
    row[COUNTED_PASSES], row[LATER_GAIN] = passes, {}
    row["first_pass"] = first     # never counted, kept for the speed before the counted passes
    for metric in PASS_METRICS:
        values, after = [v for r in passes if (v := float(r.get(metric) or 0))], float((fifth or {}).get(metric) or 0)
        middle = _statistics.median(values) if values and (len(values) == len(passes) or not whole) else ""
        row[metric] = str(middle)
        if middle and after:
            row[LATER_GAIN][metric] = middle / after if metric == "ttft_ms" else after / middle
    if any(r.get("ttft_how") == "estimate" for r in passes):      # one pass that nobody timed makes the middle one an estimate too
        row["ttft_how"] = "estimate"
        for key in ("ttft_least_ms", "ttft_most_ms"):
            ends = [r.get(key if r.get("ttft_how") == "estimate" else "ttft_ms") for r in passes]
            row[key] = str(_statistics.median(map(float, ends))) if all(ends) else ""
    for key in ("ttft_engine_ms", "ttft_before_ms"):
        row[key] = str(_statistics.median(float(r[key]) for r in passes)) if all(r.get(key) for r in passes) else ""
    open_reply = any(r.get("reply_least_tps") for r in passes)      # one pass with a span gives the middle one a span
    for key in ("reply_tps", "reply_least_tps", "reply_most_tps"):
        values = [r.get(key if r.get("reply_least_tps") else "reply_tps") for r in passes]
        row[key] = str(_statistics.median(map(float, values))) if all(values) and (open_reply or key == "reply_tps") else ""
    return row


def typed(text):
    """The commands in a text as a person types them on this computer."""
    return text.replace("./bench ", ".\\bench.cmd ") if _sys.platform == "win32" else text

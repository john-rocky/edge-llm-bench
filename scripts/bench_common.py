"""Shared display tables for the result renderers (RESULTS.md and
LEADERBOARD.md must not drift on naming).

LOGICAL_MODELS: different runtimes pull weights from different HF orgs, so the
same logical model ends up under several string IDs; entries map a
case-insensitive substring of model.id to a canonical display name. Order
matters — first hit wins, so more specific patterns come first (see the OptiQ
and CQ4 comments: builds that must not pool stay distinct).
"""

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
    "iPhone18,1": "iPhone 17 Pro",
    "SM-S942Q": "Galaxy S26",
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


def tilde(path: str) -> str:
    """A path as a published record may carry it: this account's home directory as ~."""
    home = _os.path.expanduser("~") + _os.sep
    return "~/" + path[len(home):] if path.startswith(home) else path


def logical_model(model_id: str) -> str:
    """Canonical display name for a model, collapsing per-runtime HF IDs."""
    needle = model_id.lower()
    for pat, name in LOGICAL_MODELS:
        if pat in needle:
            return name
    return model_id


def runtime_display(runtime: str) -> str:
    return {
        "mlx-swift": "mlx-swift",
        "llama.cpp": "llama.cpp",
        "coreml-llm": "coreml-llm",
        "executorch": "executorch",
        "anemll": "anemll",
        "litert-lm": "litert-lm",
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
import tempfile as _tempfile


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
        _os.replace(tmp, path)
    except BaseException:
        try:
            _os.unlink(tmp)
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

import json as _json
import os as _os
import subprocess as _subprocess

_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
BANDWIDTH_JSON = _os.path.join(_ROOT, "devices", "memory-bandwidth.json")
ARTIFACT_BYTES_JSON = _os.path.join(_ROOT, "models", "artifact-bytes.json")


def left_out_records(root):
    """The committed files of results/raw that this clone keeps off the disk (the README's small clone is a sparse
    checkout without them), as repo paths. Empty in a full clone and outside git."""
    try:
        listed = _subprocess.run(["git", "-C", str(root), "ls-files", "-t", "-z", "--", "results/raw"],
                                 stdout=_subprocess.PIPE, stderr=_subprocess.DEVNULL)
    except OSError:
        return set()
    if listed.returncode:
        return set()
    return {_os.fsdecode(entry[2:]) for entry in listed.stdout.split(b"\0") if entry.startswith(b"S ")}


# What a command that needs every record says in such a clone.
GET_ALL_RECORDS = "run `git sparse-checkout disable` first (it downloads every record; they take about 1 GB of disk space)"


def _load_json(path):
    try:
        with open(path) as fh:
            return _json.load(fh)
    except (OSError, ValueError):
        return {}


def bandwidth_ceiling(device_identifier: str):
    """-> (gbps, basis, source) for a record's device.modelIdentifier, or
    (None, basis, source) when the registry says nothing citable exists."""
    d = _load_json(BANDWIDTH_JSON).get("devices", {}).get(device_identifier)
    if not d:
        return None, "unregistered", ""
    return d.get("gbps"), d.get("basis", ""), d.get("source", "")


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
        if path == name or path.endswith("/" + name) or base == prefix + name:
            return True
    # ONNX Runtime's matrix selects the directory containing the ONNX and external data.
    return bool(files and path) and all(name.startswith(path + "/") for name in files)


def artifact_entry(arm: str, model_id: str, platform: str = "",
                   model_file: str = "", captured: str = "", *, device: str = "",
                   session_file: str = ""):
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
    the cell has no file=. Undated entries still use only `model_file`."""
    best, dated = None, None
    for e in _load_json(ARTIFACT_BYTES_JSON).get("artifacts", []):
        if e.get("arm") != arm or e.get("model_id") != model_id:
            continue
        plat = e.get("platform") or ""
        if plat and plat != platform:
            continue
        since = e.get("since") or ""
        files = e.get("resolved_files") or e.get("files") or []
        match_file = model_file or (session_file if since else "")
        if match_file and not _artifact_matches(match_file, model_id, files):
            continue
        if since:
            if (match_file and captured and captured[:10] >= since
                    and (not e.get("device") or e["device"] == device)
                    and (dated is None or since > dated["since"])):
                dated = e
            continue
        if best is None or (plat and not (best.get("platform") or "")):
            best = e
    if dated is not None:
        return dated
    # A llama.cpp side build on another device (llama.cpp-npu / llama.cpp-gpu, the
    # Android NPU / GPU rows since 2026-10-07) loads the same GGUF the CPU arm's row
    # registers (cells file= is the same file), so its bytes are that entry's.
    if best is None and arm.startswith("llama.cpp-"):
        return artifact_entry("llama.cpp", model_id, platform, model_file, captured,
                              device=device, session_file=session_file)
    return best


def artifact_bytes(arm: str, model_id: str, platform: str = "",
                   model_file: str = "", captured: str = ""):
    """Bytes a decode step reads for this cell: the entry's `streamed_bytes`
    (artifact minus per-token-gathered tables, scripts/artifact_streamed_bytes.py)
    when present, else the whole artifact's `bytes`; None = not registered.
    model_file / captured: artifact_entry."""
    e = artifact_entry(arm, model_id, platform, model_file, captured)
    if not e:
        return None
    return e.get("streamed_bytes") or e.get("bytes")


def bandwidth_utilization(decode_tps, arm: str, model_id: str,
                          device_identifier: str, platform: str = "",
                          model_file: str = "", captured: str = "", *, session_file: str = ""):
    """-> dict(pct, bytes, artifact_bytes, streamed, gbps, basis) or None when
    any input is missing. pct = decode_tps * bytes / (gbps * 1e9) * 100, with
    bytes = the per-token figure (streamed_bytes if registered, else the
    artifact). model_file / captured / session_file: artifact_entry."""
    if not decode_tps:
        return None
    e = artifact_entry(arm, model_id, platform, model_file, captured,
                       device=device_identifier if arm.startswith("litert-lm") else "",
                       session_file=session_file)
    gbps, basis, _ = bandwidth_ceiling(device_identifier)
    nbytes = (e.get("streamed_bytes") or e.get("bytes")) if e else None
    if not nbytes or not gbps:
        return None
    return {"pct": decode_tps * nbytes / (gbps * 1e9) * 100.0,
            "bytes": nbytes, "artifact_bytes": e.get("bytes"),
            "streamed": bool(e.get("streamed_bytes")),
            "gbps": gbps, "basis": basis}


def fmt_bw(u, estimate_mark: str = "~") -> str:
    """'12.3%' — prefixed with `estimate_mark` when the ceiling is not a vendor
    figure (estimate / derived), so a reader never mistakes it for one."""
    if not u:
        return "—"
    mark = "" if u["basis"] == "vendor" else estimate_mark
    return f"{mark}{u['pct']:.1f}%"


# litert-community/Qwen3-{0.6B,1.7B,4B}: on 2026-10-31 (UTC; Hub commits 2670e142, ebb4eef4, 965e091f,
# 04:49-05:08) the Hub replaced three files in place, under the same names, with GPU-composite exports
# that keep their weights in a separate section (the cards since: "a new LiteRT Torch export ... GPU
# composite ops", "external weights"). android/bench/run_cell.py labels a file by its name, so the Android
# rows captured since carry the replaced files' labels (first: the Galaxy S26 sitting of 2026-11-01 UTC).
# The records' model sha256 (read 2026-11-03): every Android LiteRT-LM row of these files captured before
# 2026-10-31 holds an earlier content, every row since the new one. The Windows rows of these files (first: the
# sittings of 2026-11-06 UTC, whose model files' sha256 on the PC were read equal to the Hub's before them) run the
# same litert-lm-cpu / litert-lm-gpu arms on the new content (and litert-lm-gpu-igpu, the GPU arm on the PC's integrated
# GPU, from 2026-11-07), and scripts/run_windows_matrix.py labels them by the same file names. -> (model id, file, first UTC date, labels the rows carry, the label of the content they ran: the
# recipe as the Hub card states it)
QWEN3_06B_APPLE_DYNAMIC_INT4 = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32"
REPLACED_FILE_LABELS = (
    ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-10-31",
     ("INT4 (dynamic, block-32 weights, FP32 act; GPU-graph build 2026-08-04)",),
     "INT4 (dynamic, block-32 weights, FP32 act; GPU-composite export, external weights; Hub file of 2026-10-31)"),
    ("litert-community/Qwen3-1.7B", "Qwen3_1.7B.litertlm", "2026-10-31",
     ("INT8 (dynamic_wi8_afp32: int8 weights, FP32 act; CPU-recipe file)",),
     "INT8 (dynamic_wi8_afp32: int8 weights, FP32 act; GPU-composite export, external weights; Hub file of 2026-10-31)"),
    ("litert-community/Qwen3-4B", "qwen3_4b_mixed_int4.litertlm", "2026-10-31",
     ("INT4 (mixed, blockwise gs32)",),
     "INT4 (dynamic, block-32 weights, FP32 act; GPU-composite export, external weights; Hub file of 2026-10-31)"),
    # The Mac16,9 records since 2026-10-31 carry Hub revisions bd472017, 8768ea43 and 8d42ab5f.
    # All resolve to bf1aba9ce8d96312…, the Hub file iPhone19,2 ran on 2026-12-01 UTC.
    (QWEN3_06B_APPLE_DYNAMIC_INT4, "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-10-31",
     ("INT4 (dynamic, block-32 weights, FP32 act; GPU-graph build 2026-08-04)",),
     "INT4 (dynamic, block-32 weights, FP32 act; GPU-composite export, external weights; Hub file of 2026-10-31)"),
)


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
    applied. Returns (label, corrected?).
    """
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
                        and runtime in ("litert-lm-cpu", "litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack", "litert-lm-gpu",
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

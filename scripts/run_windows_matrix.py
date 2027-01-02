#!/usr/bin/env python3
"""Runs the windows rows of cells files through a pluggable executor.
LiteRT-LM CPU rows use the engine default unless ynnpack=1 requests --enable_ynnpack=true.
A LiteRT-LM row runs the program that windows/build_litert_lm.ps1 builds; with engine=package it runs Google's own wheel for Windows
(scripts/windows_package.py), several passes in one process for both tasks.

A native-benchmark-<P>x<D> row runs each engine's own benchmark with the counts forced, by the phones' rules
(android/bench/run_cell.py): LiteRT-LM's --benchmark flags, with regime=warm five iterations in one process;
llama.cpp's llama-bench of the same release asset, two launches per run (the prefill one, then the decode one on a P-token
context) with five repetitions each. One record a run: the middle one of passes 2 to 4, and all passes (NATIVE_PASSES; --native-passes 4
leaves out the fifth, which no number reads).

The Windows counterpart of scripts/run_mac_matrix.py and android/ddp/run_ddp.py. It plans the
`windows` rows of one or more cells files (matrices/README.md grammar) using android/bench/run_cell.py's
command rules, fetches and SHA256-verifies pinned Windows x64 llama.cpp release assets from
windows/engine-pins.json (a CUDA label's CUDA runtime zip with it), dispatches execution to a pluggable executor (`register_executor`), and
writes schema/result.v1.json records (`<campaign>/<stem>.jsonl` + `decoded/*.decoded.txt`) from the
landed host logs (`<campaign>/<log_subdir>/<invocation>/`).

  scripts/run_windows_matrix.py --fetch-only [--engines-dir D]
  scripts/run_windows_matrix.py <cells...> --campaign <date>-windows --model-dir <id>=<dir>...

Another harness (e.g. a remote Windows RTX lab executor) registers its transport and calls `main`:

  import run_windows_matrix
  run_windows_matrix.register_executor("lab", fn)  # fn(plan, campaign_dir, args) -> int
  sys.exit(run_windows_matrix.main(["--executor", "lab", ...]))
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import hashlib
import itertools
import json
import os
import pathlib
import re
import shlex
import sys
import urllib.request
import uuid

REPO = pathlib.Path(__file__).resolve().parents[1]
PINS_PATH = REPO / "windows" / "engine-pins.json"
for _p in (REPO / "scripts", REPO / "android" / "bench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from engine_settings import settings  # noqa: E402
import bench_common  # noqa: E402
import model_bits  # noqa: E402
import parsers  # noqa: E402
import record_conditions  # noqa: E402
import run_cell  # noqa: E402
import validate_cells  # noqa: E402
import which_unit  # noqa: E402
import windows_package  # noqa: E402

LITERT_EXE = "litert_lm_advanced_main_windows.exe"
HARNESS = "scripts/run_windows_matrix.py"
HARNESS_STAMP = "2026-10-windows-cli-v1"
# the weekly lists (run_job.ps1 -Undisturbed) record successful attempts and why a run was made again
WEEK_STAMP = "2026-12-windows-undisturbed-v1"
RSS_BASIS = "PeakWorkingSet64 of the engine process, read every 0.5 s while it runs"
NAMESPACE = uuid.UUID("5d3f8a2e-1c47-4b8e-9a51-7e2c0f6b9d14")
GPU_SUBSTR = "NVIDIA"
ROW_KEYS = {"backend", "context-tokens", "runs", "ynnpack", "local", "file", "exclude", "manual", "adapter", "regime",
            "beside", "cpu-threads", "threads", "threads-prompt", "engine", "passes", "native-prompt", "drafter", "drafter-file"}
# A LiteRT-LM GPU row's adapter= (validate_cells.ADAPTERS) -> what the host is told and what the run's log has to show.
# LiteRT-LM's WebGPU path asks Dawn by a power preference (use_low_power=0, from the GPU priority) and reads no device
# flag, so a row without adapter= runs on the discrete GPU (the run's `Selected adapter:` line has to name NVIDIA,
# GPU_SUBSTR). adapter=igpu runs under Windows' per-app graphics preference GpuPreference=1; on the tool's exe
# (windows/run_job.ps1 sets the value before the run and removes it after), and its line has to say
# adapterType=Integrated GPU. The arm is litert-lm-gpu-<adapter>: the
# same exe and file on another GPU is another cell, never a run of the litert-lm-gpu one.
ADAPTERS = {
    "igpu": {"preference": "GpuPreference=1;", "substr": "Intel", "line": "adapterType=Integrated GPU"},
}
ADAPTER_LINE = "Selected adapter: "
# A llama.cpp row's backend= -> the registry flavor of its release asset, and the tool dir it runs from on the host.
# backend=gpu is the Vulkan asset (the arm llama.cpp-gpu), backend=cuda the CUDA one (llama.cpp-cuda): two arms, so the
# two rows of one model and task land in capture files and cells of their own.
LLAMA_FLAVOR = {"": "cpu", "gpu": "vulkan", "cuda": "cuda"}
LLAMA_TOOL = {"": "llama-cpu", "gpu": "llama-gpu", "cuda": "llama-cuda"}
# The device a GPU row's own `using device` line has to name: Vulkan<n> on the Vulkan asset, CUDA<n> on the CUDA one.
LLAMA_DEVICE_PREFIX = {"gpu": "Vulkan", "cuda": "CUDA"}
# A native-benchmark row's tool and the device its GPU launches name (--device). llama-bench silences llama's log, so its
# JSON is the witness: `devices` has to be this one and `gpu_info` has to name GPU_SUBSTR at its index.
LLAMA_BENCH_EXE = "llama-bench.exe"
LLAMA_BENCH_DEVICE = {"gpu": "Vulkan0", "cuda": "CUDA0"}
ANDROID_FLAGS = ("-t", "-ub", "--device")
CPU_THREADS_DROPPED = 1  # any number: the -t of a GPU row goes with the flags above
# A llama.cpp text row's program (2026-12-23, methodology/fairness-rules.md cold-warm-split): the same request goes to one
# llama-server for every pass. llama-cli cannot make a second pass, its next turn reads the text from the prompt cache; it
# starts this same server code in its own process and sends it this same request.
LLAMA_SERVER_EXE = "llama-server.exe"
# How often a text launch of either runtime does its task in one process. Every pass is a record, and conditions.countedPass
# names the last one: of four or five the middle of passes 2 to 4 is the launch's number, with fewer the first is
# (bench_common.launch_rows). The first is kept as the cold one. --passes sets the job default for both runtimes.
# A row with passes= uses that count instead.
TEXT_PASSES = 2
# conditions.sampler of a llama.cpp text row: what we ask for, and that nothing else is ours
LLAMA_SAMPLER = f"temperature 0 ({parsers.LLAMA_SAMPLER_FLAGS}), the rest from the model file"
RE_FIRST_ANSWER = re.compile(r"^===TWO_PASS answer 1===\n(.*?)^===TWO_PASS ", re.M | re.S)
UNSAFE = frozenset(' \t"%!^&|<>')
# run_cell's --chat-template-kwargs value for a Gemma 4 GGUF, quoted for sh: on the host one word, quoted for
# cmd.exe and CommandLineToArgvW (no blank, its quotes balanced), the one word exempt from UNSAFE.
# run_cell.llama_thinking_flags' one word, as the phone's shell and as cmd.exe want it quoted
THINKING_WORDS = {shlex.quote('{"enable_thinking":%s}' % value): r'"{\"enable_thinking\":%s}"' % value for value in ("true", "false")}
# The KV cache an NPU bundle was exported with, by file (conditions.contextTokens, the form of Android's own bundles:
# "aot-fixed-<n>"). The file's metadata does not state it and the settings echo reads 0; the source is written per row.
NPU_CACHE_TOKENS = {
    # the engine's refusal of a longer prefill on the host: "Exceeding the maximum number of tokens allowed: 4200 >= 4096"
    "gemma-4-E2B-it_intel_PTL.litertlm": 4096,
}


def raw_root() -> pathlib.Path:
    """Where campaigns live: BENCH_RAW_ROOT, else <repo>/results/raw."""
    return pathlib.Path(os.environ.get("BENCH_RAW_ROOT") or REPO / "results" / "raw")


def file_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def model_identity(metas: list, model_file: str, device_sha: str | None = None) -> tuple:
    """What the host wrote into every launch of one run about the model file and about itself -> (the fields of the
    record's model, those of its provenance). Keep the highest form but only a unanimous hash. A file in
    numbered shards: one hash of all of them (model_bits.content_key)."""
    forms = []
    for meta in metas:
        version = meta.get("runnerForm")
        if version is not None:
            try:
                forms.append(int(version))
            except (TypeError, ValueError, OverflowError):
                forms.append(record_conditions.RUNNER_FORM)
    said = [meta.get("modelSha256") or {} for meta in metas]
    # A resumed job can have a launch from before the host upgrade.
    # Keep the stricter form and require evidence from both launches.
    provenance = {"runnerForm": max(forms)} if forms else {}
    # A weekly job also hashes the model when it installs it. Older launches have only that reading.
    if device_sha and not forms and not any("modelSha256" in meta for meta in metas):
        return {"sha256": device_sha}, {"modelShaSource": "device"}
    shas = said[0]
    if any(other != shas for other in said) or sorted(shas) != sorted(record_conditions.parts(model_file)):
        return {}, provenance
    key = model_bits.content_key(shas)
    if device_sha and len(shas) == 1:
        if key != device_sha:
            return {}, provenance
        return {"sha256": key}, {**provenance, "modelShaSource": "device"}
    return {"sha256": key}, {**provenance, "modelShaSource": "host"}


# By default a launch of a native-benchmark row makes five passes in one process, and its number is the middle one of passes 2 to 4, for
# the prompt speed, the reply speed and the first token each (bench_common.launch_rows; methodology/fairness-rules.md
# cold-warm-split). A pass is one iteration of LiteRT-LM (regime=warm), and one repetition of llama-bench, whose launches run
# one whole untimed prompt before the first timed prompt repetition and one untimed token before the first timed reply
# repetition: prompt repetition n is pass n + 1, reply repetition n is pass n. The phones' runner keeps its own two iterations
# (run_cell.WARM_ITERATIONS).
NATIVE_PASSES = 5
NATIVE_STAMP = "+passes-2-4"
# engine=package rows: the word that stands for the package's folder until its pin names it (windows/engine-pins.json), and the part of
# their harnessStamp that keeps their series apart from the one of the program that we build
PACKAGE_TOOL = "litert-package"
PACKAGE_STAMP = "+package"
# a pass in conditions.launchPasses, field by field, and the summary's column of it that launch_rows reads
PASS_SPEEDS = {"promptTokensPerSecond": "prefill_tps", "decodeTokensPerSecond": "decode_tps", "firstTokenLatencyMS": "ttft_ms"}


def native_counts(task: str) -> tuple | None:
    """(prefill, decode) of a native-benchmark-<P>x<D> task, None for a prompt task."""
    if not validate_cells.NATIVE_TASK.match(task):
        return None
    return tuple(int(n) for n in task[len("native-benchmark-"):].split("x"))


@dataclasses.dataclass(frozen=True)
class WinRow:
    """A planned windows row and its edge-llm-bench arm."""

    index: int
    runtime: str
    backend: str
    model_id: str
    task: str
    runs: int
    ctx: int
    ynnpack: bool
    arm: str
    file_opt: str = ""
    adapter: str = ""
    regime: str = "cold"
    beside: str = ""  # another registered release than the pinned one, run in turn with the pinned row
    cpu_threads: int = 0  # --num_cpu_threads=<N>; 0: no flag, the engine's own count
    threads: int = 0  # the CPU threads of the reply (threads=), of the prompt too unless the next one says another count
    threads_prompt: int = 0  # llama.cpp's for the prompt (threads-prompt=)
    engine: str = ""
    passes: int = 0  # 0 takes the job default
    native_prompt: str = ""
    drafter: str = ""
    drafter_file: str = ""
    drafter_repo: str = ""
    drafter_sha: str = ""
    spec_type: str = "draft-mtp"
    draft_max: int | None = None

    def asked_threads(self, phase: str | None = None) -> int:
        """The count this row, or one launch of its llama-bench run, was told; 0: none, the engine's own."""
        return (self.threads_prompt if phase == "prefill" else 0) or self.threads or self.cpu_threads

    @property
    def row_id(self) -> str:
        return f"r{self.index:02d}"

    @property
    def stem(self) -> str:
        # a warm row's captures keep a name of their own, as run_cell.capture_stem's do
        return (f"{self.arm}_{self.model_id.replace('/', '_')}_{self.task}"
                + ("__prompt-text" if self.native_prompt == "text" else "")
                + (f"__beside{self.beside}" if self.beside else "")
                + ("__warm" if self.regime == "warm" else "") + ("__package" if self.package else ""))

    @property
    def package(self) -> bool:
        """Does the row run Google's own package (engine=package)? Its arm is the one of the program we build: the record's
        engineArtifact and harnessStamp tell the two apart."""
        return self.engine == "package"

    @property
    def native(self) -> tuple | None:
        return native_counts(self.task)

    @property
    def two_launch(self) -> bool:
        """A run = llama-bench's prefill launch, then its decode launch (run_cell.LLAMA_BENCH_PHASES)."""
        return run_cell.llama_bench_two_launch(self.runtime, self.task)

    @property
    def server(self) -> bool:
        """A run = one llama-server that answers the same request once for each pass."""
        return self.runtime == "llama.cpp" and not self.native

    def run_logs(self, run_idx: int) -> list:
        """The run's launches as [(phase or None, name of its host log and JSON)], in the order the host runs them."""
        if self.two_launch:
            return [(phase, f"{self.row_id}-{run_idx}-{phase}_run1") for phase in run_cell.LLAMA_BENCH_PHASES]
        return [(None, f"{self.row_id}_run{run_idx}")]

    @property
    def tool(self) -> str:
        if self.package:
            return PACKAGE_TOOL
        return ("litert" if self.runtime == "litert-lm" else LLAMA_TOOL[self.backend]) + (f"@{self.beside}" if self.beside else "")

    @property
    def cell(self) -> tuple:
        """What a row and its beside= rows share."""
        return (self.arm, self.model_id, self.task, self.file_opt, self.ctx, self.regime, self.engine)


@dataclasses.dataclass
class Plan:
    """Planned Windows matrix job: rows, staged model files, llama.cpp labels, and job.json dict."""

    rows: list
    models: dict  # model_key(row) -> (Path, size_bytes)
    labels: dict  # tool -> pinned label
    job: dict
    passes: int = TEXT_PASSES  # default for text launches
    native_passes: int = NATIVE_PASSES  # default for native launches
    packages: dict = dataclasses.field(default_factory=dict)  # beside tag (empty for the weekly pin) -> wheel pin
    choices: dict = dataclasses.field(default_factory=dict)

    def passes_for(self, row):
        return row.passes or (self.native_passes if row.native else self.passes)


def package_row_problems(row: dict) -> list:
    """What an engine=package row cannot be."""
    out = []
    if (row["runtime"], row["backend"]) not in (("litert-lm", "cpu"), ("litert-lm", "gpu")):
        out.append("engine=package is a litert-lm backend=cpu|gpu row's word only")
    if row["ynnpack"]:
        out.append("no ynnpack= with engine=package (the package chooses the CPU library by the model file)")
    if row["native"] and row["regime"] != "warm":
        out.append("a native-benchmark row with engine=package needs regime=warm (its launches make several passes)")
    return out


def model_key(row: WinRow) -> str:
    return f"{row.runtime} {row.model_id.lower()} {row.file_opt}".rstrip()


def load_pins(pins_path: pathlib.Path = PINS_PATH) -> dict:
    """windows/engine-pins.json's llama.cpp entries, plus BENCH_EXTRA_PINS's windows_llama.cpp (add-only)."""
    pins = dict(json.loads(pins_path.read_text(encoding="utf-8"))["llama.cpp"])
    extra_path = os.environ.get("BENCH_EXTRA_PINS")
    if extra_path:
        extra = json.loads(pathlib.Path(extra_path).read_text(encoding="utf-8"))
        for label, entry in (extra.get("windows_llama.cpp") or {}).items():
            if label in pins:
                raise SystemExit(f"BENCH_EXTRA_PINS {extra_path}: windows_llama.cpp {label!r} is already "
                                 f"in {pins_path} (the extra registry only adds labels)")
            pins[label] = entry
    return pins


def load_litert_pins(pins_path: pathlib.Path = PINS_PATH) -> dict:
    """windows/engine-pins.json's litert-lm entries, plus BENCH_EXTRA_PINS's windows_litert-lm (add-only)."""
    pins = dict(json.loads(pins_path.read_text(encoding="utf-8")).get("litert-lm") or {})
    extra_path = os.environ.get("BENCH_EXTRA_PINS")
    if extra_path:
        extra = json.loads(pathlib.Path(extra_path).read_text(encoding="utf-8"))
        for label, entry in (extra.get("windows_litert-lm") or {}).items():
            if label in pins:
                raise SystemExit(f"BENCH_EXTRA_PINS {extra_path}: windows_litert-lm {label!r} is already "
                                 f"in {pins_path} (the extra registry only adds labels)")
            pins[label] = entry
    return pins


def pin_assets(pin: dict) -> list:
    """The release assets a llama.cpp label stages, its own zip first: a CUDA label names the release's CUDA runtime
    zip (`cudart`: the CUDA runtime and cuBLAS DLLs its CUDA backend loads) beside it, expanded into the same dir."""
    return [pin] + ([pin["cudart"]] if pin.get("cudart") else [])


def llama_files(pin: dict) -> dict:
    """{file name: sha256} of the files of a label the witness reads on the host: llama-cli.exe and its dll_files."""
    return {"llama-cli.exe": pin["llama_cli_sha256"], **(pin.get("dll_files") or {})}


def llama_bench_files(pin: dict) -> dict:
    """The same for a native-benchmark row: llama-bench.exe, a small launcher, with the DLL its code is in
    (`llama_bench_files`), and the label's dll_files."""
    return {**pin["llama_bench_files"], **(pin.get("dll_files") or {})}


def llama_server_files(pin: dict) -> dict:
    """The same for a text row: llama-server.exe with the DLL its code is in (`llama_server_files`), and dll_files."""
    return {**pin["llama_server_files"], **(pin.get("dll_files") or {})}


def default_llama_tag(pins_path: pathlib.Path = PINS_PATH) -> str | None:
    """Default Windows llama.cpp release tag from windows_pins, if present."""
    try:
        doc = json.loads(pins_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return (doc.get("windows_pins") or {}).get("llama.cpp")


def pinned_label(pins: dict, backend: str, llama_tag: str | None = None,
                 pins_path: pathlib.Path = PINS_PATH) -> str:
    flavor = LLAMA_FLAVOR[backend]
    tag = llama_tag or os.environ.get("BENCH_WIN_LLAMA_TAG") or ""
    labels = [k for k, v in pins.items() if v.get("flavor") == flavor]
    if tag:
        labels = [k for k in labels if pins[k].get("tag") == tag]
    elif len(labels) > 1:
        def_tag = default_llama_tag(pins_path)
        if def_tag:
            preferred = [k for k in labels if pins[k].get("tag") == def_tag]
            if preferred:
                labels = preferred
    if len(labels) != 1:
        detail = f" for tag {tag!r}" if tag else ""
        raise ValueError(f"windows/engine-pins.json: want one {flavor} label{detail}, got {labels}")
    return labels[0]


def fetch_engines(engines_dir: pathlib.Path, pins: dict, labels: list, dry_run: bool = False,
                  fetch=urllib.request.urlretrieve) -> dict:
    """Download and verify pinned Windows llama.cpp zip assets (pin_assets: a CUDA label's runtime zip as well) into
    <engines_dir>/llama-<label>/; a dir with an asset missing or mismatching moves aside. -> {label: [zip paths]}"""

    def matches(p: pathlib.Path, asset: dict) -> bool:
        return p.is_file() and p.stat().st_size == asset["size"] and file_sha256(p) == asset["sha256"]

    out = {}
    for label in labels:
        assets = pin_assets(pins[label])
        dests = out[label] = [engines_dir / f"llama-{label}" / a["artifact"] for a in assets]
        if dry_run or all(matches(d, a) for d, a in zip(dests, assets)):
            for dest, asset in zip(dests, assets):
                print(f"  llama.cpp {label}: {dest} ({asset['sha256'][:12]})")
            continue
        folder = dests[0].parent
        if folder.exists():
            stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S%f")
            aside = folder.with_name(f"{folder.name}.unverified-{stamp}")
            print(f"  llama.cpp {label}: moving {folder} aside to {aside}")
            folder.rename(aside)
        folder.mkdir(parents=True)
        for dest, asset in zip(dests, assets):
            tmp = dest.with_name(dest.name + ".download")
            fetch(asset["url"], str(tmp))
            if not matches(tmp, asset):
                tmp.unlink(missing_ok=True)
                raise ValueError(f"llama.cpp {label}: {asset['url']} did not match its pin")
            tmp.rename(dest)
    return out


def load_rows(cells_files: list, engines: list | None = None) -> list:
    """Parse and check windows rows from one or more cells files."""
    rows, problems, halves = [], [], {}
    for cells in cells_files:
        for lineno, raw in enumerate(pathlib.Path(cells).read_text(encoding="utf-8").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            plat, rt, mid, task, opts = validate_cells.parse_line(line)
            if plat != "windows" or opts.get("manual") == "1" or opts.get("exclude"):
                continue
            if engines and not any(rt.startswith(e) for e in engines):
                continue
            where = f"{cells}:{lineno} (windows {rt} {mid} {task})"
            if why := validate_cells.drafter_error(plat, rt, mid, task, opts):
                problems.append(f"{where}: {why}")
                continue
            mode, helper = opts.get("drafter", ""), {}
            backend, file = opts.get("backend", ""), opts.get("file", "")
            if mode:
                halves.setdefault(validate_cells.drafter_pair(plat, rt, mid, task, opts), {})[mode] = where
                if rt == "llama.cpp":
                    _, file, helper = validate_cells.windows_gguf(mid, opts)
            ctx = opts.get("context-tokens", "")
            ynnpack = opts.get("ynnpack") == "1"
            adapter = opts.get("adapter", "")
            regime = opts.get("regime", "cold")
            native = native_counts(task)
            if set(opts) - ROW_KEYS:
                problems.append(f"{where}: unsupported option(s): {sorted(set(opts) - ROW_KEYS)}")
            if rt == "litert-lm":
                if backend not in ("cpu", "gpu", "npu"):
                    problems.append(f"{where}: litert-lm needs backend=cpu|gpu|npu")
            elif rt == "llama.cpp":
                if backend not in LLAMA_FLAVOR:
                    problems.append(f"{where}: llama.cpp takes no backend= (CPU), backend=gpu (Vulkan) or backend=cuda")
            else:
                problems.append(f"{where}: runtime must be litert-lm or llama.cpp")
            if task.startswith(("native-", "endurance-")) and native is None:
                problems.append(f"{where}: only prompt tasks and native-benchmark-<P>x<D> are supported on windows")
            if native and backend == "npu":
                problems.append(f"{where}: a native-benchmark row runs on the CPU or a GPU, not on the NPU")
            if regime == "warm" and not run_cell.warm_capable(rt, backend, task):
                problems.append(f"{where}: regime=warm is a litert-lm native-benchmark-<P>x<D> row on "
                                "backend=cpu|gpu only (llama-bench is warm by itself)")
            if native and rt == "llama.cpp":
                if ctx:
                    problems.append(f"{where}: no context-tokens= (llama-bench sizes its own context)")
            elif backend == "npu":
                if ctx:
                    problems.append(f"{where}: no context-tokens= on the NPU (a bundle's cache is fixed at export)")
                if not opts.get("file"):
                    problems.append(f"{where}: the NPU row needs file=<the bundle of this SoC>")
            elif not ctx.isdigit():
                problems.append(f"{where}: needs context-tokens=")
            if ynnpack and (rt, backend) != ("litert-lm", "cpu"):
                problems.append(f"{where}: ynnpack=1 is for litert-lm backend=cpu rows only")
            cpu_threads = int(opts.get("cpu-threads", "0"))
            if "cpu-threads" in opts and ((rt, backend) != ("litert-lm", "cpu") or cpu_threads < 1):
                problems.append(f"{where}: cpu-threads=<N, 1 or more> is for litert-lm backend=cpu rows only")
            if adapter and ((rt, backend) != ("litert-lm", "gpu") or adapter not in ADAPTERS):
                problems.append(f"{where}: adapter= is {'|'.join(sorted(ADAPTERS))} on a litert-lm backend=gpu row only")
            engine = opts.get("engine", "")
            if engine:
                problems += [f"{where}: {why}" for why in package_row_problems(
                    {"runtime": rt, "backend": backend, "ynnpack": ynnpack, "native": native, "regime": regime})]
            thread_problems = validate_cells.row_threads("windows", rt, opts)
            problems += [f"{where}: {why}" for why in thread_problems]
            if thread_problems:
                continue
            threads = [int(opts.get(k, "0")) for k in ("threads", "threads-prompt")]
            arm = (run_cell.arm_name(rt, backend or None, ynnpack or None) + (f"-{adapter}" if adapter else "")
                   + (f"-threads{cpu_threads}" if cpu_threads else ""))
            if mode:
                arm += f"-drafter-{mode}"
            runs = int(opts.get("runs", "3"))
            rows.append(WinRow(len(rows), rt, backend, mid, task, runs, int(ctx or 0),
                               ynnpack, arm, file, adapter, regime, opts.get("beside", ""), cpu_threads, *threads, engine,
                               int(opts.get("passes", 0)), opts.get("native-prompt", ""), mode,
                               helper.get("file", ""), helper.get("repo", ""), helper.get("sha256", ""),
                               helper.get("specType", "draft-mtp"), helper.get("draftMax")))
    validate_cells.drafter_pairs(halves, problems)
    seen = {}
    for row in rows:
        if row.stem in seen:
            problems.append(f"{row.stem}: two rows of one arm, model and task (files {seen[row.stem]!r} and "
                            f"{row.file_opt!r}) would share a capture file and pool in one cell")
        seen.setdefault(row.stem, row.file_opt)
    if problems:
        raise ValueError("; ".join(problems))
    return rows


def prompt_file(task: str) -> pathlib.Path:
    return REPO / "prompts" / "text" / f"{task}.txt"


def task_budget(task: str) -> int:
    tsv = REPO / "prompts" / "text" / "budgets.tsv"
    for line in tsv.read_text(encoding="utf-8").splitlines():
        words = line.split("\t")
        if words[0] == task:
            return int(words[1])
    raise ValueError(f"task {task}: no budget in {tsv}")


def lab_args(row: WinRow, model_filename: str, budget: int | None, gpu_substr: str = GPU_SUBSTR,
             bench_phase: str | None = None, passes: int = TEXT_PASSES, native_passes: int = NATIVE_PASSES) -> list:
    return settings("windows", sys.modules[__name__], row, model_filename, budget, gpu_substr,
                    bench_phase, row.passes or passes, row.passes or native_passes).args


PASS_STAMP = {2: "+two-pass", 3: "+three-pass", 4: "+four-pass", 5: "+five-pass"}


def pass_stamp(row: WinRow, passes: int) -> str:
    """The suffix of a text launch's harnessStamp, "+two-pass" as on the phones: a series is cut where the program or the
    counted pass changed. LiteRT-LM made two passes here before (its records then have the stamp without a suffix)."""
    return "" if passes == TEXT_PASSES and not row.server else PASS_STAMP[passes]


def server_args(args: list, ctx_checkpoints: int | None = None) -> list:
    return settings("windows-server", sys.modules[__name__], args, ctx_checkpoints).args


def server_inputs(row: WinRow, model_filename: str) -> dict:
    return dict(prompt=prompt_file(row.task).read_text(encoding="utf-8"),
                thinking=False if row.drafter else run_cell.thinking(model_filename),
                top_1=bool(row.drafter), budget=task_budget(row.task) if row.drafter else None)


def server_request(row: WinRow, model_filename: str) -> dict:
    """The body a text row's llama-server gets, every pass the same."""
    return settings("request", "matrix", **server_inputs(row, model_filename)).options


def in_turn(rows: list) -> list:
    """[(row, turn)] for launches that take turns: the rows of one model on one place of compute (the CPU, the NVIDIA GPU)
    beside each other, in the order of the file's first such row, under one name `turn` ("" for a row with nothing beside
    it); run_job.ps1 Get-RunOrder then makes run 1 of each, run 2 of each, and so on. The Intel GPU and the NPU keep to
    themselves: the job removes a model's GPU caches whenever the adapter changes, so taking turns with the NVIDIA GPU
    would make every launch build them again."""
    from render_dashboard import model_row
    if any(row.native for row in rows):
        raise ValueError("--in-turn: a native-benchmark row's launches do not take turns")
    if any(row.drafter for row in rows):
        raise ValueError("--in-turn: the two halves of a drafter= row already take turns with each other")
    if any(row.beside for row in rows):
        raise ValueError("--in-turn: the two releases of a beside= row already take turns with each other")
    groups = {}
    for row in rows:
        place = row.adapter or {"": "cpu", "cuda": "gpu"}.get(row.backend, row.backend)
        groups.setdefault(f"{model_row(row.model_id)} {place}", []).append(row)
    ordered = [(row, turn if len(group) > 1 else "") for turn, group in groups.items() for row in group]
    return [(dataclasses.replace(row, index=n), turn) for n, (row, turn) in enumerate(ordered)]


def parse_model_specs(specs: list) -> dict:
    """`--model-file [<runtime>:]<model_id>=<path>[:<size>]` -> {(rt_or_empty, mid.lower()): (Path, size)},
    and {(rt_or_empty, mid.lower(), file name): (Path, size)} for a row that names its file=. An id given
    several files has no plain entry (None): each of its rows has to name one."""
    out = {}
    for item in specs or []:
        lhs, sep, rhs = item.partition("=")
        if not sep or not lhs or not rhs:
            raise ValueError(f"--model-file {item!r}: want [<runtime>:]<model_id>=<path>[:<size>]")
        if ":" in lhs and lhs.split(":", 1)[0] in ("litert-lm", "llama.cpp"):
            rt, mid = lhs.split(":", 1)
        else:
            rt, mid = "", lhs
        size = None
        if ":" in rhs and rhs.rsplit(":", 1)[1].isdigit():
            rhs, size_s = rhs.rsplit(":", 1)
            size = int(size_s)
        path = pathlib.Path(rhs).expanduser()
        if size is None and path.is_file():
            size = path.stat().st_size
        out[(rt, mid.lower(), path.name)] = (path, size)
        plain = (rt, mid.lower())
        out[plain] = None if plain in out and out[plain] != (path, size) else (path, size)
    return out


def resolve_model(row: WinRow, model_specs: dict, beside: pathlib.Path | None = None) -> tuple:
    mid = row.model_id.lower()
    hit = None
    if row.file_opt:
        hit = model_specs.get((row.runtime, mid, row.file_opt)) or model_specs.get(("", mid, row.file_opt))
    if not hit and beside and beside.with_name(row.file_opt).is_file():
        hit = (beside.with_name(row.file_opt), None)
    if not row.drafter:
        hit = hit or model_specs.get((row.runtime, mid)) or model_specs.get(("", mid))
        if not hit and row.runtime == "llama.cpp":      # an id with a helper file too: the model's own is the one that the id names
            own = row.model_id.rpartition("/")[2].removesuffix(".gguf") + ".gguf"
            hit = model_specs.get((row.runtime, mid, own)) or model_specs.get(("", mid, own))
    if hit is None:
        name = row.file_opt or "<path>"
        raise ValueError(f"{row.runtime} {row.model_id}: pass --model-file {row.model_id}={name}")
    path, size = hit
    if size is None:
        if not path.is_file():
            raise ValueError(f"{path}: file does not exist and no :<size> was given")
        size = path.stat().st_size
    return path, size


def releases_in_turn(rows: list, launches: dict) -> list:
    """The launches with each cell's releases in turn: run 1 of the pinned row, run 1 of its beside= row, then run 2 of the
    beside= row, run 2 of the pinned row, and so on: the host is warmer for the second of a pair, and a side that ran first in
    every pair cannot be called faster. A row without another release beside it keeps its launches as they are."""
    groups = {}
    for row in rows:
        key = (bench_common.plain_arm(row.arm), *row.cell[1:], row.beside) if row.drafter else row.cell
        groups.setdefault(key, []).append(row)
    out = []
    for group in groups.values():
        if len(group) == 1:
            out += launches[group[0].index]
            continue
        by_run = []
        for row in group:
            runs = {}
            for launch in launches[row.index]:
                if row.two_launch:
                    runs.setdefault(int(launch["id"].split("-")[1]), []).append(launch)
                else:
                    runs.update({k: [dict(launch, runs=1, firstRun=k)] for k in range(1, row.runs + 1)})
            by_run.append(runs)
        for k in range(1, max(row.runs for row in group) + 1):
            for runs in by_run if k % 2 else by_run[::-1]:
                out += runs.get(k, [])
    return out


def plan_job(cells_files: list, campaign: str, pins: dict, model_specs: dict,
             engines: list | None = None, run_timeout_s: int = 1800,
             llama_tag: str | None = None, ctx_checkpoints: int | None = None, take_turns: bool = False,
             passes: int = TEXT_PASSES, native_passes: int = NATIVE_PASSES,
             package_label: str = "", private_weights: bool = False, litert_label: str = "") -> Plan:
    if native_passes not in (4, 5):
        raise ValueError(f"native_passes={native_passes}: a native-benchmark launch makes 4 passes or 5 (its number is the middle of 2 to 4)")
    rows, turns, packages = load_rows(cells_files, engines), {}, {}
    for row in rows:
        if not row.drafter:
            continue
        build = package_label if row.package else litert_label
        if row.server:
            build = llama_tag or os.environ.get("BENCH_WIN_LLAMA_TAG") or default_llama_tag()
        if why := validate_cells.drafter_build_error(row.runtime, row.beside or build):
            raise ValueError(why)
    for version in {row.beside for row in rows if row.package}:
        pin = windows_package.pinned(version or package_label, pins_path=PINS_PATH)
        if not pin:
            raise ValueError(f"windows/engine-pins.json: no litert-lm-package entry for {version or package_label or 'the pin'}")
        if any(other["folder"] == pin["folder"] or other["sha256"] == pin["sha256"] for other in packages.values()):
            raise ValueError("Two Windows package releases need different wheels and folders")
        packages[version] = pin
    if take_turns:
        ordered = in_turn(rows)
        rows, turns = [row for row, _ in ordered], {row.row_id: turn for row, turn in ordered if turn}
    models, labels, links, weights = {}, {}, {}, {}
    choices = {}
    launches = {row.index: [] for row in rows}
    for row in rows:
        count = row.passes or (native_passes if row.native else passes)
        key = model_key(row)
        if key not in models:
            models[key] = resolve_model(row, model_specs)
        name = models[key][0].name
        if row.drafter_file:
            helper = dataclasses.replace(row, file_opt=row.drafter_file)
            if model_key(helper) not in models:
                models[model_key(helper)] = resolve_model(helper, model_specs, beside=models[key][0])
        if (row.beside or row.native_prompt) and row.runtime == "litert-lm" and not row.package:
            # the engine writes its caches beside the model file: another release gets the file under a folder of its own
            folder = row.beside + ("__prompt-text" if row.native_prompt else "")
            name = f"@{folder}\\{name}"
            links[name] = {"name": name, "bytes": models[key][1], "parts": [], "link": models[key][0].name}
        if row.runtime == "llama.cpp":
            labels[row.tool] = pinned_label(pins, row.backend, llama_tag=row.beside or llama_tag)
        if row.two_launch:
            # one launch entry per llama-bench launch, prefill then decode for each run: the host's job runs its
            # entries in order, so a job cut short leaves whole runs behind
            if not pins[labels[row.tool]].get("llama_bench_files"):
                raise ValueError(f"windows/engine-pins.json: {labels[row.tool]} lists no llama_bench_files, so a "
                                 f"{row.task} record could not name its llama-bench")
            phases = {phase: settings("windows", sys.modules[__name__], row, name, None, GPU_SUBSTR,
                                      phase, passes, count) for phase, _ in row.run_logs(1)}
            choices[row.index] = settings("phases", list(phases.values()))
            for run_idx in range(1, row.runs + 1):
                for phase, log in row.run_logs(run_idx):
                    launches[row.index].append({
                        "id": log.removesuffix("_run1"),
                        "stem": row.stem,
                        "tool": row.tool,
                        "exe": LLAMA_BENCH_EXE,
                        "runs": 1,
                        "args": phases[phase].args,
                    })
            continue
        budget = None if row.native else task_budget(row.task)
        if row.package:
            pin = packages[row.beside]
            cache = windows_package.cache_name(pin, name, row.task if private_weights else "", row.native_prompt)
            if row.backend == "cpu":
                weights[cache] = dict(folder=cache, model=name, bytes=models[key][1])
            launch = {"id": row.row_id, "stem": row.stem, "runs": row.runs, **windows_package.launch(
                row, name, budget, count, pin, cache)}
            if row.adapter:
                adapter = settings("adapter", ADAPTERS[row.adapter]["preference"])
                launch["gpuPreference"] = adapter.record["GpuPreference"]
                choices[row.index] = adapter
            if row.row_id in turns:
                launch["turn"] = turns[row.row_id]
            launches[row.index].append(launch)
            continue
        choice = settings("windows", sys.modules[__name__], row, name, budget, GPU_SUBSTR, None, count, count)
        launch = {
            "id": row.row_id,
            "stem": row.stem,
            "tool": row.tool,
            "runs": row.runs,
            "args": choice.args,
        }
        if row.server:
            if not pins[labels[row.tool]].get("llama_server_files"):
                raise ValueError(f"windows/engine-pins.json: {labels[row.tool]} lists no llama_server_files, so a "
                                 f"{row.task} record could not name its llama-server")
            # the executor writes the request's file (write_job), run_job.ps1 sends it `passes` times
            choice = settings("windows-server", sys.modules[__name__], choice.args, ctx_checkpoints)
            body = settings("request", "matrix", **server_inputs(row, name))
            if row.drafter_file:
                launch["drafterFile"] = row.drafter_file
            choice.record.update(body.record)
            choice.options = body.options
            launch.update(exe=LLAMA_SERVER_EXE, args=choice.args, passes=count,
                          request=f"requests\\{row.row_id}.json")
        if (row.runtime, row.backend) == ("litert-lm", "gpu"):
            # run_job.ps1: the adapter the run asks for ("" = the engine's own choice), the per-app preference that
            # gets it there, and the model file whose GPU caches the run reads or writes (the caches carry no adapter
            # in their names, so the job removes them when the adapter changes)
            launch.update(adapter=row.adapter, modelFile=name)
            if row.adapter:
                adapter = settings("adapter", ADAPTERS[row.adapter]["preference"])
                launch["gpuPreference"] = adapter.record["GpuPreference"]
                choice.record.update(adapter.record)
        choices[row.index] = choice
        if row.row_id in turns:
            launch["turn"] = turns[row.row_id]
        launches[row.index].append(launch)
    job = {
        "campaign": campaign,
        "runTimeoutSeconds": run_timeout_s,
        "models": [{"name": p.name, "bytes": s, "parts": []} for p, s in models.values()] + list(links.values()),
        "engines": {t: pins[lb]["artifact"] for t, lb in labels.items()},
        "launches": releases_in_turn(rows, launches),
    }
    if weights:
        job["cpuWeights"] = list(weights.values())
    plan = Plan(rows, models, labels, job, passes, native_passes, packages)
    plan.choices = choices
    return plan


def read_json(path: pathlib.Path) -> dict:
    """Read UTF-8 or UTF-8-BOM JSON written by PowerShell 5.1, or {} if missing."""
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))


_ISO_TS = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|z|([+-])(\d{2}):?(\d{2}))?$"
)


def utc_timestamp(text: str) -> str | None:
    """ISO-8601 timestamp (including PowerShell Get-Date -Format o's 7 fractional digits and local
    offset) -> YYYY-MM-DDTHH:MM:SSZ in UTC."""
    m = _ISO_TS.match((text or "").strip())
    if not m:
        return None
    date_s, time_s, sign, off_h, off_m = m.groups()
    dt = datetime.datetime.strptime(f"{date_s}T{time_s}", "%Y-%m-%dT%H:%M:%S")
    if sign:
        delta = datetime.timedelta(hours=int(off_h), minutes=int(off_m))
        tz = datetime.timezone(delta if sign == "+" else -delta)
    else:
        tz = datetime.timezone.utc
    return dt.replace(tzinfo=tz).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def catalog_quantization(runtime: str, model_id: str, extra_catalog: str | None = None,
                         model_file: str | pathlib.Path = "") -> str:
    """Quantization string from BENCH_EXTRA_CATALOG when present, else run_cell.guess_quant."""
    path = extra_catalog or os.environ.get("BENCH_EXTRA_CATALOG")
    if path and pathlib.Path(path).is_file():
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        for entry in data.get(runtime, []):
            if isinstance(entry, dict) and entry.get("id", "").lower() == model_id.lower():
                if entry.get("quantization"):
                    return entry["quantization"]
    return run_cell.guess_quant(str(model_file))


def engine_threads(console: str):
    """The CPU thread count the launch's log states (LiteRT-LM's settings echo, llama-cli at -lv 4, llama-bench's JSON),
    else the fact that no flag set one. A row without cpu-threads= passes no thread flag, so its engine runs its default
    (windows/README.md)."""
    m = (re.search(r"^number_of_threads: (\d+)", console, re.M) or re.search(r"\bn_threads = (\d+)", console)
         or re.search(r'^\s*"n_threads": (\d+)', console, re.M))
    return int(m.group(1)) if m else "engine default"


def thread_flags(row: WinRow, console: str, phase: str | None = None) -> list:
    """The flag of a launch whose log does not state the thread count its row asked for (threads=, cpu-threads=)."""
    asked = row.asked_threads(phase)
    return ["cpu-threads-mismatch"] if asked and engine_threads(console) != asked else []


def thread_fields(row: WinRow, launches: list) -> dict:
    """conditions.threads: the count the engine's log states; of a llama-bench run the reply's, with the prompt's beside it where
    the row names its counts. conditions.threadsAsked: what the row said."""
    out = {"threads": engine_threads(launches[-1]["console"])}
    if row.threads:
        if row.two_launch:
            out["threadsPrompt"] = engine_threads(launches[0]["console"])
        out["threadsAsked"] = {"prompt": row.asked_threads("prefill"), "reply": row.threads}
    return out


def thread_stamp(row: WinRow) -> str:
    """What a row that names its counts adds to the harnessStamp: a series of one cell goes over one state of the engine only."""
    if not row.threads:
        return ""
    return f"+threads-{row.threads}" if row.runtime == "litert-lm" else f"+threads-{row.asked_threads('prefill')}-{row.threads}"


def _litert_device(row: WinRow, console: str, gpu_substr: str = GPU_SUBSTR) -> tuple:
    """A LiteRT-LM cpu / gpu launch's device lines -> (conditions, whether it ran off the device the row asks for)."""
    cond = parsers.litert_backend_conditions(console, row.backend, row.ynnpack or None)
    off = cond.get("backendOffReason")
    if row.backend == "gpu":
        cond["gpuAccelerator"], cond["gpuAcceleratorLine"] = parsers.litert_gpu_accelerator(console)
        adapters = [ln for ln in cond["backendRegistered"] if ln.startswith(ADAPTER_LINE)]
        # the GPU the run ran on is the one its log selected (the cell's adapter= only asks for it)
        cond["gpuAdapter"] = adapters[-1][len(ADAPTER_LINE):] if adapters else None
        if row.adapter and not adapters:
            off = off or f"no {ADAPTER_LINE.strip()} line in the log (the row asks for adapter={row.adapter})"
        elif adapters and (ADAPTERS[row.adapter]["line"] if row.adapter else gpu_substr) not in adapters[-1]:
            off = off or adapters[-1]
    if off:
        cond["backendOffReason"] = off
    return cond, bool(off)


def _bench_device(row: WinRow, tests: list, gpu_substr: str = GPU_SUBSTR) -> tuple:
    """A llama-bench GPU run's device fields -> (conditions, whether they show another device than the row's), from
    its launches' JSON tests: `devices`, `n_gpu_layers` and `backends` by the phones' rule
    (parsers.llama_backend_registered), and in `gpu_info`, the asset's GPUs in index order, gpu_substr at the device's
    index."""
    device = LLAMA_BENCH_DEVICE[row.backend]
    index = int(re.search(r"\d+$", device).group())
    cond = {"ggmlDevice": device, "nGpuLayers": 99, "flashAttn": "auto (llama-bench default)",
            "ubatch": "512 (llama-bench default)", "backendRegistered": parsers.llama_bench_device_lines(tests)}
    gpus = [str(t.get("gpu_info") or "").split(", ") for t in tests]
    if not parsers.llama_backend_registered([], device, "", "llama-bench", tests):
        cond["backendOffReason"] = f"the llama-bench JSON does not show every layer on {device}"
    elif not all(len(g) > index and gpu_substr in g[index] for g in gpus):
        cond["backendOffReason"] = f"{device} is not {gpu_substr} in gpu_info: {' | '.join(', '.join(g) for g in gpus)}"
    return cond, "backendOffReason" in cond


def _one_pass(n: int, read: dict, native: tuple, flags: list | None = None) -> dict:
    """Pass n of a launch for conditions.launchPasses: its speeds, its token counts, why it ended (the engines' own benchmarks
    stop at the count they were given) and what its log says against the cell's counts."""
    return {"pass": n, **{k: read.get(k) for k in (*PASS_SPEEDS, "promptTokenCount", "generatedTokenCount")},
            "endReason": "token count" if read.get("generatedTokenCount") == native[1] else None, "flags": flags or []}


def litert_passes(console: str, native: tuple) -> list:
    """Every iteration of a LiteRT-LM launch, each read from its own BenchmarkInfo and held to the cell's counts."""
    text = parsers.cut_aggregated(console)
    starts = [m.start() for m in parsers.RE_BENCHMARK_INFO.finditer(text)] + [len(text)]
    return [_one_pass(n, read, native, parsers.litert_native_counts(text[:starts[n]], *native)["flags"])
            for n, read in enumerate(parsers.parse_litert_iterations(console), 1)]


def llama_bench_samples(console: str) -> list:
    """The tok/s of every timed repetition of a llama-bench launch of one test (samples_ts of its JSON), [] without them."""
    found = re.findall(r'"samples_ts": \[([^\]]*)\]', console)
    return [float(v) for v in found[0].split(",")] if len(found) == 1 and found[0].strip() else []


def llama_bench_passes(launches: list, native: tuple, counts: dict, made: int = NATIVE_PASSES) -> list:
    """Passes 2 to 5 (made: how many repetitions there are) of a llama-bench run: prompt repetitions 1 to 4 of its prefill launch
    beside reply repetitions 2 to 5 of its decode launch. The last prompt repetition and the first reply repetition are in
    conditions.launches (samples_ts) alone. A run of one of the two launches (runs_of) has passes with its speed alone. counts: the
    token counts that the launches' JSON showed."""
    made_by = [(LAUNCH_SPEED[x["phase"]], 2 if x["phase"] == "prefill" else 1, llama_bench_samples(x["console"])) for x in launches]
    return [_one_pass(n, {**{speed: samples[n - before] for speed, before, samples in made_by}, **counts}, native)
            for n in range(2, made + 1) if all(n - before < len(samples) for _, before, samples in made_by)]


# the speed that each of llama-bench's two launches measures; an engine that has one launch for both measures both in it
LAUNCH_SPEED = {"prefill": "promptTokensPerSecond", "decode": "decodeTokensPerSecond"}


def launch_number(passes: list, speeds=tuple(LAUNCH_SPEED.values())) -> dict:
    """The speeds of a launch from its conditions.launchPasses: what bench_common.launch_rows makes of them, {} when one of
    passes 2 to 4 is missing or lacks one of the speeds that the launch was to measure."""
    rows = [{"source": "launch", "timestamp": "", "counted_pass": NATIVE_PASSES, "launch_pass": p["pass"],
             **{column: p[k] for k, column in PASS_SPEEDS.items()}} for p in passes]
    number = next((r for r in bench_common.launch_rows(rows) if r["launch_pass"] == "2-4"), {})
    out = {k: float(number[column]) for k, column in PASS_SPEEDS.items() if number.get(column)}
    return out if set(speeds) <= set(out) else {}


def _package_flags(read):
    flags = list(read["flags"])
    if read["conditions"].get("engineCache", {}).get("xnnpackWeightCache") == "absent":
        flags.append("cpu-weight-cache-not-loaded")
    return flags


def _package_native_fields(row: WinRow, read: dict, passes: int) -> tuple:
    """The same four for a launch of Google's package (windows_package.read), whose passes hold what the package reports."""
    flags, made = _package_flags(read), []
    for n, sample in enumerate(read["samples"], 1):
        counts = (sample.get("promptTokenCount"), sample.get("generatedTokenCount"))
        wrong = [name for name, was, asked in zip(("prompt-token-count-mismatch", "decode-token-count-mismatch"), counts, row.native) if was != asked]
        made.append(_one_pass(n, sample, row.native, wrong))
        if "firstStepAtMostMS" in sample:
            made[-1]["firstStepAtMostMS"] = sample["firstStepAtMostMS"]
        flags += wrong
    cond = {
        **read["conditions"], "regime": "warm", "launchPasses": made,
        "warmupIteration": {k: v for k, v in made[0].items() if k in PASS_SPEEDS or k.endswith("TokenCount")} if made else None,
        "nativeBenchmark": {
            "iterationsRequested": passes, "iterationsParsed": len(made), "measuredIterations": [2, 3, 4],
            "requestedPrefillTokens": row.native[0], "requestedDecodeTokens": row.native[1],
            "countsMatch": bool(made) and not any(p["flags"] for p in made)},
    }
    metrics = {k: made[-1][k] for k in ("promptTokenCount", "generatedTokenCount") if made and made[-1][k] is not None}
    return metrics, cond, list(dict.fromkeys(flags)), read["off"]


def _native_fields(row: WinRow, launches: list, asked: int = NATIVE_PASSES) -> tuple:
    """A native-benchmark run's launches ({"phase", "console"} each) -> (metrics, conditions, flags, off). The five passes are
    read here (litert_passes, llama_bench_passes; asked: how many the launch was to make) into conditions.launchPasses; metrics holds the token counts, the speeds
    come from write_native_records. The counts of a llama-bench launch are read by the phones' function
    (run_cell.llama_bench_rates), and so is a row without regime=warm. The allocation a LiteRT-LM launch logs has to be the
    row's, as on the prompt rows (parsers.context_prompt_results)."""
    if row.two_launch:
        reads = []
        for launch in launches:
            try:
                parsers.parse_llama_bench_json(launch["console"])
                reads.append({"phase": launch["phase"], "console": launch["console"]})
            except (ValueError, AttributeError):  # no whole JSON of llama-bench's: no test, and the count flags say so
                reads.append({"phase": launch["phase"], "console": "[]"})
        metrics, flags = run_cell.llama_bench_rates(reads, row.native, middle=True)
        for launch, read in zip(launches, reads):
            launch["tests"] = read["tests"]
        metrics = {k: v for k, v in metrics.items() if k not in PASS_SPEEDS}  # the mean of the repetitions is no number here
        made = [len(llama_bench_samples(launch["console"])) for launch in launches]
        if not flags and set(made) != {asked}:
            flags.append(f"benchmark-iteration-count-{min(made)}-expected-{asked}")
        flags += list(dict.fromkeys(f for launch in launches for f in thread_flags(row, launch["console"], launch["phase"])))
        cond = {"launchPasses": llama_bench_passes(launches, row.native, metrics, asked),
                "contextTokens": run_cell.llama_bench_context(row.task, run_cell.LLAMA_BENCH_PHASES[-1]),
                "contextTokensBasis": run_cell.LLAMA_BENCH_CONTEXT_BASIS}
        if not row.backend:
            return metrics, cond, flags, False
        device, off = _bench_device(row, [t for launch in launches for t in launch["tests"]])
        return metrics, {**cond, **device}, flags, off
    console = launches[0]["console"]
    if row.regime == "warm":
        passes, last = litert_passes(console, row.native), parsers.litert_native_counts(console, *row.native)
        flags = list(dict.fromkeys(f for p in passes for f in p["flags"])) if passes else list(last["flags"])
        if len(passes) != asked:
            flags.insert(0, f"benchmark-iteration-count-{len(passes)}-expected-{asked}")
        metrics = {k: passes[-1][k] for k in ("promptTokenCount", "generatedTokenCount") if passes and passes[-1][k] is not None}
        cond = {
            "regime": "warm",
            "launchPasses": passes,
            "warmupIteration": {k: v for k, v in passes[0].items() if k in PASS_SPEEDS or k.endswith("TokenCount")} if passes else None,
            "nativeBenchmark": {
                "iterationsRequested": asked, "iterationsParsed": len(passes), "measuredIterations": [2, 3, 4],
                "requestedPrefillTokens": row.native[0], "requestedDecodeTokens": row.native[1],
                # the last iteration's turns
                "prefillTurns": last["prefillTurns"], "loggedPrefillTokens": last["prefillTokens"],
                "decodeTurns": last["decodeTurns"], "loggedDecodeTokens": last["decodeTokens"],
                "countsMatch": bool(passes) and not any(p["flags"] for p in passes)},
        }
    else:
        metrics, cond = parsers.parse_litert(console), {}
        flags = list(parsers.litert_native_counts(console, *row.native)["flags"])
    witnesses = [int(v) for v in re.findall(r"\bmax_tokens:\s*(\d+)", console)]
    if not witnesses:
        flags.append("allocation-witness-missing")
    elif any(v != row.ctx for v in witnesses):
        flags.append("allocation-witness-mismatch")
    flags += thread_flags(row, console)
    device, off = _litert_device(row, console)
    return metrics, {"contextTokens": row.ctx, "allocationWitnessTokens": witnesses, **device, **cond}, flags, off


def _launch_fields(row: WinRow, console: str, ctx: dict, gpu_substr: str = GPU_SUBSTR, passes: int = TEXT_PASSES):
    if row.arm == "litert-lm-npu":
        # The settings echo reads max_tokens: 0 on a bundle (its cache is fixed at export), so there is no
        # allocation to hold the launch to: the budget flag stays, the two allocation flags do not apply.
        samples, cond = parsers.context_prompt_results(console, 0, ctx["budget"], passes)
        cond["protocolFlags"] = [f for f in cond["protocolFlags"]
                                 if f != "allocation-witness-mismatch" and not f.endswith("-context-budget-exceeded")]
        lines = parsers.litert_npu_lines(console)
        cond["backendRegistered"] = lines
        samples = list(samples) + [{}] * max(0, passes - len(samples))
        return samples, cond, parsers.context_prompt_texts(console), not parsers.litert_npu_registered(lines)
    if row.runtime == "litert-lm":
        samples, cond = parsers.context_prompt_results(console, row.ctx, ctx["budget"], passes)
        device, off = _litert_device(row, console, gpu_substr)
        cond.update(device)
        samples = list(samples) + [{}] * max(0, passes - len(samples))
        return samples, cond, parsers.context_prompt_texts(console), off
    samples, cond, made, server = parsers.llama_two_pass_results(console, row.ctx or None, ctx["budget"], passes, drafts=ctx.get("drafts"))
    said = False if row.drafter else run_cell.thinking(ctx["model"])
    cond = {
        **cond,
        "chatMode": "one user turn to llama-server /v1/chat/completions, GGUF template"
                    + (f", enable_thinking={str(said).lower()}" if said is not None else ""),
        "thinking": said if said is not None else "template-default",
        "serverEnd": server["why"],
    }
    texts = [p["reply"] for p in made]
    console = server["log"]
    off = False
    if row.backend:
        lines = parsers.llama_backend_lines(console)
        used = [ln.split(": using device ")[1] for ln in lines
                if ": using device " in ln and gpu_substr in ln
                and ln.split(": using device ")[1].startswith(LLAMA_DEVICE_PREFIX[row.backend])]
        device = used[0].split(" (")[0] if used else None
        cond.update(ggmlDevice=device, nGpuLayers=99, flashAttn="on", backendRegistered=lines)
        off = device is None or not parsers.llama_backend_registered(lines, device, device, "llama-server")
    samples = samples + [{}] * (passes - len(samples))
    return samples, cond, texts, off


def _adapter_substr(row: WinRow) -> str:
    """What the log's `Selected adapter:` line has to hold for a GPU row."""
    return ADAPTERS[row.adapter]["line"] if row.adapter else GPU_SUBSTR


def _package_text_fields(row: WinRow, read: dict, budget: int, passes: int) -> tuple:
    """_launch_fields of a text launch of Google's package (windows_package.read)."""
    samples = read["samples"]
    flags = _package_flags(read) + [flag for n, sample in enumerate(samples, 1) for flag in parsers.pass_flags(n, sample, row.ctx, budget)]
    return (samples + [{}] * max(0, passes - len(samples)), {**read["conditions"], "protocolFlags": list(dict.fromkeys(flags))},
            read["texts"], read["off"])


_ISO_FRACTION = re.compile(r":\d{2}(\.\d+)")


def epoch_seconds(text: str) -> float | None:
    """The same timestamps -> seconds since the epoch, the fraction kept."""
    utc = utc_timestamp(text)
    if utc is None:
        return None
    base = datetime.datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    fraction = _ISO_FRACTION.search(text)
    return base + (float(fraction.group(1)) if fraction else 0.0)


def tool_folder(words: str, up: int = 1) -> str:
    """The folder of the first .exe of a command line, "" when the line names the .exe alone. up=2: the folder above that one."""
    parts = re.split(r"[\\/]", words.partition(".exe")[0])
    return parts[-1 - up] if len(parts) > up and ".exe" in words else ""


def engine_folder(tool: str, litert_dir: str) -> str:
    """The folder under engines that a launch's tool runs from, as run_job.ps1 names it (Get-ToolDir): litert_dir is the
    pinned LiteRT-LM's, litert@<release> runs from litert-<release>, every other tool from the folder of its own name."""
    name, _, release = tool.partition("@")
    return tool if name != "litert" else f"litert-{release}" if release else litert_dir


def command_file(command: str, options: tuple) -> str:
    """The value an option of a run's command names ("--model_path=<path>" or "-m <path>"), a path cut to its file
    name; "" when it names none."""
    words = [word.strip('"') for word in re.findall(r'"[^"]*"|\S+', command)]
    for n, word in enumerate(words):
        for option in options:
            value = (word[len(option):] if option.endswith("=") and word.startswith(option)
                     else words[n + 1] if word == option and n + 1 < len(words) else None)
            if value is not None:
                return re.split(r"[\\/]", value)[-1]
    return ""


def pair_command(row: WinRow, command: str | None) -> bool | None:
    """Does this text launch belong to a drafter pair? None when the saved words do not tell."""
    if not command:
        return None
    if row.server:
        # Both ordinary and off say --spec-type none. Only the pair uses the greedy sampler.
        if command_file(command, ("--spec-type",)) not in ("", "none") or command_file(command, ("-md",)):
            return True
        if command_file(command, ("--top-k",)) == "1" and command_file(command, ("--repeat-penalty",)) == "1.0":
            return True
        return False if command_file(command, ("--top-p",)) == "1" else None
    if row.package:
        return bool(command_file(command, ("--drafter=",)))
    return (command_file(command, ("--speculative_decoding=",)) in ("on", "adaptive")
            or command_file(command, ("--sampler_top_k=",)) == "1")


def check_runs(plan: Plan, logs: pathlib.Path, litert_dir: str = "") -> int:
    """Stops when a run in the host's log folder is not the run its row would make today -> the runs compared.

    A resumed job keeps the runs it finished by their row number alone (run_job.ps1), so with another cells file, model
    file or engine folder than at its first start an old run would be recorded as another model's. Each run's model
    file (its JSON's command), engine folder (its start line in job.log, which holds the whole path), prompt file, passes
    and llama.cpp context size (-c) are compared with its row's; a LiteRT-LM run's own log says its allocation, which the
    import reads against the row's (allocation-witness-mismatch). A llama-server run's text went in its request, which
    no log names: before a resumed job starts, the executor compares the request itself (check_kept_runs). litert_dir is
    the LiteRT-LM folder of this start; without it the folders of the runs have to be one, since host.json holds the
    sha256s of the last start's only."""
    job_log = logs / "job.log"
    lines = job_log.read_text(encoding="utf-8-sig", errors="replace").splitlines() if job_log.is_file() else []
    # the last start of a run is the one that finished: a finished run is never started again
    started = {found[1]: found[2] for found in (re.search(r"(\S+_run\d+) start: (.*)", line) for line in lines) if found}
    differences, unread, compared = [], [], 0
    unknown_drafter = []
    litert_dir = re.split(r"[\\/]", litert_dir.rstrip("\\/"))[-1]
    unasked = {path.stem for path in logs.glob("*_run*.json")}
    for row in plan.rows:
        for run_idx in range(1, row.runs + 1):
            for kept, name in ((kept, x["name"]) for phase, kept in row.run_logs(run_idx) for x in made_of(logs, kept, phase)):
                unasked.discard(name)
                path = logs / f"{name}.json"
                run = read_json(path)
                command = run.get("command")
                if not row.drafter and not row.native and (run or path.is_file()):
                    paired = pair_command(row, command)
                    if paired is None and name in started:
                        paired = pair_command(row, started[name])
                    if paired is None:
                        unknown_drafter.append(name)
                    elif paired:
                        differences.append(f"{name}: the run's drafter settings differ from {row.stem}")
                if not command:
                    continue
                compared += 1
                up = 2 if row.package else 1  # the package's folder holds python.exe in a folder of its own
                # the run's JSON names the program without its folder, and an environment before it holds another path
                folder = tool_folder(started.get(kept, ""), up) or ("" if row.package else tool_folder(command))
                if row.tool == "litert" and not litert_dir:
                    litert_dir = folder
                wanted = [("model file", command_file(command, ("--model_path=", "-m", "--model")),
                           plan.models[model_key(row)][0].name),
                          ("engine folder", folder, plan.packages[row.beside]["folder"] if row.package else engine_folder(row.tool, litert_dir))]
                if row.drafter:
                    option, mode = ("--drafter=" if row.package else "--speculative_decoding="), row.drafter
                    if row.server:
                        option, mode = "--spec-type", row.spec_type if row.drafter == "on" else "none"
                    helper = row.drafter_file if row.drafter == "on" else ""
                    greedy = row.package or row.server or command_file(command, ("--sampler_top_k=",)) == "1"
                    if command_file(command, (option,)) != mode or command_file(command, ("-md",)) != helper or not greedy:
                        differences.append(f"{name}: the run's drafter settings differ from {row.stem}")
                if row.native and row.runtime == "litert-lm":
                    actual = command_file(command, ("--native-prompt-file", "--input_prompt_file="))
                    expected = f"{row.task}.txt" if row.native_prompt else ""
                    if actual.lower() != expected.lower():
                        differences.append(f"{name}: native prompt file {actual!r}, expected {expected!r} ({row.stem})")
                if row.package:
                    wanted += [("pass count", command_file(command, ("--passes",)), str(plan.passes_for(row))),
                               ("context size", command_file(command, ("--context",)), str(row.ctx))]
                    if not row.native:
                        wanted.append(("prompt file", command_file(command, ("--chat",)), prompt_file(row.task).name))
                elif row.server:
                    wanted += [("pass count", str((run.get("server") or {}).get("passes") or ""), str(plan.passes_for(row))),
                               ("context size", command_file(command, ("-c",)), str(row.ctx))]
                elif not row.native:
                    wanted += [("pass count", command_file(command, ("--num_iterations=",)), str(plan.passes_for(row))),
                               ("prompt file", command_file(command, ("--input_prompt_file=",)), prompt_file(row.task).name)]
                for what, ran, planned in wanted:
                    if not ran:
                        unread.append(f"{name} {what}")
                    elif ran.lower() != planned.lower():
                        differences.append(f"{name}: the run's {what} is {ran}, the row's is {planned} ({row.stem})")
    if differences:
        raise RuntimeError(f"{logs.name}: runs of this invocation are not the runs of these rows, so no record is "
                           "written:\n  " + "\n  ".join(differences) + "\nResume with the cells file, the --model-file, "
                           "the --passes and the BENCH_WINDOWS_LITERT_DIR it was started with, or start a new invocation.")
    if unasked:
        print(f"warning: {logs.name}: no row of this list asks for {', '.join(sorted(unasked))}: not recorded",
              file=sys.stderr)
    if unknown_drafter:
        unread.append(f"drafter settings ({', '.join(unknown_drafter)})")
    if unread:
        print(f"warning: not compared with the rows, the host's logs do not name them: {', '.join(unread)}",
              file=sys.stderr)
    return compared


def seconds_after_first_text(console: str) -> float | None:
    """How long pass 1 went on after its first visible text, thinking included, by the engine's own clock in the events of the
    answer (timings.predicted_ms): the last event's less that of the first one with text in it. None = the answer is not
    whole or shows no text. A reply that opens with a thinking tag shows nothing for a step or two."""
    answer, first, last = RE_FIRST_ANSWER.search(console), None, None
    for line in (answer[1] if answer else "").split("\n"):
        if not line.startswith("data: {"):
            continue
        try:
            event = json.loads(line[len("data: "):])
        except ValueError:
            return None  # the answer was cut inside this event
        last = (event.get("timings") or {}).get("predicted_ms", last)
        parts = [choice.get("delta") or {} for choice in event.get("choices") or []]
        if first is None and any((part.get(k) or "").strip() for part in parts for k in ("reasoning_content", "content")):
            first = last
    return None if first is None else (last - first) / 1000


def start_to_first_text_from_log(row: WinRow, console: str, meta: dict) -> dict:
    """"Start to first word" of a run: from the start of the engine's program to the first word of its first pass, by the
    host's wall clock, loading inside -> {"startToFirstTextFromLogMS", "startToFirstTextFromLogBasis"}, {} where the log does not say it.
    llama.cpp: the end of pass 1's answer at the client, less what came after its first text (seconds_after_first_text; the
    answer's first byte says nothing, the server sends its headers while the prompt still runs). LiteRT-LM (from v0.21.0): the
    engine's first token, as on the phones."""
    start, first, basis = epoch_seconds(str(meta.get("start") or "")), None, "the engine's first token"
    if row.server:
        passes, after = parsers.parse_llama_two_pass(console)[0], seconds_after_first_text(console)
        basis = "first visible text: the end of the answer at the client less the engine's time from that text on"
        if passes and passes[0]["endedAt"] is not None and after is not None:
            first = passes[0]["endedAt"] - after
    else:
        first = parsers.litert_first_token_at(console)
    if start is None or first is None or first < start:
        return {}
    return {"startToFirstTextFromLogMS": round((first - start) * 1000, 1), "startToFirstTextFromLogBasis": basis}


def load_seconds(row: WinRow, console: str) -> float | None:
    """The run's load: LiteRT-LM's Init Total; for llama-server from its start until it listens, its own warm-up run inside."""
    if not row.server:
        return parsers.litert_load_seconds(console)
    launch = parsers.parse_llama_two_pass(console)[1]
    return None if None in (launch["readyAt"], launch["startedAt"]) else round(launch["readyAt"] - launch["startedAt"], 3)


# conditions key -> the key of a run's host JSON: the job's reads of the host around the engine process
HOST_READS = {"hostBefore": "before", "hostAfter": "after", "sshConnections": "sshConnections", "otherWork": "otherWork", "othersInside": "othersInside", "freeMemoryGiB": "freeMemoryGiB", "hostCpu": "hostCpu",
              "engineCpuSeconds": "engineCpuSeconds",      # hostCpu's rest of the run's processor time is every other program's
              "engineQos": "engineQos", "othersBeside": "othersBeside"}


def made_of(logs: pathlib.Path, name: str, phase: str | None = None) -> list:
    """Every launch the job made for this one of its list: first those that it made again, then the last one, which lies under the
    list's own name. What the job makes again because of the work beside it (another program, the network) it keeps in
    disturbed/, and the last one's JSON names it with the reason ("repeated"). {"phase", "name", "again": that reason, "" for the last
    one, "meta", "console"} each; meta is {} for one that the host did not run."""
    def launch(name, again=""):
        log_file = logs / f"{name}.log"
        meta = read_json(logs / f"{name}.json")
        if again:
            # Only the last launch carries the list of attempts.
            meta.pop("repeated", None)
        return {"phase": phase, "name": name, "again": again, "meta": meta,
                "console": log_file.read_text(errors="replace") if log_file.is_file() else ""}
    last = launch(name)
    before = [launch(x["log"].removesuffix(".log"), x.get("why") or "reason not recorded") for x in last["meta"].get("repeated") or [] if x.get("log")]
    return [x for x in before if x["meta"]] + [last]


def not_run(plan: Plan, logs: pathlib.Path) -> list:
    """The runs of a plan of which the host did not run a launch: [(row, number of the run)]."""
    return [(row, k) for row in plan.rows for k in range(1, row.runs + 1)
            if not all(read_json(logs / f"{name}.json") for _, name in row.run_logs(k))]


def valid_rate(value):
    return type(value) in (int, float) and 0 < value < float("inf")


def launch_failure(row, meta):
    """The job stops llama-server after its answers. Only the reason and timeout say whether it finished."""
    if meta.get("timedOut"):
        return "timed out"
    if row.server:
        end = (meta.get("server") or {}).get("why")
        return "" if end == "ok" else f"server ended with {end or 'no reason'}"
    return "" if meta.get("exitCode") == 0 else f"ended with exit {meta.get('exitCode')}"


def runs_of(row: WinRow, logs: pathlib.Path, key: tuple, built: set):
    """The runs of a row: (its number, its launches) each, in the order of time.

    The job records why it made a launch again (conditions.madeAgainFor). Failed attempts stay out, and so does every earlier attempt of
    a chat launch. Successful earlier attempts count for native benchmarks.
    The clock says which launch first built the caches. The set `built` tracks those launches.
    A run of llama-bench is two launches, and the job makes only the one again that work ran beside: the k-th prompt launch and the
    k-th reply launch by the clock are run k, and where one of the two was made more often, the last runs have that one alone."""
    kinds = {}
    for run_idx in range(1, row.runs + 1):
        for phase, name in row.run_logs(run_idx):
            made = made_of(logs, name, phase)
            if not made[-1]["meta"]:
                print(f"  {row.stem} run {run_idx}: not run on the host{f' ({phase})' if phase else ''}")
            kinds.setdefault(phase, []).extend(x for x in made if x["meta"])
    for made in kinds.values():
        for x in made:
            if epoch_seconds(str(x["meta"].get("start") or "")) is None:
                print(f"  {x['name']}: when it began is not on record, so it is read as the first launch of its row")
        made.sort(key=lambda x: epoch_seconds(str(x["meta"].get("start") or "")) or 0)
    for number, run in enumerate(itertools.zip_longest(*kinds.values()), 1):
        run = [x for x in run if x]
        if any(x["meta"].get("gpuCacheWrite") for x in run):
            # the job found no GPU cache of the file before this launch (removed at the job's start, or when the
            # adapter changed): it compiled and wrote them, whatever ran before it
            built.discard(key)
        failed = [x for x in run if x["again"] and (not row.native or launch_failure(row, x["meta"]))]
        for x in failed:
            bad = launch_failure(row, x["meta"])
            if not bad or (not row.native and x["meta"].get("gpuCacheWrite")):
                built.add(key)      # it wrote the caches: the attempt after it is not the first launch of the row
            print(f"  {x['name']}: in no number, {'it ended badly, and ' if bad else ''}the job made it again")
        if left := [x for x in run if x not in failed]:
            yield number, left


def builds_cache(row, conditions, first):
    """The package has direct evidence even for a repeat or a resumed job."""
    if row.package:
        return conditions.get("engineCache", {}).get("xnnpackWeightCache") == "built"
    return first and (row.runtime == "litert-lm" or bool(row.backend))


def write_native_records(row: WinRow, campaign_dir: pathlib.Path, log_rel: str, common: dict, build: str,
                         harness: str, built: set, stamp: str = HARNESS_STAMP, native_passes: int = NATIVE_PASSES,
                         package: dict | None = None, complete: set | None = None) -> tuple:
    """The records of a native-benchmark row, one per run, in the phones' form (android/bench/run_cell.py), appended to
    `<campaign_dir>/<stem>.jsonl` -> (runs the host ran, runs that are clean).

    A record is one launch (of llama-bench: its two), and metrics holds the launch's number, the middle one of passes 2 to 4
    (launch_number), so that the median over records is the median of the launches for every reader, one that knows nothing of
    passes too. conditions.launchPasses holds the passes themselves (_one_pass). A launch with a flag has them and no number.
    The run that built the engine's or the driver's caches says so (conditions.launchFirstEver, metrics.firstEver) and is in no
    pool; llama.cpp on the CPU builds none.
    LiteRT-LM, regime=warm: conditions.regime "warm", iteration 1 in conditions.warmupIteration too. llama.cpp: the prompt speed
    of the run's first launch and the reply speed of its second, or one of them where the run has one launch (runs_of);
    conditions.launches holds both with every repetition
    (samples_ts), metrics.coldRun is false and conditions carries no regime, as on the phones. Both consoles of such a run are
    joined in one log, which provenance.rawLog names. No text: the engines print none."""
    ran = clean = 0
    key = (row.arm, row.engine, common["model"]["file"], row.ctx, row.beside) + (("native-prompt=text",) if row.native_prompt else ())
    logs = campaign_dir / log_rel
    for run_idx, launches in runs_of(row, logs, key, built):
        first, last = launches[0]["meta"], launches[-1]["meta"]
        speeds = [LAUNCH_SPEED[launch["phase"]] for launch in launches] if row.two_launch else [*LAUNCH_SPEED.values()]
        version, artifact = common["engineVersion"], common["engineArtifact"]
        if row.package:
            read = windows_package.read(row, launches[0]["console"], common["model"]["file"], native_passes, package or {}, _adapter_substr(row), first)
            if stamp == WEEK_STAMP and builds_cache(row, read["conditions"], False):
                if complete is not None and not launch_failure(row, first):
                    complete.add(launches[0]["name"])
                continue  # Keep the cache writer in the host logs alone.
            (version, artifact), (metrics, fields, flags, off) = read["engine"], _package_native_fields(row, read, native_passes)
        else:
            metrics, fields, flags, off = _native_fields(row, launches, native_passes)
        for launch in launches:
            if launch["meta"].get("timedOut"):
                flags.append("engine-timeout")
            elif launch["meta"].get("exitCode") != 0:
                flags.append(f"engine-exit-{launch['meta'].get('exitCode')}")
        want_pref = ADAPTERS[row.adapter]["preference"] if row.adapter else None
        if want_pref and first.get("gpuPreference") != want_pref:
            flags.append("gpu-preference-not-applied")
            fields.setdefault("backendOffReason", f"no {want_pref} on the tool for the run (the job read back "
                                                  f"{first.get('gpuPreference')!r})")
            off = True
        if first.get("gpuCacheWrite"):
            built.discard(key)
        cold = not row.two_launch and row.regime != "warm"
        passes = fields.get("launchPasses")
        builds = builds_cache(row, fields, key not in built)
        first_ever = builds if passes is not None else cold and key not in built
        exits = [launch["meta"].get("exitCode") for launch in launches]
        starts = [epoch_seconds(str(launch["meta"].get("start") or "")) for launch in launches]
        elapsed = first.get("elapsedSeconds")
        in_order = None not in starts and starts == sorted(starts)   # a launch made again at the list's end is not
        if row.two_launch and in_order and last.get("elapsedSeconds") is not None:
            # from the first launch's start to the last one's end, as run_cell.two_launch_run counts it
            elapsed = round(starts[-1] + last["elapsedSeconds"] - starts[0], 3)
        named, told = model_identity([launch["meta"] for launch in launches], common["model"]["file"], common.get("device_sha"))
        run_stamp = (stamp + (PACKAGE_STAMP if row.package else "") + (run_cell.LLAMA_BENCH_STAMP.format(depth=row.native[0]) if row.two_launch else "")
                     + (NATIVE_STAMP if passes is not None else "") + thread_stamp(row))
        if row.native_prompt:
            run_stamp += "+text-prompt"
            fields["nativePrompt"] = "text"
        if passes is not None:
            fields["launchFirstEver"] = first_ever
            if not flags:
                flags += [f"iteration-{n}-incomplete-metrics" for n in (2, 3, 4)
                          if not any(p["pass"] == n and all(p[speed] for speed in speeds) for p in passes)]
            if not flags and not off:
                metrics.update(launch_number(passes, speeds))
        metrics.update(coldRun=cold, harnessStamp=run_stamp, firstEver=first_ever)
        peaks = [p for p in (launch["meta"].get("peakWorkingSetBytes") for launch in launches) if isinstance(p, int)]
        if peaks and max(peaks) > 0:
            metrics["memoryPeakResidentMB"] = max(peaks) / 2**20
        if row.package and "engineSettings" in fields:
            fields["engineSettings"].update(common.get("settings", {}).get("engineSettings", {}))
        run_name = f"{row.row_id}_run{run_idx}" if row.two_launch else launches[0]["name"]
        cond = {
            **common.get("settings", {}),
            "sampler": parsers.LLAMA_BENCH_SAMPLER if row.two_launch else "engine-default",
            **thread_fields(row, launches),
            **fields,
            "elapsedSeconds": elapsed,
            "exitCode": next((code for code in exits if code != 0), 0),
            "engineBuild": build,
            "launchID": str(uuid.uuid5(NAMESPACE, f"{logs.name}/{run_name}")),
        }
        if row.two_launch:
            cond["launches"] = [{
                "phase": launch["phase"],
                "engineCommand": launch["meta"].get("command"),
                **({"madeAgainFor": launch["again"]} if launch["again"] else {}),
                **({"cooldownBeforeSeconds": round(starts[n] - starts[n - 1]
                                                   - launches[n - 1]["meta"]["elapsedSeconds"], 1)}
                   if n and None not in starts and starts[n - 1] < starts[n] and launches[n - 1]["meta"].get("elapsedSeconds") is not None else {}),
                "startedAt": utc_timestamp(str(launch["meta"].get("start") or "")),
                "elapsedSeconds": launch["meta"].get("elapsedSeconds"),
                "exitCode": launch["meta"].get("exitCode"),
                "llamaBenchTests": [{**test, "samples_ts": llama_bench_samples(launch["console"])}
                                    for test in run_cell.llama_bench_tests(launch)],
                "rawLog": f"{log_rel}/{launch['name']}.log",
                **{k: launch["meta"][m] for k, m in {**HOST_READS, "repeated": "repeated"}.items() if launch["meta"].get(m)},
            } for n, launch in enumerate(launches)]
            raw_log = f"{log_rel}/{run_name}.log"
            (campaign_dir / raw_log).write_text(
                "\n".join(f"===LAUNCH {n}/{len(launches)} {launch['phase']}===\n{launch['console']}"
                          for n, launch in enumerate(launches, 1)), encoding="utf-8")
        else:
            cond.update(engineCommand=first.get("command"), **run_cell.guessing_conditions(first.get("command")))
            cond["run"] = cond["runs"] = native_passes if row.regime == "warm" else 1
            if launches[0]["again"]:
                cond["madeAgainFor"] = launches[0]["again"]
            cond.update({k: first[m] for k, m in HOST_READS.items() if first.get(m)})
            if first.get("repeated"):
                cond["repeated"] = first["repeated"]
            raw_log = f"{log_rel}/{launches[0]['name']}.log"
            if row.backend == "gpu":
                cond["gpuPreference"] = first.get("gpuPreference")
                if first.get("gpuCachePurge"):
                    cond["gpuCachePurge"] = first["gpuCachePurge"]
        start = utc_timestamp(str(first.get("start") or ""))
        model = {**common["model"], "quantization": bench_common.corrected_quant(
            row.arm, row.model_id, common["model"]["quantization"],
            {"platform": "windows", "timestamp": start or "", "model_file": common["model"]["file"]})[0], **named}
        flags = list(dict.fromkeys(flags)) + (["backend-not-registered"] if off else [])
        if flags:
            cond["protocolFlags"] = flags
        with open(campaign_dir / f"{row.stem}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "schemaVersion": 1,
                "id": str(uuid.uuid5(NAMESPACE, f"{logs.name}/{run_name}/1")),
                "runtime": row.arm,
                "engineVersion": version,
                "engineArtifact": artifact,
                "model": model,
                "task": row.task,
                "timestamp": start,
                "device": common["device"],
                **common["unit_fields"],
                "conditions": cond,
                "metrics": metrics,
                "provenance": {"rawLog": raw_log, "harness": harness, "rssBasis": RSS_BASIS,
                               **told, **({"instrument": f"windows/{windows_package.SCRIPT}"} if row.package else {})},
            }) + "\n")
        prefill, decode = metrics.get("promptTokensPerSecond"), metrics.get("decodeTokensPerSecond")
        ok = not flags and all(valid_rate(metrics.get(speed)) for speed in speeds)
        if ok:
            built.add(key)
        if complete is not None:
            # A mark can keep the speeds out of metrics. Check what each launch actually gave.
            for launch in launches:
                if launch_failure(row, launch["meta"]):
                    continue
                if row.two_launch:
                    samples = llama_bench_samples(launch["console"])
                    whole = len(samples) == native_passes and all(map(valid_rate, samples))
                elif passes is not None:
                    whole = len(passes) == native_passes and all(valid_rate(p.get(s)) for p in passes for s in speeds)
                else:
                    whole = all(valid_rate(metrics.get(s)) for s in speeds)
                if whole:
                    complete.add(launch["name"])
        ran, clean = ran + 1, clean + ok
        print(f"  {row.stem} run {run_idx}/{row.runs} {'OK' if ok else 'FAIL'} prefill {prefill} decode {decode} tok/s"
              + (f" [{', '.join(flags)}]" if flags else ""))
    return ran, clean


def write_records(plan: Plan, campaign_dir: pathlib.Path, invocation: str, *,
                  litert_label: str = "unknown", pins: dict | None = None,
                  litert_pins: dict | None = None, extra_catalog: str | None = None,
                  default_model: str = "Windows PC", harness: str = HARNESS,
                  log_subdir: str = "host-logs", litert_dir: str = "", stamp: str = HARNESS_STAMP,
                  model_shas: dict | None = None, complete: set | None = None) -> tuple:
    """Write schema/result.v1.json `<campaign_dir>/<stem>.jsonl` from `<log_subdir>/<invocation>/`, once every run there
    is known to be its row's (check_runs; RuntimeError when one is not). model_shas: file name -> the sha256 of the bytes
    on the host, for model.sha256; a file without one leaves it out.
    complete collects the launch names that gave their numbers, plus package cache builds.
    Each earlier attempt has its own name and cannot stand in for a missing launch."""
    logs = campaign_dir / log_subdir / invocation
    check_runs(plan, logs, litert_dir)
    host = read_json(logs / "host.json")
    unit = {"unit": host["unit"]} if which_unit.valid(host.get("unit")) else {}
    shas = host.get("binaries") or {}
    device = {
        "systemName": "Windows",
        "modelIdentifier": host.get("model") or default_model,
        "systemVersion": host.get("os"),
        "chip": host.get("cpu"),
        "gpu": [g.get("name") for g in host.get("gpus") or []],
        "physicalMemoryMB": (host.get("memoryBytes") or 0) // 2**20,
        "batteryState": host.get("batteryState") or "unknown",
    }
    if host.get("batteryLevel") is not None:
        device["batteryLevel"] = host["batteryLevel"]
    pins = pins if pins is not None else load_pins()
    litert_pins = litert_pins if litert_pins is not None else load_litert_pins()
    checking = os.environ.get("BENCH_TEXT_CHECK", "1") == "1"
    built, clean, total = set(), 0, 0
    (campaign_dir / "decoded").mkdir(parents=True, exist_ok=True)
    for row in plan.rows:
        path, size = plan.models[model_key(row)]
        read = (model_shas or {}).get(path.name)
        choice = plan.choices.get(row.index)
        chosen = {"engineSettings": choice.record} if choice else {}
        quant = catalog_quantization(row.runtime, row.model_id, extra_catalog, path.name)
        passes = plan.passes_for(row)
        package = plan.packages.get(row.beside) if row.package else None
        if row.package:
            build = f"{package['artifact']} ({package['label']})"
            version = artifact = ""  # each launch's own log names them
        elif row.runtime == "litert-lm":
            build = version = row.beside or litert_label
            exe = f"{row.tool}/{LITERT_EXE}" if row.beside else LITERT_EXE      # as the job's host.json names it
            lpin = litert_pins.get(build)
            if lpin is None:
                version = f"unknown ({LITERT_EXE} label {build!r} not in windows/engine-pins.json)"
            else:
                version = lpin.get("engine_version") or build
                want = dict(lpin.get("dll_files") or {})
                want[LITERT_EXE] = lpin.get("litert_lm_advanced_main_windows_sha256") or lpin.get("sha256")
                bad = sorted(
                    n for n, sha in want.items()
                    if (shas.get(exe) if n == LITERT_EXE else shas.get(f"{row.tool}/{n}", None if row.beside else shas.get(n))) != sha
                )
                if bad:
                    version = f"unknown ({', '.join(bad)} unmatched in {build})"
            artifact = f"{LITERT_EXE} sha256:{shas.get(exe)}"
        else:
            build = version = plan.labels.get(row.tool) or pinned_label(pins, row.backend, llama_tag=row.beside or None)
            want = llama_bench_files(pins[build]) if row.native else llama_server_files(pins[build])
            bad = sorted(n for n, sha in want.items() if shas.get(f"{row.tool}/{n}") != sha)
            if bad:
                version = f"unknown ({', '.join(bad)} unmatched in {build})"
            exe = LLAMA_BENCH_EXE if row.native else LLAMA_SERVER_EXE
            artifact = f"{exe} sha256:{shas.get(f'{row.tool}/{exe}')}"
        if row.native:
            model = {"id": row.model_id, "quantization": quant, "file": path.name, "onDiskSizeBytes": size}
            ran, good = write_native_records(row, campaign_dir, f"{log_subdir}/{invocation}", {
                "unit_fields": unit,
                "settings": chosen, "engineVersion": version, "engineArtifact": artifact, "model": model, "device": device, "device_sha": read,
            }, build, harness, built, stamp, passes, package, complete)
            clean, total = clean + good, total + ran
            continue
        ctx = {
            "budget": task_budget(row.task),
            "prompt": prompt_file(row.task).read_text(encoding="utf-8"),
            "model": path.name,
        }
        prompt_ver = run_cell.prompt_version(row.task)
        key = (row.arm, row.engine, path.name, row.ctx, row.beside) + (("native-prompt=text",) if row.native_prompt else ())
        for run_idx, (launch,) in runs_of(row, logs, key, built):
            name, meta, console = launch["name"], launch["meta"], launch["console"]
            identity, digest = meta, None
            if row.drafter_file:
                hashes = dict(meta.get("modelSha256") or {})
                digest = hashes.pop(row.drafter_file, None)
                if digest != (model_shas or {}).get(row.drafter_file, digest):       # two readings of one file, as in model_identity
                    digest = None
                identity = dict(meta, modelSha256=hashes)
            named, told = model_identity([identity], path.name, (model_shas or {}).get(path.name))
            drafts = ctx["drafts"] = [] if row.package else parsers.drafted(console)
            drafts.extend([None] * (passes - len(drafts)))
            if row.package:
                read = windows_package.read(row, console, path.name, passes, package, _adapter_substr(row), meta)
                if stamp == WEEK_STAMP and builds_cache(row, read["conditions"], False):
                    if complete is not None and not launch_failure(row, meta):
                        complete.add(name)
                    continue
                samples, checks, texts, off = _package_text_fields(row, read, ctx["budget"], passes)
                for n, report in enumerate(read["drafts"][:passes]):
                    if report:
                        drafts[n] = report
                version, artifact = read["engine"]
                if choice and "engineSettings" in checks:
                    checks["engineSettings"].update(choice.record)
            else:
                samples, checks, texts, off = _launch_fields(row, console, ctx, passes=passes)
            exit_code, timed_out = meta.get("exitCode"), bool(meta.get("timedOut"))
            flags = list(checks.get("protocolFlags") or []) + thread_flags(row, console)
            # An unassigned server line can expose unasked guesses, but cannot stand in for a pass.
            flags.extend(parsers.drafter_flags(drafts[:passes] if row.drafter == "on" else drafts, row.drafter))
            # another content than the registered one is a file of this PC: it has its own sha256 and no repository
            helper = (run_cell.drafter_file_conditions(row.drafter_file, row.drafter_repo if digest == row.drafter_sha else None, row.drafter_file,
                                                       {row.drafter_file: digest}) if row.drafter or any(drafts) else None)
            if row.server:
                exit_code = None  # the job ended the server (serverEnd says after what): its exit code says nothing
            if timed_out:
                flags.append("engine-timeout")
            elif exit_code != 0 and not row.server:
                flags.append(f"engine-exit-{exit_code}")
            want_pref = ADAPTERS[row.adapter]["preference"] if row.adapter else None
            if want_pref and meta.get("gpuPreference") != want_pref:
                # a job script that set no preference (or another one) ran this row on whatever GPU it got: not a
                # run of the cell, kept out of every pool as a run on another adapter is (backend-not-registered)
                flags.append("gpu-preference-not-applied")
                checks.setdefault("backendOffReason", f"no {want_pref} on the tool for the run (the job read back "
                                                     f"{meta.get('gpuPreference')!r})")
                off = True
            if meta.get("gpuCacheWrite"):
                # the job found no GPU cache of the file before this run (removed at the job's start, or when the
                # adapter changed): this run compiled and wrote them, whatever ran before it
                built.discard(key)
            first_ever = builds_cache(row, checks, key not in built)
            paired = row.runtime == "litert-lm"
            start = str(meta.get("start") or "")
            # The label of the content the run loaded: a Hub file replaced in place under the same name (the
            # litert-community Qwen3 files of 2026-10-31) takes the replacement's label from its date on, by the
            # correction the summary applies (bench_common.REPLACED_FILE_LABELS)
            run_quant = bench_common.corrected_quant(row.arm, row.model_id, quant, {
                "platform": "windows", "timestamp": utc_timestamp(start) or "", "model_file": path.name})[0]
            peak = meta.get("peakWorkingSetBytes")
            text_failed = False
            first_word, load = start_to_first_text_from_log(row, console, meta), load_seconds(row, console)
            text_stamp = stamp + (PACKAGE_STAMP if row.package else "") + pass_stamp(row, passes)
            with open(campaign_dir / f"{row.stem}.jsonl", "a", encoding="utf-8") as fh:
                for i, sample in enumerate(samples, 1):
                    value = texts[i - 1] if i <= len(texts) else ""
                    metrics = {"harnessStamp": text_stamp, **sample, "coldRun": i == 1}
                    if isinstance(peak, int) and peak > 0:
                        metrics["memoryPeakResidentMB"] = peak / 2**20
                    if "engineCache" in checks:
                        metrics["firstEver"] = first_ever
                    elif first_ever and i == 1:
                        metrics["firstEver"] = True
                    if first_word and i == 1:
                        metrics["startToFirstTextFromLogMS"] = first_word["startToFirstTextFromLogMS"]
                    pflags = list(flags)
                    cond = {
                        **chosen, **checks,
                        "sampler": "engine-default" if paired else LLAMA_SAMPLER,
                        "threads": checks["threads"] if row.package else engine_threads(console),
                        "contextTokens": row.ctx or (
                            f"aot-fixed-{NPU_CACHE_TOKENS[path.name]}" if path.name in NPU_CACHE_TOKENS
                            else "aot-fixed (cache length unrecorded)"),
                        "outputTokenBudget": ctx["budget"],
                        "elapsedSeconds": meta.get("elapsedSeconds"),
                        "exitCode": None if timed_out else exit_code,
                        "engineBuild": build,
                        "engineCommand": meta.get("command"), **run_cell.guessing_conditions(meta.get("command")),
                        "launchID": str(uuid.uuid5(NAMESPACE, f"{invocation}/{name}")),
                        "iterationIndex": i,
                        "run": i,
                        "runs": passes,
                        "regime": "cold" if i == 1 else "warm",
                        # the pass of its launch that a number reads, the phones' fields for it (methodology/android.md);
                        # launchFirstEver: this launch built the engine's or the driver's caches, so none of its passes counts
                        "countedPass": passes,
                        "launchFirstEver": first_ever,
                        "restBeforeSecondPassSeconds": 0,
                        "protocolFlags": pflags,
                    }
                    if row.drafter:
                        cond.update(speculativeDecoding=row.drafter != "off", sampler="greedy", thinking=False)
                    if helper:
                        report = drafts[i - 1] if i <= len(drafts) else None
                        cond["drafter"] = {**helper, **(report or {})}
                    if row.package and i in read["clocks"]:
                        cond["firstTokenClock"] = read["clocks"][i]
                    if launch["again"]:
                        cond["madeAgainFor"] = launch["again"]
                    if load is not None:
                        cond["loadSeconds"] = load
                    if first_word and i == 1:
                        cond["startToFirstTextFromLogBasis"] = first_word["startToFirstTextFromLogBasis"]
                    if (row.runtime, row.backend) == ("litert-lm", "gpu"):
                        # the per-app value the run ran under (None: none), as the job script read it back
                        cond["gpuPreference"] = meta.get("gpuPreference")
                        if meta.get("gpuCachePurge"):
                            cond["gpuCachePurge"] = meta["gpuCachePurge"]
                    if meta.get("before"):
                        cond["hostBefore"] = meta["before"]
                    if meta.get("after"):
                        cond["hostAfter"] = meta["after"]
                    if meta.get("repeated"):
                        cond["repeated"] = meta["repeated"]
                    for field in ("sshConnections", "otherWork", "freeMemoryGiB", "hostCpu", "engineQos"):
                        # two reads of the host around the whole engine process (run_job.ps1 since 2026-11-07) and
                        # what the job did about that process's power throttling (engineQos, from the job with
                        # -EngineQos), the same in each of its iterations: recorded as the job wrote them, never
                        # judged here
                        if field in meta:
                            cond[field] = meta[field]
                    if prompt_ver:
                        cond["promptVersion"] = prompt_ver
                    if checking:
                        verdict = parsers.text_integrity(value, check_topic=row.task not in bench_common.TEXT_KINDS,
                                                         japanese=row.task == bench_common.JAPANESE_TASK)
                        pflags.extend(verdict["flags"])
                        text_failed |= bool(verdict["flags"])
                        cond["textCheck"] = verdict
                        cond["textOutputSHA256"] = hashlib.sha256(value.encode()).hexdigest()
                    if off:
                        pflags.append("backend-not-registered")
                    text_rel = f"decoded/{row.stem}_run{name.rpartition('_run')[2]}_iter{i}.decoded.txt"
                    (campaign_dir / text_rel).write_text(value, encoding="utf-8")
                    fh.write(json.dumps({
                        "schemaVersion": 1,
                        "id": str(uuid.uuid5(NAMESPACE, f"{invocation}/{name}/{i}")),
                        "runtime": row.arm,
                        "engineVersion": version,
                        "engineArtifact": artifact,
                        "model": {
                            "id": row.model_id,
                            "quantization": run_quant,
                            "file": path.name,
                            "onDiskSizeBytes": size,
                            **named,
                        },
                        "task": row.task,
                        "timestamp": utc_timestamp(start),
                        "device": device,
                        **unit,
                        "conditions": cond,
                        "metrics": metrics,
                        "outputSample": value[:200],
                        "provenance": {
                            "rawLog": f"{log_subdir}/{invocation}/{name}.log",
                            "decodedText": text_rel,
                            "harness": harness,
                            "rssBasis": RSS_BASIS,
                            **told,
                            **({"instrument": f"windows/{windows_package.SCRIPT}"} if row.package else {}),
                        },
                    }) + "\n")
            ok = bool((exit_code == 0 or row.server) and not timed_out and not flags and not off
                      and not text_failed and valid_rate(samples[0].get("decodeTokensPerSecond")))
            if ok:
                built.add(key)
            if complete is not None and not launch_failure(row, meta) and len(samples) == passes and all(
                    valid_rate(sample.get(s)) for sample in samples for s in LAUNCH_SPEED.values()):
                complete.add(name)
            clean, total = clean + ok, total + 1
            print(f"  {row.stem} run {run_idx}/{row.runs} {'OK' if ok else 'FAIL'}")
    return clean, total


def run_unconfigured(plan: Plan, campaign_dir: pathlib.Path, args) -> int:
    del plan, campaign_dir
    if args.dry_run:
        return 0
    print("run_windows_matrix: no local Windows host runner configured; register an executor "
          "(e.g. --executor lab)", file=sys.stderr)
    return 2


EXECUTORS = {"local": run_unconfigured}


def register_executor(name: str, fn) -> None:
    """Register `fn(plan, campaign_dir, args) -> exit_status`."""
    EXECUTORS[name] = fn


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cells", nargs="*", type=pathlib.Path, help="cells files; their windows rows run")
    ap.add_argument("--fetch-only", action="store_true", help="only download and verify pinned llama.cpp zips")
    ap.add_argument("--engines-dir", type=pathlib.Path,
                    default=pathlib.Path(os.environ.get("BENCH_WINDOWS_BIN_DIR") or REPO / "windows" / "bin"))
    ap.add_argument("--campaign", help="campaign dir name (default: <date>-windows)")
    ap.add_argument("--executor", default="local", choices=sorted(EXECUTORS))
    ap.add_argument("--engines", default="all", help="comma list of runtime prefixes to run")
    ap.add_argument("--model-file", action="append", default=[], metavar="[RT:]ID=PATH[:SIZE]",
                    help="staged model file path (repeatable)")
    ap.add_argument("--litert-label", default="unknown", help="engineVersion label for LiteRT-LM rows")
    ap.add_argument("--llama-tag", default=os.environ.get("BENCH_WIN_LLAMA_TAG") or None,
                    help="llama.cpp release tag to select from windows/engine-pins.json (default: windows_pins)")
    ap.add_argument("--ctx-checkpoints", type=int, default=None,
                    help="another --ctx-checkpoints on the llama.cpp text rows than parsers.LLAMA_SERVER_FLAGS gives "
                         "(llama.cpp's own default is 32): to measure what they cost, never for a published row")
    ap.add_argument("--passes", type=int, default=TEXT_PASSES, choices=sorted(PASS_STAMP), metavar="N",
                    help="how often every text launch, of either runtime, does its task in one process (default %(default)s); of "
                         "2 or 3 the first one counts, of 4 or 5 the middle of passes 2 to 4; conditions.countedPass names the last")
    ap.add_argument("--native-passes", type=int, default=NATIVE_PASSES, choices=(4, 5), metavar="N",
                    help="how often a native-benchmark launch does its task in one process, 4 or 5 (default %(default)s): its number is "
                         "the middle of passes 2 to 4 either way")
    ap.add_argument("--in-turn", action="store_true",
                    help="the runs of one model on one place of compute take turns between the runtimes (in_turn)")
    ap.add_argument("--extra-catalog", default=os.environ.get("BENCH_EXTRA_CATALOG") or None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    pins = load_pins()
    if args.fetch_only:
        try:
            fetch_labels = (
                [k for k, v in sorted(pins.items()) if v.get("tag") == args.llama_tag]
                if args.llama_tag else sorted(pins)
            )
            if args.llama_tag and not fetch_labels:
                raise ValueError(f"windows/engine-pins.json: no llama.cpp entries for tag {args.llama_tag!r}")
            fetch_engines(args.engines_dir, pins, fetch_labels, args.dry_run)
        except (ValueError, OSError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0

    if not args.cells:
        ap.error("cells files required unless --fetch-only is set")
    for c in args.cells:
        if not c.is_file():
            ap.error(f"{c}: no such cells file")

    engines = None if args.engines == "all" else [e.strip() for e in args.engines.split(",") if e.strip()]
    campaign = args.campaign or os.environ.get("CAMPAIGN") or f"{datetime.date.today().isoformat()}-windows"
    try:
        specs = parse_model_specs(args.model_file)
        plan = plan_job(args.cells, campaign, pins, specs, engines, llama_tag=args.llama_tag,
                        ctx_checkpoints=args.ctx_checkpoints, take_turns=args.in_turn,
                        passes=args.passes, native_passes=args.native_passes,
                        litert_label="" if args.litert_label == "unknown" else args.litert_label)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    campaign_dir = raw_root() / campaign
    print(f"== [Windows] {len(plan.rows)} rows -> {campaign_dir}")
    for row in plan.rows:
        print(f"   {row.row_id} {row.arm} {row.model_id} {row.task} x{row.runs}")
    if not plan.rows:
        return 0
    return EXECUTORS[args.executor](plan, campaign_dir, args)


if __name__ == "__main__":
    sys.exit(main())

"""LiteRT-LM on Windows from Google's own wheel (litert-lm-api on PyPI): the engine=package rows of scripts/run_windows_matrix.py, how
such a launch is started and what its log says.

The PC takes a snapshot of the CPU weights before starting LiteRT-LM and after it exits. Read both with the log,
as for a local comparison. GPU rows leave caching off.

windows/engine-pins.json, "litert-lm-package", names for each release the wheel and the library by their sha256, the folder they lie in, the
thread count that the source gives when nobody passes one, and the CPU library that the engine takes for each model file (`ynnpack_by_file`,
read from a run made before the measurement). The engine looks into the file for that, so the same version can take another library for a
file that was exported again. A launch that shows another state than this list does not count.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
import re
import sys

for _p in (pathlib.Path(__file__).resolve().parent, pathlib.Path(__file__).resolve().parents[1] / "android" / "bench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cpu_library  # noqa: E402
import cpu_weights  # noqa: E402
import parsers  # noqa: E402
from litertlm_timing import first_times, mtp_report  # noqa: E402

PINS_PATH = pathlib.Path(__file__).resolve().parents[1] / "windows" / "engine-pins.json"
SCRIPT = "litertlm_package_windows.py"
WORKER_FILES = (PINS_PATH.with_name(SCRIPT), pathlib.Path(__file__).with_name("engine_settings.py"), pathlib.Path(__file__).with_name("litertlm_timing.py"))
MARK = "LITERTLM_PACKAGE "
ADAPTER_LINE = "Selected adapter: "
RE_CHOSEN = re.compile(r"Choose backend: (\w+)")
# the integrated GPU: Windows keeps the preference for it under the whole path of a program, so a copy of python.exe of its own runs there,
# and a copy has to be told where its libraries are
PYTHON_HOME = os.environ.get("BENCH_WINDOWS_PYTHON_HOME") or r"C:\Program Files\Python313"


def pinned(label: str = "", pins_path: pathlib.Path = PINS_PATH) -> dict:
    """The pin of the release `label` (default: windows_pins), with its label in it; {} when the file pins no package."""
    doc = json.loads(pathlib.Path(pins_path).read_text(encoding="utf-8"))
    pins = doc.get("litert-lm-package") or {}
    label = label or (doc.get("windows_pins") or {}).get("litert-lm-package") or ""
    return {**pins[label], "label": label} if label in pins else {}


def ready(pin, tag, opts):
    """Only queue a release the week can install and verify for this file."""
    if not pin or pin.get("tag") != tag or pin.get("engine_version") != tag:
        return False
    if not all(pin.get(k) for k in ("artifact", "size", "url", "folder", "library", "default_threads")):
        return False
    if not all(re.fullmatch(r"[a-fA-F0-9]{64}", pin.get(k) or "") for k in ("sha256", "library_sha256")):
        return False
    return opts.get("backend") != "cpu" or isinstance((pin.get("ynnpack_by_file") or {}).get(opts.get("file")), bool)


def files(pin):
    return {pin["artifact"]: pin["sha256"], f"package\\litert_lm\\{pin['library']}": pin["library_sha256"]}


def cache_name(pin, file, task="", native_prompt=None):
    """Weekly retries can put both tasks in one job. Each still starts with empty weights."""
    if task:
        file = f"{task}/{file}"
    if native_prompt == "text":
        file = f"native-prompt=text/{file}"
    key = hashlib.sha256(f"{pin['sha256']}/{file}".encode()).hexdigest()[:20]
    return "weights-" + key


def launch(row, file: str, budget: int | None, passes: int, pin: dict, cache: str) -> dict:
    """What job.json says of the row's launch: its program and its words."""
    folder = pin["folder"]
    args = ["{tool_dir}\\..\\" + SCRIPT, "--model", f"{{model:{file}}}", f"--backend={row.backend}"]
    if row.backend == "cpu":
        args += ["--threads=default", "--cache-dir", "{job}\\" + cache]
    args += ["--context", str(row.ctx), "--passes", str(passes)]
    if row.native:
        args += ["--prefill", str(row.native[0]), "--decode", str(row.native[1])]
        if row.native_prompt:
            args += ["--native-prompt-file", f"{{job}}\\prompts\\{row.task}.txt"]
    else:
        args += ["--chat", f"{{job}}\\prompts\\{row.task}.txt", "--max-output", str(budget)]
    if row.drafter:
        args.append(f"--drafter={row.drafter}")
    if row.adapter:
        return {"tool": folder + "\\pyreal", "exe": "python.exe", "args": args, "env": {"PYTHONHOME": PYTHON_HOME}}
    return {"tool": folder, "exe": "py\\python.exe", "args": args}


def lines_of(console: str) -> tuple:
    """(what the LITERTLM_PACKAGE line says, {} without one; the LITERTLM_RUN lines, each a dict). A line that the launch did not finish is
    no line."""
    from run_linux_cpu import RUN_MARK
    head, runs = {}, []
    for line in console.splitlines():
        mark = next((m for m in (MARK, RUN_MARK) if line.startswith(m)), None)
        if mark is None:
            continue
        try:
            value = json.loads(line[len(mark):])
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        if mark == MARK:
            head = value
        else:
            runs.append(value)
    return head, runs


def engine(head: dict, pin: dict) -> tuple:
    """(engineVersion, engineArtifact) of a launch: the release only when the wheel and the library it names are the pinned ones. The words
    for another one hold no release number: a reader that looks for one (fastest_forms.numbers) must not find any."""
    wheel, library = next(iter(head.get("wheel") or []), {}), head.get("library") or {}
    ran = {pin.get("artifact"): wheel.get("sha256") if wheel.get("name") == pin.get("artifact") else None,
           pin.get("library"): library.get("sha256")}
    bad = [what for what, name, sha in (("wheel", pin.get("artifact"), pin.get("sha256")), ("library", pin.get("library"), pin.get("library_sha256")))
           if not sha or ran.get(name) != sha]
    version = f"unknown (Google's package, but not the pinned {' and '.join(bad)})" if bad else pin["engine_version"]
    return version, (f"{wheel.get('name') or pin.get('artifact')} sha256:{wheel.get('sha256')} / "
                     f"{library.get('name') or pin.get('library')} sha256:{library.get('sha256')}")


def _place(row, console: str) -> tuple:
    """(conditions, why the launch did not run where its row says, or None)."""
    evidence = parsers.litert_backend_conditions(console, row.backend, None)
    lines = evidence["backendRegistered"]
    chosen = RE_CHOSEN.findall(console)
    off = f"chose backend {chosen[-1]}" if chosen and chosen[-1] != row.backend else None
    if row.backend == "gpu":
        cond = {"backendRegistered": lines}
        cond["gpuAccelerator"], cond["gpuAcceleratorLine"] = parsers.litert_gpu_accelerator(console)
        return cond, off or evidence.get("backendOffReason")
    others = sorted({m[1] for line in lines for m in [parsers.RE_SIDE_DELEGATE.search(line)] if m} - set(parsers.CPU_DELEGATES))
    return ({key: evidence[key] for key in ("backendRegistered", "ynnpackRequested", "ynnpackLines", "cpuKernels") if key in evidence},
            off or (f"a signature on {', '.join(others)}" if others else None))


def cache_state(meta, console):
    """Use Windows paths even when importing the logs on another system."""
    def snapshot(key):
        files = json.loads(meta[key])
        if not isinstance(files, dict):
            raise ValueError
        found = {}
        for name, info in files.items():
            path = pathlib.PureWindowsPath(name)
            if (not path.is_absolute() or path.suffix.lower() != ".xnnpack_cache" or not isinstance(info, list)
                    or len(info) != 4 or not all(type(x) is int for x in info) or info[0] <= 0):
                raise ValueError
            found[path] = info
        return found

    try:
        before, after = snapshot("weightsBefore"), snapshot("weightsAfter")
    except (KeyError, TypeError, ValueError):
        return "absent"
    return cpu_weights.evidence(before, after, console, pathlib.PureWindowsPath)


def read(row, console: str, file: str, passes: int, pin: dict, adapter_substr: str, meta: dict) -> dict:
    """A launch's log -> {"samples": a metrics dict for each pass, "clocks": firstTokenClock by pass, "texts": their answers, "conditions", "flags": why it does not count,
    "off": did it run on another device than its row's, "engine": (version, artifact)}. adapter_substr: what the log's line on the chosen
    GPU has to hold."""
    from run_linux_cpu import RUN_MARK, litert_result, made_context
    head, runs = lines_of(console)
    flags = [f"package-line-names-another-{what}" for what, asked in (("model", file), ("backend", row.backend)) if head and head.get(what) != asked]
    if not head:
        flags.append("package-line-missing")
    samples, clocks = [], {}
    clock = runs[0].get("init_time_in_second") if runs else None
    for n, run in enumerate(runs, 1):
        try:
            said = litert_result(RUN_MARK + json.dumps(run))
            if run.get("pass") != n:
                clock = None
            timed, label, clock = first_times(run, not row.native, clock)
            said.update(timed)
            if label:
                clocks[n] = label
        except (KeyError, TypeError, ValueError):
            said, clock = {}, None
        samples.append({key: value for key, value in said.items() if isinstance(value, (int, float)) and math.isfinite(value)})
        if not said or samples[-1] != said:     # NaN is unequal to itself, and it is left out like null
            flags.append(f"iteration-{n}-incomplete-metrics")
    if len(runs) != passes:
        flags.append(f"benchmark-iteration-count-{len(runs)}-expected-{passes}")
    if [run.get("pass") for run in runs] != list(range(1, len(runs) + 1)):
        flags.append("passes-not-in-order")
    if "invalid decode" in console.lower():
        flags.append("invalid-decode")
    made, source = made_context(console, row.ctx)
    if head and head.get("context") != row.ctx or made not in (None, row.ctx):
        flags.append("allocation-witness-mismatch")
    cond, off = _place(row, console)
    cond.update(contextTokens=row.ctx, contextRead=made is not None, allocationWitnessTokens=[made] if made else [])
    if runs and "engineSettings" in runs[0]:
        cond["engineSettings"] = runs[0]["engineSettings"]
    if source:
        cond["contextReadFrom"] = source
    if row.backend == "cpu":
        state = cache_state(meta, console)
        cond["engineCache"] = dict(xnnpackWeightCache=state, gpuCache="absent")
        library = cpu_library.of_log(console)
        cond.update(cpuLibrary=library or cpu_library.UNKNOWN, threads=pin.get("default_threads"),
                    threadsFrom=f"the package's default in {pin.get('label')}; its log names none")
        wanted, on = (pin.get("ynnpack_by_file") or {}).get(file), (library or "").split(" ")[0].split("-")[0] in (cpu_library.YNNPACK, cpu_library.BOTH)
        if library is None:
            flags.append("cpu-library-not-in-log")
        elif wanted is None:
            flags.append("cpu-library-not-known-for-file")
        elif on != wanted:
            flags.append("cpu-library-not-the-expected-one")
        if head and str(head.get("threads")) != "default":
            cond.update(threads=head.get("threads"), threadsFrom="passed")
            flags.append("threads-not-the-default")
    else:
        cond["threads"] = "engine default"
        adapters = [line for line in cond["backendRegistered"] if line.startswith(ADAPTER_LINE)]
        cond["gpuAdapter"] = adapters[-1][len(ADAPTER_LINE):] if adapters else None
        if not adapters:
            off = off or f"no {ADAPTER_LINE.strip()} line in the log"
        elif adapter_substr not in adapters[-1]:
            off = off or adapters[-1]
    if off:
        cond["backendOffReason"] = off
    version, artifact = engine(head, pin)
    if head and version.startswith("unknown"):
        flags.append("engine-not-the-pinned-one")
    return {"drafts": [mtp_report(run) if run.get("mtp_num_draft_tokens") else None for run in runs],
            "samples": samples, "clocks": clocks, "texts": [str(run.get("answer") or "") for run in runs], "conditions": cond, "flags": flags, "off": bool(off),
            "engine": (version, artifact)}

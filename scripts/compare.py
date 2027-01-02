#!/usr/bin/env python3
"""Compare a model's same-bits files in one session on one device.

This text is for people who change the program; DESCRIPTION is what --help prints.

docs/compare.md is the user's page. The Mac (--device m4max) runs the selected files in the foreground, or through its
timing queue when the machine has one (--now starts at once all the same). A phone (--device s26, pixel8a,
pixel11pro, iphone18pro) runs the model list's rows for that device, as one ordinary
dashboard-job sitting (scripts/dashboard_job.py --cells: preflight, hold, session anchor, admission), after the
Android phone's size line is checked. A comparison's campaign folders hold compare.json, so the public summary
leaves them out; --report prints one folder's numbers. A Linux x86-64 host (--device linux-cpu) runs the
llama.cpp and LiteRT-LM files on its CPU through scripts/run_linux_cpu.py, and a Windows PC measures
itself, the CPU and the GPU, through scripts/run_windows_pc.py. Without --device it is the computer this runs on.

Scope: honest operator mistakes and the record shapes written by the Mac runners.
Out of scope: deliberately setting TMPDIR under results/, redirecting links or
swapping files during a sitting.
"""
import argparse
import csv
from collections import defaultdict, namedtuple
import contextlib
import datetime
import functools
from http.client import HTTPException
import itertools
import json
import math
import os
from pathlib import Path
import platform as this_system
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import urllib.error
import uuid
from urllib.parse import quote

import answer_check
import bench_common
from bench_common import another_chip, atomic_write, build_words, in_cells, logical_model, typed
import bench_setup
import build_summary
import cell_gate
import compare_extra
import compare_screen
import compare_starts
import cpu_weights
import dashboard_plan
import fastest_forms
import litertlm_context
import mac_host_busy
import mac_program
import measured_files
import model_bits
import model_files
import model_list
import no_winner
import profile_next
import render_dashboard
import render_leaderboard
import prompt_clock
import row_colours
import run_flags
import stored_reply
import run_mac_matrix
import validate_cells

DESCRIPTION = """Measure one model in LiteRT-LM, llama.cpp and MLX with files that store the weights at the same number of
bits, and print the comparison. Without --device it measures this computer."""
EXAMPLES = """examples:
  ./bench compare --list                                 the models to choose from
  ./bench compare Qwen/Qwen3-0.6B --set w4 --dry-run     what it would do, in minutes and MB
  ./bench compare Qwen/Qwen3-0.6B --set w4 --fetch       download what is missing
  ./bench compare Qwen/Qwen3-0.6B --set w4               measure, then print the comparison
  ./bench compare myteam/MyModel --set w4 --file litert-lm=my.litertlm --file llama.cpp=my.gguf
  ./bench compare Qwen/Qwen3-0.6B --file litert-lm=new.litertlm --file litert-lm=old.litertlm

docs/compare.md explains the report."""
ROOT = model_list.ROOT
TASKS = model_list.TASKS["mac"]
CONTEXT = 2048      # tokens: what the engines are asked for on a Mac; the long text and its reply fit into it
DEFAULT_RUN_SECONDS = {
    "litert-lm": 60,
    "llama.cpp": 30,
    "mlx-swift": 30,
}
TEXT_TASKS = ("short-chat", render_leaderboard.LONG_CONTEXT_TASK_PREFIX)
NATIVE_COUNTS = re.compile(r"native-benchmark-(\d+)x(\d+)")
UNFINISHED = "the measurement did not finish"
DEVICE = "m4max"    # the Mac of the model list, which stands for this Mac
DEVICE_WORDS = {"mac": DEVICE, "linux": "linux-cpu"}  # what a person may call them
MEMORY_SHARE = 0.6  # of this computer's memory, the largest file the direct form starts
COMPILED_SHARE = 1.05  # of a Core AI file's size, the copy macOS compiles (1.00 to 1.03 in eight, macOS 27.0)
CACHE_SHARE = 1.3   # of a file's size, the most one launch of LiteRT-LM caches (prefetch_models.py runtime_cache)
CACHES = ".litert-cache"
SPARE_BYTES = 5_000_000_000  # what the direct form leaves free beside those caches
HOLD_MARGIN = 1.25
HOLD_SETUP_SECONDS = 180


def valid_time(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def run_seconds(metrics):
    """Estimate elapsed seconds from recorded wall time or the timed run phases."""
    wall = metrics.get("wallSeconds")
    if valid_time(wall) and wall > 0:
        return wall

    load = metrics.get("loadTimeSeconds", 0)
    if not valid_time(load):
        return None

    # TTFT includes prefill and is in milliseconds. Prefer the wall-clock
    # decode rate, whose denominator excludes TTFT, to reconstruct generation
    # time independently of historical totalGenerationTimeSeconds values.
    ttft = metrics.get("firstTokenLatencyMS")
    tokens = metrics.get("generatedTokenCount")
    rate = metrics.get("decodeTokensPerSecondWallClock")
    if not valid_time(rate) or rate == 0:
        rate = metrics.get("decodeTokensPerSecond")
    if valid_time(ttft) and valid_time(tokens) and valid_time(rate) and rate > 0:
        generation = ttft / 1000 + tokens / rate
    else:
        generation = metrics.get("totalGenerationTimeSeconds")
    if valid_time(generation) and generation > 0:
        return load + generation
    return None


# Process start and teardown around each run, which no record times: the real sittings of
# 2026-12-22 ran 7-8 s a run longer than their records' load + generation times.
RUN_OVERHEAD_SECONDS = 8


def hold_seconds(cells):
    """Budget each Mac cell from the median recorded run of the same runtime, model and task.

    The longest run of a runtime/task over every model is not a budget: one large model or one stalled
    run set a 0.6B cell to 49 minutes a run (2026-12-22). Without records of the same model the cell
    falls back to the median over the runtime's runs of that task, then to the runtime's default."""
    durations = defaultdict(list)
    for _, record in build_summary.iter_device_records([str(ROOT / "results/raw")]):
        if build_summary.platform_of(record) != "mac":
            continue
        wall = (record.get("conditions") or {}).get("launchWallSeconds")  # an ExecuTorch run: its whole process
        duration = run_seconds({**(record.get("metrics") or {}), **({"wallSeconds": wall} if wall else {})})
        if duration is None:
            continue
        durations[record.get("runtime"), (record.get("model") or {}).get("id"), record.get("task")].append(duration)
    history = {key: statistics.median(values) for key, values in durations.items()}
    # Without records of the same model, the median over the runtime's runs of that task (never the longest).
    by_task = defaultdict(list)
    for (runtime, _, task), values in durations.items():
        by_task[runtime, task].extend(values)
    task_history = {key: statistics.median(values) for key, values in by_task.items()}

    total = 0
    for i, row in enumerate(cells.splitlines()):
        _, runtime, mid, task, *options = row.split()
        opts = dict(opt.split("=", 1) for opt in options)
        runs = int(opts.get("runs", os.environ.get("RUNS", 4)))
        cooldown = int(opts.get("cooldown", os.environ.get("BASE_COOLDOWN",
                                                           model_list.MAC_COOLDOWN_SECONDS))) if i else 0
        arm = run_mac_matrix.arm_of(runtime, opts.get("backend"))
        # A LiteRT-LM cell names repo/name/file; its records name the repo/name
        observed = history.get((arm, mid, task), history.get((arm, "/".join(mid.split("/")[:2]), task),
                                                            task_history.get((arm, task))))
        seconds = observed if observed is not None else DEFAULT_RUN_SECONDS.get(runtime, compare_extra.RUN_SECONDS)
        first_load, pause = compare_extra.added_seconds(runtime, int(opts.get("start", 1)))
        overhead = RUN_OVERHEAD_SECONDS + pause
        total += runs * (seconds + overhead) + cooldown + first_load
        print(f"Hold estimate {runtime} {mid} {task}: {runs} x ({seconds:g}s + {overhead}s) "
              f"({'history' if observed is not None else 'default'}) + {cooldown}s cooldown"
              + (f" + up to {first_load}s for the first load, which compiles the model and is not counted"
                 if first_load else ""))
    hold = math.ceil(total * HOLD_MARGIN + HOLD_SETUP_SECONDS)
    print(f"Hold-max: {hold}s ({total:g}s cells + {HOLD_MARGIN - 1:.0%} margin "
          f"+ {HOLD_SETUP_SECONDS}s setup/cleanup)")
    return hold


def this_computer():
    """What --device is without a word: the computer this runs on, or None when compare cannot measure it."""
    if sys.platform == "darwin":
        return DEVICE
    if sys.platform.startswith("linux") and this_system.machine() == "x86_64":
        return "linux-cpu"
    if sys.platform == "win32":
        return "windows"
    return None


def file_words(runtimes):
    """The --file words for a model of one's own."""
    return " ".join(f"--file {runtime}=PATH" for runtime in runtimes if runtime != "mlx-swift")


def unknown_model(data, name, why):
    """The refusal of a name: the listed models that look like it, and where the names are."""
    near = ", ".join(f"{model['id']} ({model['base']})" for model in model_list.nearest(data, name))
    return ValueError(f"{name}: {why}." + (f" The nearest names here: {near}." if near else "")
                      + "\nAll names: ./bench compare --list\nFor files of your own, any name will do. Name one file for each "
                        f"runtime: ./bench compare {name} --set w4 {file_words(model_files.RUNTIMES)}")


def own_model(name):
    """A model that only this reader has. Every file of it comes with --file, and no server is asked about it."""
    without = {runtime: {"missing": "no --file was given for it"} for runtime in model_files.RUNTIMES}
    short = name.split("/")[-1]
    return {"id": short, "name": short, "base": name, "thinking": None, "files": [], "skip": {},
            "sets": {name: without for name in model_files.SETS}}


def resolve_model(base, own=()):
    """The model of a name: a listed one (short name or ORG/NAME), one whose files are all the reader's `own` (the values
    of --file, two or more), or what the Hugging Face Hub says of ORG/NAME."""
    data = model_list.load()
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    model = model_list.find(data, base)
    if model is None and not re.fullmatch(r"[\w.-]+(/[\w.-]+)?", base):
        raise unknown_model(data, base, "a model's name has the form ORG/NAME")
    if model is None and len(own) > 1:
        return data, own_model(base), known
    if model is None:
        if "/" not in base:
            raise unknown_model(data, base, "no model here has this short name")
        # Supplying known makes add a purely in-memory discovery, including its bit cache.
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        try:
            model = model_list.add(data, base, ["pipeline"], None, today, known=known, runtimes=model_files.RUNTIMES, own_run=True)
        except urllib.error.HTTPError as exc:
            # The Hub answers 401 for a repo that does not exist, as for one it does not show to this caller.
            if exc.code in (401, 403, 404) and base in (exc.url or ""):
                raise unknown_model(data, base, "it is not in this repository's list, and the Hugging Face Hub has no such model, "
                                                f"or it is gated (HTTP {exc.code})") from None
            raise
        except (urllib.error.URLError, HTTPException, ConnectionError, TimeoutError) as exc:
            raise unknown_model(data, base, "it is not in this repository's list, and the Hugging Face Hub, which would know it, did "
                                            f"not answer ({getattr(exc, 'reason', None) or exc or type(exc).__name__})") from None
    return data, model, known


def comparable(model, runtimes, platform):
    """{set: files} of what can be compared: at the bits of the set, two of the runtimes or more have a tested file."""
    found = {name: [file for runtime in runtimes if (file := model_list.pick(model, name, runtime, "gpu", platform))]
             for name in model_files.SETS}
    return {name: files for name, files in found.items() if len(files) > 1}


# How llama.cpp's own tool makes a GGUF whose weights all have these bits, from one with 16-bit weights
GGUF = {"w4": "llama-quantize --token-embedding-type q4_0 --output-tensor-type q4_0 MODEL-f16.gguf MODEL-Q4_0.gguf Q4_0",
        "w8": "llama-quantize MODEL-f16.gguf MODEL-Q8_0.gguf Q8_0",
        "w4h8": "llama-quantize --token-embedding-type q8_0 --output-tensor-type q8_0 MODEL-f16.gguf MODEL-Q4_0.gguf Q4_0",
        "w4e8": "llama-quantize --token-embedding-type q8_0 --output-tensor-type q4_0 MODEL-f16.gguf MODEL-Q4_0.gguf Q4_0 "
                "(only for a model whose output layer is not its embedding)"}


def own_files(model, target_set, runtimes):
    """What a reader can do where fewer than two engines have a file with these bits: bring the one that is missing. A file that nobody has asked
    anything yet is there: the comparison itself asks it. One with answers that cannot be used is not."""
    failed = model_list.broken_contents(model)
    here = [runtime for runtime in runtimes if any(file["sha256"] not in failed for file in model_list.members(model, target_set, runtime))]
    need = [runtime for runtime in ("litert-lm", "llama.cpp") if runtime not in here][:2 - len(here)]
    command = f"./bench compare {shlex.quote(model['base'])} --set {target_set} {file_words(need)}"
    make = f" llama.cpp's own tool makes a GGUF with these bits: {GGUF[target_set]}" if "llama.cpp" in need and target_set in GGUF else ""
    return f"\nWith {'a file' if len(need) == 1 else 'files'} of your own it works: {command}.{make}"


def too_few(model, target_set, runtimes, platform):
    """The refusal of a comparison with fewer than two sides, with the sets that have them, and what a file of one's own does."""
    sets = " or ".join(f"--set {name}" for name in comparable(model, runtimes, platform))
    closed = [f"\n{compare_screen.NAMES[runtime]}: {what}" for runtime in runtimes if (what := behind_a_sign_in(model, runtime))]
    return ValueError(f"{target_set}: at least two runtime files are needed for a comparison, and {model['base']} has fewer "
                      f"with these bits. " + (f"It can be compared with {sets}." if sets else
                                              "What can be compared: ./bench compare --list")
                      + ("".join(closed) or own_files(model, target_set, runtimes)))


def named_beforehand(files, known, platform, **facts):
    """no_winner.beforehand for files of the model list. known: models/file-bits.json."""
    lengths = litertlm_context.listed()
    return no_winner.beforehand(platform, [
        {"bits": known.get(file["sha256"]), **file, "fixed_context": file.get("fixed_context") or (
            length["tokens"] if (length := lengths.get(file["sha256"])) and length["fixed"] else None)} for file in files], **facts)


def no_winner_lines(args, model, known, platform, runtimes, files, **facts):
    """What this comparison will not decide, in sentences, each with what to type for one that does: another set of the model,
    else the list."""
    better = [name for name, found in comparable(model, runtimes, platform).items()
              if name != args.set and not any(not one.of for one in named_beforehand(found, known, platform))]
    return no_winner.lines(named_beforehand(files, known, platform, **facts), "To see which is faster, take other files of the model: "
                           f"{shlex.join(['./bench', 'compare', args.model, '--set', better[0]])}" if better else
                           "The models for which one is named: ./bench compare --list")


def mac_benchmark():
    """The benchmark program of this Mac, None without one."""
    try:
        return mac_program.find(ROOT)
    except ValueError:  # $YS_BIN names no file: the run itself says so
        return None


# The model and the bits that --list begins with, as ./bench setup and the README do: small, and comparisons of it have named a
# faster engine on Linux and on a Mac.
FIRST = bench_setup.FIRST_MODEL, "w4"


def print_models(device):
    """What can be compared on this computer: each model of the list with tested files of two runtimes at the same bits, and
    what their download takes. The smallest first, behind the one to begin with (FIRST). A star stands at the sets that will name
    no faster engine."""
    data = model_list.load()
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    if device == "linux-cpu":
        import linux_engines
        where, platform = "this Linux computer", device
        runtimes = [runtime for runtime in model_files.RUNTIMES if runtime in linux_engines.releases()]
    elif (data["devices"].get(device) or {}).get("platform") == "mac":
        where, platform, runtimes = "this Mac", "mac", model_files.RUNTIMES
    elif device == "windows":
        import run_windows_pc
        where, platform, runtimes = "this Windows PC", device, list(run_windows_pc.RUNTIMES)
    else:
        raise ValueError("--list shows what a Mac, a Linux computer or a Windows PC can compare. For a phone, "
                         "./bench compare MODEL --device "
                         f"{device} --dry-run says whether it can.")
    here = platform != "mac" or this_computer() == DEVICE
    if not here:
        where = "a Mac with as much memory as this computer"
    limit, rows, large, marks, named = MEMORY_SHARE * memory_bytes(), [], 0, {}, []
    for model in data["models"]:
        sets = comparable(model, runtimes, platform)
        fits = {name: sum(file["bytes"] for file in files) for name, files in sets.items()
                if max(file["bytes"] for file in files) <= limit}
        large += bool(sets) and not fits
        if fits:
            star = {name: "".join(marks.setdefault(line, "*" * (len(marks) + 1)) for line in no_winner.lines(
                named_beforehand(sets[name], known, platform))) for name in fits}
            begin = model["base"] == FIRST[0] and FIRST[1] in fits and not star[FIRST[1]]
            names = sorted(fits, key=lambda name: begin and name != FIRST[1])  # its set to begin with stands first too
            named.extend((not begin or name != FIRST[1], size, model["id"], name) for name, size in fits.items() if not star[name])
            rows.append((not begin, min(fits.values()), model["id"], model["base"],
                         ", ".join(f"{name}{star[name]} ({bench_setup.megabytes(fits[name])})" for name in names)))
    rows.sort()
    wide = [max((len(row[column]) for row in rows), default=0) for column in (2, 3)]
    print(f"{len(rows)} models can be compared on {where}. Type the short name or the full one.")
    if rows and not rows[0][0]:
        print("Begin with the first one: it is small, and its report can say which engine is faster.")
    print(f"\n{'Short name':<{wide[0]}}  {'Full name':<{wide[1]}}  --set (download)")
    for _, _, short, full, sets in rows:
        print(f"{short:<{wide[0]}}  {full:<{wide[1]}}  {sets}")
    if large:
        print(f"\n{large} more need more memory than this computer has.")
    general = no_winner.lines(no_winner.beforehand(platform, program=mac_benchmark() if platform == "mac" else None))
    if marks or general:
        print("\n" + "\n".join([*(f"{star} {line}" for line, star in marks.items()), *general]))
    if named:
        other, _, short, name = min(named)
        print(typed(f"\nTo download the {'smallest' if other else 'first'} one: ./bench compare {short} --set {name} --fetch"))
    print(typed(f"For files of your own: ./bench compare myteam/MyModel --set w4 {file_words(runtimes)}"))
    if not here:
        print("This computer is not a Mac: type these commands on a Mac.")


def bit_label(bits):
    widths = ", ".join(f"{g} {model_bits.group_width(bits, g)}"
                       for g in ("body", "head", "embedding", "ple")
                       if model_bits.group_width(bits, g) is not None)
    return f"{widths}; {bits['bpw']} bits/weight"


PAIRED = "litert-lm", "llama.cpp", "mlx-swift"     # the engines of which a comparison takes two files, an old one and a new one


def overrides(values, target_set, runtimes=model_files.RUNTIMES):
    """{runtime: the reader's own files of it, one or two}. `runtimes`: those that this device measures. Of two files one has to be of the set,
    and the other may have any bits: whoever makes a model faster often changes just them."""
    found = {}
    *others, last = runtimes
    use = f"use {', '.join(others)} or {last}" if others else f"use {last}"
    example = [runtime for runtime in runtimes if runtime in model_files.RUNTIMES][-1]
    for value in values:
        runtime, sep, name = value.partition("=")
        if not sep or not name:
            raise ValueError(f"--file {value}: write it as RUNTIME=PATH, for example --file {example}=/path/to/the/file")
        if runtime in model_files.RUNTIMES + model_files.EXTRA_RUNTIMES and runtime not in runtimes:
            raise ValueError(f"{compare_screen.NAMES[runtime]} is not measured here: {use}")
        if runtime not in runtimes:
            raise ValueError(f'unknown runtime "{runtime}": {use}')
        if len(before := found.setdefault(runtime, [])) > (runtime in PAIRED):
            raise ValueError(f"--file names {'three' if runtime in PAIRED else 'two'} files for {compare_screen.NAMES[runtime]}, and a "
                             f"comparison takes {'two files of an engine at most' if runtime in PAIRED else 'one file of this engine'}")
        path = Path(name).expanduser().absolute()
        if not path.exists():
            raise ValueError(f"local file not found: {path}")
        try:
            if path.suffix == ".gguf" and not path.is_dir():
                names = model_bits.shard_names(path.name, (p.name for p in path.parent.iterdir()))
                if path.name not in names:
                    raise ValueError("requested file is not a member of its named GGUF split")
            config = (compare_extra.fetched_config(runtime, path, hub_cache())
                      if runtime in model_files.EXTRA_RUNTIMES else None)
            bits = model_bits.read_model(str(path), **({"config": config} if config else {}))
        except model_files.UNREADABLE as exc:
            raise ValueError(f"{path}: cannot read bits: {exc}") from exc
        actual = model_files.set_of(bits)
        if bits["format"] != model_files.FORMATS[runtime]:
            raise ValueError(f"{runtime}: expected {model_files.FORMATS[runtime]}, read {bits['format']}")
        if runtime in model_files.EXTRA_RUNTIMES:
            if actual != target_set:
                raise ValueError(wrong_bits(runtime, [{"local": str(path), "bits": bits, "set": actual}], target_set))
            before.append(compare_extra.local_file(runtime, path, bits))
            continue
        if path.is_dir():
            if not mlx_complete(path):
                raise ValueError(f"{path}: incomplete local MLX directory (weights, config or tokenizer missing)")
            files = [path / n for n in model_bits.mlx_shards([p.name for p in path.iterdir()])]
            primary = ""
        elif bits["format"] == "gguf":
            files = [path.parent / n for n in model_bits.shard_names(path.name, (p.name for p in path.parent.iterdir()))]
            primary = files[0].name
        else:
            files, primary = [path], path.name
        before.append({"runtime": runtime, "local": str(path), "file": primary,
                       "bytes": sum(p.stat().st_size for p in files), "shards": len(files),
                       "set": actual, "bits": bits, "ref": str(path),
                       "parts": [p.name for p in files]})
    for runtime, files in found.items():    # whole files are read only when nothing speaks against them
        if target_set not in {file["set"] for file in files}:
            raise ValueError(wrong_bits(runtime, files, target_set))
        for file in files:
            file["sha256"] = file.get("sha256") or answer_check.content_key(Path(file["local"]))
        if len({file["sha256"] for file in files}) < len(files):
            raise ValueError(f"the two files for {compare_screen.NAMES[runtime]} have the same content, so there is nothing to compare: "
                             f"{' and '.join(file['local'] for file in files)}")
        compare_screen.name_sides(files)
    return found


def one_length(files):
    """The context length for which one of the reader's two LiteRT-LM files was exported ("fixed_context"), None where both take the length
    they are asked for. Two different ones are no comparison."""
    made = {file["name"]: file["fixed_context"] for file in files if file.get("name") and file.get("fixed_context")}
    if len(set(made.values())) > 1:
        raise ValueError(f"{' and '.join(f'{name} was exported for {length:,} tokens of context' for name, length in made.items())}. With different "
                         "lengths the two cannot be set against each other. Export both files for the same length")
    return next(iter(made.values()), None)


def wrong_bits(runtime, files, target_set):
    """The refusal of the reader's own files of a runtime, when none of them has the bits of the comparison's set."""
    held = " and ".join(f"{file['local']} holds {bit_label(file['bits'])}" for file in files)
    sets = [name for name in dict.fromkeys(file["set"] for file in files) if name]
    many = len(files) > 1
    return f"{compare_screen.NAMES[runtime]}: {held}. " + (
        (f"One of the two has to have the bits of --set {target_set}. Use --set {' or --set '.join(sets)} for them." if many else
         f"Those are the bits of --set {sets[0]}, and this comparison is --set {target_set}. Use --set {sets[0]} for this file.") if sets else
        f"No comparison takes {'two such files: one of them' if many else 'such a file: it'} has to be one of --set {', '.join(model_files.SETS)}.")


def select_files(model, known, target_set, local, platform="mac"):
    selected = []
    for runtime in model_files.RUNTIMES:
        if runtime in local:
            selected.extend(local[runtime])
            continue
        slot = model["sets"].get(target_set, {}).get(runtime, {})
        if isinstance(slot, list) and slot:
            candidates = [f for f in model_list.members(model, target_set, runtime)
                          if model_list.ref_of(f) in slot]
            if not candidates:
                raise ValueError(f"{runtime}: inconsistent model list slot {slot}")
            # Prefer the list's tested file, but comparisons also measure new, unchecked files.
            # The sitting's GPU rows take the same file as the platform's GPU rows (model_list.GPU_FORM).
            file = model_list.pick(model, target_set, runtime, "gpu", platform)
            if file not in candidates:
                file = candidates[0]
            bits = known[file["sha256"]]
            if model_files.set_of(bits) != target_set or bits["format"] != model_files.FORMATS[runtime]:
                raise ValueError(f"{model_list.ref_of(file)}: stored read bits do not match {target_set}/{runtime}")
            selected.append({**file, "ref": model_list.ref_of(file), "bits": bits})
        else:
            reason, gated = slot if isinstance(slot, dict) else {}, gated_file(model, runtime)
            why = f"{gated} can be read only after a sign-in" if gated else reason.get("missing", model_files.NO_FILE)
            print(f"{runtime}: missing from {target_set}: {why}")
            near = list(reason.get("other_files", []))
            near.extend(f"{model_list.ref_of(f)} ({f['set']}, {bit_label(known[f['sha256']])})"
                        for f in model["files"] if f["runtime"] == runtime and f["set"] is not None)
            for ref in near:
                print(f"  nearest: {ref}")
    for file in selected:
        if "local" in file:
            for other in selected:
                if other is not file and not model_files.same_shape(file["bits"], other["bits"]):
                    raise ValueError(f"{file['ref']} and {other['ref']} have different weight group sizes")
    return selected


def local_forms(files, model, known, device):
    """Apply trials of this Mac only. The two tasks must be able to run the same file."""
    if not device or not os.path.isfile(fastest_forms.local_table()):
        return
    import forms
    table = fastest_forms.table(fastest_forms.local_table())
    name = fastest_forms.one_model(logical_model(model["base"]).split(" (")[0])
    for file in files:
        if "local" in file:
            continue
        runtime, target = file["runtime"], file["set"]
        here = {"place": ("mac", "GPU", runtime), "shown": device}
        lines = [x for x in fastest_forms.for_device(here, table) if x["devices"]]
        trials = [forms.Trial(**t) for x in lines for t in x.get("trials", []) if fastest_forms.one_model(t["model"]) == name
                  and t["task"] in TASKS and str(t["bits"]) == target[1]]
        notes, wanted = [], set()
        for _, _, t in forms.choices(trials).values():
            if t.files[0] != t.files[1]:
                if t.verdict != "same":
                    wanted.add(tuple(t.files[t.winner()]))
            elif t.verdict == "faster":
                if t.form == "mac-gpu-mlx-heads-of-512" or (t.form == "mac-gpu-mlx" and render_leaderboard.mlx_variable(model["base"])):
                    file["sdpa"] = True
                    notes.append("MLX Swift uses MLX_SDPA_D512_MIN_KL=1000000")
                else:
                    line = next(x for x in lines if x["id"].partition("@")[0] == t.form)
                    notes.append("compare cannot run " + line["form"])
        # A file written by hand has the table columns alone.
        for x in lines:
            if "@" in x["id"] or x["status"] not in ("fastest", "open", "file") or x["proof"] != "measured in turns":
                continue
            if x["status"] == "file" and x["form"][0] != target[1]:
                continue
            if not any(fastest_forms.factors(x, dict(model=name, task=task)) for task in TASKS):
                continue
            if x["id"].partition("@")[0] == "mac-gpu-mlx" and render_leaderboard.mlx_variable(model["base"]):
                file["sdpa"] = True
                notes.append("MLX Swift uses MLX_SDPA_D512_MIN_KL=1000000")
            elif any(c in ("model_file", "model_id") and positive for group in x["shows"] for c, positive, _ in group):
                matches = [f for f in model_list.members(model, target, runtime)
                           if fastest_forms.fits(x["shows"], dict(model_id=f["repo"], model_file=f["file"]))]
                if len(matches) == 1:
                    wanted.add((matches[0]["repo"].lower(), Path(matches[0]["file"]).name.lower()))
        if len(wanted) > 1:
            notes.append("the tasks chose different files, so compare keeps the listed file")
        elif wanted:
            repo, filename = wanted.pop()
            available = model_list.members(model, target, runtime)
            found = next((f for f in available if f["repo"].lower() == repo and Path(f["file"]).name.lower() == filename
                          and f["sha256"] not in model_list.broken_contents(model)), None)
            bits = known.get(found["sha256"]) if found else None
            if (found and bits and model_files.set_of(bits) == target and bits["format"] == model_files.FORMATS[runtime]
                    and (found.get("fixed_context") or CONTEXT) >= CONTEXT
                    and all(model_files.same_shape(bits, other["bits"]) for other in files if "local" in other)):
                settings = {k: file[k] for k in ("sdpa",) if k in file}
                file.clear()
                file.update(found, ref=model_list.ref_of(found), bits=bits, **settings)
                notes.append(f"{render_leaderboard.runtime_name(runtime)} uses {file['file'] or file['repo']}")
            else:
                notes.append(f"compare cannot run {filename or repo} with {target}")
        if notes:
            file["form_note"] = ", ".join(dict.fromkeys(notes))


def form_notes(files):
    notes = [f["form_note"] for f in files if f.get("form_note")]
    return ["From ./bench forms on this Mac, " + ", ".join(notes) + "."] if notes else []


def tracked_cells(model, selected):
    """Read the tracked same-bits blocks, matching their annotated file references."""
    listed = [file for file in selected if "local" not in file]     # a file of the reader's own may have other bits than the set
    if not listed:
        return {}
    header = f"# --- {model['name']} {listed[0]['set']} ---"
    tracked = {}
    for name in ("dashboard-tracked-v1-mac.cells", "dashboard-tracked-onchange-v1-mac.cells"):
        path = ROOT / "matrices" / name
        if not path.is_file():
            continue
        refs = set()
        in_block = False
        for line in path.read_text().splitlines():
            if line.startswith("# --- "):
                in_block = line == header
                refs = set()
            elif in_block and line.startswith("#   "):
                refs.add(line[4:].split(" revision ", 1)[0])
            elif in_block and line.startswith("mac "):
                _, runtime, _, task, *_ = line.split()
                if task in TASKS and any(f["runtime"] == runtime and "local" not in f
                                         and f["ref"] in refs for f in selected):
                    tracked[runtime, task] = line
    return tracked


def native_prompt_row(row, mode):
    """An explicit choice overrides the model list only for LiteRT-LM's fixed counts."""
    if not mode or row.split()[1] != "litert-lm" or not NATIVE_COUNTS.fullmatch(row.split()[3]):
        return row
    return row.replace(" native-prompt=text", "") + (" native-prompt=text" if mode == "text" else "")


def make_cells(model, selected, campaign, rounds=compare_starts.STARTS, native_prompt=None):
    # A LiteRT-LM file keeps the length it was exported for, so of two such files the other one, and the other engines, get the same.
    context = one_length(selected) or CONTEXT
    if context < CONTEXT:
        name = next(file["name"] for file in selected if file.get("fixed_context") == context)
        raise ValueError(f"{name} was exported for {context:,} tokens of context, and a comparison on a Mac needs {CONTEXT:,}")
    tracked = tracked_cells(model, selected) if context == CONTEXT else {}
    compiled = None
    catalog = {}
    for file in selected:
        runtime = file["runtime"]
        if "local" in file:
            file["repo"] = f"local/{campaign}-{compare_screen.side(file)}"
            mid = compare_extra.model_id(file, model) if runtime in model_files.EXTRA_RUNTIMES else file["repo"]
        elif all((runtime, task) in tracked for task in TASKS):
            mid = tracked[runtime, TASKS[0]].split()[2]
        else:
            if compiled is None:
                try:
                    compiled = model_list.compiled_ids()
                except FileNotFoundError as exc:
                    raise ValueError("compiled model catalog is missing; cannot resolve "
                                     f"the model ID for {file['ref']}") from exc
            mid = model_list.catalog_id(file, compiled)
        file["model_id"] = mid
        patterns = ["*"]
        if file["file"]:
            patterns = file["parts"] if "local" in file else model_list.shards(file)
        fields = {"id": mid, "displayName": f"{model['name']} ({file.get('name') or file['set']})",
                  "hfRepoId": file["repo"], "primaryFile": file["file"],
                  "hfFilePatterns": patterns,
                  "quantization": bit_label(file["bits"]),
                  "onDiskSizeMB": round(file["bytes"] / 1e6)}
        if model.get("params_b"):
            fields["parameterCountB"] = model["params_b"]
        if runtime in ("litert-lm", "llama.cpp") and model.get("thinking") is not None:
            fields["chatTemplateThinking"] = model["thinking"]
        catalog.setdefault(runtime, []).append(fields)
    rows = []
    # The compared files rest alike: as long as the longest rest of any of them, also of the list's row that one of them takes.
    heavy = any(file["bytes"] > model_list.HEAVY_BYTES for file in selected) or any(" cooldown=60 " in row for row in tracked.values())
    for task in TASKS:
        for file in selected:
            extra = file["runtime"] in model_files.EXTRA_RUNTIMES
            if extra and task != compare_extra.TEXT:
                continue
            if (file["runtime"], task) in tracked:
                row = tracked[file["runtime"], task]
                rows.append(row.replace(" context-tokens=", " cooldown=60 context-tokens=") if heavy and " cooldown=" not in row else row)
                continue
            options = ["runs=4", *(file["options"] if extra else [])]
            if heavy:
                options.append("cooldown=60")
            options.append(f"context-tokens={CONTEXT if extra else context}")
            if "local" in file and not extra:
                options.append("local=1")
            rows.append(" ".join(["mac", file["runtime"], file["model_id"], task, *options]))
    rows = [native_prompt_row(row, native_prompt) for row in rows]
    cells = "\n".join([model_list.MAC_ANCHOR, *compare_starts.turn_rows(rows, rounds)]) + "\n"
    return cells, catalog


def locations(campaign, private):
    root = run_mac_matrix.comparison_root(campaign)
    if private:
        return root / "plans", root / "raw", root / "summary"
    # Public records go to results/raw; results/summary is rebuilt from the git index only (CLAUDE.md).
    return root, (ROOT / "results" / "raw").resolve(), root / "summary"


def yardstick():
    """The Mac program the sitting runs (mac_program.py: $YS_BIN, this checkout's build, the released one)."""
    program = mac_program.find(ROOT)
    if program is None:
        raise ValueError(f"no benchmark program here yet: run {mac_program.SETUP}, then this command again")
    return program


def run_command(campaign, plan, raw, summary, files=()):
    """The Mac runner over the plan's cells, with the staged inputs only."""
    home = plan / "models/.home"
    hf_home = home / ".cache/huggingface"
    cache = hf_home / "hub"
    program = mac_program.find(ROOT)
    return ["env", *mac_program.runner_env(program),
            *([f"BENCH_OWN_PROGRAM_DAY={datetime.date.fromtimestamp(program.path.stat().st_mtime)}"] if program and not mac_program.released(program) else []),
            *(["MLX_SDPA_D512_MIN_KL=1000000"] if any(f.get("sdpa") for f in files) else []),
            *([f"BENCH_LITERT_CACHE_DIR={plan / 'models' / CACHES}"] if caches_with_the_models() else []),
            f"BENCH_RAW_ROOT={raw}", f"BENCH_EXTRA_CATALOG={plan / 'catalog.json'}",
            f"BENCH_MODELS_DIR={plan / 'models'}", f"HF_HUB_CACHE={cache}",
            f"HF_HOME={hf_home}", f"BENCH_MODEL_HOME={home}",
            "HF_HUB_OFFLINE=1", "ROUNDS=1", "GATE_RETRY=0", *compare_extra.runner_env(plan / "models", files),
            sys.executable, str(ROOT / "scripts" / "run_mac_matrix.py"), str(plan / "compare.cells"),
            "--campaign", campaign, "--summary-dir", str(summary), "--cleanup-staged"]


def memory_bytes():
    """This computer's memory."""
    if sys.platform == "win32":
        import windows_pc
        return windows_pc.memory()[0]
    if sys.platform != "darwin":
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True))


def require_memory(files):
    """Refuse a file that takes more than MEMORY_SHARE of this computer's memory. The model list's own limit for the Mac is
    set for one machine and stays for the queue's runs."""
    memory = memory_bytes()
    for file in files:
        if file["bytes"] > MEMORY_SHARE * memory:
            raise ValueError(f"{file['ref']} is {file['bytes'] / 1e9:.1f} GB, more than {MEMORY_SHARE:.0%} of this "
                             f"{'Mac' if sys.platform == 'darwin' else 'computer'}'s memory ({memory / 1e9:.1f} GB)")


def caches_with_the_models():
    """Whether LiteRT-LM's caches go into the run's own folder, beside the model links, and are removed with them. A
    released program takes that folder, unless the user names another one."""
    program = mac_program.find(ROOT)
    return not os.environ.get("BENCH_LITERT_CACHE_DIR") and program is not None and mac_program.released(program)


def cpu_cache_plan(files, cache_for, dry_run, fetch=False, extra_cache=None):
    """One full start for each LiteRT-LM file whose weights the package cannot load yet."""
    if not dry_run:
        cpu_weights.prune()
    builds = []
    for file in files:
        if file["runtime"] == "litert-lm":
            source = source_of(file)
            path = source / file["file"] if source else None
            for cache in (cache_for, extra_cache) if extra_cache else (cache_for,):
                if not path or not path.is_file() or cpu_weights.missing(cache(file), path):
                    builds.append(file)
    if not dry_run:
        downloads = (hub_cache(), sum(f["bytes"] for f in missing_models(files, None))) if fetch and builds else None
        cpu_weights.require_space(sum(file["bytes"] for file in builds), SPARE_BYTES, downloads)
    return builds


def cpu_cache_line(builds):
    size = sum(file["bytes"] for file in builds)
    starts = "one extra start" if len(builds) == 1 else f"{len(builds)} extra starts"
    return cpu_weights.NOTE + (f" Allow {size / 1e9:.1f} GB and {starts}." if builds else "")


def cache_need(files):
    """(folder, bytes) of the caches LiteRT-LM writes while it runs: the weights in the GPU's layout and the GPU
    programs. The runner removes the weights after each row (bench_matrix_mac.sh drop_weight_caches). llama.cpp and MLX
    write none."""
    folder = (Path.home() if caches_with_the_models() else
              Path(os.environ.get("BENCH_LITERT_CACHE_DIR") or mac_program.temporary_folder()))
    return folder, int(CACHE_SHARE * max((file["bytes"] for file in files if file["runtime"] == "litert-lm"), default=0))


def compiled_need(files):
    """Bytes of the compiled copy that macOS keeps of the Core AI model."""
    return int(COMPILED_SHARE * sum(file["bytes"] for file in files if file["runtime"] == "core-ai"))


def disk_line(files):
    folder, need = cache_need(files)
    where = "the run's own folder" if caches_with_the_models() else folder
    compiled = compiled_need(files)
    return ("Disk: the model files are linked, not copied." +
            (f" LiteRT-LM writes up to about {need / 1e9:.1f} GB of caches to {where} while it runs." if need else "") +
            (f" macOS compiles the Core AI model into a copy of about {compiled / 1e9:.1f} GB in "
             f"~/{run_mac_matrix.COMPILED}. The run removes the copy it made." if compiled else ""))


def require_disk(files):
    """Refuse a run whose caches would fill the disk. A run in the queue starts later, on another free space."""
    folder, need = cache_need(files)
    compiled = compiled_need(files)
    disks = defaultdict(list)
    for place, size, words in (
            (folder, need, f"LiteRT-LM writes up to about {need / 1e9:.1f} GB of caches while it runs"),
            (Path.home(), compiled, f"macOS compiles the Core AI model into a copy of about {compiled / 1e9:.1f} GB")):
        if size:
            disks[os.stat(place).st_dev].append((place, size, words))
    for needs in disks.values():
        free = shutil.disk_usage(needs[0][0]).free
        if free < sum(size for _, size, _ in needs) + SPARE_BYTES:
            raise ValueError(f"The disk has {free / 1e9:.1f} GB free. {', '.join(words for *_, words in needs)}, and "
                             f"{SPARE_BYTES / 1e9:.0f} GB should stay free: free some space, then run the command again.")


@contextlib.contextmanager
def ended_by_signals():
    """A closed terminal and a plain `kill` take this program through every `finally`, so the staged models are removed.
    While a step runs, compare_screen.Screen.step handles them itself and ends the runner and the engine too."""
    before = {number: signal.signal(number, run_mac_matrix.terminate) for number in compare_screen.ending_signals()
              if number != signal.SIGINT}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def size_limit(device, queue):
    """The largest file a run takes: the model list's limit in the queue, else require_memory's share of this Mac."""
    if queue:
        return device["max_file_bytes"]
    return MEMORY_SHARE * memory_bytes() if sys.platform == "darwin" else math.inf


@contextlib.contextmanager
def timing_window(device, label):
    """The machine's timing lock for a run in the foreground: the file ops/dashboard-v1/schedule.json names as the
    device's quiet_lock, taken as the dashboard job takes it. A lock another run holds ends the command with the
    holder's line. A machine without that file has nothing to hold."""
    import dashboard_job
    with open(dashboard_job.SCHEDULE, encoding="utf-8") as stream:
        entry = json.load(stream)["devices"].get(device) or {}
    path = dashboard_job.expand(entry.get("quiet_lock"))
    if not path or not os.path.exists(path):
        yield
        return
    try:
        lock = dashboard_job.quiet_lock_take(entry, label)
    except dashboard_job.Busy as exc:
        raise ValueError(str(exc)) from None
    try:
        yield
    finally:
        dashboard_job.quiet_lock_release(lock)


def run_direct(steps, hold, directory, screen):
    """The comparison in the foreground: a Mac without a timing queue runs the runner's dry run, then the run; Linux has
    the run only. Then the report. The first step that fails ends it -> that step's exit code. A run whose capture
    finished still gets its report: the runner also fails when a file has no number, and the table gives the reason. The
    steps' whole output is in compare.log beside the records; compare_screen.py says what a person needs of it."""
    if screen.verbose and hold:
        print(f"This takes up to {math.ceil(hold / 60)} minutes. Close heavy programs first: "
              "other work on the CPU, the GPU or in memory changes the numbers.", flush=True)
    screen.start(directory, hold, lambda row: read_speed(directory, row))
    try:
        for step, command in steps:
            rc = screen.step(step, command, ROOT)
            if rc:
                finished = step == "run" and (directory / "artifact_hashes.json").is_file()  # the replies are checked
                if screen.verbose:
                    print(f"compare: the {step} ended with exit code {rc}; its records, if any: {directory}",
                          file=sys.stderr)
                elif not finished:
                    print(f"compare: {screen.failure(step, rc)}", file=sys.stderr)
                screen.ended = rc
                # a capture that finished has every number, or the reason why not: the report decides, now and with --report
                return show_report(directory, screen) if finished else rc if rc > 0 else 128 - rc
        return show_report(directory, screen)
    except compare_screen.Stopped as exc:
        print(f"compare: {screen.stopped()}", file=sys.stderr)
        return 128 + exc.args[0]
    finally:
        screen.log.close()


def show_report(directory, screen):
    """The checks in one line, the report, where the log is, and what the comparison ends with -> the exit code."""
    manifest = json.loads((directory / "compare.json").read_text())
    if manifest.get("platform") == "linux-cpu":
        import run_linux_cpu
        return run_linux_cpu.show_report(directory, manifest, screen)
    records = list(comparison_rows(directory, manifest, run_mac_matrix.captured_hashes(directory)))
    report = mac_checks(directory, manifest, records)
    arms = report.arms
    platform = {build_summary.as_csv_row(r)["platform"] for r, _ in records}   # a Mac's compare.json names none
    # of the runtimes on one part of the machine; the screen names one that ran on another (compare_screen.comparable)
    alike = all(report.starts.whole(task) for task in TASKS) and not any(render_leaderboard.not_ranked(*platform, a[2], (a[0], arms[a]), (b[0], arms[b]), metric)
                    for a, b in itertools.combinations(arms, 2)
                    if a[2] == b[2] and len({render_leaderboard.place(*platform, key[0]) for key in (a, b)}) == 1
                    for metric in ("prefill_tps", "decode_tps"))
    return screen.report(compare_screen.verdict(screen.rows, report.checks, screen.repeats, alike), lambda: report_campaign(directory, report))


class AppleStarts:
    """The starts that count, in the order the device recorded them. A plan alone proves no order."""

    def __init__(self, manifest, cells, numbers=None, failures=()):
        self.legacy = "starts" not in manifest
        self.rounds = manifest.get("starts", 1)
        self.failed = bool(failures)
        self.missing, self.sides, self.rows = [], {}, {}
        if self.legacy:  # Older folders count runs and have no numbered starts to check.
            return
        files = {run_mac_matrix.identity_of(f): f for f in manifest["files"] if "model_id" in f}
        times = {}
        for cell in requested_cells(manifest):
            runtime, mid, task, *_ = cell
            file = files.get((runtime, mid), {})
            name = compare_screen.subject(runtime, task, file)
            starts, kept, launches = {}, [], []
            for n, (when, passes) in enumerate(bench_common._places(cells.get(cell, [])), 1):
                runs = dict(passes)
                first = passes[0][1]
                # The Mac puts the number in the file name. The phone lists the files of each pull.
                source = Path(first["source"]).name
                match = re.search(r"_start(\d+)(?:_|[.])", source) if first["platform"] == "mac" else None
                number = int(match[1]) if match else (numbers or {}).get(source, n)
                if number in starts or not 1 <= number <= self.rounds:
                    self.missing.append(f"{name}, unexpected start {number}.")
                    continue
                # Whole-machine CPU readings go by the measured losses in the order, not the limit on the list of programs.
                busy = any(row.get("beside_read") != render_leaderboard.LOAD_READ and float(row.get("beside_cores") or 0) > render_leaderboard.BESIDE_MOST
                           for _, row in passes)
                if busy and first["platform"] == "mac":
                    self.missing.append(f"{name}, start {number} did not count because the Mac was busy.")
                    starts[number] = None
                    continue
                if (list(runs) != list(range(1, compare_starts.RUNS + 1)) or
                        any(row["cold_run"] != "False" or render_leaderboard.is_backend_off(row)
                            or (row["cpu_capped"] == "true" and not render_leaderboard.shallow_cap(row))
                            for _, row in passes[1:])):
                    continue
                if start := compare_starts.start_row(runs):
                    starts[number] = dict(start, timestamp=when)
                    kept.extend(runs.values())
                    times[cell, len(launches)] = {n: row.get("timestamp") for n, row in runs.items()}
                    launches.append(runs)
                elif compare_starts.start_row({i: dict(row, text_check="") if failed_reply(row["text_check"]) else row
                                              for i, row in runs.items()}):
                    starts[number] = None  # the start finished, but its reply gives its task no speed
            for number in range(1, self.rounds + 1):
                if number not in starts:
                    self.missing.append(f"{name}, start {number} is missing or incomplete.")
            good = [row for row in starts.values() if row]
            self.rows[cell] = kept
            known = all(row["platform"] != "mac" or row.get("beside_cores") not in (None, "") for row in kept)
            self.sides[cell] = compare_starts.Side(runtime, good, "", file, known, [], file.get("name", ""), launches)
        places = compare_starts.start_places(times)
        for cell, side in self.sides.items():
            side.places.extend(places[cell, i] for i in range(len(side.launches)))

    def arm(self, cell, rows):
        """Keep all the passes of complete starts. arm_row takes their medians and checks the clocks of the original runs."""
        if self.legacy:  # older folders can still show partial numbers
            return warm_arm(rows)
        sources = {(r["source"], r["source_record"]) for r in self.rows[cell]}
        kept = [r for r in rows if (r["source"], r["source_record"]) in sources]
        arm = warm_arm(kept or rows)
        if not kept:
            arm.update(warm=None, prefill=None, warm_n=0)
        else:
            arm["warm_n"] = len(arm["launches"])
            # The common clock can move a reply by one token. A tie between starts
            # on the engines' own clocks must not become a lead by that token.
            if span := arm["ranges"]["decode_tps"]:
                speeds = compare_starts.speeds(self.sides[cell], False)
                arm["ranges"]["decode_tps"] = [min(span[0], *speeds), max(span[1], *speeds), span[2]]
        return arm

    def problem(self, one, other):
        if self.rounds == 1:
            return "too few starts"
        a, b = self.sides[one], self.sides[other]
        if self.missing or self.failed:
            return "a start did not count"
        if len({bench_common.load_read(r.get("beside_read")) for cell in (one, other) for r in self.rows[cell]}) > 1:
            return "nobody could tell whether the Mac was busy"
        if no_winner.heavy(a.file) or no_winner.heavy(b.file):
            return no_winner.HEAVY_MAC
        if any(not row["timestamp"] or not row["gen_tokens"] or not row["prompt_tokens"] for side in (a, b) for row in side.runs):
            return "a start lacks its time or token counts"
        count = sum(cell[2] == one[2] for cell in self.sides)
        return compare_starts.no_order(a, b, computer="Mac", sides=count)

    def whole(self, task):
        cells = [cell for cell in self.sides if cell[2] == task]
        return self.rounds > 1 and all(not self.problem(a, b) for a, b in itertools.combinations(cells, 2))

    def explain(self):
        if self.rounds == 1:
            print(compare_starts.ONE_START)
        else:
            print(compare_starts.NUMBER, "The speeds are the medians of the starts.")


MacReport = namedtuple("MacReport", "checks records arms told flagged reasons starts text_failed")


def mac_checks(directory, manifest, records):
    """Read the checks once for the verdict, the tables and the last line, whether measuring or reading a saved report."""
    import dashboard_job
    rows = [compare_screen.Measurement(model_list.MAC_ANCHOR)] if "anchor" in manifest else []
    names = {run_mac_matrix.identity_of(file): file for file in manifest["files"]}
    for arm, model_id, task, *prompt in requested_cells(manifest):
        file = names[arm, model_id]
        rows.append(compare_screen.Measurement(" ".join(["mac", file["runtime"], model_id, task, "runs=4", *prompt, *(
            [f"backend={file['backend']}"] if file.get("backend") else [])]), file))
    standing = list(comparison_rows(directory, manifest, run_mac_matrix.captured_hashes(directory), first_launches=False))
    flagged, problems = flagged_cells(directory, manifest), speed_problems(manifest, standing)
    problems.update({key: f"{why}, in the repeat too" for key, (kind, why) in flagged.items()  # hot runs are recorded, not compared
                     if kind == "HOT" and problems.get(key) == UNFINISHED})
    told, found = reply_words(records), defaultdict(list)
    for row, _ in records:
        found[record_cell(row)].append(build_summary.as_csv_row(row))
    failures = dashboard_job.campaign_notes(str(directory)).get("failures", [])
    starts = AppleStarts(manifest, found, failures=failures)
    arms = {key: with_check(with_replies(starts.arm(key, ran), key, told), key, flagged) for key, ran in found.items()}
    arms = {key: arm for task in {key[2] for key in arms} for key, (_, arm) in render_leaderboard.settled(
        records[0][0]["platform"], task, {key: (key[0], arm) for key, arm in arms.items() if key[2] == task}).items()}
    ended = {tuple(line.split()[1:4]) for line in failures}
    local, reasons = doubts(records, arms)
    replies = failed_replies([*records, *standing], local) & set(requested_cells(manifest))
    checks = compare_screen.checked(
        rows, arms, problems, {row.key: speed[0] for row in rows if (speed := read_speed(directory, row))},
        {row.key for row in rows if row.cell in ended}, flagged,
        check_runs=starts.legacy, text_failed=replies)
    said = [compare_screen.doubt_lines(key, [word for word in words if word != GARBLED_REPLY], names.get(key[:2]))
            for key, words in local.items() if key not in problems]
    checks = checks._replace(wrong=[*checks.wrong, *(line for false, _ in said for line in false), *starts.missing],
                             notes=[*checks.notes, *(line for _, moved in said for line in moved)])
    if failures and not starts.legacy and not starts.missing:
        checks = checks._replace(wrong=[*checks.wrong, *[f"Failed start: {line.removeprefix('FAIL ')}." for line in failures]])
    return MacReport(checks._replace(text_failed=text_failure_lines(replies, names)), records, arms, told, flagged, reasons, starts, replies)


def flagged_cells(directory, manifest):
    """{key: (the kind, the words)} of what the runner's check found in a Mac's measurement and in its repeat too (cell_gate.py)."""
    import dashboard_job
    arms = {(file["runtime"], file["model_id"]): run_mac_matrix.identity_of(file) for file in manifest["files"]}
    found = filter(None, map(compare_screen.FLAGGED.match, dashboard_job.campaign_notes(str(directory)).get("flagged", [])))
    prompt = lambda line: ("native-prompt=text",) if "native-prompt=text" in line.string.split() else ()
    return {cell_key(arms.get((line[1], line[2]), (line[1], line[2])), line[3], prompt(line)): (line[4], compare_screen.trouble(line[4], line[5], 4))
            for line in found}


def first_token_timed(row, record, a_pass=False):
    """The row with its first token on the clock that the orders read: the measured first step of the pass, for the check from pass to
    pass, or the same estimate from the stored runs as in the order of prompt speeds. A row for a whole launch keeps its own number."""
    if row and row.get("ttft_ms") and (a_pass or not (record.get("conditions") or {}).get("launchPasses")):
        row.update(prompt_clock.first_token_columns(build_summary.as_csv_row(row), render_leaderboard._first_steps))
    return row


def read_row(source, record, key, screens, directory):
    """build_summary.device_row with the place of the record, also of one outside this checkout: an order asks some things of the stored
    reply itself, and opens the record again (render_leaderboard._raw_file). None = a record without a measurement."""
    row = first_token_timed(build_summary.device_row(source, record, screens, raw_dirs=[str(directory.parent)]), record)
    return row and dict(row, source=os.path.abspath(source), source_record=key)


def stored_rows(directory, *, first_launches=True):
    """The campaign's measurements, with the flags that need all the launches of a row. A launch with its passes inside it has a row
    for each of them, as in the summary: only so an order sees that a side slowed down from pass to pass."""
    return [(dict(first_token_timed(each, record, a_pass=True), source=os.path.abspath(path)), record)
            for path, record, row in build_summary.measurement_rows(directory, raw_dirs=[str(directory.parent)],
                                                                   first_launches=first_launches)
            for each in build_summary.launch_pass_rows(row, path, record)]


def read_speed(directory, row):
    """(runs, prefill, decode) of one measurement of the plan, from the final attempt so far.
    None without a record. On Linux a measurement is one start of an engine (compare_starts.py)."""
    rows = {}
    for source, record, key in run_mac_matrix.campaign_records(directory):
        how = record.get("conditions") or {}
        if cell_key((record.get("runtime"), (record.get("model") or {}).get("id")), record.get("task"), bench_common.prompt_of_record(record)) != row.key:
            continue
        if row.start is not None and "start" not in how:
            if not re.search(rf"_start{row.start}(?:_|[.])", Path(source).name):
                continue
        elif row.start is not None and (how.get("start"), how.get("repeated")) != (row.start, row.again):
            continue
        if found := read_row(source, record, key, {}, directory):
            rows[how["run"] if row.start and "start" in how else len(rows) + 1] = build_summary.as_csv_row(found)
    if not rows:
        return None
    if row.start:
        found = compare_starts.start_row(rows)
        return len(rows), *(found and float(found[name]) for name in ("prefill_tps", "decode_tps"))
    rows = list(rows.values())
    arm = warm_arm(rows)
    return len(rows), arm["prefill"], arm["warm"]


def warm_arm(rows):
    """arm_row's aggregate with the prefill speed and its spread of the warm runs alone, or without one."""
    arm = dict(render_leaderboard.arm_row(rows), own_run=True)
    if arm["prefill_regime"] == "warm":
        return arm
    prefill = dict(prefill=None, prefill_spread=0.0)
    if not arm["prefill_regime"] and arm["warm_n"] and rows[0]["platform"] not in render_leaderboard.REGIME:
        # arm_row pools prefill over both regimes on a platform REGIME does not name (Linux CPU);
        # the warm prefill is arm_row's over the warm runs alone, as REGIME "warm" would select.
        warm = render_leaderboard.arm_row([r for r in rows if r["cold_run"] == "False"])
        prefill = {key: warm[key] for key in prefill}
    return {**arm, **prefill}


def reply_words(rows):
    """{(runtime, model): words} of the files whose replies to the long text repeat themselves or are off the question
    (run_flags.told_words), plus open questions by cell (record_cell) for long benchmarks."""
    texts, long = defaultdict(list), defaultdict(list)
    for row, _ in rows:
        if ((row["task"] or "").startswith(TEXT_TASKS) and not (row["text_check"] or "").startswith("FAIL")
                and run_flags.BEGAN_HOT not in run_flags.row_flags(row)):
            texts[row["runtime"], row["model_id"]].append(row)
        elif render_leaderboard.long_answer([row], {}):
            long[record_cell(row)].append(build_summary.as_csv_row(row))
    told = {file: words for file, runs in texts.items() if (words := run_flags.told_words(runs))}
    if long:
        answers = render_leaderboard.long_answers([*(build_summary.as_csv_row(row) for row, _ in rows), *render_leaderboard.load("device-runs.csv")])
        told.update({cell: render_leaderboard.long_answer(runs, answers)["open"] for cell, runs in long.items()})
    return told


def with_replies(arm, cell, words, starts=False):
    """A benchmark number has no reply of its own: the words of its file's replies stand beside it, so it is in no order either. starts:
    the arm is over one number for each start, so the words of its text count starts, and those of the file every run."""
    if cell in words:
        arm = dict(arm, open=words[cell])
    if cell[2].startswith(TEXT_TASKS) and not starts or cell[:2] not in words:
        return arm
    return dict(arm, warm_told=words[cell[:2]], cold_told=words[cell[:2]])


def with_check(arm, cell, flagged):
    """A number with what the runner's check found in the repeat too and its own runs do not show (compare_screen.rough_speeds)."""
    kind, why = flagged.get(cell, ("", ""))
    return dict(arm, unsteady=why) if kind in ("HOT", "COLLAPSE", "LEVEL") else arm


def told_apart(pair, told, every):
    """(cell, words) of the first of `pair` whose file is in told (reply_words): why the two are in no order. None where neither is,
    and where one reason stands beside every number of the table (`every`, its cells): the model does it, and the order stands."""
    if len(said := {run_flags.reason_words(told.get(cell[:2], "")) for cell in every}) == 1 and said < set(run_flags.SAID.values()):
        return None
    return next(((cell, told[cell[:2]]) for cell in pair if cell[:2] in told), None)


def prefill_ratio(left, right, names=()):
    """The prefill part of a ratio line for two (runtime, arm): none when the runs of either do not agree. names: of the two, where the
    engines' own do not tell them apart."""
    names = names or [compare_screen.NAMES.get(runtime, runtime) for runtime, _ in (left, right)]
    apart = [f"{name}'s are {arm['prefill_spread']:.1f} % apart" for name, (_, arm) in zip(names, (left, right))
             if arm["prefill_spread"] > render_leaderboard.SPREAD_FLAG]
    if apart:
        return f"no prefill ratio (of the prefill speeds, {' and '.join(apart)})"
    prefill, other = left[1]["prefill"], right[1]["prefill"]
    return f"prefill {number(prefill / other if prefill is not None and other else None)}x"


def ratio(mine, other, metric, one, another, passes="runs", regime="warm"):
    """One number of a ratio line. It is as rough as the rougher of the two speeds, and marked like one."""
    rough = any(metric in compare_screen.rough_speeds(arm, passes, regime) for _, arm in (one, another))
    return f"{number(mine / other if mine is not None and other else None)}x{' (rough)' if rough else ''}"


def speed_problems(manifest, records):
    """{requested cell without a number: why, in a reader's words}. The cells are unmeasured_cells' own."""
    requested = requested_cells(manifest)
    ran = {record_cell(row) for row, _ in records}
    refused = refused_cells(requested, records)
    problems = {}
    for cell in unmeasured_cells(manifest, records):
        if refused.get(cell) == TEXT_FAILED:
            continue
        if cell not in ran:
            why = UNFINISHED
        elif cell in refused:
            ended = {flag for row, _ in records if record_cell(row) == cell for flag in render_leaderboard.run_ended_flags(row)}
            why = ("the system's Low Power Mode was on" if refused[cell].startswith("no number: every run") and ended == {"low-power-mode"} else
                   "the engine ran another number of tokens than the benchmark asks for"
                   if refused[cell].startswith("no number: ran") else "its answers to the long text were not checked")
        else:
            why = compare_screen.NOT_COUNTED
        problems[cell] = why
    return problems


def queue_tool():
    """This machine's timing queue, kept outside the repository (BENCH_QUIET_TOOLS, or "quiet_tools" in the untracked
    ops/local-paths.json), or None."""
    import dashboard_job
    directory = dashboard_job.quiet_tools_dir()
    tool = Path(directory).expanduser() / "band_queue.py" if directory else None
    return tool if tool and tool.is_file() else None


def queue_command(queue, body, label, hold, released=True):
    lane = os.environ.get("WEEKLY_MAC_QUEUE_LANE", "m4max")
    return [sys.executable, str(queue), "add", "--lane", lane, "--kind", "bench",
            "--label", label, "--hold-max", str(hold), "--mem-need", "24",
            # The note names who queued the entry: COMPARE_OWNER.
            "--note", f"{os.environ.get('COMPARE_OWNER') or 'compare.py (owner not named: set COMPARE_OWNER)'}"
                      f": same-bits comparison {label}",
            # The queue wants a purpose for each entry.
            "--part", f"lineup:same-bits comparison of one model across runtimes ({label})",
            # Arms from the model list are released builds and public files; a --file override is not.
            *(["--released-only", "every arm runs the pinned released engine on a public model-list file"]
              if released else []),
            "--cwd", str(ROOT), "--form", "Model conversion comparison, Mac GPU, prefill 1024, "
            "decode 256, context 2048, 4 runs per arm and task",
            # The queue numbers an entry only with a dry check: the body itself with the runner's --dry-run.
            # band_queue reads a leading `env NAME=VALUE` as the check switch, so the body follows it whole.
            "--dry-check", shlex.join(["env", "COMPARE_DRY_CHECK=1", *body, "--dry-run"]), "--", *body]


def submit_queue(command):
    """The host timing queue prints the new job ID."""
    if sys.platform != "darwin":
        raise ValueError("the Mac queue can only be submitted on macOS; use --dry-run here")
    return subprocess.check_output(command, text=True, cwd=ROOT).strip()


def link_file(source, target):
    """A staged model file is a link to the bytes behind the snapshot's own symlinks, never a copy: a hard link, or a
    symbolic link when the two lie on different volumes. LiteRT-LM, llama.cpp and MLX all load through either."""
    source = Path(source).resolve(strict=True)
    try:
        os.link(source, target)
    except OSError:
        os.symlink(source, target)
    return target


def stage_local(file, root):
    path = Path(file["local"])
    dest = root / file["runtime"] / file["repo"].replace("/", "__")
    if path.is_dir():
        shutil.copytree(path, dest, copy_function=link_file)
    else:
        dest.mkdir(parents=True)
        for name in file["parts"]:
            link_file(path.parent / name, dest / name)
    # Verify the staged artifact, since the caller may still be converting it.
    staged = dest / file["file"] if file["file"] else dest
    bits = model_bits.read_model(str(staged))
    if any(bits[k] != file["bits"][k] for k in ("format", "groups", "bpw", "tied_head")):
        raise ValueError(f"{path}: bits changed while staging")
    if answer_check.content_key(staged) != file["sha256"]:
        raise ValueError(f"{path}: content changed while staging")


def hub_cache():
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache/huggingface").expanduser()
    return Path(os.environ.get("HF_HUB_CACHE") or home / "hub").expanduser().resolve()


def mlx_types():
    """Read the pinned Swift model factory registries, or the checked-in type list."""
    scripts_root = Path(__file__).resolve().parents[1]
    fallback = json.loads(model_files.MLX_TYPES.read_text())
    lock = json.loads((scripts_root / "environment.lock.json").read_text())
    revision = lock["arms"]["mlx-swift-lm"]["mac"]["revision"]
    derived = Path(os.environ.get("DD_MAC") or ROOT / ".build/dd-mac")
    for checkout in (ROOT / "ios/BenchmarkApp/Vendored/mlx-swift-lm",
                     ROOT / "ios/BenchmarkApp/.build/checkouts/mlx-swift-lm",
                     derived / "SourcePackages/checkouts/mlx-swift-lm"):
        factories = [checkout / name for name in fallback["sources"]]
        if all(path.is_file() for path in factories):
            if (checkout / ".git").exists():
                head = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                                      capture_output=True, text=True, check=False)
                if head.returncode != 0 or head.stdout.strip() != revision:
                    continue
            else:
                # Vendored exports can carry the source revision without Git metadata.
                witness = checkout / "REVISION"
                try:
                    vendored_revision = witness.read_text().strip()
                except OSError:
                    continue
                if vendored_revision != revision:
                    continue
            types = set()
            for path in factories:
                source = path.read_text()
                # Match literal model-type keys regardless of the factory expression,
                # including aliases assigned through a dictionary subscript.
                types.update(re.findall(r'"([a-z0-9][\w.-]*)"\s*:', source))
                types.update(re.findall(r'\[\s*"([a-z0-9][\w.-]*)"\s*\]\s*=', source))
            if types:
                if fallback["revision"] == revision:
                    types.update(fallback["model_types"])
                return types
    if fallback["revision"] != revision:
        raise ValueError(f"MLX Swift model type list needs updating for {revision}")
    return set(fallback["model_types"])


def gated_file(model, runtime):
    """A file of this runtime that the Hugging Face Hub shows only after a sign-in, or None."""
    return next((entry["ref"] for entry in model.get("unread", [])
                 if entry["runtime"] == runtime and re.search(r"HTTP Error 40[13]\b", entry.get("error", ""))), None)


def behind_a_sign_in(model, runtime):
    """What to do about a gated_file, or None."""
    ref = gated_file(model, runtime)
    if not ref:
        return None
    org, name, *file = ref.split("/")
    repo, file = f"{org}/{name}", "/".join(file)
    return (f"{ref} can be read only after a sign-in, so its bits are not known. Accept its licence on "
            f"https://huggingface.co/{repo}, get it with `hf auth login` and `hf download {f'{repo} {file}'.strip()}`, "
            f"then add --file {runtime}=PATH")


def left_out(model, target_set, files):
    """[(runtime, why)] of the runtimes that have no file in this comparison."""
    slots = model["sets"].get(target_set, {})
    return [(runtime, behind_a_sign_in(model, runtime)
             or (slots[runtime].get("missing") if isinstance(slots.get(runtime), dict) else None)
             or model_files.OTHER_BITS)
            for runtime in model_files.RUNTIMES if runtime not in {file["runtime"] for file in files}]


def engine_versions(files=()):
    """The versions the Mac program names, {} without one, and those of ExecuTorch and Core AI for their files."""
    try:
        program = mac_program.find(ROOT)
    except ValueError:  # $YS_BIN names no file: the run itself says so
        program = None
    return {**(mac_program.versions(program.pins) if program else {}),
            **compare_extra.versions(files, program.pins if program else None)}


def slower_forms(files, versions, platform, device="", tasks=None):
    """A sentence for each file that this comparison runs in another form than the fastest public one that is known for its runtime
    here (methodology/fastest-forms.tsv): another build or another file. versions: {runtime: version}; nothing is said of a runtime
    without one. device: its name on the pages, for a line of the table that holds for one device only."""
    out = []
    for file in files:
        arm, version = file.get("arm") or run_mac_matrix.arm_of(file["runtime"], file.get("backend")), versions.get(file["runtime"])
        if not version:
            continue
        row = {"place": (platform, render_leaderboard.place(platform, arm), fastest_forms.engine(arm)), "platform": platform, "runtime": arm,
               "shown": device, "model": logical_model(file["model_id"]).split(" (")[0], "model_id": file["model_id"], "model_file": file.get("file") or "",
               "engine_version": version, "day": datetime.date.today().isoformat()}
        found = {}      # of the texts of one comparison a form gets one sentence, with what was measured for this model before an estimate
        if file.get("sdpa"):
            row["harness_stamp"] = "mlx-sdpa-d512-min-kl-1000000"
        for form in filter(None, (fastest_forms.known(dict(row, task=task), fastest_forms.table(local=True)) for task in tasks or TASKS)):
            gains = found[form.line["id"]].gains if form.line["id"] in found else {}
            best = {m: max((g[m] for g in (gains, form.gains) if m in g), key=lambda v: (v is not None, not isinstance(v, fastest_forms.Estimate), v or 0))
                    for m in {**gains, **form.gains}}
            found[form.line["id"]] = form._replace(gains=best)
        out += [fastest_forms.sentence(form, render_leaderboard.runtime_name(arm), f"this comparison runs {version} and the listed file") for form in found.values()]
    return list(dict.fromkeys(out))


def slower_phone_forms(device, platform, rows):
    """slower_forms for the rows [(list row, file)] of a phone's sitting. A row runs the build that it names, else the pinned one."""
    if not fastest_forms.table(local=True):
        return []
    read = lambda *parts: json.loads(Path(fastest_forms.ROOT, *parts).read_text())      # of the checkout whose table is read
    pins, lock, schedule = read("android", "engine-pins.json"), read("environment.lock.json"), read("ops", "dashboard-v1", "schedule.json")
    out, tasks = [], {}
    for row, file in rows:
        _, runtime, model_id, task, opts = validate_cells.parse_line(row)
        arm = render_dashboard.arm_of(platform, runtime, opts)
        version = opts.get("engine-build") or fastest_forms.pinned(platform, runtime, pins, lock, {}, {})
        tasks.setdefault((runtime, arm, model_id, opts.get("file") or file.get("file"), version), []).append(task)
    for (runtime, arm, model_id, file, version), here in tasks.items():
        out += slower_forms([{"runtime": runtime, "arm": arm, "model_id": model_id, "file": file}], {runtime: version}, platform,
                            (schedule["devices"].get(device) or {}).get("display", ""), here)
    return list(dict.fromkeys(out))


def print_slower_forms(platform, task, arms):
    """Under a table: what the numbers of a runtime were not measured in. arms: {what the line is called: (arm, arm_row result)}."""
    for line in dict.fromkeys(fastest_forms.sentence(form, render_leaderboard.runtime_name(runtime), "it was not measured here") for runtime, arm in arms.values()
                              if (form := render_leaderboard.faster_form(platform, task, runtime, arm))):
        print(line)


def unsupported_mlx(files, args):
    """Check the actual config at the selected revision, before staging or queueing."""
    dropped = []
    for file in files:
        if file["runtime"] != "mlx-swift":
            continue
        directory = Path(file["local"]) if "local" in file else published_source(file)
        if directory is None or ("local" in file and not verified_source(file, directory)):
            # Missing inputs are handled by the completeness preflight. A dry run
            # can still show the prospective cells without downloading anything.
            if args.dry_run:
                print(f"mlx-swift: model type check pending (unverified {directory or snapshot(file)})")
            continue
        config = json.loads((directory / "config.json").read_text())
        model_type = config.get("model_type") if isinstance(config, dict) else None
        if not model_files.mlx_runs(model_type, mlx_types()):
            reason = f"unsupported model type: {model_type!r} (pinned mlx-swift-lm)"
            dropped.append({"runtime": file["runtime"], "ref": file["ref"], "reason": reason})
            print(f"Dropped mlx-swift {file['ref']}: {reason}")
    return dropped


def other_contexts(files):
    """The listed Core AI files that are here and do not fit the context length that the command gives every runtime, as
    unsupported_mlx names its own. (compare_extra.select has refused such a --file.)"""
    dropped = []
    for file in files:
        if file["runtime"] == "core-ai" and "local" not in file and (source := published_source(file)):
            if why := compare_extra.other_context(source / file["file"]):
                dropped.append({"runtime": file["runtime"], "ref": file["ref"], "reason": why})
                print(f"Dropped {file['runtime']} {file['ref']}: {why}")
    return dropped


def hub_repo(file):
    # The MLX loader opens the catalog ID, while file-based runtimes use hfRepoId.
    repo = file["model_id"] if file["runtime"] == "mlx-swift" else file["repo"]
    return hub_cache() / ("models--" + repo.replace("/", "--"))


def snapshot(file):
    return hub_repo(file) / "snapshots" / file["revision"]


def model_directory(file):
    root = Path(os.environ.get("BENCH_MODELS_DIR") or Path.home() / "Documents/models").expanduser()
    return run_mac_matrix.artifact_directory(root, file)


def present(path):
    return path.is_file() and path.stat().st_size > 0


def mlx_complete(directory, tokenizer=True, *, raise_io=False):
    """Check the config and indexed shards, and the tokenizer when required."""
    try:
        if not present(directory / "config.json"):
            return False
        if tokenizer and not (present(directory / "tokenizer_config.json")
                              and (present(directory / "tokenizer.json") or present(directory / "tokenizer.model")
                                   or all(present(directory / name) for name in ("vocab.json", "merges.txt")))):
            return False
        names = [p.name for p in directory.iterdir()]
        shards = model_bits.mlx_shards(names)
        if not all(present(directory / name) for name in shards):
            return False
        for index in directory.glob("*.safetensors.index.json"):
            weights = json.loads(index.read_text())["weight_map"]
            if not isinstance(weights, dict) or not weights:
                return False
            if any(not isinstance(name, str) or name not in shards for name in weights.values()):
                return False
        return all(present(directory / name) for name in model_bits.MLX_SIDE_FILES if name in names)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if raise_io and isinstance(exc, OSError):
            raise
        return False


def verified_source(file, directory, *, raise_io=False):
    try:
        if file["runtime"] in model_files.EXTRA_RUNTIMES:
            return compare_extra.verified(file, directory)
        complete = (all(present(directory / name) for name in model_list.shards(file))
                    if file["file"] else mlx_complete(directory, tokenizer="where" not in file, raise_io=raise_io))
        return complete and answer_check.content_key(directory / file["file"]) == file["sha256"]
    except (OSError, ValueError) as exc:
        if raise_io and isinstance(exc, OSError):
            raise
        return False


def named_content(file, directory):
    """The content key of a snapshot folder as far as the names of its blobs tell it (small files are read), None when
    one of them does not."""
    if not file["file"]:
        return measured_files.folder_key(directory)
    try:
        shas = {Path(name).name: measured_files.blob_sha256(directory / name)
                or (answer_check.sha256(directory / name) if (directory / name).stat().st_size <= measured_files.SMALL
                    else None) for name in model_list.shards(file)}
    except (OSError, ValueError):
        return None
    return model_bits.content_key(shas) if shas and all(shas.values()) else None


def cached_sources(file):
    """The repo's snapshot folders that can hold the selected content: the pinned revision's first, then those whose
    blobs are named as this content. A later commit that did not touch the file is another folder with the same bytes."""
    pinned = snapshot(file)
    yield pinned
    if file.get("form_note"):
        yield Path.home() / ".cache/edge-llm-bench/new-mac/hub" / pinned.relative_to(hub_cache())
    for directory in measured_files.snapshots((file["model_id"] if file["runtime"] == "mlx-swift" else file["repo"]),
                                              str(hub_cache())):
        if Path(directory) != pinned and named_content(file, Path(directory)) == file["sha256"]:
            yield Path(directory)


def published_source(file):
    # The comparison home supplies its own main ref for a detached MLX revision.
    ordinary = [] if file["runtime"] == "mlx-swift" else [model_directory(file)]
    return next((directory for directory in (*ordinary, *cached_sources(file))
                 if verified_source(file, directory)), None)


def source_of(file):
    """The directory the model file lies in, or None while it is not here."""
    if "local" in file:
        path = Path(file["local"])
        return path if path.is_dir() else path.parent
    return Path(file["source_directory"]) if "source_directory" in file else published_source(file)


def stage_published(file, root):
    """Stage verified local inputs only; no Hub requests in the queue path."""
    source = Path(file["source_directory"]) if "source_directory" in file else published_source(file)
    if source is None or not verified_source(file, source):
        raise ValueError(f"{file['ref']}: local model missing or incomplete; run compare --fetch")
    dest = run_mac_matrix.artifact_directory(root, file)
    if file["file"]:
        for name in model_list.shards(file):
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)    # two files of one repository lie side by side
            link_file(source / name, target)
    else:
        shutil.copytree(source, dest, copy_function=link_file)


def download(ref, repo, revision, dest, choose):
    """The files of a Hub revision that `choose` names, where they are not whole in dest."""
    found, available = model_bits.hub_files(repo, revision)
    if found != revision:
        raise ValueError(f"{ref}: selected revision changed")
    names = choose(available)
    # Inspect the metadata so partial downloads are replaced, not trusted.
    missing = []
    for name in names:
        path = dest / name
        size = available[name]["size"]
        digest = available[name].get("sha256")
        if (not present(path) or (size is not None and path.stat().st_size != size)
                or (digest and answer_check.sha256(path) != digest)):
            missing.append(name)
    # If every size matches but the content key differs, refresh the files.
    for name in missing or names:
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        url = f"{model_bits.HUB}/{repo}/resolve/{revision}/{quote(name)}"
        with model_bits.open_hub(url) as source, atomic_write(path, "wb") as target:
            shutil.copyfileobj(source, target)
            size = available[name]["size"]
            if size is not None and target.tell() != size:
                raise ValueError(f"{ref}: incomplete download of {name}")


def fetch_tokenizer(file):
    """The tokenizer and chat template an ExecuTorch file was exported with, from its checkpoint's repo."""
    repo, revision, folder = compare_extra.tokenizer_source(file, source_of(file), hub_cache())
    download(file["ref"], repo, revision, folder,
             lambda available: [name for name in compare_extra.PROMPT_FILES if name in available])


def fetch_published(file):
    """Populate a revision-addressed snapshot without changing ordinary model selection."""
    if "local" in file:  # only an ExecuTorch file of one's own needs more than itself
        return fetch_tokenizer(file)
    dest = snapshot(file)
    if not verified_source(file, dest):
        # Reuse a complete ordinary MLX directory if the repo cache was lost.
        local = model_directory(file)
        if not file["file"] and verified_source(file, local):
            dest.mkdir(parents=True, exist_ok=True)
            names = model_bits.mlx_shards([p.name for p in local.iterdir()])
            names += [name for name in model_bits.MLX_SIDE_FILES if present(local / name)]
            for name in names:
                # Replace a dangling snapshot link without writing through it into blobs/.
                with (local / name).open("rb") as source, atomic_write(dest / name, "wb") as target:
                    shutil.copyfileobj(source, target)
        else:
            download(file["ref"], file["repo"], file["revision"], dest, lambda available:
                     compare_extra.published_names(file, available) if file["runtime"] in model_files.EXTRA_RUNTIMES else
                     model_list.shards(file) if file["file"] else
                     model_bits.mlx_shards(available) + [n for n in model_bits.MLX_SIDE_FILES if n in available])
    if not verified_source(file, dest):
        raise ValueError(f"{file['ref']}: fetched model is incomplete or does not match selected content")
    if file["runtime"] == "executorch":
        fetch_tokenizer(file)


def anchor_file(selected):
    """Resolve the same anchor that make_cells adds to every sitting."""
    _, runtime, repo, *_ = model_list.MAC_ANCHOR.split()
    if any(f["runtime"] == runtime and f["model_id"] == repo for f in selected):
        return None
    anchor = next((f for model in model_list.load()["models"] for f in model["files"]
                   if f["runtime"] == runtime and f["repo"] == repo and not f["file"]), None)
    if anchor is None:
        raise ValueError(f"the model list has no pinned session anchor {repo}")
    return {**anchor, "model_id": repo, "ref": model_list.ref_of(anchor)}


def complete(file):
    source = source_of(file)
    return source is not None and (file["runtime"] != "executorch"
                                   or compare_extra.tokenizer_ready(file, source, hub_cache()))


def missing_models(files, anchor):
    required = files + ([anchor] if anchor else [])
    return [file for file in required if not complete(file)]


def fetch_command(args):
    command = [sys.executable, str(ROOT / "scripts/compare.py"), args.model,
               "--set", args.set, "--device", args.device, "--fetch"]
    if args.private:
        command.append("--private")
    if getattr(args, "default_forms", False):
        command.append("--default-forms")
    for override in args.file:
        command.extend(["--file", override])
    return shlex.join(command)


def bench_command(args, *mode):
    """This comparison as a person types it."""
    return shlex.join(["./bench", "compare", args.model, "--set", args.set,
                       *(["--device", args.device] if args.device != this_computer() else []),
                       *(["--private"] if args.private else []), *(["--now"] if args.now else []),
                       *(["--default-forms"] if getattr(args, "default_forms", False) else []),
                       *(["--quick"] if args.quick else []), *(word for file in args.file for word in ("--file", file)), *mode])


def only_tokenizer(file):
    """Whether an ExecuTorch file is here and just the tokenizer it was exported with is not."""
    return file.get("runtime") == "executorch" and source_of(file) is not None


def lacking(missing, programs=()):
    """"2 model files (772 MB) and 2 programs (56 MB)": what a comparison still has to download."""
    models = [file for file in missing if not only_tokenizer(file)]
    parts = [compare_screen.file_count(models)] if models else []
    if len(models) < len(missing):
        parts.append("the tokenizer for ExecuTorch")
    if programs:
        size = bench_setup.megabytes(sum(program["bytes"] for program in programs))
        parts.append(f"{len(programs)} program{'' if len(programs) == 1 else 's'} ({size})")
    return " and ".join(parts)


def not_here(missing, args, programs=()):
    words = lacking(missing, programs)
    return (f"{words[0].upper()}{words[1:]} {'is' if len(missing) + len(programs) == 1 else 'are'} not here yet. "
            f"Download first: {bench_command(args, '--fetch')}")


def fetch_missing(files, args, screen, anchor=None, again=None):
    """Download the model files that are not here. What stops a download is one line that says what to do; the files
    that are complete stay."""
    again = again or bench_command(args, "--fetch")
    missing = missing_models(files, anchor)
    chosen = [file["ref"] for file in files]
    if missing:
        screen.say(f"Downloading {lacking(missing)}.")
    for number, file in enumerate(missing, 1):
        size = f" ({bench_setup.megabytes(file['bytes'])})" if file.get("bytes") else ""
        if only_tokenizer(file):
            print(f"Fetching the tokenizer for {file['ref']}", flush=True)
            repo = compare_extra.tokenizer_source(file, source_of(file), hub_cache())[0]
            screen.say(f"{number} of {len(missing)}  The tokenizer of {repo}: ExecuTorch reads the text with it")
        else:
            print(f"Fetching {file['ref']}{size}", flush=True)
            screen.say(f"{number} of {len(missing)}  {compare_screen.name_of(file)}"
                       + (", and the tokenizer of its model" if file.get("runtime") == "executorch" else "")
                       + ("" if file["ref"] in chosen else
                          ": the small model that every comparison runs first, as a reference"))
        try:
            fetch_published(file)
        except (OSError, HTTPException) as exc:
            if getattr(exc, "errno", None) in bench_setup.FULL:
                raise ValueError(f"The disk is full: free some space, then run {again} again.") from exc
            raise ValueError(bench_setup.network_reason(exc, file["ref"], again)) from exc


@contextlib.contextmanager
def staging(root):
    """A new folder that becomes `root` in one rename when the block ends well, and is removed otherwise."""
    if root.exists() or root.is_symlink():
        raise FileExistsError(root)
    folder = Path(tempfile.mkdtemp(prefix=f".{root.name}-", dir=root.parent))
    try:
        yield folder
        folder.rename(root)
    except BaseException:
        run_mac_matrix.remove_staged(folder)
        raise


def stage_models(root, files):
    """Publish the complete, verified staging directory."""
    with staging(root) as folder:
        populate_models(folder, files)
    for file in files:
        file["capture_sha256"] = file["sha256"]


def populate_models(root, files):
    """Populate only campaign-owned models, including the CLI's default home layouts."""
    for file in files:
        if file["runtime"] in model_files.EXTRA_RUNTIMES:
            compare_extra.stage(file, source_of(file), run_mac_matrix.artifact_directory(root, file), link_file,
                                bit_label(file["bits"]))
        elif "local" in file:
            stage_local(file, root)
        else:
            stage_published(file, root)
        staged = run_mac_matrix.artifact_path(root, file)
        digest = answer_check.content_key(staged, file["runtime"])
        if digest != file["sha256"]:
            raise ValueError(f"{file['ref']}: staged artifact does not match selected content")

    # The binary's Foundation Documents lookup and HubClient's default cache
    # lookup both derive from its home directory. Only the child process gets
    # this home; the Python runner keeps the real home and raw/summary paths.
    (root / CACHES).mkdir()
    home = root / ".home"
    cache = home / ".cache/huggingface/hub"
    for file in files:
        if file["runtime"] != "mlx-swift":
            continue
        repo = cache / ("models--" + file["model_id"].replace("/", "--"))
        revision = run_mac_matrix.mlx_capture_revision(file)
        (repo / "refs").mkdir(parents=True)
        (repo / "refs/main").write_text(revision)
        (repo / "snapshots").mkdir()
        snapshot = repo / "snapshots" / revision
        snapshot.symlink_to(os.path.relpath(run_mac_matrix.artifact_path(root, file), snapshot.parent),
                            target_is_directory=True)
    make_model_home(home, root, cache)


def make_model_home(home, models, cache):
    documents = home / "Documents"
    documents.mkdir(parents=True)
    (documents / "models").symlink_to(os.path.relpath(models, documents), target_is_directory=True)
    for parent in (home / ".cache/huggingface", home / "Library/Caches/huggingface"):
        parent.mkdir(parents=True, exist_ok=True)
        hub = parent / "hub"
        if hub != cache:
            hub.symlink_to(os.path.relpath(cache, hub.parent), target_is_directory=True)
    # Keep existing runtime caches available through both home-relative cache
    # layouts. Hugging Face is the exception: it must see only pinned inputs.
    real_home = Path.home()
    real_xdg = Path(os.environ.get("XDG_CACHE_HOME") or real_home / ".cache").expanduser().absolute()
    for source, target in ((real_xdg, home / ".cache"),
                           (real_home / "Library/Caches", home / "Library/Caches")):
        if source.is_dir():
            for entry in source.iterdir():
                if entry.name.casefold() not in ("huggingface", "edge-llm-bench"):
                    (target / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    logs = real_home / "Library/Logs"
    if logs.is_dir():
        (home / "Library/Logs").symlink_to(logs.resolve(), target_is_directory=True)


def write_plan(plan, raw, campaign, cells, catalog, model, selected, target_set, private, dropped=(), rounds=compare_starts.STARTS):
    root = run_mac_matrix.comparison_root(campaign)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if private:
        plan.mkdir(mode=0o700)
        raw.mkdir(mode=0o700)
    (root / "summary").mkdir(mode=0o700)
    (plan / "compare.cells").write_text(cells)
    (plan / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n")
    anchor = anchor_file(selected)
    files = selected + ([anchor] if anchor else [])
    for file in files:
        if "local" not in file:
            source = published_source(file)
            if source is None:
                raise ValueError(f"{file['ref']}: local model missing or incomplete; run compare --fetch")
            file["source_directory"] = str(source.resolve())
        if file["runtime"] == "executorch":  # a queued run stages again under another Hub cache
            file["tokenizer_directory"] = str(compare_extra.tokenizer_source(file, source_of(file), hub_cache())[2])
    stage_models(plan / "models", files)
    try:
        campaign_dir = raw / campaign
        campaign_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        manifest = {"base": model["base"], "set": target_set, "thinking": model.get("thinking"), "files": selected,
                    "catalog_sha256": answer_check.sha256(plan / "catalog.json"), "anchor": anchor, "dropped": dropped, "starts": rounds}
        manifest["requested_cells"] = run_mac_matrix.validate_capture_manifest(manifest, [plan / "compare.cells"])
        (campaign_dir / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n")
    except BaseException:
        run_mac_matrix.remove_staged(plan / "models")
        raise


PHONE_PLATFORMS = ("android", "ios")


def size_line_path():
    """The Android phones' size line: a table of `<device><TAB><bytes>` lines, the largest model file each phone has
    run. BENCH_PHONE_SIZE_LINE, else "phone_size_line" in this machine's ops/local-paths.json (untracked)."""
    import dashboard_job
    path = os.environ.get("BENCH_PHONE_SIZE_LINE") or dashboard_job.local_path("phone_size_line")
    if not path:
        raise ValueError("no size line for the Android phones, nothing is queued: name the table of the largest model "
                         "file each phone has run (<device><TAB><bytes> lines) in BENCH_PHONE_SIZE_LINE or as "
                         "\"phone_size_line\" in ops/local-paths.json")
    return Path(path).expanduser()


def size_line(device):
    """The bytes of `device`'s size line, or None when the table has no readable line for it."""
    try:
        text = size_line_path().read_text(encoding="utf-8")
    except OSError:
        return None
    for row in text.splitlines():
        fields = row.split("\t")
        if len(fields) >= 2 and fields[0] == device and fields[1].isdecimal():
            return int(fields[1])
    return None


def device_rows(data, model, target_set, platform):
    """(the platform's session anchor row, [(row, file)], the list's reasons for no rows): the rows model_list writes for
    this model and set (scripts/model_list.py platform_rows, the tables' generator), each with the file it runs."""
    lines, used = model_list.platform_rows({**data, "models": [model]}, platform)
    anchor = next(line for line in model_list.table({**data, "models": []}, platform, True).splitlines()
                  if line.startswith(platform + " "))
    blocks = {f"# --- {model['name']} {s} ---": s for s in model_files.SETS}
    files = iter(used)  # one file per row of a set block, in the rows' order; followed-file rows take none
    current, rows, reasons = None, [], []
    for line in lines:
        if line.startswith("# --- "):
            current = blocks.get(line)
            if line.startswith((f"# --- {model['name']} {target_set}: ", f"# --- {model['name']}: no complete set")):
                reasons.append(line[len("# --- "):])
        elif current is not None and line.startswith(platform + " "):
            file = next(files)
            if current == target_set:
                rows.append((line, file))
    if next(files, None) is not None:
        raise ValueError(f"{model['base']}: the model list's {platform} rows and files do not line up")
    return anchor, rows, reasons


def tracked_catalog(device, platform, weekly):
    """The extra_catalog that the device's entry for the model's own table names (the weekly round's table or the
    on-change one; schedule.json parts, split or extra_cells), or None. The job gives an entry's catalog to that file
    only, so the sitting passes it on itself."""
    schedule = ROOT / "ops" / "dashboard-v1" / "schedule.json"
    if not schedule.is_file():
        return None
    dev = json.loads(schedule.read_text())["devices"].get(device, {})
    table = f"matrices/dashboard-tracked-{'' if weekly else 'onchange-'}v1-{platform}.cells"
    # The job's own lookup of a file's entry (dashboard_plan: normalised paths, rungs).
    entry = dashboard_plan.scheduled_entry(dev, table, str(ROOT))
    return entry.get("extra_catalog") or None if entry else None


def app_ids(catalog=None):
    """{runtime: ids} the iPhone app resolves: its compiled catalog (under None, by id alone), and per runtime one
    extra catalog (the app adds extra entries per runtime, from one file): the weekly entry's own when it names one,
    else the list's generated models/extra-catalog.json."""
    ids = defaultdict(set)
    ids[None] = set(model_list.compiled_ids().values())
    for path in ([ROOT / catalog] if catalog else [model_list.CATALOG]):
        if path.is_file():
            for runtime, entries in json.loads(path.read_text()).items():
                if not runtime.startswith("_"):
                    ids[runtime].update(entry["id"] for entry in entries)
    return ids


def screen_rows(data, rows, device, catalog=None):
    """(rows the device runs, [reason]): a row the list excludes on this device (exclude-on) is not run; on an
    Android phone a file above the phone's size line, and on the iPhone a model id the app cannot resolve for the
    row's runtime, is held with its reason before anything is queued."""
    platform = data["devices"][device]["platform"]
    line = size_line(device) if platform == "android" else None
    if platform == "android" and line is None:
        raise ValueError(f"{device}: no readable size line in {size_line_path()}; nothing is queued")
    ids = app_ids(catalog) if platform == "ios" else None
    kept, notes = [], []
    for row, file in rows:
        _, runtime, mid, *_ = row.split()
        options = dict(opt.split("=", 1) for opt in row.split()[4:] if "=" in opt)
        excluded = validate_cells.parse_exclude_on(options["exclude-on"]) if "exclude-on" in options else {}
        if device in excluded:
            notes.append(f"not run on {device} (model list: {excluded[device]}): {row}")
        elif line is not None and file["bytes"] > line:
            notes.append(f"held on {device}: {model_list.ref_of(file)} is {file['bytes']} bytes, above the phone's "
                         f"size line of {line} bytes (the largest file that passed there): {row}")
        elif ids is not None and mid not in ids[None] and mid not in ids[runtime]:
            notes.append(f"held on {device}: the app's catalogs (compiled, {catalog or model_list.CATALOG.name}) "
                         f"have no {runtime} id {mid}: {row}")
        elif why := compare_extra.phone_lacks(row, file, platform):
            notes.append(f"held on {device}: {why}: {row}")
        else:
            kept.append((row, file))
    return kept, notes


def phone_command(device, plan, suffix, catalog=None):
    """One ordinary dashboard-job sitting of the cells file: it takes the phone's hold, runs the session anchor and
    admission, then the rows; --comparison puts the plan's compare.json into each campaign folder before its first
    record, and the job refuses a folder that exists; --no-post leaves the commit to a person. The rows are the weekly tracked entry's
    rows, so the sitting carries that entry's catalog, if it names one."""
    return [*(["env", f"BENCH_EXTRA_CATALOG={catalog}"] if catalog else []),
            sys.executable, str(ROOT / "scripts" / "dashboard_job.py"), device,
            "--cells", str(plan / "compare.cells"), "--suffix", suffix,
            "--comparison", str(plan / "compare.json"), "--no-post"]


def submit_phone(command, plan):
    """Check the sitting with the job's own --dry-run, which ends here when the phone is busy or absent, then start
    it on its own; it logs to the plan folder."""
    rc = subprocess.run([*command, "--dry-run"], cwd=ROOT).returncode
    if rc:
        raise ValueError(f"the phone run did not start; the job's last lines say why (exit {rc})")
    with (plan / "sitting.log").open("ab") as log:
        return subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True).pid


FROM_A_MAC = "a phone is measured from a Mac, with the phone on its USB cable: type this line there. Here --dry-run shows the plan"


def phone_plan(screen, args, data, model, kept, notes):
    """The first lines: the model, the phone, each engine with its file, and what is left out."""
    label = data["devices"][args.device].get("label") or args.device
    screen.planned = True
    screen.say(f"{model['base']} with {compare_screen.SETS.get(args.set, args.set)}, on the phone {label}")
    engines = {}  # one line for each, also where it runs more than one task
    for row, file in kept:
        platform, runtime, _, _, *options = row.split()
        where = next((word[8:].upper() for word in options if word.startswith("backend=")), "CPU" if platform == "android" else "")
        engines[f"  {compare_screen.NAMES.get(runtime, runtime)}{where and f' on the {where}'}: {compare_screen.name_of(file)}"] = None
    for line in engines:
        screen.say(line)
    for note in notes:
        screen.say(f"  Left out: {note}")
    screen.say()


def on_a_mac():
    return sys.platform == "darwin"


def prepare_phone(args, data, model):
    if not on_a_mac() and not args.dry_run:
        raise ValueError(FROM_A_MAC)
    screen = compare_screen.Screen(args.verbose)
    with screen.planning():
        return plan_phone(args, data, model, screen)


def plan_phone(args, data, model, screen):
    device = data["devices"][args.device]
    platform = device["platform"]
    for given, why in ((args.file, "--file: a phone runs the files of the model list only"),
                       (args.private, "--private: the records of a phone go to results/raw"),
                       (args.fetch, "--fetch: a phone run downloads its files itself"),
                       (args.now, "--now: a phone run always starts at once")):
        if given:
            raise ValueError(why)
    anchor, rows, reasons = device_rows(data, model, args.set, platform)
    rows = [(native_prompt_row(row, getattr(args, "native_prompt", None)), file) for row, file in rows]
    print(f"Device: {args.device} ({platform}); the model list's {platform} rows of {model['name']} {args.set}: "
          f"{len(rows)}")
    for reason in reasons:
        print(f"  {reason}")
    if not rows:
        raise ValueError(f"{args.device}: the model list has no {args.set} files of {model['base']} for this phone")
    for row, file in rows:
        print(f"  {row}\n    file: {model_list.ref_of(file)} ({file['bytes']} bytes)")
    catalog = tracked_catalog(args.device, platform, bool(model.get("weekly_round")))
    kept, notes = screen_rows(data, rows, args.device, catalog)
    words = [next((note[:-len(row) - 2] for row, _ in rows if note.endswith(f": {row}")), note) for note in notes]
    phone_plan(screen, args, data, model, kept, words)
    if platform == "android":
        print(f"Size line {args.device}: {size_line(args.device)} bytes ({size_line_path()})")
    else:
        print(f"Size line {args.device}: the model list's {device['max_file_bytes']} bytes (its rows)")
    for note in notes:
        print(f"  {note}")
    for line in slower_phone_forms(args.device, platform, kept):
        print(f"  {line}")
        screen.say(f"  {line}")
    runtimes = {row.split()[1] for row, _ in kept}
    if len(runtimes) < 2:
        raise ValueError(f"{args.device}: {len(runtimes)} runtime left on this phone; at least two are needed for a comparison")
    rounds = 1 if args.quick else compare_starts.STARTS
    if platform == "ios":
        screen.say(f"Each file starts {rounds} times per task, in turns. Each start has four runs." if rounds > 1
                   else "Each file starts once per task, with four runs.")
    for line in no_winner.lines(no_winner.beforehand(platform, [file for _, file in kept], starts=rounds)):
        screen.say(line)
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
    suffix = f"compare-{slug}-{args.set}-{uuid.uuid4().hex[:8]}"
    plan = run_mac_matrix.comparison_root(f"{datetime.date.today()}-{suffix}-{args.device}")
    head = [f"# compare.py: {model['name']} ({model['base']}) {args.set} on {args.device}, one dashboard-job sitting.",
            "# The session anchor row and the model list's rows for this device.",
            *(f"# {note}" for note in notes)]
    payload = [row for row, _ in kept]
    if platform == "ios":
        payload = compare_starts.turn_rows(payload, rounds)
    cells = "\n".join([*head, "", anchor, *payload]) + "\n"
    command = phone_command(args.device, plan, suffix, catalog)
    print(f"Thinking: {model.get('thinking') if model.get('thinking') is not None else 'model default'}")
    print(f"Cells ({plan / 'compare.cells'}):\n{cells}", end="")
    print(f"Queue: {shlex.join(command)}")
    if args.dry_run:
        where = "" if on_a_mac() else " on the Mac that has the phone on its USB cable"
        said = f"Nothing was measured. To measure{where}: {bench_command(args)}"
        print(said)     # with --verbose this is the screen, else the log
        screen.say(said)
        return
    plan.mkdir(mode=0o700, parents=True, exist_ok=False)
    (plan / "compare.cells").write_text(cells)
    files = {model_list.ref_of(f): f for _, f in kept}
    requested = [[cell["arm"], cell["model_id"], cell["task"], *bench_common.prompt_key(cell["opts"])]
                 for cell in render_dashboard.load_cells(plan / "compare.cells") if not cell["anchor"]]
    manifest = {"base": model["base"], "set": args.set, "thinking": model.get("thinking"), "device": args.device,
                "platform": platform, "suffix": suffix, "catalog": catalog, "anchor": anchor,
                "rows": payload, "requested_cells": list(dict.fromkeys(map(tuple, requested))),
                **({"starts": rounds} if platform == "ios" else {}),
                "not_run": notes, "files": [{key: f[key] for key in ("runtime", "repo", "file", "revision", "sha256",
                                                                       "bytes")} for f in files.values()]}
    (plan / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n")
    with contextlib.redirect_stdout(screen.out):  # the checks before the start speak for themselves
        process = submit_phone(command, plan)
    folder = f"results/raw/<date>-dashboard-v1-{args.device}-{suffix}"
    print(f"The measurement runs in the background: process {process}, log {plan / 'sitting.log'}\n"
          f"The report, when it has ended: ./bench compare --report {folder}-{platform}\n"
          f"If it had to start again, the folder ends with -r2-{platform}.", file=screen.out)


def prepare(args):
    """Plan the comparison, then fetch, queue or run it -> the exit code (None: 0)."""
    if args.minutes and args.device != "windows":
        raise ValueError(f"--minutes is for a Windows PC, and this comparison runs on {args.device}")
    if args.threads is not None and args.device != "windows":
        raise ValueError(f"--threads is for a Windows PC, and this comparison runs on {args.device}")
    if args.device == "linux-cpu":
        import run_linux_cpu  # imports this module; the Linux arm plans and runs its own cells
        return run_linux_cpu.prepare(args)
    if args.device == "windows":
        import run_windows_pc  # the same for the Windows PC this runs on
        return run_windows_pc.prepare(args)
    devices = model_list.load()["devices"]
    device = devices.get(args.device)
    if not device or device["platform"] not in ("mac", *PHONE_PLATFORMS):
        raise ValueError(f'unknown --device "{args.device}": leave it out for this computer, or use one of linux-cpu, '
                         f"{', '.join(devices)}")
    data, model, known = resolve_model(args.model, args.file)
    if args.quick and device["platform"] == "android":
        raise ValueError("--quick is not available on Android")
    if device["platform"] in PHONE_PLATFORMS:
        return prepare_phone(args, data, model)
    queue = None if args.now else queue_tool()
    # With a queue the console is read by the tools around it: it stays the planner's own.
    screen = compare_screen.Screen(verbose=bool(queue) or args.verbose)
    with screen.planning():
        local = overrides(args.file, args.set, model_files.RUNTIMES + model_files.EXTRA_RUNTIMES)
        files = select_files(model, known, args.set, local, device["platform"])
        ident = bench_setup.output(["sysctl", "-n", "hw.model"]) if on_a_mac() else ""
        shown = render_leaderboard._shown_devices().get(ident, render_leaderboard.device_name(ident))
        if not getattr(args, "default_forms", False):
            local_forms(files, model, known, shown)
        extra, not_extra = compare_extra.select(model, known, args.set, local, files, size_limit(device, queue))
        files += extra
        for file in files:
            if file.get("name") and file["runtime"] == "litert-lm":
                file["fixed_context"] = litertlm_context.fixed(file["local"])
        for file in files:
            print(f"{file['runtime']}: {file['ref']} ({file['set']}; {bit_label(file['bits'])})")
        if len(files) < 2:
            raise too_few(model, args.set, model_files.RUNTIMES, device["platform"])
        if not queue and sys.platform == "darwin":
            require_memory(files)
        slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
        label = f"compare-{slug}-{args.set}"
        campaign = f"{datetime.date.today()}-{label}-{uuid.uuid4().hex[:8]}-mac"
        # A run in the foreground holds the timing lock from the first check that reads whole model files to the report.
        direct = not queue and not args.dry_run and not args.fetch and sys.platform == "darwin"
        with timing_window(args.device, label) if direct else contextlib.nullcontext():
            return prepare_mac(args, data, device, model, known, files, not_extra, queue, label, campaign, screen, shown)


def prepare_mac(args, data, device, model, known, files, not_extra, queue, label, campaign, screen, shown):
    plan, raw, summary = locations(campaign, args.private)
    rounds = 1 if args.quick else compare_starts.STARTS
    cells, catalog = make_cells(model, files, campaign, rounds, getattr(args, "native_prompt", None))
    absent = left_out(model, args.set, files) + not_extra
    nobody = functools.partial(no_winner_lines, args, model, known, "mac", model_files.RUNTIMES, program=mac_benchmark(), starts=rounds)
    if args.fetch:
        versions = engine_versions(files)
        screen.plan(model, args.set, files, absent, versions, no_winner=nobody(files), forms=form_notes(files) + slower_forms(files, versions, "mac", shown))
        fetch_missing(files, args, screen, anchor_file(files))
    dropped = unsupported_mlx(files, args) + other_contexts(files)
    reasons = [(file["runtime"], "this version of it cannot run this type of model" if file["runtime"] == "mlx-swift" else
                file["reason"]) for file in dropped]
    if dropped:
        files = [file for file in files if file["runtime"] not in dict(reasons)]
        if len(files) < 2:
            raise ValueError(f"{args.set}: at least two supported runtime files are needed for a comparison")
        cells, catalog = make_cells(model, files, campaign, rounds, getattr(args, "native_prompt", None))
        absent = [*absent, *reasons]
    if not args.fetch:
        versions = engine_versions(files)
        screen.plan(model, args.set, files, absent, versions, cells, no_winner=nobody(files), forms=form_notes(files) + slower_forms(files, versions, "mac", shown))
    print("\n".join(nobody(files)))
    for runtime, why in reasons if args.fetch else ():
        screen.say(f"{compare_screen.NAMES[runtime]} is left out of the measurement: {why}.")
    print(f"Thinking: {model.get('thinking') if model.get('thinking') is not None else 'model default'}")
    print(f"Records: {raw / campaign}\nSummary: {summary}")
    print(f"Cells ({plan / 'compare.cells'}):\n{cells}", end="")
    if not args.dry_run:
        anchor = anchor_file(files)
        missing = missing_models(files, anchor)
        if args.fetch:
            if missing:
                raise ValueError("model inputs remain incomplete after fetching")
            print(f"All model inputs are local.\n{disk_line(files)}")
            after = (f"To measure: {bench_command(args)}" if this_computer() == DEVICE else
                     "Nothing was measured: this computer is not a Mac.")
            screen.say(f"All model files are here. {disk_line(files)}\n{after}")
            return
        if missing and not screen.verbose:
            raise ValueError(not_here(missing, args))
        if missing:
            names = "\n".join(f"  {file['runtime']} {file['model_id']} ({file['ref']})" for file in missing)
            raise ValueError(f"missing or incomplete model inputs:\n{names}\nRun {fetch_command(args)} first.")
    hold = hold_seconds(cells)
    body = run_command(campaign, plan, raw, summary, files)
    command = queue_command(queue, body, label, hold,
                            released=not any(file.get("local") for file in files)) if queue else body
    print(f"{'Queue' if queue else 'Run'}: {shlex.join(command)}")
    if args.dry_run:
        print(disk_line(files))
        mac = this_computer() == DEVICE
        program = mac_program.find(ROOT) is not None
        if mac and not program:
            print(f"There is no benchmark program here yet: run {mac_program.SETUP} before the measurement.")
        screen.dry_run(hold, disk_line(files), bench_command(args), program=program, mac=mac)
        return
    if args.device in model.get("skip", {}) or (queue and any(f["bytes"] > device["max_file_bytes"] for f in files)):
        raise ValueError(f"{args.device}: {model_list.holds(data, model, args.device, files)}")
    if not queue and sys.platform != "darwin":
        raise ValueError("a Mac comparison runs on macOS; use --dry-run here")
    yardstick()  # refuse before staging, not seconds into the sitting
    if not queue:
        require_disk(files)
    with contextlib.nullcontext() if queue else ended_by_signals():
        screen.say(f"Checking {compare_screen.file_count(files)}.")
        write_plan(plan, raw, campaign, cells, catalog, model, files, args.set, args.private, dropped, rounds)
        queue_id, compiled = None, []
        try:
            if not queue:
                compiled = run_mac_matrix.new_compiled_copies(plan / "models", files, yardstick().path)
                return run_direct((("dry run", [*body, "--dry-run"]), ("run", body)), hold, raw / campaign, screen)
            queue_id = submit_queue(command)
        finally:
            if queue_id is None:  # the run has ended, or there will be none; a queued one removes them itself
                run_mac_matrix.remove_staged(plan / "models")
                for copy in run_mac_matrix.remove_compiled(compiled):
                    screen.say(f"The copy that macOS compiled of the Core AI model is still there: {copy}")
    print(f"Queue ID: {queue_id}")


def number(value):
    return "—" if value is None else f"{value:.2f}"


def record_set(record):
    """Read an explicit set or per-group widths, never infer a set from a file name."""
    model = record.get("model", {})
    bits = model.get("bits")
    if isinstance(bits, dict):
        groups = bits.get("groups", bits)
        if not isinstance(groups, dict):
            return None
        widths = {g: {"width": str(v.get("width") if isinstance(v, dict) else v)}
                  for g, v in groups.items()}
        return model_files.set_of({"groups": widths})
    label = bits if isinstance(bits, str) else model.get("quantization")
    # The comparison catalog itself stamps this group-width label on its records.
    if isinstance(label, str):
        if label in model_files.SETS:
            return label
        widths = re.fullmatch(r"body (\d+), head (\d+), embedding (\d+)(?:, ple (\d+))?; .+ bits/weight", label)
        if widths:
            return model_files.set_of({"groups": {g: {"width": w} for g, w in zip(
                ("body", "head", "embedding", "ple"), widths.groups()) if w is not None}})
    return None


def recipe_key(record, manifest):
    """The prompt and decoding settings that are not in device-runs.csv.

    Mac records omit thinking and chatTemplate on arms using their normal
    templates. The llama.cpp arm stamps template-default and jinja explicitly
    (fairness-rules.md, same-budget). Native benchmarks have no parameters.
    """
    conditions = record.get("conditions") or {}
    thinking = conditions.get("thinking")
    if thinking in (None, "template-default"):
        thinking = record["model"].get("chatTemplateThinking", manifest.get("thinking"))
    template = conditions.get("chatTemplate") or "jinja"
    parameters = tuple(sorted((record.get("parameters") or {}).items()))
    # An engine that keeps the sampler its model file names says so (LiteRT-LM on the Mac and the iPhone since
    # 2026-12-23); how a token is picked is each engine's own setting, not part of the work two arms share.
    sampler = conditions.get("sampler")
    if isinstance(sampler, str) and (sampler.startswith("model file") or sampler == "engine-default" and str(record.get("runtime")).startswith("litert-lm")):
        sampler = None
    return parameters, thinking, template, sampler


def comparison_rows(directory, manifest, hashes, *, first_launches=True):
    """Records that can be attributed to a selected comparison arm."""
    files = {run_mac_matrix.identity_of(f): f for f in manifest["files"]}
    target_set = manifest.get("set")
    if target_set not in model_files.SETS:
        raise ValueError(f"{directory}: comparison manifest has no valid set")
    # A file named with --file or just found on the Hub stands in no list; its bits were read when the comparison began. read_from: as in models/file-bits.json,
    # the names that tell a mixture of experts: the model's, the file's and its folders', but not the reader's own home folder. experts: by the config
    # of the model, or of the file's own repository or folder, where this computer has it
    home = f"{Path.home()}{os.sep}"
    render_leaderboard.READ_HERE.update({f["sha256"]: {
        **f["bits"], "read_from": f"{manifest.get('base')}/{f['ref'].removeprefix(home)}",
        "experts": render_leaderboard.experts_in_cache(*filter(None, (manifest.get("base"), f["ref"] if os.path.isabs(f["ref"]) else "/".join(f["ref"].split("/")[:2]))))}
        for f in manifest["files"] if f.get("sha256") and f.get("bits")})
    rows = []
    for row, record in stored_rows(directory, first_launches=first_launches):
        if manifest.get("platform") in ("windows", "linux-cpu") and record.get("runtime") in ("litert-lm", "litert-lm-cpu"):
            if not cpu_weights.counted(record):
                continue
        if (record.get("conditions") or {}).get("chatTemplate") == "bare":
            continue
        if row["task"] not in TASKS or not row["model_id"]:
            continue
        row["runtime"] = record.get("runtime")    # one program runs a comparison, and its plan names the runtimes as that program does
        if not row["text_check"] and ((record.get("conditions") or {}).get("textCheck") or {}).get("status") == "FAIL":
            # The runner's check failed the reply and the rule on stored replies finds nothing against it (stored_reply.verdict): it
            # was checked, so its number stands. The two do not agree, so it is in no order.
            row["text_check"] = f"MARKED:{run_flags.OTHER_WORDS}"
        # A repeated row is marked over both attempts before its numbers are read.
        if (not (first_launches and row["made_again"])
                and row["thermal_initial"] not in set(cell_gate.OK_THERMAL.split(",")) | {"", None}):
            continue
        identity = (row["runtime"], row["model_id"])
        if identity not in files:
            continue
        if row["platform"] == "mac" and row["runtime"].startswith("executorch-") and manifest.get("starts"):
            row["compare_start"] = True
        observed_set = record_set(record)
        file = files[identity]
        expected_hash = file.get("capture_sha256")
        if (not expected_hash or expected_hash != file.get("sha256")
                or hashes.get(record.get("id")) != expected_hash):
            continue
        if not run_mac_matrix.matches_artifact(record, file):
            continue
        if (row["task"].startswith(render_leaderboard.LONG_CONTEXT_TASK_PREFIX) and not row["text_check"]
                and row["made_again"] != build_summary.FIRST):
            continue
        file_set = model_files.set_of(file["bits"])     # of two files of one runtime, one may have other bits than the set
        if (file_set != target_set and not file.get("name")
                or (observed_set is not None and observed_set != file_set)
                or (record.get("model", {}).get("bits") is not None and observed_set is None and file_set is not None)):
            continue
        if "local" in file and not row.get("model_sha256"):
            # The Mac's program does not name the content it ran, and no list has this file's name. The hash was compared just above.
            row["model_sha256"] = file["sha256"]
        rows.append((row, record))
    if manifest.get("platform") != "windows":  # Windows selects its tasks before judging the replies.
        build_summary.mark_the_models_word([row for row, _ in rows])
    yield from rows


def cell_key(identity, task, prompt=()):
    """The whole name of a row of the plan: its (runtime, file), its task, and its prompt where it asks for the text."""
    return (*identity, task, *prompt)


def record_cell(row):
    return cell_key((row["runtime"], row["model_id"]), row["task"], bench_common.prompt_of_record(row))


def requested_cells(manifest):
    # Older plans requested both standard tasks for each selected arm.
    requested = manifest.get("requested_cells")
    if requested is None:
        requested = [(f["runtime"], f["model_id"], task) for f in manifest["files"] for task in TASKS]
    return list(dict.fromkeys(tuple(cell) for cell in requested))


def refused_cells(requested, rows):
    """{requested cell: why it has no number, however fast its runs were}.

    When every reply fails the text check, the file has no number on that task. If the required reply could not be checked,
    the file still has no number on any task. A native benchmark with other token counts has none either, nor
    has a cell whose runs all ended badly; a run that did is not read for the rest."""
    runs, ended, counted = defaultdict(list), defaultdict(list), defaultdict(list)
    for row, _ in rows:
        cell = record_cell(row)
        flags = render_leaderboard.run_ended_flags(row)
        (ended if flags else runs)[cell].append(row)
        if set(flags) <= set(run_flags.COUNT_FLAGS):  # it ran to its end, so its counts are the engine's own
            counted[cell].append(row)
    refused = {}
    for cell in requested:
        if ended[cell] and not runs[cell] and not counted[cell]:
            flags = sorted({flag for row in ended[cell] for flag in render_leaderboard.run_ended_flags(row)})
            refused[cell] = f"no number: every run ended badly ({', '.join(flags)}, {len(ended[cell])} runs)"
            continue
        counts = NATIVE_COUNTS.fullmatch(cell[2])
        if counts:
            seen = {(row["prompt_tokens"], row["gen_tokens"]) for row in counted[cell]}
            wrong = sorted("x".join("?" if n is None else str(n) for n in pair)
                           for pair in seen - {(int(counts[1]), int(counts[2]))})
            if wrong:
                refused[cell] = f"no number: ran {', '.join(wrong)} tokens, not {counts[1]}x{counts[2]}"
    for cell in requested:
        task = cell[2]
        checks = [row["text_check"] or "" for row in runs[cell]]
        if checks and all(failed_reply(check) for check in checks):
            refused.setdefault(cell, TEXT_FAILED)
            continue
        if not task.startswith(TEXT_TASKS) or any(check.startswith(READ) for check in checks):
            continue
        checked = [check for check in checks if check]
        why = (f"{len(checked)} fail / {len(checked)} checked" if checked else
               "no reply was checked" if checks else "no run that counts")
        for other in requested:
            if other[:2] == cell[:2]:
                refused.setdefault(other, f"no number: {task} has {why}")
    return refused


TEXT_FAILED = "no number: a reply failed the text check"
TEXT_ORDER_REASON = "a reply failed the text check"
NO_TEXT_ORDER = f"No order: {TEXT_ORDER_REASON}."
GARBLED_REPLY = "the words of the reply are out of order"


def failed_reply(check):
    """A check that found a bad reply. An unchecked reply still has its own rule."""
    return bool(check and check.startswith("FAIL") and check != f"FAIL:{run_flags.UNCHECKED}")


def failed_replies(rows, doubts=()):
    """The cells (record_cell) with a broken reply in the report."""
    return ({record_cell(row) for row, _ in rows
             if failed_reply(row["text_check"]) and not render_leaderboard.run_ended_flags(row)}
            | {cell for cell in doubts if GARBLED_REPLY in doubts[cell]})


def text_failure_lines(cells, files):
    lines = []
    for runtime, mid, task, *_ in sorted(cells):
        file = files.get((runtime, mid), {})
        name = file.get("name") or Path(file.get("file") or "").name or compare_screen.named(runtime)
        lines.append(f"{name} gave a broken reply on {compare_screen.on_task(task)}. Its speed there is not a result.")
    return list(dict.fromkeys(lines))


# what the summary's text_check says of a reply that was read and leaves its run in the number (stored_reply.verdict)
READ = ("PASS", "MARKED")


def only_text_failed(arm):
    """The text check alone left the text cell without a number, so its own counts say why."""
    return (arm["text_checked_n"] == arm["text_fail_n"]
            and bool(arm["text_checked_n"] or not render_leaderboard.run_ended_reason(arm)))


def print_left_out(arms):
    """{name: arm_row result}: under a table, the runs its numbers leave out because they ended badly."""
    for name, arm in arms.items():
        if render_leaderboard.run_ended_reason(arm):
            print(f"Left out: {name}: {render_leaderboard.run_ended_reason(arm)}")


def text_label(arm, flags=False):
    text = f"{arm['text_fail_n']} fail / {arm['text_checked_n']} checked" if arm["text_checked_n"] else "unchecked"
    return text + (f" ({arm['text_fail_flags']})" if flags and arm["text_fail_flags"] else "")


def refused_text_label(arm, task, why):
    if why == TEXT_FAILED:
        return text_label(arm, flags=True) if arm["text_fail_n"] else why
    if task.startswith(TEXT_TASKS) and only_text_failed(arm):
        return text_label(arm, flags=True)
    return why


def print_failures(directory):
    """The launches that ended without a record, under the tables: a ratio over the others is read with them."""
    import dashboard_job
    for line in dashboard_job.campaign_notes(str(directory)).get("failures", []):
        print(f"Failed: {line.replace(' (gate retry)', ' (the repeat)')}")


def unmeasured_cells(manifest, rows, cold=frozenset()):
    """The requested cells without a number: refused_cells', and those without a usable run with both timing rates: a
    warm run, or a cold one for the cells of `cold`, the phone cells whose regime that is."""
    rows = list(rows)
    requested = set(requested_cells(manifest))
    measured = set()
    for row, _ in rows:
        text_check = row["text_check"] or ""
        cell = record_cell(row)
        if (row["cold_run"] is not (cell in cold) or row["first_ever"] or text_check.startswith("FAIL")
                or (row["task"].startswith(("short-chat", "long-context-")) and not text_check.startswith(READ))
                or run_flags.left_out(row) or render_leaderboard.is_backend_off(row)
                or (row["cpu_capped"] == "true" and not render_leaderboard.shallow_cap(build_summary.as_csv_row(row)))):
            continue
        if all(not isinstance(row[key], bool) and valid_time(row[key]) and row[key] > 0
               for key in ("prefill_tps", "decode_tps")):
            measured.add(cell)
    return sorted((requested - measured) | set(refused_cells(requested, rows)))


def require_measured_cells(manifest, rows):
    missing = unmeasured_cells(manifest, rows)
    if missing:
        raise ValueError("no speed for " + ", ".join(" ".join(cell) for cell in missing))


def phone_clocks(records, arms, doubted):
    """Check each second answer behind the row against its own launch, including launches that ran out of order."""
    import record_truth
    first, counted = {}, []
    for row, record in records:
        if row["counted_pass"] != 2:
            continue
        cell = record_cell(row)
        if cell not in arms:
            continue
        run = record_truth.Run(row["source"], record)
        launch = run.conditions.get("launchID") or (record.get("provenance") or {}).get("rawLog")
        if not launch:
            stem = re.fullmatch(r"(.+)_iter[0-9]+[.]json", run.path)
            launch = stem[1] if stem else row["timestamp"]
        key = cell, launch
        if row["launch_pass"] == 1:
            first[key] = run if key not in first else None
        elif row["launch_pass"] == 2 and (row["source"], row["source_record"]) in arms[cell]["records"]:
            counted.append((key, run))
    for key, run in counted:
        cell = key[0]
        room, why = record_truth.android_pass_time(first.get(key), run)
        if why:
            doubted.setdefault(cell, []).append(f"{' '.join(cell)}: {why}")
        else:
            arm = arms[cell]
            arm["clock_room"] = max(room, arm.get("clock_room", 1))


# These checks concern the engine, file or clock behind every task. A short prompt, a cut reply, the order
# of launches or a change from an earlier speed says something about that task alone.
FILE_RULES = {"file-unknown", "file-name", "file-label", "engine-file", "engine-log", "engine-place",
              "speed-log", "speed-time", "speed-clock", "two-clocks", "changed-midway"}


def order_doubts(local, shared, arms):
    """Keep the original finding in the checks. Give each other task of that file the reason it cannot be ranked."""
    reasons = dict(local)
    files = dict(shared)
    for cell, arm in arms.items():
        unfit, _ = render_leaderboard._second_clock(cell[2], tuple(arm["records"]))
        if unfit:
            reasons.setdefault(cell, [render_leaderboard.UNFIT])
            files.setdefault(cell, "its speeds do not fit the time its runs took")
        elif render_leaderboard.reply_clocks_apart(arm):
            files.setdefault(cell, "the engine and the wall clock disagree on the reply speed")
    for source, words in files.items():
        why = words.removeprefix(" ".join(source) + ": ")
        for cell in arms:
            if cell[:2] == source[:2]:
                reasons.setdefault(cell, [f"{compare_screen.subject(source[0], source[2])}: {why}"])
    return reasons


def long_text_clocks(arms):
    """Where the benchmark has no call time, keep the same file's long texts for the pair's prompt check."""
    for (runtime, model, task, *_), arm in arms.items():
        if not NATIVE_COUNTS.fullmatch(task) or not arm["records"] or any(render_leaderboard._call_times(task, arm["records"])):
            continue
        arm["long_texts"] = {text: other for (engine, mid, text, *_), other in arms.items()
                             if text.startswith(render_leaderboard.LONG_CONTEXT_TASK_PREFIX) and (engine, mid) == (runtime, model)
                             and other["model_file"] == arm["model_file"]}


def doubts(records, arms):
    """Two maps from (runtime, model id, task) to reasons. The checks name the task that showed the problem.
    The orders also take account of what another task showed about the same engine and file."""
    import record_truth
    import session_check
    import sitting_facts
    if not records or records[0][0]["platform"] not in ("mac", "ios", "android"):
        return {}, {}
    long_text_clocks(arms)
    android = records[0][0]["platform"] == "android"

    def build_of(row):
        key = session_check.prefill_key(row)      # MLX's context is a limit, no allocation: the dashboard gives it another one
        return (key[:5] + ("",) + key[6:] if row["runtime"] == "mlx-swift" else key), row["engine_version"]
    runs, mine, older = defaultdict(list), defaultdict(list), defaultdict(lambda: defaultdict(list))
    logs, found, shared = {}, defaultdict(list), {}
    for row, record in records:
        cell = record_cell(row)
        source = row.get("source") or ""
        if android:
            if row["counted_pass"] != 2 or row["launch_pass"] != 2 or row["first_ever"]:
                continue
            flags = run_flags.row_flags(row)
            for flag in (run_flags.BROKEN, run_flags.ONE_WORD, run_flags.REPEATS):
                if flag in flags:
                    found[cell].append(run_flags.said(flag))
                    if flag == run_flags.REPEATS or not failed_reply(row["text_check"]):
                        shared.setdefault(cell, run_flags.said(flag))
        else:
            mine[build_of(row)].append(build_summary.as_csv_row(row))
        if run_flags.left_out(row):
            continue
        reply, log = record.get("outputSample"), None
        if android:
            _, reply, _ = session_check.reply_text(source, record, logs)
            if raw := (record.get("provenance") or {}).get("rawLog"):
                log = session_check.cache_text(str(Path(source).with_name(os.path.basename(raw))), logs)
        if reply and cell[2].startswith(TEXT_TASKS) and stored_reply.garbled(reply):
            found[cell].append(GARBLED_REPLY)
        runs[cell].append(record_truth.Run(source, record, log, reply=reply, ordered=True))
    for cell, cell_runs in runs.items():
        for rule, words, _ in record_truth.doubts({" ".join(map(str, cell)): cell_runs})[0]:
            found[cell].append(words)
            if rule in FILE_RULES:
                shared.setdefault(cell, words)
    if android:
        phone_clocks(records, arms, found)
        return dict(found), order_doubts(found, shared, arms)
    for _, words in sitting_facts.pass_facts([record for row, record in records if run_flags.BEGAN_HOT not in run_flags.row_flags(row)]):
        for cell in runs:
            if " ".join(map(str, cell)) in words:
                found[cell].append(words)
    summary = ROOT / "results" / "summary" / "device-runs.csv"
    if summary.is_file() and not any(another_chip(record) for _, record in records):
        with open(summary, newline="", encoding="utf-8") as fh:
            for row in in_cells(csv.DictReader(fh)):
                older[build_of(row)][row["campaign"]].append(row)
    for key, rows in mine.items():
        sittings = sorted((s for campaign, s in older[key].items() if campaign != rows[0]["campaign"]),
                          key=lambda s: max(r["timestamp"] for r in s), reverse=True)
        if before := next(filter(render_leaderboard.is_full_and_counted, sittings), None):
            cell = record_cell(rows[0])
            found[cell] += [f"{' '.join(cell)}: {what} {now:.1f}, but {then:.1f}{compare_screen.EARLIER}{Path(before[0]['campaign']).name}{update and f'; {update}'}"
                            for what, now, then, update in sitting_facts.moved_alike(key[0][0], cell[2], rows, before)]
    local = {cell: words for cell, words in found.items() if words}
    return local, order_doubts(local, shared, arms)


def marked_speeds(arm, decode, rough, task):
    """The two speeds of a row, each with its mark when it is only a rough one or in no order because of the time its runs took."""
    late = compare_screen.late_speeds(task, arm)
    return [compare_screen.marked(render_leaderboard.marked_value(arm, speed, number(speed)), metric, rough, late)
            for metric, speed in (("prefill_tps", arm["prefill"]), ("decode_tps", decode))]


def print_table_notes(rows):
    for text in render_leaderboard.table_notes(rows):
        print("\n" + text)


def faster(platform, task, one, another, metric, rough=False, names=()):
    """Which of two (runtime, arm_row result) is the faster one -> (which: 0, 1 or None, how many times, the report's words). Every
    `./bench compare` asks this, and it asks the leaderboard's own rule (render_leaderboard.order). rough: one of the two speeds is only
    a rough one. names: what the words call the two (default: the runtimes as the records name them)."""
    pair = one, another
    found, words = (render_leaderboard.order(platform, task, *pair, metric),
                    render_leaderboard.order_words(platform, task, *pair, metric, names=names))
    if not found:
        return None, "", starts_first(words, pair, names)
    number = "prefill_ordered" if metric == "prefill_tps" else (
        "warm" if render_leaderboard.headline_regime(platform, task, one[1]) == "warm" else "cold_median")
    sides = [(arm[number], arm["ranges"][metric]) for _, arm in (pair[found[0]], pair[1 - found[0]])]
    times = compare_screen.times_as_fast(*sides, rough)
    room = max(arm.get("clock_room", 1) for _, arm in pair)
    if sides[0][0] / sides[1][0] < room:
        words += f" (the launch clock alone cannot rule out a {100 * (room - 1):.0f} % error)"
    profile_next.heard(platform, task, metric, pair, found[0], sides[0][0] / sides[1][0], times, names)
    return found[0], times, words


def starts_first(words, pair, names=()):
    """Why the leaderboard's rule names nobody. Where too few starts are a reason, how many more it takes stands in place of what else follows
    from them: numbers that lie too near for so few, or too few passes. Two that are about the same are a result, and no missing order."""
    why = words.removeprefix("no order: ").split("; ")
    if why[0].startswith("about the same"):
        return "; ".join(why)
    launches = [re.search(r"\ba single launch\b|fewer than (\d+) launches", reason) for reason in why]
    needed = max((int(found[1] or 2) for found in launches if found), default=0)
    if not needed:
        return words
    rest = [reason for reason, found in zip(why, launches) if not found and not re.search(r"fewer than \d+ counted passes", reason)]
    starts = {name: len(arm["launches"]) for name, (_, arm) in zip(names or [compare_screen.called(runtime) for runtime, _ in pair], pair)}
    return "no order: " + "; ".join([*rest, compare_screen.too_few(starts, needed)])


def ratio_words(platform, task, one, another, prompt, reply, doubted=(), passes="runs", regime="warm"):
    """The two ratios as they stand over their orders. "—" where it would be read as a lead and is none: something speaks against one of the numbers (doubts), or the
    launches of the two lie across each other, 21 to 53 against 48 to 50, and the middle one says which of them fell on a slow launch."""
    def one_of(metric, value):
        no_lead = doubted or any("of the two overlap:" in w for w in render_leaderboard.why_none(platform, task, one, another, metric))
        if no_lead:
            return "—"
        return ratio(value, 1, metric, one, another, passes, regime) if one and another else f"{number(value)}x"
    return f"prefill {one_of('prefill_tps', prompt)}, decode {one_of('decode_tps', reply)}"


def faster_line(where, platform, task, sides, metric, names, passes="starts"):
    """The sentence that names the faster side, or says why neither is (faster). sides: (runtime, the aggregate of all its passes, the one
    that tells how far its numbers lie apart) of each. names: what the sentence calls the two."""
    doing, pair = compare_screen.DOING[metric], [side[:2] for side in sides]
    rough = any(metric in compare_screen.rough_speeds(arm, passes) for _, _, arm in sides)
    who, times, words = faster(platform, task, *pair, metric, rough, names)
    if who is None:
        words = words.removeprefix("no order: ")
        if pair[0][0] == pair[1][0] and words.startswith(("about the same", "the runs of the two overlap:")):
            words = compare_starts.NEAR
        if same := re.match(r"about the same \((.+?)\)(.*)", words):
            speeds = ", ".join("{} {:.0f} to {:.0f}".format(name, *arm["ranges"][metric][:2]) for name, (_, arm) in zip(names, pair))
            return f"{where}, the two are about the same at {doing}, {same[1]}: {speeds} tok/s{same[2]}."
        if words == compare_starts.NEAR:
            words += " ({} tok/s)".format(", ".join("{} {:.0f} to {:.0f}".format(name, *arm["ranges"][metric][:2])
                                                    for name, (_, arm) in zip(names, pair)))
        return f"{where}, no order at {doing}: {words}."
    name, slower = names[who], names[1 - who]
    kind, _, held = words.partition(")")     # behind the kind of the order: what held the faster one back
    if kind.endswith(f"({render_leaderboard.SAME_BITS}"):
        return f"{where}, {name} is {times} times as fast as {slower} at {doing}{held}."
    if pair[0][0] == pair[1][0]:    # two files of one engine: which file is faster is just what was asked
        return f"{where}, {name} is {times} times as fast as {slower} at {doing}, each with its own bits{held}."
    return f"{where}, {name} gives {times} times the tok/s of {slower} at {doing}, {render_leaderboard.AS_PUBLISHED}{held}."


def small_gain(asked):
    """How large a gain has to be to show where two files of one engine are too near each other: APART, or as much as the passes of one of
    them or the two medians lie apart, if that is more. asked: what faster_line was asked of the two, each speed once."""
    sizes = {}
    for where, _, _, sides, metric, *_ in (near := [one for one in asked if compare_starts.NEAR in faster_line(*one)]):
        speed, apart = ("prefill", "prefill_spread") if metric == "prefill_tps" else ("warm", "spread")
        one, other = (side[-1] for side in sides)
        if one.get("unsteady") or other.get("unsteady"):     # how much that did to the speed is not known
            return []
        distance = 100 * (max(one[speed], other[speed]) / min(one[speed], other[speed]) - 1)
        sizes[where, metric] = math.ceil(round(max(render_leaderboard.APART, one[apart], other[apart], distance), 1))
    if len(set(sizes.values())) == 1 and (len(near) == len(asked) or set(sizes.values()) == {render_leaderboard.APART}):
        return [f"A gain of less than {next(iter(sizes.values()))} % is not told apart from chance here."]
    return [f"{where}, a gain of less than {size} % at {compare_screen.DOING[metric]} is not told apart from chance."
            for (where, metric), size in sizes.items()]


def print_named(files):
    """Of two files of one engine, which ones they were: a file's name says nothing a week later."""
    for file in files:
        if file.get("name"):
            print(f"{file['name']}: {bit_label(file['bits'])}, sha256 {file['sha256']}.")


def print_orders(platform, task, one, another, passes="runs", regime="warm", doubted=(), names=()):
    """Under a ratio: which of the two is faster, or why neither is called so, for the prompt and for the reply. `doubted`: what
    speaks against one of the two numbers (doubts). names: faster's."""
    if doubted:
        # A finding on another task must not hide what the clocks here say about this pair.
        clocks = [why for metric in compare_screen.DOING for why in render_leaderboard._clocks_differ(platform, task, one, another, metric)]
        print("  no order: " + "; ".join(dict.fromkeys([doubted[0], *clocks])))
        return
    for word, metric in (("prompt", "prefill_tps"), ("reply", "decode_tps")):
        rough = any(metric in compare_screen.rough_speeds(arm, passes, regime) for _, arm in (one, another))
        who, times, words = faster(platform, task, one, another, metric, rough, names)
        print(f"  {word}: {words}{f', {times} times' if rough and who is not None else ''}")


def print_whole_table(platform, task, shown):
    """Under a table with three speeds of one kind or more from one place of compute (CPU, GPU, NPU): which one is the fastest of them, by the
    pairs in render_leaderboard.row_marks. Numbers that are about the same share the word only when each has an order
    with everyone else. A sign points to the reason below when a comparison is missing. Two numbers have their own lines
    (print_orders), and between two places nothing is said. shown: [(runtime, regime, prompt speed, reply speed, arm_row result, what speaks
    against its numbers (doubts))], as the table has them. -> the sentences for the last line, only from numbers that have an order."""
    places, found = defaultdict(list), []
    for one in shown:
        if not render_leaderboard.release_mark(one[4]):
            places[render_leaderboard.place(platform, one[0])].append(one)
    where = "their own benchmarks" if NATIVE_COUNTS.fullmatch(task) else compare_screen.task_words(task)
    for place, group in places.items():
        arms = [one[0] for one in group]
        group = {one[0] if arms.count(one[0]) == 1 else (one[0], n): one for n, one in enumerate(group)}     # two files of one runtime are two numbers
        called = [compare_screen.called(runtime) for runtime in arms]
        names = {key: name if called.count(name) == 1 else f"{name} ({one[0] if key == one[0] else one[4]['model_file']})"
                 for (key, one), name in zip(group.items(), called)}
        lines, notes, claims, most = [], defaultdict(list), defaultdict(list), 0
        forms = render_leaderboard.colour_forms(platform, task, {key: (one[0], one[4]) for key, one in group.items()})
        form_args = {"forms": forms} if forms else {}
        for word, metric, at in (("prompt", "prefill_tps", 2), ("reply", "decode_tps", 3)):
            there = {key: one for key, one in group.items() if one[at] is not None}
            if len(there) < 3:
                continue
            wrong, unlike = {}, {key: REGIME_RUNS[one[1]] for key, one in there.items() if len({one[1] for one in there.values()}) > 1}
            for key, (runtime, *_, why) in there.items():
                for words in reversed(why):     # far from an earlier number is no proof that this one is wrong
                    (unlike if compare_screen.EARLIER in words else wrong)[key] = re.sub(rf"^{re.escape(runtime)} \S+ {re.escape(task)}[ :]*", "", words)
            row = render_leaderboard.row_marks(platform, task, {key: (one[0], one[4]) for key, one in there.items()}, metric, outside=wrong, unlike=unlike, **form_args)
            # The leaderboard's page can estimate this number. Here it is a range, and beside a number without an order against it, it could be the
            # first or the last of all. An order with other bits (row.pairs has none) says on which side of the range the other number lies.
            untimed = {key: open_to for key, one in there.items() if row.marks.get(key) != "grey" and {row_colours.UNTIMED, row_colours.OTHER_RUNS} & {few for few, _ in row.notes.get(key, ())}
                       and (open_to := [other for other, its in there.items() if other != key and row.marks.get(other) != "grey"
                                        and not render_leaderboard.order(platform, task, (one[0], one[4]), (its[0], its[4]), metric)])}
            speeds = {key: row_colours.painted(platform, task, (one[0], one[4]), metric) for key, one in there.items()}
            claim = None if untimed else fastest_by_order(row, speeds)
            line = marked_words(row, names, speeds, claim, untimed)
            whole = [few for few, _ in filter(None, (row.note, None if untimed else row.wide))]      # what concerns the row, not one number
            lines.append(f"  {word}{SIGN if whole else ''}: {line}")
            for few in whole:
                notes["", few].append(word)
            for few in dict.fromkeys(few for some in row.notes.values() for few, _ in some):
                if whose := [names[key] for key in there if names[key] + SIGN in line and few in [words for words, _ in row.notes.get(key, ())]]:
                    notes[compare_screen.listing(whose), NOT_TIMED if few in (row_colours.UNTIMED, row_colours.OTHER_RUNS) else few].append(word)
            most = max(most, len(there))
            if claim:
                claims[claim].append(compare_screen.DOING[metric])
        if lines:
            print("\n".join([f"On the {place}, all {most} together:", *lines, *(
                f" {SIGN} {', '.join(filter(None, (whose, ' and '.join(words))))}: {few}" for (whose, few), words in notes.items())]))
        for (first, behind, whole), doing in claims.items():
            at, count, left = " and at ".join(doing), len(first) + len(behind), [names[key] for key in names if key not in (*first, *behind)]
            without = "" if whole else f" ({compare_screen.listing(left)} left out)"        # the reason stands with the sign above
            if not behind:
                found.append(f"On {where}, {f'all {count}' if whole else who(names, first, '', '')} on the {place} are about the same at {at}{without}.")
            elif whole:
                found.append(f"On {where}, {who(names, first)} the fastest of all {count} on the {place} at {at}{ALIKE if len(first) > 1 else ''}.")
            else:
                found.append(f"On {where}, {who(names, first)} faster than {who(names, behind, '', '')} on the {place} at {at}{without}.")
    return found


SIGN, ALIKE = " \u203b", " (about the same)"
NOT_TIMED = "the first word was not timed in this run"


def marked_words(row, names, speeds, claim, untimed=()):
    """Say what the pairs prove, using the same claim as the last line. A sign points to a note below the table."""
    signed = {key: names[key] + (SIGN if row.notes.get(key) else "") for key in speeds}
    valid = [key for key in speeds if key not in row.why]
    apart = [f"{names[key]} is not compared: {row.why[key].removeprefix(names[key] + ' ')}" for key in speeds if key in row.why]
    if untimed:
        said = [f"{signed[key]} has no order" + ("" if len(others) == len(valid) - 1 else f" with {compare_screen.listing([names[other] for other in others])}")
                for key, others in untimed.items()]
        return "; ".join([f"{compare_screen.listing(said)}, so none is called the fastest", *apart])

    first, behind, whole = claim or ((), (), False)
    said = []
    if first and not behind:
        said.append(f"{who(signed, first)} about the same")
    elif whole:
        said.append(f"{who(signed, first)} the fastest{ALIKE if len(first) > 1 else ''}")
    elif first:
        said.append(f"{who(signed, first)} faster than {who(signed, behind, '', '')}")
    left = [key for key in valid if key not in (*first, *behind)]
    if left and first:
        said[0] += f" ({who(signed, left, '', '')} left out)"
    elif not said:
        marked = [signed[key] for key in valid if row.notes.get(key)]
        said.append("no order" + (f" for {compare_screen.listing(marked)}" if marked else ""))

    # Two neighbours can each be close to a third without being close to each other.
    rest = [key for key in valid if key not in first]
    level = {key: [other for other in valid if row.pairs.get((key, other)) == "same"] for key in rest}
    told = set()
    for key in sorted(rest, key=lambda key: -len(level[key])):
        if near := [other for other in level[key] if (other, key) not in told]:
            said.append(f"{signed[key]} is about the same as {compare_screen.listing([signed[other] for other in near])}")
            told.update((key, other) for other in near)
    return "; ".join([*said, *apart])


def ordered_end(row, speeds, pick):
    """The highest or lowest speed and its peers must agree with each other and beat (or trail) each remaining rival.
    Return the peers, their rivals and whether they cover the row. A pair judged by the numbers alone proves neither."""
    valid = [key for key in speeds if key not in row.why and speeds[key] is not None]
    if len(valid) < 2:
        return None
    top = pick(valid, key=speeds.get)
    first = tuple(key for key in valid if key == top or row.pairs.get((top, key)) == "same")
    behind = tuple(key for key in valid if key not in first and row.pairs.get((top, key)) == "order")
    if len(first) + len(behind) < 2 or any(row.pairs.get(pair) != "same" for pair in itertools.permutations(first, 2)):
        return None
    for key in first:
        for other in behind:
            ahead = speeds[key] > speeds[other] if pick is max else speeds[key] < speeds[other]
            if not ahead or row.pairs.get((key, other)) != "order":
                return None
    return first, behind, len(first) + len(behind) == len(speeds)


def fastest_by_order(row, speeds):
    """What the last line can say, using the speeds the orders were read from. Leave out no other contender for first place."""
    claim = ordered_end(row, speeds, max)
    if claim and "best" in row.marks.values():
        first, behind, _ = claim
        if not any(mark == "best" and key not in (*first, *behind) for key, mark in row.marks.items()):
            return claim


def who(names, keys, one="is", more="are"):
    """"MLX is", "LiteRT-LM and MLX are"."""
    return f"{compare_screen.listing([names[key] for key in keys])} {one if len(keys) == 1 else more}".strip()


REGIME_RUNS = {"cold": "first runs", "warm": "later runs"}
PASSES = {"cold": "starts", "warm": "runs"}      # what a phone's number is the median of


def planned_runs(manifest):
    """Planned starts per cell, or runs for older iPhone plans. Android defaults to three starts."""
    cells, rows = requested_cells(manifest), {}
    if manifest.get("starts"):
        return dict.fromkeys(cells, manifest["starts"])
    for row in manifest.get("rows") or []:
        platform, runtime, model_id, task, options = render_dashboard.parse_line(row)
        rows[(render_dashboard.arm_of(platform, runtime, options), model_id, task) + bench_common.prompt_key(options)] = options.get("runs", {"android": 3}.get(platform))
    return {cell: int(rows[cell]) for cell in cells if rows.get(cell)}


def lost_runs(platform, planned, arms, rows, regimes, table, *, replies=None):
    """What a phone's records lack beside the plan, in lines for the end of its report. arms, rows: {cell: its aggregate, its rows}, of the cells
    with a number. table: how many rows the tables have."""
    short, lines = [], []
    for cell, arm in arms.items():
        name = compare_screen.subject(cell[0], cell[2])
        if platform == "ios" and cell in planned:
            if why := compare_screen.short_runs(name, planned[cell], len(rows[cell]), arm["warm_n"]):
                lines.append(why)
        elif platform == "android":
            count = arm["cold_n"] if regimes[cell] == "cold" else min(arm["warm_n"], len(arm["launches"]))
            # a start that built the engine's caches is in no number, and nothing is lost by it
            built = {row["timestamp"] for row in rows[cell] if row["first_ever"] == "True"}
            if count + len(built) < planned.get(cell, 0):
                short.append((name, count, planned[cell]))
        text = (rows if replies is None else replies)[cell]
        unread = sum(not row["text_check"] for row in text) if cell[2].startswith(TEXT_TASKS) else 0
        if unread:
            lines.append(f"{unread} of the {len(text)} replies of {name} {'is' if unread == 1 else 'are'} not on record, so nobody checked "
                         f"{'it' if unread == 1 else 'them'}.")
    return compare_starts.few(short, table, told=False) + lines


def hot_runs(platform, name, arm):
    """A run that began hot can agree with the others and still have half its usual speed."""
    phone = "iPhone" if platform == "ios" else "Android phone"
    return [f"{name}: the {phone} was already hot when a run began ({' and '.join(arm['hot_start'])}), so its speeds are not a "
            "result. Let the phone cool down, then measure again."] if arm["hot_start"] else []


def report_phone(directory, manifest):
    """One phone sitting's table: each arm's numbers from render_leaderboard.arm_row in the regime its platform
    headlines (Android cold launches, iPhone warm runs), LiteRT-LM paired only with an arm in the same regime.
    Replies that no runner checked are screened here, as the sitting ran without its post step: every iPhone run's,
    by the session checker (text_screen.json), and an Android llama.cpp run's, by the same rules over its log."""
    import dashboard_job
    import session_check
    if manifest["platform"] == "ios":
        print("Reply screen (the verdict in its lines is the commit check's, not this table's):", flush=True)
        run_mac_matrix.screen_campaign(directory)
    session = directory / "SESSION.json"
    state = json.loads(session.read_text()) if session.is_file() else {}
    if state.get("verdict") not in (None, "COMPLETED"):
        print(f"Sitting verdict: {state['verdict']}, {state.get('cells_with_records')} of "
              f"{state.get('cells_expected')} cells with records")
    notes = dashboard_job.campaign_notes(str(directory)).get("flagged", []) + (state.get("flagged") or [])
    for line in dict.fromkeys(notes):
        print(f"Flagged: {line}")
    logs, rows, cells, others = {}, [], defaultdict(list), set()

    def screen(row, record):
        if (row["platform"] == "android" and not row["text_check"]
                and (row["task"] or "").startswith(session_check.TEXT_TASKS)):
            _, reply, whole = session_check.reply_text(row["source"], record, logs)
            if reply is not None:
                off = session_check.reply_rules(reply, whole)
                row["text_check"] = stored_reply.verdict("FAIL:" + ",".join(off) if off else "PASS:screen",
                                                         row["run_flags"].split(","), lambda: stored_reply.restates_the_request(reply, row["task"]))

    for row, record in stored_rows(directory):
        if not compare_extra.names_listed_file(record, manifest["files"]):
            others.add(f"Not counted: {row['runtime']} {row['model_id']}: its records do not name the listed file")
        else:
            screen(row, record)
            rows.append((row, record))
    build_summary.mark_the_models_word([row for row, _ in rows])
    for row, _ in rows:
        cells[record_cell(row)].append(build_summary.as_csv_row(row))
    # The plan is still accounted for by the final attempt.
    standing, progress = [], defaultdict(list)
    for row, record in stored_rows(directory, first_launches=False):
        if compare_extra.names_listed_file(record, manifest["files"]):
            screen(row, record)
            standing.append((row, record))
    build_summary.mark_the_models_word([row for row, _ in standing])
    for row, _ in standing:
        progress[record_cell(row)].append(build_summary.as_csv_row(row))
    requested = requested_cells(manifest)
    refused = refused_cells(requested, rows)
    told = reply_words(rows)
    starts = None
    failures = dashboard_job.campaign_notes(str(directory)).get("failures", [])
    if manifest["platform"] == "ios":
        ledger = directory / "compare-starts.tsv"
        numbers = {}
        if ledger.is_file():
            for line in ledger.read_text().splitlines():
                index, source = line.split("\t", 1)
                numbers[source] = int(index)
        starts = AppleStarts(manifest, cells, numbers, failures)
    arms = {cell: with_replies(starts.arm(cell, cells[cell]) if starts else dict(render_leaderboard.cell_row(cells[cell]), own_run=True),
                               cell, told) for cell in requested if cells[cell]}
    local, doubted = doubts(rows, arms)
    text_failed = failed_replies([*rows, *standing], local) & set(requested)
    failed_tasks = {cell[2] for cell in text_failed}
    files = {(row["runtime"], row["model_id"]): {"file": row["model_file"]} for row, _ in rows}
    regimes = {cell: render_leaderboard.headline_regime(manifest["platform"], cell[2], arm) for cell, arm in arms.items()}
    progress_arms = {cell: render_leaderboard.arm_row(progress[cell]) for cell in requested if progress[cell]}
    progress_regimes = {cell: render_leaderboard.headline_regime(manifest["platform"], cell[2], arm)
                        for cell, arm in progress_arms.items()}
    missing = unmeasured_cells(manifest, standing, {cell for cell, regime in progress_regimes.items() if regime == "cold"})
    missing = [cell for cell in missing if refused.get(cell) != TEXT_FAILED]
    wrong, rough, remarks, first = [], [], [], []
    for task in dict.fromkeys(cell[2] for cell in requested):
        print(f"\n{manifest['base']} {manifest['set']} | {manifest['platform']} {manifest['device']} | {task} | "
              f"{directory.name}")
        print("| Runtime | Model | Regime | Prefill tok/s | Decode tok/s | n | Decode spread % | Text check | "
              "CPU-capped runs |")
        print("|---|---|---|---:|---:|---:|---:|---|---|")
        results, shown_rows, keys = [], [], {}
        for cell in (cell for cell in requested if cell[2] == task):
            runtime, mid, *_ = cell
            if cell not in arms:
                print(f"| {runtime} | {mid} | — | — | — | 0 | — | {refused.get(cell, '—')} | — |")
                continue
            arm, regime = arms[cell], regimes[cell]
            if why := refused.get(cell):
                text = refused_text_label(arm, task, why)
                print(f"| {runtime} | {mid} | {regime} | — | — | 0 | — | {text} | — |")
                continue
            prefill = arm["prefill"]
            decode, count, spread = ((arm["warm"], arm["warm_n"], arm["spread"]) if regime == "warm" else
                                     (arm["cold_median"], arm["cold_n"], arm["cold_spread"]))
            words = render_leaderboard.note_beside(render_leaderboard.beside_words(arm, regime))
            unlike = compare_screen.rough_speeds(arm, PASSES[regime], regime)
            shown_rows.append(arm)
            shown = marked_speeds(arm, decode, unlike, task)
            text = text_label(arm, flags=cell in missing)
            if cell in text_failed and not arm["text_fail_n"]:
                text = TEXT_ORDER_REASON
            print(f"| {runtime} | {mid}{render_leaderboard.sampler_detail(arm)} | {regime} | {shown[0]} | {shown[1]}{words} | {count} | "
                  f"{number(spread if count else None)} | {text} | "
                  f"{arm['cpu_capped_counted_n']} counted, {arm['cpu_capped_n']} left out |")
            if cell in missing and arm.get("ceiling_fell"):
                print(f"{runtime}: {arm['ceiling_fell']}, no order")
            if cell not in missing:
                keys[runtime] = cell
                results.append((runtime, regime, prefill, decode, (runtime, arm), doubted.get(cell, [])))
                rough += [compare_screen.rough_phrase(compare_screen.subject(runtime, task), unlike)] if unlike else []
        print_table_notes(shown_rows)
        print_left_out({f"{cell[0]} {cell[1]}": arms[cell] for cell in requested if cell[2] == task and cell in arms})
        print_slower_forms(manifest["platform"], task, {r[0]: r[4] for r in results})
        judged = render_leaderboard.settled(manifest["platform"], task, {r[0]: r[4] for r in results})
        results = [(*r[:4], judged[r[0]], r[5]) for r in results]
        for runtime, regime, _, _, (_, arm), _ in results:
            replies = compare_screen.reply_lines(runtime, task, arm, regime, text_failure_reported=keys[runtime] in text_failed)
            for lines, more in zip((wrong, remarks), replies):
                lines += more
            unfit, late = compare_screen.clock_lines(runtime, task, arm)
            wrong, remarks = wrong + unfit, remarks + late
            wrong += hot_runs(manifest["platform"], compare_screen.subject(runtime, task), arm)
        if task in failed_tasks:
            print(NO_TEXT_ORDER)
        for runtime, regime, prefill, decode, one, why_one in results:
            for other, other_regime, p, d, another, why_other in results:
                if (runtime.startswith("litert-lm") and not other.startswith("litert-lm")
                        and regime == other_regime and None not in (prefill, decode, p, d)):
                    ratios = ratio_words(manifest["platform"], task, one, another, prefill / p, decode / d, why_one + why_other, PASSES[regime], regime)
                    print(f"{runtime} / {other}: {ratios}"
                          + render_leaderboard.pair_mark(manifest["platform"], task, one, another))
                    why = starts and starts.problem(keys[runtime], keys[other])
                    blocked = why_one + why_other or ([why] if why else [])
                    if task in failed_tasks and not blocked:
                        blocked = [TEXT_ORDER_REASON]
                    print_orders(manifest["platform"], task, one, another, PASSES[regime], regime, blocked)
        if task not in failed_tasks and (not starts or starts.whole(task)):
            first += print_whole_table(manifest["platform"], task, [(runtime, regime, prefill, decode, one[1], why)
                                                                    for runtime, regime, prefill, decode, one, why in results])
    for cell in (cell for cell in arms if cell not in missing):
        false, moved = compare_screen.doubt_lines(cell, [word for word in local.get(cell, []) if word != GARBLED_REPLY])
        wrong, remarks = wrong + false, remarks + moved
    if starts:
        starts.explain()
        wrong += starts.missing
    planned = planned_runs(manifest)
    if not starts or starts.legacy:
        wrong += lost_runs(manifest["platform"], planned, {cell: progress_arms[cell] for cell in progress_arms
                                                            if cell not in missing and refused.get(cell) != TEXT_FAILED},
                           progress, progress_regimes, len(requested), replies=cells)
    wrong += [f"A start has no number: {line.removeprefix('FAIL ')}." for line in failures]
    for line in sorted(others):
        print(line)
    import phone_engines
    phone_engines.print_engines(rows)
    compare_extra.print_notes(manifest["platform"], rows)
    print_failures(directory)
    if not state.get("admitted"):
        raise ValueError(f"the sitting was not admitted ({state.get('reason') or 'no SESSION.json'}): "
                         "its numbers are not a comparison")
    if missing:
        if starts:
            print("\n".join(starts.missing))
        raise ValueError("incomplete comparison cells: " + ", ".join(" ".join(cell) for cell in missing))
    return compare_screen.Checks(list(dict.fromkeys(wrong)), rough, list(dict.fromkeys(remarks)), "phone", (*first, *(() if planned.keys() >= arms.keys() else (
        "How many starts were planned is not on record, so a start that left nothing behind is not missed here.",))),
                                 text_failure_lines(text_failed, files))


def print_mac_engines(records):
    """The engine versions the records name, and what this checkout pins otherwise."""
    engines = {row["runtime"]: row["engine_version"] for row, _ in records if row["engine_version"]}
    if records:
        print(f"Engines: {mac_program.engines_line(engines, ROOT)}")
    for words in sorted({build_words(build_summary.record_arm(record)) for _, record in records} - {""}):
        print(f"LiteRT-LM here is a {words}.")


@profile_next.closes
def report_campaign(directory, mac=None):
    manifest_path = directory / "compare.json"
    if not directory.is_dir() or not manifest_path.is_file():
        raise ValueError("no comparison is in this folder. --report takes the folder with compare.log and "
                         "compare.json in it, which a comparison names on its first and last lines")
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict):
        raise ValueError(f"{manifest_path}: invalid comparison manifest")
    if manifest.get("platform") in PHONE_PLATFORMS:
        return report_phone(directory, manifest)
    if manifest.get("platform") == "linux-cpu":
        import run_linux_cpu  # imports this module
        return run_linux_cpu.report(directory, manifest)
    if manifest.get("platform") == "windows":
        import run_windows_pc
        return run_windows_pc.report(directory, manifest)
    for note in form_notes(manifest["files"]):
        print(note)
    files = {run_mac_matrix.identity_of(f): f for f in manifest["files"]}
    target_set = manifest.get("set")
    if not (directory / "artifact_hashes.json").is_file():  # the run writes it at its end
        done = {cell_key((record.get("runtime"), (record.get("model") or {}).get("id")), record.get("task"), bench_common.prompt_of_record(record))
                for _, record, _ in run_mac_matrix.campaign_records(directory)}
        planned = len(requested_cells(manifest)) + bool(manifest.get("anchor"))
        raise ValueError(f"stopped after {min(len(done), planned)} of {planned} measurements; there is no report")
    if mac is None:
        records = list(comparison_rows(directory, manifest, run_mac_matrix.captured_hashes(directory)))
        mac = mac_checks(directory, manifest, records)
    records, told, doubted, flagged = mac.records, mac.told, mac.reasons, mac.flagged
    refused = refused_cells(requested_cells(manifest), records)
    failed_tasks = {cell[2] for cell in mac.text_failed}
    groups, asked, first = defaultdict(lambda: defaultdict(list)), [], []
    for row, record in records:
        identity = row["runtime"], row["model_id"]
        group = (row["campaign"], row["platform"], row["device"], row["task"],
                 row["context_tokens"], row["prompt_version"], manifest["base"], target_set,
                 recipe_key(compare_extra.same_words(record), manifest))
        groups[group][(*identity, row["model_file"], *bench_common.prompt_of_record(row))].append(build_summary.as_csv_row(row))
    for (campaign, platform, device, task, context, prompt, base, set_name, _), arms in sorted(
            groups.items(), key=lambda x: str(x[0])):
        print(f"\n{base} {set_name} | {platform} {device} | {task} | ctx={context} | "
              f"prompt={prompt or 'default'} | {campaign}")
        print("| Runtime | Warm prefill tok/s | Warm decode tok/s | Warm n | Decode spread % | Text check | File | Bits |")
        print("|---|---:|---:|---:|---:|---|---|---|")
        results, read, keys = [], {}, {}
        for identity, rows in sorted(arms.items(), key=lambda x: (x[0][0] not in model_files.RUNTIMES, str(x[0]))):
            # Every aggregate, including the text-check counts, comes from arm_row.
            runtime, mid, recorded_file, *mode = identity
            cell = keys[runtime, mid] = cell_key((runtime, mid), task, mode)
            arm = with_check(with_replies(mac.starts.arm(cell, rows), cell, told), cell, flagged)
            if texts := mac.arms[cell].get("long_texts"):
                arm["long_texts"] = texts
            read[f"{runtime} {mid}"] = arm
            file = files[runtime, mid]
            bits, ref = bit_label(file["bits"]), file["ref"]
            name = compare_screen.column(file) if file.get("name") else runtime     # which names an engine's backend too
            name = " ".join((name, *mode))
            text = text_label(arm, flags=True)
            if cell in mac.text_failed and not arm["text_fail_n"]:
                text = TEXT_ORDER_REASON
            if why := refused.get(cell):
                print(f"| {name} | — | — | 0 | — | {refused_text_label(arm, task, why)} | {ref} | {bits} |")
                continue
            words = render_leaderboard.note_beside(render_leaderboard.beside_words(arm, "warm"))
            words += f" {mark}" if (mark := render_leaderboard.beside_mark(platform, runtime, arm)) else ""
            prefill, decode = marked_speeds(arm, arm["warm"], compare_screen.rough_speeds(arm), task)
            print(f"| {name} | {prefill} | {decode}{words} | {arm['warm_n']} | "
                  f"{number(arm['spread']) if arm['warm_n'] else '—'} | {text} | {ref}{render_leaderboard.sampler_detail(arm)} | {bits} |")
            results.append((file, (runtime, arm), doubted.get(cell, [])))
        print_table_notes([a for _, (_, a), _ in results])
        print_left_out(read)
        print_slower_forms(platform, task, {n: side for n, (_, side, _) in enumerate(results)})
        if task in failed_tasks:
            print(NO_TEXT_ORDER)
        judged = render_leaderboard.settled(platform, task, {n: side for n, (_, side, _) in enumerate(results)})
        results = [(file, judged[n], why) for n, (file, _, why) in enumerate(results)]
        for file, one, why_one in results:
            for their, other, why_other in results:
                own = one[0] == other[0]        # the two files of one engine, each pair once
                if not (file.get("name") and file["number"] < their["number"] if own else one[0] == "litert-lm"):
                    continue
                names = (file["name"], their["name"]) if own else [compare_screen.with_file(compare_screen.called(side[0]), side_file)
                                                                   for side_file, side in ((file, one), (their, other))]
                heads = names if own else (compare_screen.with_file("LiteRT-LM", file), compare_screen.with_file(other[0], their))
                print(f"{' / '.join(heads)} ({file['ref']} / {their['ref']}): {prefill_ratio(one, other, names if own else ())}, "
                      f"decode {ratio(one[1]['warm'], other[1]['warm'], 'decode_tps', one, other)}"
                      + render_leaderboard.pair_mark(platform, task, one, other))
                why = mac.starts.problem(*(keys[run_mac_matrix.identity_of(side)] for side in (file, their)))
                if any(len(side[1]["launches"]) < mac.starts.rounds for side in (one, other)):
                    why = "too few starts"
                blocked = why_one + why_other or ([why] if why else [])
                if task in failed_tasks and not blocked:
                    blocked = [TEXT_ORDER_REASON]
                print_orders(platform, task, one, other, doubted=blocked, names=names if file.get("name") or their.get("name") else ())
                if own and not blocked:
                    asked += [(f"On {compare_screen.on_task(task)}", platform, task, [(*side, side[1]) for side in (one, other)],
                               metric, names, "runs") for metric in ("prefill_tps", "decode_tps")]
        if task not in failed_tasks and mac.starts.whole(task) and all(
                len(arm["launches"]) >= mac.starts.rounds for _, (_, arm), _ in results):
            first += print_whole_table(platform, task, [(rt, "warm", arm["prefill"], arm["warm"], arm, why) for _, (rt, arm), why in results])
    mac.starts.explain()
    answer, gain = [faster_line(*one) for one in asked], small_gain(asked)
    print("".join(f"{line}\n" for line in gain), end="")
    print_named(files.values())
    print_failures(directory)
    print_mac_engines(records)
    compare_extra.print_notes("mac", records)
    for line in mac_host_busy.beside_runs(record for _, record, _ in run_mac_matrix.campaign_records(directory, first_launches=True)):
        print(line)
    return mac.checks._replace(found=(*answer, *gain, *first))


def record_folder(path):
    """The folder of a comparison's records: the one named, or the one that lies in it, two levels down."""
    directory = path.expanduser().resolve()
    inside = [] if (directory / "compare.json").is_file() else list(directory.glob("raw/*/compare.json"))
    return inside[0].parent if len(inside) == 1 else directory


def report(path, private):
    """The tables of one stored comparison, or of all private ones, each with the line it ends with -> the exit code."""
    if private:
        root = Path.home().resolve() / ".cache/edge-llm-bench/compare"
        paths = [directory for campaign in (sorted(root.iterdir()) if root.is_dir() else [])
                 if ((directory := campaign / "raw" / campaign.name) / "compare.json").is_file()]
    else:
        paths = [record_folder(path)]
        if not paths[0].exists() and str(path) == path.name:  # the name of a comparison in the user's cache
            named = locations(path.name, True)[1] / path.name
            paths = [named] if named.is_dir() else paths
    if not paths:
        raise ValueError("no measured run is in this folder")
    code, failures = 0, []
    for directory in paths:
        try:
            checks = report_campaign(directory)
        except ValueError as exc:
            line = f"{directory.name}: {exc}"
            if (str(exc).startswith("incomplete comparison cells") and (directory / "compare.log").is_file()
                    and not (directory / "artifact_hashes.json").is_file()):   # written when a run has ended well
                line += (f". The run stopped before its end. {directory / 'compare.log'} has what the programs printed. "
                         "A comparison cannot be continued: run the same ./bench compare command again to start a new one")
            failures.append(line)
            continue
        print(compare_screen.ending(checks, directory / compare_screen.LOG))
        code = max(code, compare_screen.exit_code(checks))
    if failures:
        raise ValueError("\n".join(failures))
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(prog=typed("./bench compare"), description=DESCRIPTION, epilog=typed(EXAMPLES),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model", nargs="?", help="a short name of --list, or ORG/NAME of a model on the Hugging Face Hub. With a "
                                                 "--file for each runtime, any name of your own")
    parser.add_argument("--default-forms", action="store_true", help="use the usual files and settings, not those that a trial on this Mac found fastest")
    parser.add_argument("--list", action="store_true", help="print the models that this computer can compare")
    parser.add_argument("--set", choices=list(model_files.SETS), default="w8",
                        help="the bits of the weights: w4 = 4, w8 = 8; w4e8 = 4 with an 8-bit token embedding; w4h8 = the same "
                             "with an 8-bit output head too (default: %(default)s)")
    parser.add_argument("--native-prompt", choices=("text", "fill"), help="message for LiteRT-LM fixed-length benchmarks")
    parser.add_argument("--device", help="another device than this computer: a phone, by the names in docs/compare.md")
    parser.add_argument("--file", action="append", default=[], metavar="RUNTIME=PATH",
                        help="a file of your own for one runtime: litert-lm, llama.cpp or mlx-swift; on a Mac executorch or core-ai too. "
                             "Twice for the same runtime of the first three: the two files are compared with each other")
    parser.add_argument("--private", action="store_true", help="on a Mac: keep the records out of this checkout")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="say what would run, how long it takes and what is missing; measure "
                                                             "nothing. With --verbose, the plan as the programs read it")
    mode.add_argument("--fetch", action="store_true", help="download what is missing, and measure nothing")
    parser.add_argument("--now", action="store_true",
                        help="do not wait. On Linux: measure on a busy machine too, and mark the numbers as no result. On a Mac "
                             "that queues its measurements: start at once")
    parser.add_argument("--quick", action="store_true",
                        help="on a computer or iPhone: one start of each engine for a task instead of three. The report has "
                             "the numbers and does "
                             "not say who is faster")
    parser.add_argument("--verbose", action="store_true",
                        help="on a Mac or Linux: print everything the programs print, not only the lines for a reader")
    parser.add_argument("--minutes", type=float,
                        help="on Windows: begin no start that would end later than this many minutes from now")
    parser.add_argument("--threads", type=int, metavar="N",
                        help="on Windows: N CPU threads for each engine, instead of its own default. Only when both have "
                             "the same number does the report say who is faster on the CPU")
    parser.add_argument("--report", nargs="?", const="", metavar="FOLDER",
                        help="print the report of an earlier comparison again: the folder that holds its compare.log")
    args = parser.parse_args(argv)
    args.device = DEVICE_WORDS.get(args.device, args.device) or this_computer()
    try:
        if args.report is None and args.device is None:
            raise ValueError(f"this computer ({this_system.system()} {this_system.machine()}) is not one that compare can "
                             "measure: it takes a Mac with Apple silicon, a Linux computer or a Windows PC with an x86-64 "
                             "processor, or a phone.")
        if args.list and args.report is None:
            print_models(args.device)
            return 0
        if args.report is not None:
            if (args.model or args.file or args.dry_run or args.fetch or args.now or args.quick or args.minutes
                    or args.threads is not None or bool(args.report) == bool(args.private)):
                parser.error("--report takes one folder, the one that holds compare.log, or --private")
            return report(Path(args.report) if args.report else None, args.private)
        else:
            if not args.model:
                parser.error(typed("name a model, for example Qwen/Qwen3-0.6B. All names: ./bench compare --list"))
            return prepare(args) or 0
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(typed(f"compare: {exc}"), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("compare: stopped.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())

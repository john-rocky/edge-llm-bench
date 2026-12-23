#!/usr/bin/env python3
"""Compare a model's same-bits files in one session on one device.

docs/compare.md is the user's page. The Mac (--device m4max) runs the selected files in the foreground, or through its
timing queue when the machine has one (--now starts at once all the same). A phone (--device s26, pixel8a,
pixel11pro, iphone18pro) runs the model list's own rows for that device, byte for byte, as one ordinary
dashboard-job sitting (scripts/dashboard_job.py --cells: preflight, hold, session anchor, admission), after the
Android phone's size line is checked. A comparison's campaign folders hold compare.json, so the public summary
leaves them out; --report prints one folder's numbers. A Linux x86-64 host (--device linux-cpu) runs the
llama.cpp and LiteRT-LM files on its CPU through scripts/run_linux_cpu.py.

Scope: honest operator mistakes and the record shapes written by the Mac runners.
Out of scope: deliberately setting TMPDIR under results/, redirecting links or
swapping files during a sitting (review findings 1 and 3).
"""
import argparse
from collections import defaultdict
import contextlib
import datetime
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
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
from bench_common import atomic_write
import bench_setup
import build_summary
import cell_gate
import compare_screen
import dashboard_plan
import mac_program
import measured_files
import model_bits
import model_files
import model_list
import render_dashboard
import render_leaderboard
import run_flags
import run_mac_matrix
import validate_cells

ROOT = model_list.ROOT
TASKS = model_list.TASKS["mac"]
DEFAULT_RUN_SECONDS = {
    "litert-lm": 60,
    "llama.cpp": 30,
    "mlx-swift": 30,
}
TEXT_TASKS = ("short-chat", render_leaderboard.LONG_CONTEXT_TASK_PREFIX)
NATIVE_COUNTS = re.compile(r"native-benchmark-(\d+)x(\d+)")
UNFINISHED = "the measurement did not finish"
DEVICE = "m4max"    # --device without a word: the Mac of the model list, which stands for this Mac
MEMORY_SHARE = 0.6  # of the Mac's memory, the largest file the direct form starts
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
        duration = run_seconds(record.get("metrics") or {})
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
        # A LiteRT-LM cell names repo/name/file; its records name the repo/name
        observed = history.get((runtime, mid, task), history.get((runtime, "/".join(mid.split("/")[:2]), task),
                                                                task_history.get((runtime, task))))
        seconds = observed if observed is not None else DEFAULT_RUN_SECONDS[runtime]
        total += runs * (seconds + RUN_OVERHEAD_SECONDS) + cooldown
        print(f"Hold estimate {runtime} {mid} {task}: {runs} x ({seconds:g}s + {RUN_OVERHEAD_SECONDS}s) "
              f"({'history' if observed is not None else 'default'}) + {cooldown}s cooldown")
    hold = math.ceil(total * HOLD_MARGIN + HOLD_SETUP_SECONDS)
    print(f"Hold-max: {hold}s ({total:g}s cells + {HOLD_MARGIN - 1:.0%} margin "
          f"+ {HOLD_SETUP_SECONDS}s setup/cleanup)")
    return hold


def resolve_model(base):
    data = model_list.load()
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    model = next((m for m in data["models"] if m["base"].casefold() == base.casefold()), None)
    if model is None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", base):
            raise ValueError("expected ORG/NAME")
        # Supplying known makes add a purely in-memory discovery, including its bit cache.
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        try:
            model = model_list.add(data, base, ["pipeline"], None, today, known=known)
        except urllib.error.HTTPError as exc:
            # The Hub answers 401 for a repo that does not exist, as for one it does not show to this caller.
            if exc.code in (401, 403, 404) and base in (exc.url or ""):
                raise ValueError(f"{base}: the Hugging Face Hub has no such model, or it is gated "
                                 f"(HTTP {exc.code})") from None
            raise
    return data, model, known


def bit_label(bits):
    widths = ", ".join(f"{g} {model_bits.group_width(bits, g)}"
                       for g in ("body", "head", "embedding", "ple")
                       if model_bits.group_width(bits, g) is not None)
    return f"{widths}; {bits['bpw']} bits/weight"


def overrides(values, target_set):
    found = {}
    for value in values:
        runtime, sep, name = value.partition("=")
        if not sep or not name:
            raise ValueError("--file expects RUNTIME=PATH")
        if runtime in found:
            raise ValueError(f"duplicate --file for {runtime}")
        path = Path(name).expanduser().absolute()
        if not path.exists():
            raise ValueError(f"local file not found: {path}")
        if runtime not in model_files.RUNTIMES:
            raise ValueError(f"{runtime}: model_bits has no same-bits reader for this runtime "
                             "(ExecuTorch .pte is currently unsupported)")
        try:
            if path.suffix == ".gguf" and not path.is_dir():
                names = model_bits.shard_names(path.name, (p.name for p in path.parent.iterdir()))
                if path.name not in names:
                    raise ValueError("requested file is not a member of its named GGUF split")
            bits = model_bits.read_model(str(path))
        except model_files.UNREADABLE as exc:
            raise ValueError(f"{path}: cannot read bits: {exc}") from exc
        actual = model_files.set_of(bits)
        if actual != target_set:
            raise ValueError(f"{runtime} {path}: requested set {target_set}, read set "
                             f"{actual or 'none'} ({bit_label(bits)})")
        if bits["format"] != model_files.FORMATS[runtime]:
            raise ValueError(f"{runtime}: expected {model_files.FORMATS[runtime]}, read {bits['format']}")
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
        found[runtime] = {"runtime": runtime, "local": str(path), "file": primary,
                          "bytes": sum(p.stat().st_size for p in files), "shards": len(files),
                          "set": actual, "bits": bits, "ref": str(path),
                          "parts": [p.name for p in files],
                          "sha256": answer_check.content_key(path)}
    return found


def select_files(model, known, target_set, local, platform="mac"):
    selected = []
    for runtime in model_files.RUNTIMES:
        if runtime in local:
            selected.append(local[runtime])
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
            reason = slot if isinstance(slot, dict) else {}
            print(f"{runtime}: missing from {target_set}: {reason.get('missing', 'no public file')}")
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


def tracked_cells(model, selected):
    """Read the tracked same-bits blocks, matching their annotated file references."""
    header = f"# --- {model['name']} {selected[0]['set']} ---"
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


def make_cells(model, selected, campaign):
    tracked = tracked_cells(model, selected)
    compiled = None
    catalog = {}
    for file in selected:
        runtime = file["runtime"]
        if "local" in file:
            file["repo"] = f"local/{campaign}-{runtime}"
            mid = file["repo"]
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
        fields = {"id": mid, "displayName": f"{model['name']} ({file['set']})",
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
    for task in TASKS:
        for file in selected:
            if (file["runtime"], task) in tracked:
                rows.append(tracked[file["runtime"], task])
                continue
            options = ["runs=4"]
            if file["bytes"] > model_list.HEAVY_BYTES:
                options.append("cooldown=60")
            options.append("context-tokens=2048")
            if "local" in file:
                options.append("local=1")
            rows.append(" ".join(["mac", file["runtime"], file["model_id"], task, *options]))
    cells = "\n".join([model_list.MAC_ANCHOR, *rows]) + "\n"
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


def run_command(campaign, plan, raw, summary):
    """The Mac runner over the plan's cells, with the staged inputs only."""
    home = plan / "models/.home"
    hf_home = home / ".cache/huggingface"
    cache = hf_home / "hub"
    return ["env", *mac_program.runner_env(mac_program.find(ROOT)),
            *([f"BENCH_LITERT_CACHE_DIR={plan / 'models' / CACHES}"] if caches_with_the_models() else []),
            f"BENCH_RAW_ROOT={raw}", f"BENCH_EXTRA_CATALOG={plan / 'catalog.json'}",
            f"BENCH_MODELS_DIR={plan / 'models'}", f"HF_HUB_CACHE={cache}",
            f"HF_HOME={hf_home}", f"BENCH_MODEL_HOME={home}",
            "HF_HUB_OFFLINE=1", "ROUNDS=1",
            sys.executable, str(ROOT / "scripts" / "run_mac_matrix.py"), str(plan / "compare.cells"),
            "--campaign", campaign, "--summary-dir", str(summary), "--cleanup-staged"]


def memory_bytes():
    """This Mac's memory."""
    return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True))


def require_memory(files):
    """Refuse a file that takes more than MEMORY_SHARE of this Mac's memory. The model list's own limit for the Mac is
    set for one machine and stays for the queue's runs."""
    memory = memory_bytes()
    for file in files:
        if file["bytes"] > MEMORY_SHARE * memory:
            raise ValueError(f"{file['ref']} is {file['bytes'] / 1e9:.1f} GB, more than {MEMORY_SHARE:.0%} of this "
                             f"Mac's memory ({memory / 1e9:.1f} GB)")


def caches_with_the_models():
    """Whether LiteRT-LM's caches go into the run's own folder, beside the model links, and are removed with them. A
    released program takes that folder, unless the user names another one."""
    program = mac_program.find(ROOT)
    return not os.environ.get("BENCH_LITERT_CACHE_DIR") and program is not None and mac_program.released(program)


def cache_need(files):
    """(folder, bytes) of the caches LiteRT-LM writes while it runs: the weights in the GPU's layout and the GPU
    programs. The runner removes the weights after each launch (bench_matrix_mac.sh drop_big_caches). llama.cpp and MLX
    write none."""
    folder = (Path.home() if caches_with_the_models() else
              Path(os.environ.get("BENCH_LITERT_CACHE_DIR") or mac_program.temporary_folder()))
    return folder, int(CACHE_SHARE * max((file["bytes"] for file in files if file["runtime"] == "litert-lm"), default=0))


def disk_line(files):
    folder, need = cache_need(files)
    where = "the run's own folder" if caches_with_the_models() else folder
    return ("Disk: the model files are linked, not copied." +
            (f" LiteRT-LM writes up to about {need / 1e9:.1f} GB of caches to {where} while it runs." if need else ""))


def require_disk(files):
    """Refuse a run whose caches would fill the disk. A run in the queue starts later, on another free space."""
    folder, need = cache_need(files)
    free = shutil.disk_usage(folder).free
    if need and free < need + SPARE_BYTES:
        raise ValueError(f"The disk has {free / 1e9:.1f} GB free. LiteRT-LM writes up to about {need / 1e9:.1f} GB of "
                         f"caches while it runs, and {SPARE_BYTES / 1e9:.0f} GB should stay free: free some space, then "
                         "run the command again.")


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
                if finished:
                    show_report(directory, screen)
                return rc if rc > 0 else 128 - rc
        return show_report(directory, screen)
    except compare_screen.Stopped as exc:
        print(f"compare: {screen.stopped()}", file=sys.stderr)
        return 128 + exc.args[0]
    finally:
        screen.log.close()


def show_report(directory, screen):
    """The checks in one line, the report, and where the log is -> the exit code."""
    if screen.verbose:
        report(directory, False)
        return 0
    manifest = json.loads((directory / "compare.json").read_text())
    records = list(comparison_rows(directory, manifest, run_mac_matrix.captured_hashes(directory)))
    problems = speed_problems(manifest, records)
    problems.update({key: f"{reason}, in the repeat too" for key, (kind, reason) in screen.flagged.items()
                     if kind == "HOT" and problems.get(key) == UNFINISHED})  # hot runs are recorded, not compared
    arms = {row.key: warm_arm(found) for row in screen.rows
            if (found := [build_summary.as_csv_row(r) for r, _ in records
                          if (r["runtime"], r["model_id"], r["task"]) == row.key])}
    runs = {row.key: speed[0] for row in screen.rows if (speed := read_speed(directory, row))}
    import dashboard_job
    failed = {tuple(line.split()[1:4]) for line in dashboard_job.campaign_notes(str(directory)).get("failures", [])}
    screen.say()
    for line in compare_screen.verdict(screen.rows, arms, problems, screen.flagged, screen.repeats, runs, failed):
        screen.say(line)
    try:
        with contextlib.redirect_stdout(screen.out):
            report(directory, False)
    except ValueError:
        if not problems:
            raise
        screen.closing()
        return 2
    screen.closing()
    return 0


def read_speed(directory, row):
    """(runs, prefill, decode) of one measurement of the plan, from the records written so far, as the report's
    aggregate reads them; None without a record."""
    rows = []
    for source, record, _ in run_mac_matrix.campaign_records(directory):
        if (record.get("runtime"), (record.get("model") or {}).get("id"), record.get("task")) == row.key:
            found = build_summary.device_row(source, record, {}, raw_dirs=[str(directory.parent)])
            if found is not None:
                rows.append(build_summary.as_csv_row(found))
    if not rows:
        return None
    arm = warm_arm(rows)
    return len(rows), arm["prefill"], arm["warm"]


def warm_arm(rows):
    """arm_row's aggregate with the prefill speed and its spread of the warm runs alone, or without one."""
    arm = render_leaderboard.arm_row(rows)
    if arm["prefill_regime"] == "warm":
        return arm
    prefill = dict(prefill=None, prefill_spread=0.0)
    if not arm["prefill_regime"] and arm["warm_n"] and rows[0]["platform"] not in render_leaderboard.REGIME:
        # arm_row pools prefill over both regimes on a platform REGIME does not name (Linux CPU);
        # the warm prefill is arm_row's over the warm runs alone, as REGIME "warm" would select.
        warm = render_leaderboard.arm_row([r for r in rows if r["cold_run"] == "False"])
        prefill = {key: warm[key] for key in prefill}
    return {**arm, **prefill}


def prefill_ratio(left, right):
    """The prefill part of a ratio line for two (runtime, arm): none when the runs of either do not agree."""
    apart = [f"{compare_screen.NAMES.get(runtime, runtime)}'s are {arm['prefill_spread']:.1f} % apart" for runtime, arm in (left, right)
             if arm["prefill_spread"] > render_leaderboard.SPREAD_FLAG]
    if apart:
        return f"no prefill ratio (of the prefill speeds, {' and '.join(apart)})"
    prefill, other = left[1]["prefill"], right[1]["prefill"]
    return f"prefill {number(prefill / other if prefill is not None and other else None)}x"


def speed_problems(manifest, records):
    """{requested cell without a number: why, in a reader's words}. The cells are unmeasured_cells' own."""
    checks, ran = defaultdict(list), defaultdict(int)
    for row, _ in records:
        ran[row["runtime"], row["model_id"], row["task"]] += 1
        if (row["task"] or "").startswith(TEXT_TASKS):
            checks[row["runtime"], row["model_id"]].append(row["text_check"] or "")
    refused = refused_cells(requested_cells(manifest), records)
    problems = {}
    for cell in unmeasured_cells(manifest, records):
        answers = checks[cell[:2]]
        if answers and all(answer.startswith("FAIL") for answer in answers):
            why = (f"all {len(answers)} answers to the long text failed the check for empty, repeating or off-topic text, "
                   "and a fast wrong answer is not a result")
        elif not ran[cell]:
            why = UNFINISHED
        elif cell in refused:
            why = ("the engine ran another number of tokens than the benchmark asks for"
                   if refused[cell].startswith("no number: ran") else "its answers to the long text were not checked")
        else:
            why = "none of its runs can be counted"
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
            # The queue's status board shows this note as the entry's owner; COMPARE_OWNER names the caller.
            "--note", f"{os.environ.get('COMPARE_OWNER') or 'compare.py (owner not named: set COMPARE_OWNER)'}"
                      f": same-bits comparison {label}",
            # The host queue asks every timing which speed work it serves; this one lines up runtimes.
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
    fallback = json.loads((scripts_root / "models/mlx-swift-types.json").read_text())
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


def left_out(model, target_set, files):
    """[(runtime, why)] of the runtimes that have no file in this comparison."""
    slots = model["sets"].get(target_set, {})
    return [(runtime, (slots[runtime].get("missing") if isinstance(slots.get(runtime), dict) else None)
             or "there is no public file with these bits")
            for runtime in model_files.RUNTIMES if runtime not in {file["runtime"] for file in files}]


def engine_versions():
    """The versions the Mac program names, {} without one."""
    try:
        program = mac_program.find(ROOT)
    except ValueError:  # $YS_BIN names no file: the run itself says so
        program = None
    return mac_program.versions(program.pins) if program else {}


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
        if not isinstance(model_type, str) or model_type not in mlx_types():
            reason = f"unsupported model type: {model_type!r} (pinned mlx-swift-lm)"
            dropped.append({"runtime": file["runtime"], "ref": file["ref"], "reason": reason})
            print(f"Dropped mlx-swift {file['ref']}: {reason}")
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


def mlx_complete(directory):
    """Check the model and tokenizer, including every indexed weight shard."""
    try:
        if not all(present(directory / name) for name in ("config.json", "tokenizer_config.json")):
            return False
        if not (present(directory / "tokenizer.json") or present(directory / "tokenizer.model")
                or all(present(directory / name) for name in ("vocab.json", "merges.txt"))):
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
    except (OSError, ValueError, KeyError, TypeError):
        return False


def verified_source(file, directory):
    try:
        complete = (all(present(directory / name) for name in model_list.shards(file))
                    if file["file"] else mlx_complete(directory))
        return complete and answer_check.content_key(directory / file["file"]) == file["sha256"]
    except (OSError, ValueError):
        return False


def named_content(file, directory):
    """The content key of a snapshot folder as far as the names of its blobs tell it (small files are read), None when
    one of them does not."""
    try:
        names = (model_list.shards(file) if file["file"] else
                 model_bits.mlx_shards([p.name for p in directory.iterdir()])
                 + [name for name in model_bits.MLX_SIDE_FILES if (directory / name).exists()])
        shas = {Path(name).name: measured_files.blob_sha256(directory / name)
                or (answer_check.sha256(directory / name) if (directory / name).stat().st_size <= measured_files.SMALL
                    else None) for name in names}
    except (OSError, ValueError):
        return None
    return model_bits.content_key(shas) if shas and all(shas.values()) else None


def cached_sources(file):
    """The repo's snapshot folders that can hold the selected content: the pinned revision's first, then those whose
    blobs are named as this content. A later commit that did not touch the file is another folder with the same bytes."""
    pinned = snapshot(file)
    yield pinned
    for directory in measured_files.snapshots((file["model_id"] if file["runtime"] == "mlx-swift" else file["repo"]),
                                              str(hub_cache())):
        if Path(directory) != pinned and named_content(file, Path(directory)) == file["sha256"]:
            yield Path(directory)


def published_source(file):
    # The comparison home supplies its own main ref for a detached MLX revision.
    ordinary = [] if file["runtime"] == "mlx-swift" else [model_directory(file)]
    return next((directory for directory in (*ordinary, *cached_sources(file))
                 if verified_source(file, directory)), None)


def stage_published(file, root):
    """Stage verified local inputs only; no Hub requests in the queue path."""
    source = Path(file["source_directory"]) if "source_directory" in file else published_source(file)
    if source is None or not verified_source(file, source):
        raise ValueError(f"{file['ref']}: local model missing or incomplete; run compare --fetch")
    dest = run_mac_matrix.artifact_directory(root, file)
    if file["file"]:
        dest.mkdir(parents=True)
        for name in model_list.shards(file):
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            link_file(source / name, target)
    else:
        shutil.copytree(source, dest, copy_function=link_file)


def fetch_published(file):
    """Populate a revision-addressed snapshot without changing ordinary model selection."""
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
            revision, available = model_bits.hub_files(file["repo"], file["revision"])
            if revision != file["revision"]:
                raise ValueError(f"{file['ref']}: selected revision changed")
            names = (model_list.shards(file) if file["file"] else
                     model_bits.mlx_shards(available) + [n for n in model_bits.MLX_SIDE_FILES if n in available])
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
                url = f"{model_bits.HUB}/{file['repo']}/resolve/{revision}/{quote(name)}"
                with model_bits.open_hub(url) as source, atomic_write(path, "wb") as target:
                    shutil.copyfileobj(source, target)
                    size = available[name]["size"]
                    if size is not None and target.tell() != size:
                        raise ValueError(f"{file['ref']}: incomplete download of {name}")
    if not verified_source(file, dest):
        raise ValueError(f"{file['ref']}: fetched model is incomplete or does not match selected content")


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


def missing_models(files, anchor):
    required = files + ([anchor] if anchor else [])
    return [file for file in required if "local" not in file and published_source(file) is None]


def fetch_command(args):
    command = [sys.executable, str(ROOT / "scripts/compare.py"), args.model,
               "--set", args.set, "--device", args.device, "--fetch"]
    if args.private:
        command.append("--private")
    for override in args.file:
        command.extend(["--file", override])
    return shlex.join(command)


def bench_command(args, *mode):
    """This comparison as a person types it."""
    return shlex.join(["./bench", "compare", args.model, "--set", args.set,
                       *(["--device", args.device] if args.device != DEVICE else []),
                       *(["--private"] if args.private else []),
                       *(word for file in args.file for word in ("--file", file)), *mode])


def not_here(missing, args):
    return (f"{compare_screen.file_count(missing)} {'is' if len(missing) == 1 else 'are'} not here yet. "
            f"Download first: {bench_command(args, '--fetch')}")


def fetch_missing(files, args, screen, anchor=None):
    """Download the model files that are not here. What stops a download is one line that says what to do; the files
    that are complete stay."""
    again = bench_command(args, "--fetch")
    missing = missing_models(files, anchor)
    chosen = [file["ref"] for file in files]
    if missing:
        screen.say(f"Downloading {compare_screen.file_count(missing)}.")
    for number, file in enumerate(missing, 1):
        size = f" ({bench_setup.megabytes(file['bytes'])})" if file.get("bytes") else ""
        print(f"Fetching {file['ref']}{size}", flush=True)
        screen.say(f"{number} of {len(missing)}  {compare_screen.name_of(file)}"
                   + ("" if file["ref"] in chosen else ": the small model that every comparison runs first, as a reference"))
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
        if "local" in file:
            stage_local(file, root)
        else:
            stage_published(file, root)
        staged = run_mac_matrix.artifact_path(root, file)
        digest = answer_check.content_key(staged)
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


def write_plan(plan, raw, campaign, cells, catalog, model, selected, target_set, private, dropped=()):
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
    stage_models(plan / "models", files)
    try:
        campaign_dir = raw / campaign
        campaign_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        manifest = {"base": model["base"], "set": target_set, "thinking": model.get("thinking"), "files": selected,
                    "catalog_sha256": answer_check.sha256(plan / "catalog.json"), "anchor": anchor, "dropped": dropped}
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
    if sys.platform != "darwin":
        raise ValueError("phone sittings start on the Mac the phones are attached to; use --dry-run here")
    rc = subprocess.run([*command, "--dry-run"], cwd=ROOT).returncode
    if rc:
        raise ValueError(f"the phone run did not start; the job's last lines say why (exit {rc})")
    with (plan / "sitting.log").open("ab") as log:
        return subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True).pid


def prepare_phone(args, data, model):
    device = data["devices"][args.device]
    platform = device["platform"]
    for given, why in ((args.file, "--file: a phone sitting runs the model list's files only"),
                       (args.private, "--private: a phone sitting writes its records as every dashboard-job sitting"),
                       (args.fetch, "--fetch: stages Mac inputs only"),
                       (args.now, "--now: for the Mac's queue; a phone run always starts at once")):
        if given:
            raise ValueError(why)
    anchor, rows, reasons = device_rows(data, model, args.set, platform)
    print(f"Device: {args.device} ({platform}); the model list's {platform} rows of {model['name']} {args.set}: "
          f"{len(rows)}")
    for reason in reasons:
        print(f"  {reason}")
    if not rows:
        raise ValueError(f"{args.device}: the model list writes no {args.set} row of {model['base']}")
    for row, file in rows:
        print(f"  {row}\n    file: {model_list.ref_of(file)} ({file['bytes']} bytes)")
    catalog = tracked_catalog(args.device, platform, bool(model.get("weekly_round")))
    kept, notes = screen_rows(data, rows, args.device, catalog)
    if platform == "android":
        print(f"Size line {args.device}: {size_line(args.device)} bytes ({size_line_path()})")
    else:
        print(f"Size line {args.device}: the model list's {device['max_file_bytes']} bytes (its rows)")
    for note in notes:
        print(f"  {note}")
    runtimes = {row.split()[1] for row, _ in kept}
    if len(runtimes) < 2:
        raise ValueError(f"{args.device}: {len(runtimes)} runtime left after the screen above; "
                         "at least two are needed for a comparison")
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
    suffix = f"compare-{slug}-{args.set}-{uuid.uuid4().hex[:8]}"
    plan = run_mac_matrix.comparison_root(f"{datetime.date.today()}-{suffix}-{args.device}")
    head = [f"# compare.py: {model['name']} ({model['base']}) {args.set} on {args.device}, one dashboard-job sitting.",
            "# The session anchor row and the model list's rows for this device, each byte for byte.",
            *(f"# {note}" for note in notes)]
    cells = "\n".join([*head, "", anchor, *(row for row, _ in kept)]) + "\n"
    command = phone_command(args.device, plan, suffix, catalog)
    print(f"Thinking: {model.get('thinking') if model.get('thinking') is not None else 'model default'}")
    print(f"Cells ({plan / 'compare.cells'}):\n{cells}", end="")
    print(f"Queue: {shlex.join(command)}")
    if args.dry_run:
        return
    plan.mkdir(mode=0o700, parents=True, exist_ok=False)
    (plan / "compare.cells").write_text(cells)
    files = {model_list.ref_of(f): f for _, f in kept}
    requested = [[cell["arm"], cell["model_id"], cell["task"]]
                 for cell in render_dashboard.load_cells(plan / "compare.cells") if not cell["anchor"]]
    manifest = {"base": model["base"], "set": args.set, "thinking": model.get("thinking"), "device": args.device,
                "platform": platform, "suffix": suffix, "catalog": catalog, "anchor": anchor,
                "rows": [row for row, _ in kept], "requested_cells": requested,
                "not_run": notes, "files": [{key: f[key] for key in ("runtime", "repo", "file", "revision", "sha256",
                                                                       "bytes")} for f in files.values()]}
    (plan / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Sitting pid: {submit_phone(command, plan)} (log {plan / 'sitting.log'})")
    print(f"Report after it ends: compare.py --report results/raw/<date>-dashboard-v1-{args.device}-{suffix}-{platform} "
          f"(after the job's retry: ...-r2-{platform})")


def prepare(args):
    """Plan the comparison, then fetch, queue or run it -> the exit code (None: 0)."""
    if args.device == "linux-cpu":
        import run_linux_cpu  # imports this module; the Linux arm plans and runs its own cells
        return run_linux_cpu.prepare(args)
    data, model, known = resolve_model(args.model)
    device = data["devices"].get(args.device)
    if device and device["platform"] in PHONE_PLATFORMS:
        return prepare_phone(args, data, model)
    if not device or device["platform"] != "mac":
        raise ValueError(f"{args.device}: not linux-cpu, nor a Mac or phone of the model list "
                         f"({', '.join(data['devices'])})")
    queue = None if args.now else queue_tool()
    # With a queue the console is read by the tools around it: it stays the planner's own.
    screen = compare_screen.Screen(verbose=bool(queue) or args.verbose)
    with screen.planning():
        files = select_files(model, known, args.set, overrides(args.file, args.set), device["platform"])
        for file in files:
            print(f"{file['runtime']}: {file['ref']} ({file['set']}; {bit_label(file['bits'])})")
        if len(files) < 2:
            raise ValueError(f"{args.set}: at least two runtime files are needed for a comparison")
        if not queue and sys.platform == "darwin":
            require_memory(files)
        slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
        label = f"compare-{slug}-{args.set}"
        campaign = f"{datetime.date.today()}-{label}-{uuid.uuid4().hex[:8]}-mac"
        # A run in the foreground holds the timing lock from the first check that reads whole model files to the report.
        direct = not queue and not args.dry_run and not args.fetch and sys.platform == "darwin"
        with timing_window(args.device, label) if direct else contextlib.nullcontext():
            return prepare_mac(args, data, device, model, files, queue, label, campaign, screen)


def prepare_mac(args, data, device, model, files, queue, label, campaign, screen):
    plan, raw, summary = locations(campaign, args.private)
    cells, catalog = make_cells(model, files, campaign)
    absent = left_out(model, args.set, files)
    if args.fetch:
        screen.plan(model, args.set, files, absent, engine_versions())
        fetch_missing(files, args, screen, anchor_file(files))
    dropped = unsupported_mlx(files, args)
    if dropped:
        files = [file for file in files if file["runtime"] != "mlx-swift"]
        if len(files) < 2:
            raise ValueError(f"{args.set}: at least two supported runtime files are needed for a comparison")
        cells, catalog = make_cells(model, files, campaign)
        absent = [*absent, *((file["runtime"], "this version of it cannot run this type of model") for file in dropped)]
    if not args.fetch:
        screen.plan(model, args.set, files, absent, engine_versions(), cells)
    elif dropped:
        screen.say("MLX is left out of the measurement: this version of it cannot run this type of model.")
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
            screen.say(f"All model files are here. {disk_line(files)}\nTo measure: {bench_command(args)}")
            return
        if missing and not screen.verbose:
            raise ValueError(not_here(missing, args))
        if missing:
            names = "\n".join(f"  {file['runtime']} {file['model_id']} ({file['ref']})" for file in missing)
            raise ValueError(f"missing or incomplete model inputs:\n{names}\nRun {fetch_command(args)} first.")
    hold = hold_seconds(cells)
    body = run_command(campaign, plan, raw, summary)
    command = queue_command(queue, body, label, hold,
                            released=not any(file.get("local") for file in files)) if queue else body
    print(f"{'Queue' if queue else 'Run'}: {shlex.join(command)}")
    if args.dry_run:
        print(disk_line(files))
        if mac_program.find(ROOT) is None:
            print(f"There is no benchmark program here yet: run {mac_program.SETUP} before the measurement.")
        screen.dry_run(hold, disk_line(files), bench_command(args), mac_program.find(ROOT) is not None)
        return
    if args.device in model.get("skip", {}) or (queue and any(f["bytes"] > device["max_file_bytes"] for f in files)):
        raise ValueError(f"{args.device}: {model_list.holds(data, model, args.device, files)}")
    if not queue and sys.platform != "darwin":
        raise ValueError("a Mac comparison runs on macOS; use --dry-run here")
    yardstick()  # refuse before staging, not seconds into the sitting
    if not queue:
        require_disk(files)
    with contextlib.nullcontext() if queue else ended_by_signals():
        write_plan(plan, raw, campaign, cells, catalog, model, files, args.set, args.private, dropped)
        queue_id = None
        try:
            if not queue:
                return run_direct((("dry run", [*body, "--dry-run"]), ("run", body)), hold, raw / campaign, screen)
            queue_id = submit_queue(command)
        finally:
            if queue_id is None:  # the run has ended, or there will be none; a queued one removes them itself
                run_mac_matrix.remove_staged(plan / "models")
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
    return parameters, thinking, template, conditions.get("sampler")


def comparison_rows(directory, manifest, hashes):
    """Records that can be attributed to a selected comparison arm."""
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    target_set = manifest.get("set")
    if target_set not in model_files.SETS:
        raise ValueError(f"{directory}: comparison manifest has no valid set")
    screens = {}
    raw_dirs = [str(directory.parent)]
    for source, record, _ in run_mac_matrix.campaign_records(directory):
        if (record.get("conditions") or {}).get("chatTemplate") == "bare":
            continue
        row = build_summary.device_row(source, record, screens, raw_dirs=raw_dirs)
        if row is None or row["task"] not in TASKS or not row["model_id"]:
            continue
        # A run the runner's thermal gate calls HOT is not paired (cell_gate.py; empty states pass there too).
        if row["thermal_initial"] not in set(cell_gate.OK_THERMAL.split(",")) | {"", None}:
            continue
        identity = (row["runtime"], row["model_id"])
        if identity not in files:
            continue
        observed_set = record_set(record)
        file = files[identity]
        expected_hash = file.get("capture_sha256")
        if (not expected_hash or expected_hash != file.get("sha256")
                or hashes.get(record.get("id")) != expected_hash):
            continue
        if not run_mac_matrix.matches_artifact(record, file):
            continue
        if row["task"].startswith(render_leaderboard.LONG_CONTEXT_TASK_PREFIX) and not row["text_check"]:
            continue
        if (model_files.set_of(file["bits"]) != target_set
                or (observed_set is not None and observed_set != target_set)
                or (record.get("model", {}).get("bits") is not None and observed_set is None)):
            continue
        yield row, record


def requested_cells(manifest):
    # Older plans requested both standard tasks for each selected arm.
    requested = manifest.get("requested_cells")
    if requested is None:
        requested = [(f["runtime"], f["model_id"], task) for f in manifest["files"] for task in TASKS]
    return list(dict.fromkeys(tuple(cell) for cell in requested))


def refused_cells(requested, rows):
    """{requested cell: why it has no number, however fast its runs were}.

    A file with a requested text task and no passing reply to it has no number in any task: a fast wrong answer is not
    a result. A native benchmark whose engine did not run exactly the token counts the task names has none either, nor
    has a cell whose runs all ended badly; a run that did is not read for the rest."""
    runs, ended, counted = defaultdict(list), defaultdict(list), defaultdict(list)
    for row, _ in rows:
        cell = row["runtime"], row["model_id"], row["task"]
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
        runtime, mid, task = cell
        checks = [row["text_check"] or "" for row in runs[cell]]
        if not task.startswith(TEXT_TASKS) or any(check.startswith("PASS") for check in checks):
            continue
        checked = [check for check in checks if check]
        why = (f"{len(checked)} fail / {len(checked)} checked" if checked else
               "no reply was checked" if checks else "no run that counts")
        for other in requested:
            if other[:2] == (runtime, mid):
                refused.setdefault(other, f"no number: {task} has {why}")
    return refused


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
        cell = (row["runtime"], row["model_id"], row["task"])
        if (row["cold_run"] is not (cell in cold) or row["first_ever"] or text_check.startswith("FAIL")
                or (row["task"].startswith(("short-chat", "long-context-")) and not text_check.startswith("PASS"))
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
        raise ValueError("incomplete comparison cells: " + ", ".join(" ".join(cell) for cell in missing))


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
    screens, logs, rows, cells = {}, {}, [], defaultdict(list)
    for source, record, _ in run_mac_matrix.campaign_records(directory):
        row = build_summary.device_row(source, record, screens, raw_dirs=[str(directory.parent)])
        if row is not None:
            if (row["platform"] == "android" and not row["text_check"]
                    and (row["task"] or "").startswith(session_check.TEXT_TASKS)):
                _, reply = session_check.reply_text(source, record, logs)
                if reply is not None:
                    off = session_check.reply_rules(reply)
                    row["text_check"] = "FAIL:" + ",".join(off) if off else "PASS:screen"
            rows.append((row, record))
            cells[row["runtime"], row["model_id"], row["task"]].append(build_summary.as_csv_row(row))
    requested = requested_cells(manifest)
    refused = refused_cells(requested, rows)
    arms = {cell: render_leaderboard.arm_row(cells[cell]) for cell in requested if cells[cell]}
    regimes = {cell: render_leaderboard.headline_regime(manifest["platform"], cell[2], arm) for cell, arm in arms.items()}
    missing = unmeasured_cells(manifest, rows, {cell for cell, regime in regimes.items() if regime == "cold"})
    for task in dict.fromkeys(task for *_, task in requested):
        print(f"\n{manifest['base']} {manifest['set']} | {manifest['platform']} {manifest['device']} | {task} | "
              f"{directory.name}")
        print("| Runtime | Model | Regime | Prefill tok/s | Decode tok/s | n | Decode spread % | Text check | "
              "CPU-capped runs |")
        print("|---|---|---|---:|---:|---:|---:|---|---|")
        results = []
        for cell in (cell for cell in requested if cell[2] == task):
            runtime, mid, _ = cell
            if cell not in arms:
                print(f"| {runtime} | {mid} | — | — | — | 0 | — | {refused.get(cell, '—')} | — |")
                continue
            arm, regime = arms[cell], regimes[cell]
            if cell in refused:
                own = task.startswith(TEXT_TASKS) and only_text_failed(arm)
                print(f"| {runtime} | {mid} | {regime} | — | — | 0 | — | "
                      f"{text_label(arm) if own else refused[cell]} | — |")
                continue
            prefill = arm["prefill"]
            decode, count, spread = ((arm["warm"], arm["warm_n"], arm["spread"]) if regime == "warm" else
                                     (arm["cold_median"], arm["cold_n"], arm["cold_spread"]))
            print(f"| {runtime} | {mid} | {regime} | {number(prefill)} | {number(decode)} | {count} | "
                  f"{number(spread if count else None)} | {text_label(arm)} | "
                  f"{arm['cpu_capped_counted_n']} counted, {arm['cpu_capped_n']} left out |")
            if cell not in missing:
                results.append((runtime, regime, prefill, decode))
        print_left_out({f"{cell[0]} {cell[1]}": arms[cell] for cell in requested if cell[2] == task and cell in arms})
        for runtime, regime, prefill, decode in results:
            for other, other_regime, p, d in results:
                if (runtime.startswith("litert-lm") and not other.startswith("litert-lm")
                        and regime == other_regime and None not in (prefill, decode, p, d)):
                    print(f"{runtime} / {other}: prefill {number(prefill / p)}x, decode {number(decode / d)}x")
    print_failures(directory)
    if not state.get("admitted"):
        raise ValueError(f"the sitting was not admitted ({state.get('reason') or 'no SESSION.json'}): "
                         "its numbers are not a comparison")
    if missing:
        raise ValueError("incomplete comparison cells: " + ", ".join(" ".join(cell) for cell in missing))
    return True


def print_linux_notes(requested, records):
    """What a Linux table cannot show: whose replies nobody read, and the sampler each engine ran the benchmark with."""
    for runtime in sorted({cell[0] for cell in requested} -
                          {cell[0] for cell in requested if cell[2].startswith(TEXT_TASKS)}):
        print(f"{runtime}: its replies are not checked on Linux, it runs the benchmark task only.")
    samplers = {row["runtime"]: record["conditions"]["nativeSampler"] for row, record in records
                if record["conditions"].get("nativeSampler")}
    if samplers:
        print("Sampler of the benchmark task: " + ", ".join(f"{rt} {name}" for rt, name in sorted(samplers.items())) + ".")


def print_mac_engines(records):
    """The engine versions the records name, and what this checkout pins otherwise."""
    engines = {row["runtime"]: row["engine_version"] for row, _ in records if row["engine_version"]}
    if records:
        print(f"Engines: {mac_program.engines_line(engines, ROOT)}")


def report_campaign(directory):
    manifest_path = directory / "compare.json"
    if not directory.is_dir() or not manifest_path.is_file():
        raise ValueError(f"{directory}: expected a single campaign directory containing compare.json (raw/<campaign>)")
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict):
        raise ValueError(f"{manifest_path}: invalid comparison manifest")
    if manifest.get("platform") in PHONE_PLATFORMS:
        return report_phone(directory, manifest)
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    target_set = manifest.get("set")
    records = list(comparison_rows(directory, manifest, run_mac_matrix.captured_hashes(directory)))
    refused = refused_cells(requested_cells(manifest), records)
    groups = defaultdict(lambda: defaultdict(list))
    for row, record in records:
        identity = row["runtime"], row["model_id"]
        group = (row["campaign"], row["platform"], row["device"], row["task"],
                 row["context_tokens"], row["prompt_version"], manifest["base"], target_set,
                 recipe_key(record, manifest))
        groups[group][(*identity, row["model_file"])].append(build_summary.as_csv_row(row))
    for (campaign, platform, device, task, context, prompt, base, set_name, _), arms in sorted(
            groups.items(), key=lambda x: str(x[0])):
        print(f"\n{base} {set_name} | {platform} {device} | {task} | ctx={context} | "
              f"prompt={prompt or 'default'} | {campaign}")
        print("| Runtime | Warm prefill tok/s | Warm decode tok/s | Warm n | Decode spread % | Text check | File | Bits |")
        print("|---|---:|---:|---:|---:|---|---|---|")
        results, read = [], {}
        for identity, rows in sorted(arms.items(), key=lambda x: str(x[0])):
            # Every aggregate, including the text-check counts, comes from arm_row.
            arm = warm_arm(rows)
            runtime, mid, recorded_file = identity
            read[f"{runtime} {mid}"] = arm
            file = files[runtime, mid]
            bits = bit_label(file["bits"])
            ref = file["ref"]
            text = text_label(arm, flags=True)
            why = refused.get((runtime, mid, task))
            if why:
                own = task.startswith(TEXT_TASKS) and only_text_failed(arm)
                print(f"| {runtime} | — | — | 0 | — | {text if own else why} | {ref} | {bits} |")
                continue
            print(f"| {runtime} | {number(arm['prefill'])} | {number(arm['warm'])} | {arm['warm_n']} | "
                  f"{number(arm['spread']) if arm['warm_n'] else '—'} | {text} | {ref} | {bits} |")
            results.append((runtime, ref, arm))
        print_left_out(read)
        for runtime, ref, arm in results:
            if runtime != "litert-lm":
                continue
            for other, other_ref, theirs in results:
                if other == runtime:
                    continue
                decode, d = arm["warm"], theirs["warm"]
                print(f"LiteRT-LM / {other} ({ref} / {other_ref}): "
                      f"{prefill_ratio((runtime, arm), (other, theirs))}, "
                      f"decode {number(decode / d if decode is not None and d else None)}x")
    print_failures(directory)
    if manifest.get("platform") == "linux-cpu":
        print_linux_notes(requested_cells(manifest), records)
    else:
        print_mac_engines(records)
    require_measured_cells(manifest, records)
    return bool(groups)


def report(path, private):
    if private:
        root = Path.home().resolve() / ".cache/edge-llm-bench/compare"
        paths = []
        if root.is_dir():
            for campaign in sorted(root.iterdir()):
                directory = campaign / "raw" / campaign.name
                if (directory / "compare.json").is_file():
                    paths.append(directory)
    else:
        paths = [path.expanduser().resolve()]
    measured = False
    failures = []
    for directory in paths:
        try:
            measured |= report_campaign(directory)
        except ValueError as exc:
            failures.append(f"{directory.name}: {exc}")
    if failures:
        raise ValueError("\n".join(failures))
    if not measured:
        raise ValueError("no comparison records found")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", help="ORG/NAME")
    parser.add_argument("--set", choices=list(model_files.SETS), default="w8")
    parser.add_argument("--device", default=DEVICE,
                        help="a Mac or phone of the model list, or linux-cpu for this Linux host (default: %(default)s)")
    parser.add_argument("--file", action="append", default=[], metavar="RUNTIME=PATH")
    parser.add_argument("--private", action="store_true", help="keep the sitting in the private comparison cache")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--fetch", action="store_true",
                      help="download missing model inputs to local storage and measure nothing")
    parser.add_argument("--now", action="store_true",
                        help="on a Mac with a timing queue: run in the foreground at once instead of queueing")
    parser.add_argument("--verbose", action="store_true",
                        help="on a Mac or Linux: print everything the programs print, not only the reader's lines")
    parser.add_argument("--report", nargs="?", const="", metavar="CAMPAIGN_DIR")
    args = parser.parse_args(argv)
    try:
        if args.report is not None:
            if (args.model or args.file or args.dry_run or args.fetch or args.now
                    or bool(args.report) == bool(args.private)):
                parser.error("--report needs one campaign directory containing compare.json or --private")
            report(Path(args.report) if args.report else None, args.private)
        else:
            if not args.model:
                parser.error("ORG/NAME is required")
            return prepare(args) or 0
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"compare: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("compare: stopped.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())

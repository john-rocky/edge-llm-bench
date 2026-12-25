#!/usr/bin/env python3
"""The Linux x86-64 CPU arm of compare.py: plan a comparison (compare.py --device linux-cpu), run it here, and print the
report. compare.py starts this file as the runner; its whole output is in compare.log beside the records.

llama.cpp runs its pinned release server with four requests in one process (one cold, three warm).
LiteRT-LM runs the pinned Python package's own benchmark (scripts/litertlm_package_bench.py), four runs in
one process (one cold, three warm), on the native-benchmark task only: for a text prompt the package reports the
speed of the last prefill turn alone, which is not the prompt's. The report names a faster engine on that task only.

LiteRT-LM keeps its CPU weight cache. A full start that writes it runs before the questions and does not count.
Before anything is measured, each engine answers the four short questions of answer_check.py. A file that gives no usable
answers is not measured: its speed says nothing.

On that task each engine has three counted starts, the two in turns: A B, B A, A B. compare_starts.py has the rule: which runs
make the number of a start, and when one engine may be called faster. A start in which other programs used the engine's
cores does not count, and its round runs once more with both engines.

The records stay in the private comparison cache: the shared summary, page and session text screen
do not read Linux records. The runner stamps its own text check on every text run, as the Android
runner does (parsers.text_integrity).
"""
import argparse
from collections import Counter, namedtuple
import contextlib
import datetime
import functools
import hashlib
import http.client
import itertools
import json
from engine_settings import reported, settings
import math
import statistics
import os
from pathlib import Path
import platform
import re
import shlex
import signal
import socket
import subprocess
from subprocess import Popen
import sys
import tarfile
import tempfile
import threading
import time
from types import SimpleNamespace
import uuid
import zipfile

import answer_check
import build_summary
from bench_common import prompt_key
import compare
import compare_screen
import compare_starts
import cpu_weights
import gen_task_prompts
import linux_engines as engines
import litertlm_context
import mac_program
from litertlm_npu_mac import first_step_at_most
import model_bits
import model_list
import no_winner
import profile_next
import program_names
import record_truth
import render_leaderboard
import run_mac_matrix as matrix
import stored_reply
from stored_reply import word_slips
import validate_cells

sys.path.insert(0, str(matrix.REPO))
from android.bench import parsers  # noqa: E402

PLATFORM = "linux-cpu"      # the cells' platform column and compare.py's --device name
RECORD_PLATFORM = "linux"   # the records' platform
TEXT, NATIVE = compare.TASKS
PROMPT, BUDGET = gen_task_prompts.PROMPTS[TEXT]
CONTEXT = 2048  # tokens; in the benchmark another length where LiteRT-LM's file is made for one (context_of)
RUNS, STARTS = compare_starts.RUNS, compare_starts.STARTS
# A quiet machine: other programs take at most this part of the engine's cores, right before a start and in each of its runs
# that count. Not what an order asks for (order_line): on a quiet machine with 8 cores this share was 2 to 6 %, up to half a core, so
# quiet starts would not count. The load of the last minute also counts what waits for a core or a disk. It is read before the first start
# only: later it is the load of the start before.
OTHERS_PERCENT, LOAD_PER_CORE = 10, 0.25
# From order_line() cores of other programs on, a speed stands and an order needs a larger lead or is none. So the
# first start of the benchmark waits this many seconds for less than that, and each later one the second number. Then it runs all the
# same. The long text runs in one start, which gives no order, and so does the benchmark with --quick: they wait for nothing.
FOR_AN_ORDER = 300, 30
PAUSE = 15       # seconds between two starts, so that one engine's heat is not the next one's
MAX_WAIT = 3600  # seconds a measurement waits for a quiet machine
LOOK_EVERY, SAY_EVERY = 10, 60  # seconds that one look at the machine takes while it waits, and between two lines about it
ANSWER_SECONDS, START_SECONDS = 600, 3600  # the longest one answer of llama.cpp and one start of LiteRT-LM may take
# How long a measurement takes, roughly: loading, and per run a second plus so many thread-seconds per GB of the file (1,024
# tokens in, 256 out). Read from three comparisons with files of 0.2 to 0.4 GB on eight cores of a Ryzen 7 5800X: 4 to 5 minutes
# each, where this says 5 to 6.
LOAD_SECONDS, RUN_SECONDS, THREAD_SECONDS_PER_GB = 5, 1, 100
QUESTION_SECONDS = 15  # for each engine: it loads the file and answers four short questions
USUAL_THREADS = 8  # for a plan that is made on another machine
PROC, CPUS, CGROUPS = Path("/proc"), Path("/sys/devices/system/cpu"), Path("/sys/fs/cgroup")
CELL_OPTIONS = {"native-prompt", "runs", "context-tokens", "local", "cooldown"}
INSTRUMENT = Path(__file__).resolve().with_name("litertlm_package_bench.py")
ASKS = INSTRUMENT.with_name("litertlm_answers.py")
ANSWERS_MARK = "LITERTLM_ANSWERS "  # the prefix of its one line
RUN_MARK = "LITERTLM_RUN "  # the prefix of the instrument's one line per run
# LiteRT-LM's log: the context length it made of the placeholder in the model file, or the shorter one that the file was made
# with; and what each CPU library took of a graph
MADE_CONTEXT = re.compile(r"magic_number=\d+, target_number=(\d+)")
SHORTER_CONTEXT = re.compile(r"max_num_tokens \(\d+\) is larger than what the static model supports \((\d+)\)")
TAKEN = re.compile(r"Replacing (\d+) out of (\d+) node\(s\) with delegate \((\w+)\) node.* for subgraph \d+ \((decode|prefill(?:_\d+)?)\)")
CPU_LIBRARIES = {"YNNPackDelegate": "YNNPACK", "TfLiteXNNPackDelegate": "XNNPACK"}
TAKEN_AT_LEAST = 0.5  # of a graph's operations. In the logs of five model files it is 0.86 to 0.99


# ---------------------------------------------------------------- planning (compare.py --device linux-cpu)
def fixed_context(file):
    """The context length a LiteRT-LM file was made for, None where it takes the length that is asked for or that is not known:
    from the list (models/litertlm-context.json), else from the file when it is here."""
    known = litertlm_context.listed().get(file["sha256"])
    if known:
        return known["tokens"] if known["fixed"] else None
    source = compare.published_source(file) if "local" not in file else None
    path = file.get("local") or source and source / file["file"]
    return litertlm_context.fixed(path) if path else None


def context_of(files, task):
    """The context length a task asks the engines for. A LiteRT-LM file that is made for one length keeps it, whatever is asked
    for, so in the benchmark, which both engines run, llama.cpp gets the same."""
    return next((file["fixed_context"] for file in files if task == NATIVE and file.get("fixed_context")), CONTEXT)


def make_cells(model, files, campaign, native_prompt=None):
    """(cells text, its cells). LiteRT-LM runs the native benchmark only (the module's docstring says why)."""
    compiled = None
    for file in files:
        if "local" in file:
            file["repo"] = f"local/{campaign}-{compare_screen.side(file)}"
            file["model_id"] = file["repo"]
            continue
        if compiled is None:
            try:
                compiled = model_list.compiled_ids()
            except FileNotFoundError as exc:
                raise ValueError(f"compiled model catalog is missing; cannot resolve the model ID for {file['ref']}") from exc
        file["model_id"] = model_list.catalog_id(file, compiled)
    rows, cells = [], []
    # the same rest before every start, whichever engine comes next
    heavy = max((file["bytes"] for file in files), default=0) > model_list.HEAVY_BYTES
    for task in compare.TASKS:
        for file in files:
            if (file["runtime"], task) == (engines.LITERT, TEXT):
                print(f"{engines.LITERT}: no {TEXT} row on Linux: its Python package does not report the "
                      "speed of a text prompt")
                continue
            options = [f"runs={RUNS}"]
            if file["runtime"] == engines.LITERT and task == NATIVE and native_prompt == "text":
                options.append("native-prompt=text")
            if heavy:
                options.append("cooldown=60")
            options.append(f"context-tokens={context_of(files, task)}")
            if "local" in file:
                options.append("local=1")
            rows.append(" ".join([PLATFORM, file["runtime"], file["model_id"], task, *options]))
            cells.append([file["runtime"], file["model_id"], task, *(o for o in options if o == "native-prompt=text")])
    return "\n".join(rows) + "\n", cells


def stage(root, files):
    """Stage the verified inputs under the plan, published in one rename (no model home: no Mac loader)."""
    with compare.staging(root) as staged_root:
        for file in files:
            if "local" in file:
                compare.stage_local(file, staged_root)
            else:
                compare.stage_published(file, staged_root)
            if answer_check.content_key(matrix.artifact_path(staged_root, file)) != file["sha256"]:
                raise ValueError(f"{file['ref']}: staged artifact does not match selected content")
    for file in files:
        file["capture_sha256"] = file["sha256"]


def plan_starts(tasks, rounds):
    """[(place of the cell in the plan, number of its start)], in the order they run. The long text has one engine here, so
    there is nobody to take turns with: it starts once, first, and shows whether the file's answers can be used."""
    native = [place for place, task in enumerate(tasks) if task == NATIVE]
    return ([(place, 1) for place, task in enumerate(tasks) if task == TEXT]
            + [(place, number) for number in range(1, rounds + 1) for place in compare_starts.in_turns(native, number)])


def start_seconds(size, threads):
    """Estimate a full CPU benchmark start from the file size in bytes."""
    return LOAD_SECONDS + RUNS * (RUN_SECONDS + THREAD_SECONDS_PER_GB * size / 1e9 / threads)


def usual_seconds(files, sides, threads):
    """Roughly how long a comparison takes on a quiet machine. sides: of each start."""
    size = {compare_screen.side(file): file["bytes"] for file in files}
    pause = 60 if max(size.values()) > model_list.HEAVY_BYTES else PAUSE
    return len(files) * QUESTION_SECONDS + sum(pause + start_seconds(size[one], threads) for one in sides)


def threads_line(device, conditions):
    """Under the files: what the thread count beside each engine's name is."""
    more = (f" This machine has {device['sockets']} processors with {device['physicalCores']} cores together."
            if device["sockets"] > 1 else "")
    return f"{conditions['cpuThreads']} threads: one per core of {'one' if more else 'the'} processor.{more}"


def write_plan(plan, raw, campaign, cells, model, files, target_set, releases, requested, rounds, now):
    root = matrix.comparison_root(campaign)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    plan.mkdir(mode=0o700)
    raw.mkdir(mode=0o700)
    (plan / "compare.cells").write_text(cells)
    for file in files:
        if "local" not in file:
            source = compare.published_source(file)
            if source is None:
                raise ValueError(f"{file['ref']}: local model missing or incomplete; run compare --fetch")
            file["source_directory"] = str(source.resolve())
    stage(plan / "models", files)
    campaign_dir = raw / campaign
    campaign_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {"platform": PLATFORM, "engines": releases, "base": model["base"], "set": target_set,
                "thinking": model.get("thinking"), "files": files, "anchor": None, "dropped": [],
                "requested_cells": requested, "starts": rounds, "now": now}
    (campaign_dir / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n")


def prepare(args):
    """Select each Linux runtime's same-bits file, then fetch, or stage them in the private cache, measure and report
    -> the exit code (None: 0). With or without --private: the shared summary, page and session text screen do not read
    Linux records."""
    args.private = False  # not a word the reader has to type
    _, model, known = compare.resolve_model(args.model, args.file)
    screen = compare_screen.Screen(args.verbose)
    with screen.planning():
        return plan_and_run(args, model, known, screen)


def plan_and_run(args, model, known, screen):
    releases = engines.releases()
    runtimes = [runtime for runtime in compare.model_files.RUNTIMES if runtime in releases]
    local = compare.overrides(args.file, args.set, runtimes)
    files, chosen = [], compare.select_files(model, known, args.set, local, PLATFORM)
    left_out = [(runtime, why if runtime in releases else "it is not measured on Linux")
                for runtime, why in compare.left_out(model, args.set, chosen)]
    for file in chosen:
        if file["runtime"] in releases:
            files.append(file)
        else:
            print(f"{file['runtime']}: not measured on Linux; left out")
            left_out.append((file["runtime"], "it is not measured on Linux"))
    for file in files:
        print(f"{file['runtime']}: {file['ref']} ({file['set']}; {compare.bit_label(file['bits'])})")
    if len(files) < 2:
        raise compare.too_few(model, args.set, runtimes, PLATFORM)
    for file in files:
        if file["runtime"] == engines.LITERT and (length := fixed_context(file)):
            file["fixed_context"] = length
    compare.one_length(files)
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
    label = f"compare-{slug}-{args.set}"
    campaign = f"{datetime.date.today()}-{label}-{uuid.uuid4().hex[:8]}-{PLATFORM}"
    plan, raw, _ = compare.locations(campaign, True)
    cells, requested = make_cells(model, files, campaign, getattr(args, "native_prompt", None))
    rounds, lines = 1 if args.quick else STARTS, cells.splitlines()
    starts = plan_starts([cell[2] for cell in requested], rounds)
    host, conditions = machine() if on_linux() else (None, {})
    threads = conditions.get("cpuThreads")
    sides = {(file["runtime"], file["model_id"]): compare_screen.side(file) for file in files}
    litert = any(f["runtime"] == engines.LITERT for f in files)
    builds = compare.cpu_cache_plan(files, lambda f: cache_for(f, releases[engines.LITERT], getattr(args, "native_prompt", None)), args.dry_run, args.fetch) if litert else []
    planned = [sides[tuple(requested[place][:2])] for place, _ in starts]
    planned.extend(compare_screen.side(f) for f in builds)
    nobody = compare.no_winner_lines(args, model, known, PLATFORM, runtimes, files, starts=rounds)
    print("\n".join(nobody))
    screen.plan(model, args.set, files, left_out, {file["runtime"]: releases[file["runtime"]]["tag"] for file in files},
                "".join(f"{lines[place]} start={number}\n" for place, number in starts),
                f"on this CPU: {cpu_name()}" if on_linux() else "", threads and threads_line(host, conditions), threads,
                usual_seconds(files, planned, threads or USUAL_THREADS), args.now, nobody,
                compare.slower_forms(files, {file["runtime"]: releases[file["runtime"]]["tag"] for file in files}, "linux", tasks=[NATIVE, TEXT]))
    if litert:
        print(compare.cpu_cache_line(builds))
        screen.say(compare.cpu_cache_line(builds))
    for file in files:
        if file.get("fixed_context", CONTEXT) < no_winner.NEEDED:
            raise ValueError(f"{file['ref']} is made for {file['fixed_context']:,} tokens, and the benchmark needs {no_winner.NEEDED:,}. "
                             "Choose another file with --file, or other bits with --set")
    if not args.dry_run:
        if not on_linux():
            raise ValueError(f"{PLATFORM} measures on Linux x86-64 only; use --dry-run here")
        if engines.LITERT in {file["runtime"] for file in files}:
            engines.require_python(compare.bench_command(args, *(["--fetch"] if args.fetch else [])))
        compare.require_memory(files)
    programs = list(dict.fromkeys(file["runtime"] for file in files))
    used = [releases[runtime] for runtime in programs]
    if args.fetch:  # the programs first: they are small, and one that does not start here is known before the models come
        engines.fetch(programs, compare.bench_command(args, "--fetch"), screen.say)
        compare.fetch_missing(files, args, screen)
    print(f"Thinking: {model.get('thinking') if model.get('thinking') is not None else 'model default'}")
    print(f"Records: {raw / campaign}")
    print(f"Cells ({plan / 'compare.cells'}):\n{cells}", end="")
    if not args.dry_run:
        missing = compare.missing_models(files, None)
        if args.fetch:
            if missing:
                raise ValueError("model inputs remain incomplete after fetching")
            print("All model inputs are local.")
            screen.say(f"The model files and the programs are here.\nTo measure: {compare.bench_command(args)}")
            return None
        if missing or engines.missing(used):
            raise ValueError(compare.not_here(missing, args, engines.missing(used)))
    command = [sys.executable, "-u", str(Path(__file__).resolve()), str(plan / "compare.cells"), "--campaign", campaign,
               *(["--now"] if args.now else [])]
    print(f"Run (on a host no other job uses): {shlex.join(command)}")
    if args.dry_run:
        lacking = compare.lacking(compare.missing_models(files, None), engines.missing(used))
        load, quiet = os.getloadavg()[0] if on_linux() else 0, (threads or USUAL_THREADS) * LOAD_PER_CORE
        notes = [f"To download first: {lacking}." if lacking else "Nothing to download: the model files and the programs are here."]
        if load > quiet:
            notes.append(f"This machine is busy now: its load is {load:.1f} and has to be {quiet:g} or less.")
        screen.dry_run(None, "\n".join(notes), compare.bench_command(args),
                       compare.bench_command(args, "--fetch") if lacking else None)
        return None
    with compare.ended_by_signals():
        try:
            screen.say(f"Checking {compare_screen.file_count(files)}.")
            write_plan(plan, raw, campaign, cells, model, files, args.set, releases, requested, rounds, args.now)
            return compare.run_direct((("run", command),), None, raw / campaign, screen)
        finally:
            matrix.remove_staged(plan / "models")  # the runner does it too, unless it was stopped


# ---------------------------------------------------------------- the runner
def read_cells(path):
    """The cells compare.py writes for this arm, and nothing else."""
    rows = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            plat, rt, mid, task, opts = validate_cells.parse_line(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{number}: {exc}") from exc
        if (plat != PLATFORM or rt not in (engines.LLAMA, engines.LITERT) or task not in compare.TASKS
                or (rt, task) == (engines.LITERT, TEXT) or opts.get("runs") != str(RUNS)
                or not re.fullmatch(r"\d+", opts.get("context-tokens", ""))
                or int(opts["context-tokens"]) < (no_winner.NEEDED if task == NATIVE else CONTEXT) or set(opts) - CELL_OPTIONS):
            raise ValueError(f"{path}:{number}: unsupported {PLATFORM} comparison cell: {line}")
        rows.append((plat, rt, mid, task, opts))
    if len({opts["context-tokens"] for *_, task, opts in rows if task == NATIVE}) > 1:
        raise ValueError(f"{path}: the engines are asked for more than one context length in the benchmark")
    return rows


def verify_staged(manifest, plan):
    """Hash the staged files the runner loads."""
    verified = {}
    for file in manifest["files"]:
        path = matrix.artifact_path(plan / "models", file)
        digest = answer_check.content_key(path)
        if digest != file["capture_sha256"] or digest != file["sha256"]:
            raise ValueError(f"comparison artifact changed: {path}")
        verified[file["runtime"], file["model_id"]] = digest
    return verified


def on_linux():
    return platform.system() == "Linux" and platform.machine() == "x86_64"


def cpu_name():
    return re.search(r"^model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text(), re.M)[1]


def core_limit():
    """How many cores' time a container or a service gives this program (`docker run --cpus=2`), or None without a limit: the
    smallest of the limits on its control group and on those above it."""
    found = []
    for line in (PROC / "self/cgroup").read_text().splitlines():
        _, kinds, name = line.split(":", 2)
        if kinds and "cpu" not in kinds.split(","):
            continue
        top = CGROUPS / "cpu" if kinds else CGROUPS  # version 1 has a folder of its own for each kind
        group = top / name.strip("/")
        for folder in (group, *(above for above in group.parents if above.is_relative_to(top))):
            try:
                quota, period = ([(folder / f"cpu.cfs_{what}_us").read_text().strip() for what in ("quota", "period")] if kinds else
                                 (folder / "cpu.max").read_text().split())
            except OSError:
                continue  # inside a container the groups above it are not shown
            if quota not in ("max", "-1"):
                found.append(int(quota) / int(period))
    return min(found, default=None)


def machine():
    if not on_linux():
        raise ValueError("the pinned binaries require Linux x86-64")
    sockets = {}
    allowed = os.sched_getaffinity(0)
    for cpu in sorted(allowed):
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        package = int((topology / "physical_package_id").read_text())
        core = int((topology / "core_id").read_text())
        sockets.setdefault(package, {}).setdefault(core, cpu)
    # One hardware thread per physical core in the largest allowed package.
    package = max(sockets, key=lambda p: len(sockets[p]))
    cpus = sorted(sockets[package].values())
    limit = core_limit()
    if limit is not None and limit < len(cpus):
        raise ValueError(f"this container or service may use the time of {limit:g} cores, and the engines would start {len(cpus)} "
                         "threads, so their speeds would be those of the limit. Give it whole cores instead, for example with "
                         f"docker run --cpuset-cpus=0-{max(int(limit), 1) - 1}")
    device = dict(systemName="Linux", systemVersion=platform.release(), modelIdentifier=cpu_name(),
                  processorCount=len(allowed), physicalCores=sum(map(len, sockets.values())),
                  sockets=len(sockets))
    conditions = dict(cpuThreads=len(cpus), cpuSocket=package, backend="cpu",
                      cpusAllowedList=",".join(map(str, cpus)), contextTokens=CONTEXT,
                      maxOutputTokens=BUDGET)
    return device, conditions


def busy_ticks(names=("cpu",)):
    """The clock ticks that these lines of /proc/stat were busy for ("cpu": all of them together)."""
    lines = (line.split() for line in (PROC / "stat").read_text().splitlines())
    return sum(int(fields[i]) for fields in lines if fields and fields[0] in names for i in (1, 2, 3, 6, 7, 8))


class Others:
    """What other programs take of the engine's cores, and of the second threads of those cores, while it runs. The look
    before a start (gate) sees nothing of a program that begins later."""

    def __init__(self, cpus, pid):
        self.pid, self.cores, self.names = pid, len(cpus.split(",")), set()
        for cpu in cpus.split(","):
            for part in (CPUS / f"cpu{cpu}" / "topology/thread_siblings_list").read_text().strip().split(","):
                first, _, last = part.partition("-")
                self.names.update(f"cpu{n}" for n in range(int(first), int(last or first) + 1))
        self.last = self.read()

    def read(self):
        """(when, the ticks these cores were busy for, the ticks the engine used). An engine that has ended keeps its line
        until it is waited for."""
        own = (PROC / str(self.pid) / "stat").read_text().rpartition(")")[2].split()[11:13]  # user and system time
        return time.monotonic(), busy_ticks(self.names), sum(map(int, own))

    def run(self):
        """What the records keep of one run, from the call before to this one."""
        (began, busy, own), self.last = self.last, self.read()
        seconds = self.last[0] - began
        others = (self.last[1] - busy - self.last[2] + own) / os.sysconf("SC_CLK_TCK")
        share = 100 * others / max(seconds, 0.001) / self.cores  # with the second threads it can be over 100
        return dict(runSeconds=round(seconds, 3), othersCpuPercent=round(min(max(share, 0), 100), 1))


class Memory(threading.Thread):
    """An engine's memory while it runs: VmRSS and VmHWM of its /proc/<pid>/status, twice a second from its start. This program
    reads the two lines itself, so no process starts beside the engine. `./bench memory` lays them over load, prompt and reply."""
    EVERY = 0.5
    BASIS = ("VmRSS and VmHWM (the highest since the start) of /proc/<engine pid>/status every 0.5 s; reads = [seconds after the start, "
             "VmRSS, VmHWM], parts = [part, from, to], MB = 2^20 bytes")

    def __init__(self, pid):
        super().__init__(daemon=True)
        self.began, self.status, self.reads = time.monotonic(), PROC / str(pid) / "status", []
        self.ended, self.last = threading.Event(), None
        self.start()

    def run(self):
        while True:
            try:
                kb = dict(re.findall(r"^(VmRSS|VmHWM):\s+(\d+) kB", self.status.read_text(), re.M))
            except OSError:
                return
            if len(kb) == 2:  # an engine that has ended keeps the file, without these lines
                self.reads.append([round(time.monotonic() - self.began, 2), *(round(int(kb[k]) / 1024, 1) for k in ("VmRSS", "VmHWM"))])
            if self.ended.wait(self.EVERY):
                return

    def of_run(self, metrics):
        """What the record of the run that has just ended keeps: the reads since the run before, and where its parts lie. The
        engine gives the length of the prompt and of the reply, and they end now. Counts or speeds that are none leave the
        parts out; check_metrics refuses such a run."""
        end, begin, parts = time.monotonic() - self.began, self.last, []
        try:
            reply = end - metrics["generatedTokenCount"] / metrics["decodeTokensPerSecond"]
            prompt = reply - metrics["promptTokenCount"] / metrics["promptTokensPerSecond"]
            if math.isfinite(prompt):
                parts = [["load", 0, prompt]] if begin is None else []
                parts += [["prompt", prompt if begin is None else begin, reply], ["reply", reply, end]]
        except (KeyError, TypeError, ZeroDivisionError):
            pass
        reads, self.reads, self.last = self.reads, [], end
        return dict(basis=self.BASIS, reads=reads, parts=[[part, round(a, 2), round(b, 2)] for part, a, b in parts])


def busy_cores(during):
    """(cores in use, [(program, cores)], the busiest first) over so many seconds. It catches a job that just started, before
    the load of the last minute shows it."""
    def program_ticks():
        found = {}
        for path in PROC.glob("[0-9]*/stat"):
            try:
                name, _, rest = path.read_text(errors="replace").partition("(")[2].rpartition(")")
            except OSError:  # it has ended
                continue
            found[path.parent.name] = name, sum(map(int, rest.split()[11:13]))  # user and system time
        return found

    start = time.monotonic()
    before, programs = busy_ticks(), program_ticks()
    time.sleep(during)
    after, seconds = busy_ticks(), time.monotonic() - start
    ticks = Counter()
    for pid, (name, used) in program_ticks().items():
        ticks[name] += used - programs.get(pid, (name, used))[1]
    per_core = os.sysconf("SC_CLK_TCK") * seconds
    return (after - before) / per_core, [(name, used / per_core) for name, used in ticks.most_common(3)]


def busy_words(load, busy, programs, cores, first):
    """What keeps the machine from being quiet, now, and what quiet is."""
    most = cores * OTHERS_PERCENT / 100
    # compare.log, beside the records, keeps what is printed here: the names are those a record may hold
    said = program_names.mask([p for p in programs if p[1] >= 0.1])
    names = ", ".join(f"{name} {used:.1f}" for name, used in said)
    hidden = any(name == program_names.OTHER for name, _ in said)
    where = f" Which programs they are: {program_names.LOCAL_LOG} in the run's folder." if hidden and busy > most else ""
    quiet = f"a load of {cores * LOAD_PER_CORE:g} and {most:.1f} busy threads" if first else f"{most:.1f} busy threads"
    now = (f"{busy:.1f} of its {os.cpu_count()} processor threads are busy" + (f" ({names})" if names else "") if busy > most else
           "it is still falling, and no program uses much of the processor now")
    return (f"its load is {load[0]:.1f}, " if first else "") + now, f"Quiet is {quiet} at most.{where}"


def order_line():
    """From how many cores of other programs on an order needs a larger lead or is none (devices/other-programs.tsv)."""
    return render_leaderboard.cores_beside("linux", "CPU")


def beside_words(busy, programs):
    """What other programs take on a quiet machine, and what that means for the report."""
    names = ", ".join(f"{name} {used:.1f}" for name, used in program_names.mask([p for p in programs if p[1] >= 0.1]))
    return (f"other programs take {busy:.1f} processor threads{f' ({names})' if names else ''}. From {order_line():g} on "
            "the report may not say which engine is faster.")


def gate(max_wait, now=False, cores=USUAL_THREADS, first=True, patience=0):
    """Launch only on a quiet host; the load before each launch goes into its records. With `now` it launches on a busy one
    too, and the records say so. cores: how many the engine uses. first: no engine ran in the last minute. patience: how many
    seconds a quiet host is given to become as quiet as an order needs (FOR_AN_ORDER)."""
    begun, told, seconds = time.monotonic(), None, 1 if first else LOOK_EVERY
    ends = datetime.datetime.now() + datetime.timedelta(seconds=max_wait)
    while True:
        busy, programs = busy_cores(seconds)
        load = os.getloadavg()
        print(f"load average {load[0]:.2f} {load[1]:.2f} {load[2]:.2f}, busy cores {busy:.2f}", flush=True)
        quiet = busy <= cores * OTHERS_PERCENT / 100 and (not first or load[0] <= cores * LOAD_PER_CORE)
        beside = patience and round(busy, 3) >= order_line()      # as the record keeps it
        waited, (what, limits) = time.monotonic() - begun, busy_words(load, busy, programs, cores, first)
        if now or quiet and (not beside or waited >= patience):
            if not quiet:
                program_names.hide([p for p in programs if p[1] >= 0.1])      # the exact names, beside the run
                print(f"busy machine, measured at once: {what}. {limits}", flush=True)
            elif beside:
                program_names.hide([p for p in programs if p[1] >= 0.1])
                print(f"quiet enough for a speed: {beside_words(busy, programs)}", flush=True)
            elif told is not None:
                print("quiet machine again: measuring", flush=True)
            return dict(loadAverage=load, busyCoresBeforeLaunch=round(busy, 3), quietHost=quiet,
                        launchTime=datetime.datetime.now(datetime.timezone.utc).isoformat())
        if waited >= max_wait:
            program_names.hide([p for p in programs if p[1] >= 0.1])
            raise ValueError(f"the machine stayed busy for {compare_screen.minutes(max_wait)}: {what}. {limits}")
        if told is None or waited - told >= SAY_EVERY:
            limit = patience if quiet else max_wait
            until = "" if told is None else f"Waited {waited / 60:.0f} of {compare_screen.pause(limit)}; "
            if quiet:
                until = (until or f"It waits {compare_screen.pause(limit)} for less, ") + "then it measures all the same"
            else:
                until = f"{until}it gives up at {ends:%H:%M}" if until else f"It waits until {ends:%H:%M} at most"
            program_names.hide([p for p in programs if p[1] >= 0.1])
            print(f"waiting for a quiet machine: {beside_words(busy, programs) if quiet else f'{what}. {limits}'} {until}.", flush=True)
            told = waited
        seconds = LOOK_EVERY


def why_busy(runs):
    """Why a start is no measurement, in the words of compare_starts.not_counted; "" when the machine was quiet. runs: the
    conditions of each of its runs. What happened in the first one is in no number."""
    found = []
    if runs[0].get("quietHost") is False:
        found.append(f"before it started (load {runs[0]['loadAverage'][0]:.1f}, {runs[0].get('busyCoresBeforeLaunch', 0):.1f} busy threads)")
    others = max((run.get("othersCpuPercent") or 0 for run in runs[1:]), default=0)
    if others > OTHERS_PERCENT:
        found.append(f"while it ran (other programs took {others:.1f} % of the engine's cores)")
    return " and ".join(found)


def clock_apart(runs):
    """The first run that counts whose speeds do not fit the time it took, in the words of compare_starts.check_clock, or ""."""
    return next((run["clockApart"] for run in runs[1:] if run.get("clockApart")), "")


def request(sock, route, payload=None):
    connection = http.client.HTTPConnection("localhost", timeout=ANSWER_SECONDS)
    try:
        connection.sock = socket.socket(socket.AF_UNIX)
        connection.sock.settimeout(ANSWER_SECONDS)
        connection.sock.connect(str(sock))
        if payload is None:
            connection.request("GET", route)
        else:
            connection.request("POST", route, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        data = json.load(response)
        if response.status == 503 and route == "/health":
            return None
        if response.status != 200:
            raise ValueError(f"{route} HTTP {response.status}: {data}")
        return data
    finally:
        connection.close()


def llama_plan(task, thinking):
    if task == NATIVE:
        return settings("request", "native", None, BUDGET)
    return settings("request", "text", PROMPT, BUDGET, thinking)


def llama_request(task, thinking):
    plan = llama_plan(task, thinking)
    return plan.endpoint, plan.options


def llama_result(task, response):
    t = response["timings"]
    # In a context of just the benchmark's length the server says "truncated" with the last token, and nothing is missing.
    whole = task == NATIVE and (t.get("prompt_n"), t.get("predicted_n")) == (1024, BUDGET)
    if t.get("cache_n") or response.get("truncated") and not whole:
        raise ValueError("prompt cached or truncated")
    metrics = dict(promptTokenCount=t["prompt_n"], generatedTokenCount=t["predicted_n"],
                   promptTokensPerSecond=t["prompt_per_second"],
                   decodeTokensPerSecond=t["predicted_per_second"])
    if task != TEXT:
        return metrics, None
    choice = response["choices"][0]
    if choice.get("finish_reason"):     # "stop": the model ended its reply, "length": the token budget did
        metrics["stopReason"] = choice["finish_reason"]
    return metrics, choice["message"]["content"] or ""


class StartDied(ValueError):
    """An engine ended before its runs were through. That start leaves no record, and its round runs once more."""


@contextlib.contextmanager
def llama_server(argv, env, log, wait):
    """A server that is ready: (its socket, its process, what wait() read before it started, the open log, its memory)."""
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        sock = Path(temp) / "server.sock"
        plan = settings("server", "linux", prefix=argv, host=sock)
        cmd = plan.args
        launch = wait()
        launch["engineSettings"] = plan.record
        server = Popen(cmd, env=env, cwd=temp, stdout=stream, stderr=subprocess.STDOUT)
        memory = Memory(server.pid)
        try:
            deadline = time.monotonic() + 300
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    if request(sock, "/health"):
                        break
                except (FileNotFoundError, ConnectionRefusedError):
                    pass
                time.sleep(0.2)
            else:
                if server.poll() is not None:
                    raise StartDied(f"llama.cpp ended while it loaded the file (exit code {server.poll()})")
                raise ValueError("llama.cpp did not load the file in 5 minutes")
            if gpu := re.search(r"offloaded [1-9]\d*/\d+ layers to GPU.*", log.read_text(errors="replace")):
                raise ValueError(f"llama.cpp did not run on the CPU alone: {gpu[0].strip()}")
            yield sock, server, launch, stream, memory
        except socket.timeout as exc:
            raise ValueError(f"llama.cpp gave no answer in {compare_screen.minutes(ANSWER_SECONDS)}: this machine is too "
                             "slow for the file, or other programs keep it busy") from exc
        except (ConnectionError, FileNotFoundError, http.client.HTTPException) as exc:
            raise StartDied("llama.cpp ended before its answers were through") from exc
        finally:
            memory.ended.set()
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def llama_runs(argv, env, task, thinking, log, wait, cpus):
    """(metrics, reply, what the records keep of the launch and of this run, its memory, cold) of each run. wait: gate(), with
    its words."""
    body = llama_plan(task, thinking)
    route, payload = body.endpoint, body.options
    with llama_server(argv, env, log, wait) as (sock, server, launch, stream, memory):
        launch["engineSettings"].update(body.record)
        made = request(sock, "/props")["default_generation_settings"]["n_ctx"]
        others = Others(cpus, server.pid)
        for i in range(RUNS):
            response = request(sock, route, payload)
            run = others.run()
            print(json.dumps(response["timings"]), file=stream, flush=True)
            metrics, reply = llama_result(task, response)
            yield metrics, reply, dict(launch, contextTokens=made, **run), memory.of_run(metrics), i == 0


def text_tokens(sock, thinking):
    """How many tokens the long text is for the model of this server, with its chat template, or None when the server does not say."""
    try:
        return request(sock, "/v1/chat/completions/input_tokens", llama_request(TEXT, thinking)[1])["input_tokens"]
    except (ValueError, KeyError) as exc:
        print(f"the tokens of the long text were not counted: {exc}", flush=True)
        return None


def llama_answers(argv, env, log, thinking):
    """([(text, did the limit cut it)]: llama.cpp's answers to the short questions, the tokens of the long text)."""
    with llama_server(argv, env, log, dict) as (sock, _, launch, stream, _):
        choices = []
        for question, _ in answer_check.QUESTIONS:
            body = settings("request", "answers", question, answer_check.LIMIT)
            choices.append(request(sock, body.endpoint, body.options)["choices"][0])
        launch["engineSettings"].update(body.record)
        print("\nANSWER_SETTINGS " + json.dumps(launch), file=stream, flush=True)
        length = text_tokens(sock, thinking)
    return [(choice["message"].get("content") or "", choice.get("finish_reason") == "length") for choice in choices], length


class NoAnswer(Exception):
    """What an engine said when it stopped at the four short questions."""


def litert_answers(argv, env, log):
    """The answers of LiteRT-LM, from a process of its own (litertlm_answers.py)."""
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        engine = Popen(argv, env=env, cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        try:
            output, _ = engine.communicate(timeout=ANSWER_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f"LiteRT-LM did not answer four short questions in {compare_screen.minutes(ANSWER_SECONDS)}: this "
                             "machine is too slow for the file, or other programs keep it busy") from exc
        finally:
            engine.kill()  # nothing, when it has ended
            engine.wait()
        stream.write(output)
    line = next((line for line in output.splitlines() if line.startswith(ANSWERS_MARK)), None)
    if line is None:
        if engine.returncode > 0 and (said := compare_screen.engine_error(output.splitlines())):
            raise NoAnswer(f"it stopped with an error before it answered: {said}")
        raise ValueError(f"LiteRT-LM gave no answers (exit code {engine.returncode}), see {log}")
    return json.loads(line[len(ANSWERS_MARK):])


def files_by_cell(manifest):
    return {(file["runtime"], file["model_id"]): file for file in manifest["files"]}


def too_long(directory, files, cells):
    """{cell: why it is not measured}: the long text, where the model's own tokenizer makes more tokens of it than the reply leaves of
    the context. It is counted after the short questions (ask), and stands beside the answers. files: files_by_cell."""
    counted = {path.name.removesuffix(".answers.json"): json.loads(path.read_text(encoding="utf-8")).get("textTokens")
               for path in directory.glob("*.answers.json")}
    most = CONTEXT - BUDGET
    return {cell: f"this model's tokenizer makes {tokens:,} tokens of it, and only {most:,} leave room for the reply"
            for cell in cells if cell[2] == TEXT and (tokens := counted.get(compare_screen.side(files[cell[:2]])) or 0) > most}


def ask(directory, file, program, path, conditions, thinking):
    """Four short questions to one engine, before anything is measured -> why its file cannot be used, or None. The report
    reads the answers again."""
    runtime = file["runtime"]
    name = compare_screen.with_file(compare_screen.NAMES[runtime], file)
    print(f"=== QUESTIONS {name} ===", flush=True)
    argv, env = engine_command(runtime, program, path, conditions, ASKS)
    if runtime == engines.LITERT:
        argv += ["--cache-dir", str(conditions["weights"])]
    log = directory / f"{compare_screen.side(file)}-questions.log"
    try:
        texts, length = llama_answers(argv, env, log, thinking) if runtime == engines.LLAMA else (litert_answers(argv, env, log), None)
    except NoAnswer as exc:
        print(f"answers: none: {exc}", flush=True)
        return f"{compare_screen.NAMES[runtime]} with {file['ref']}: {exc}"
    how = reported(log.read_text(errors="replace"), "ANSWER_SETTINGS ")
    answers = compare_starts.judged_answers(texts)
    with (directory / f"{compare_screen.side(file)}.answers.json").open("x") as stream:
        json.dump({"runtime": runtime, "file": file["ref"], "answers": answers, "conditions": how, **({"textTokens": length} if length else {})},
                  stream, indent=2)
    wrong = "".join(f' Wrong: {compare_starts.said(answer)} to "{answer["question"]}"' for answer in answers if not answer["right"])
    if compare_starts.one_answer([answer["text"] for answer in answers]):
        wrong = f" All {len(answers)} are the same: {compare_starts.said(answers[0])}"
    print(f"answers: {sum(answer['right'] for answer in answers)} of {len(answers)} are right.{wrong}", flush=True)
    why = compare_starts.wrong_answer({answer["question"]: answer for answer in answers}, {})
    return why and f"{compare_screen.NAMES[runtime]} with {file['ref']}: {why}"


def cpu_libraries(output):
    """{graph: {CPU library: [operations it took, of how many]}} of the graphs that read a prompt and write an answer, in the
    order of LiteRT-LM's log. The log can name a graph several times. With a smaller number of operations the line is about
    what the lines before it left, and what it took is added. With as many or more, the graph was planned anew."""
    found = {}
    for took, of, delegate, graph in TAKEN.findall(output):
        took, of, library = int(took), int(of), CPU_LIBRARIES.get(delegate, delegate)
        taken = found.get(graph)
        if not taken or of >= next(iter(taken.values()))[1]:
            found[graph] = {library: [took, of]}
        elif library in taken:
            taken[library][0] += took
        else:
            taken[library] = [took, of]
    return found


def made_context(output, asked=CONTEXT, fixed=None):
    """(the context length LiteRT-LM made, what says so), (None, None) when nothing does. Most model files hold a placeholder for
    it, and the engine writes the length it was asked for in its place, which its log names. Another file keeps the length it
    was made for (`fixed`, read from the file): the log names it only when it is shorter than asked for."""
    if shorter := SHORTER_CONTEXT.search(output):
        return int(shorter[1]), "log"
    if made := {int(number) for number in MADE_CONTEXT.findall(output)}:
        return asked if asked in made else max(made), "log"
    return (fixed, "model file") if fixed == asked else (None, None)


def launch_checks(output, asked=CONTEXT, fixed=None):
    """The launch's own log lines: every model signature the engine named was taken by a CPU delegate
    (parsers.litert_backend_conditions), and by more than half. Returns what the records keep of them."""
    if re.search(r"Invalid decode", output, re.IGNORECASE):
        raise ValueError("LiteRT-LM reported invalid decode")
    evidence = parsers.litert_backend_conditions(output, "cpu", None, side=True)
    delegates = {m[1] for line in evidence.get("backendRegistered") or []
                 for m in [parsers.RE_SIDE_DELEGATE.search(line)] if m}
    if not delegates:
        raise ValueError("LiteRT-LM named no delegate for the model's signatures")
    others = sorted(delegates.difference(parsers.CPU_DELEGATES))
    if others:
        raise ValueError(f"LiteRT-LM ran model signatures on {', '.join(others)} for a CPU cell")
    libraries, (made, source) = cpu_libraries(output), made_context(output, asked, fixed)
    for graph, taken in libraries.items():
        took, of = sum(took for took, _ in taken.values()), next(iter(taken.values()))[1]
        if took < TAKEN_AT_LEAST * of:
            raise ValueError(f"LiteRT-LM's CPU library took {took} of the {of} operations of {graph}. The rest ran in slow code, "
                             "so this is not LiteRT-LM's speed")
    return dict({key: evidence[key] for key in ("ynnpackRequested", "ynnpackMode", "ynnpackLines") if key in evidence},
                contextTokens=made or asked, contextRead=made is not None, **({"contextReadFrom": source} if source else {}),
                cpuLibraries=libraries)


def litert_result(line):
    """The metrics of a run, from the counts and speeds the engine reported (litertlm_package_bench.py)."""
    row = json.loads(line[len(RUN_MARK):])
    # the first token at the latest, by the engine's own counter: an order of prompt speeds needs it (prompt_clock.py)
    step = "after_open_in_second" in row and first_step_at_most(0, row["after_open_in_second"], SimpleNamespace(**row))
    return dict({"firstStepAtMostMS": step} if step else {}, promptTokenCount=row["last_prefill_token_count"],
                promptTokensPerSecond=row["last_prefill_tokens_per_second"],
                generatedTokenCount=row["last_decode_token_count"],
                decodeTokensPerSecond=row["last_decode_tokens_per_second"],
                firstTokenLatencyMS=row["time_to_first_token_in_second"] * 1000)


def litert_results(output, runs=RUNS):
    """One metrics dict per run."""
    rows = [line for line in output.splitlines() if line.startswith(RUN_MARK)]
    if len(rows) != runs:
        raise ValueError(f"LiteRT-LM printed {len(rows)} runs, {runs} were asked for")
    yield from map(litert_result, rows)


def litert_runs(argv, env, log, wait, cpus, asked=CONTEXT, fixed=None):
    """Four runs of the package's own benchmark in one process, with its own weight cache. What the other
    programs did in a run is read when its line comes. asked, fixed: made_context."""
    cmd = [*argv, "--prefill", "1024", "--decode", str(BUDGET), "--runs", str(RUNS)]
    output, seen = [], []
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        launch = wait()
        engine = Popen(cmd, env=env, cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        memory = Memory(engine.pid)
        out_of_time = threading.Event()
        late = threading.Timer(START_SECONDS, lambda: (out_of_time.set(), engine.kill()))
        try:
            late.start()
            others = Others(cpus, engine.pid)
            for line in engine.stdout:
                if line.startswith(RUN_MARK):
                    seen.append((others.run(), memory.of_run(litert_result(line))))
                output.append(line)
                stream.write(line)
            code = engine.wait()
        finally:
            late.cancel()
            memory.ended.set()
            engine.kill()  # nothing, when it has ended
            engine.wait()
            engine.stdout.close()
    if out_of_time.is_set():
        raise ValueError(f"LiteRT-LM did not finish its {RUNS} runs in {compare_screen.minutes(START_SECONDS)}")
    if code or len(seen) < RUNS:
        raise StartDied(f"LiteRT-LM ended after {len(seen)} of its {RUNS} runs (exit code {code})")
    launch = dict(launch, **reported("".join(output), RUN_MARK), **launch_checks("".join(output), asked, fixed))
    for i, (metrics, (run, reads)) in enumerate(zip(list(litert_results("".join(output))), seen)):
        yield metrics, None, dict(launch, **run), reads, i == 0


def text_check(text):
    """parsers.text_integrity, with the rules by which the report reads a reply (stored_reply: whether it repeats itself and
    whether it names what was asked; a loop on one line has no repeated lines to count), and one for words in random order."""
    verdict, slips = parsers.text_integrity(text), len(word_slips(text))
    flags = [flag for flag, found in (
        ("text-empty-or-degenerate", "text-empty-or-degenerate" in verdict["flags"]
         or stored_reply.garbled(text, slips)),
        ("text-off-task-screen", stored_reply.off_task(text) or no_answer_in_words(text)),
        ("text-repetition-loop", "text-repetition-loop" in verdict["flags"] or stored_reply.repeats(text))) if found]
    return dict(verdict, status="FAIL" if flags else "PASS", flags=flags, wordSlips=slips)


FILLER, QUESTION = (set(re.findall("[a-z]{4,}", part.lower())) for part in PROMPT.rsplit("\n\n", 1))
SMALL = set("a an and are as at be but by can for from in into is it its of on or that the they this to when with without you your".split())


def no_answer_in_words(text):
    """Does a reply name the subject by chance only? It shares fewer than two words with the question, and it is the filler text
    again or tokens in random order, with one small word in 25 or fewer. A short list of good points can share as few words with
    the question. Of 283 different replies in results/raw, the seven of random tokens had one small word in 31 or fewer, every
    other one had one in 11 or more."""
    words = re.findall("[a-z]+", text.lower())
    return stored_reply.latin(text) and len(QUESTION & set(words)) < 2 and (
        2 * sum(word in FILLER for word in words) > len(words) or 25 * sum(word in SMALL for word in words) <= len(words))


def check_metrics(metrics, task, context=CONTEXT):
    for field in ("promptTokensPerSecond", "decodeTokensPerSecond"):
        value = metrics.get(field)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"missing or invalid {field}")
    p, d = metrics.get("promptTokenCount"), metrics.get("generatedTokenCount")
    if not (type(p) is int and type(d) is int and 0 < d <= BUDGET and 0 < p <= context - BUDGET):
        raise ValueError(f"invalid counts {p}x{d}")
    if task == NATIVE and (p, d) != (1024, BUDGET):
        raise ValueError(f"expected 1024x{BUDGET}, got {p}x{d}")
    # The 1K text prompt is over 1,024 tokens with a chat template (a 2026-12-22 Mac record of Qwen3.5-0.8B: 1,359); fewer than
    # 1,024 means the engine did not get it (a dropped user turn, android/bench/testdata/litert-lm/README.md).
    if task == TEXT and p < 1024:
        raise ValueError(f"a {p}-token prompt for the 1K text task")


def engine_command(runtime, program, path, conditions, script=INSTRUMENT):
    """(how an engine starts with a file on the comparison's cores and with its context, its environment). script: what drives
    LiteRT-LM."""
    threads, context = str(conditions["cpuThreads"]), str(conditions["contextTokens"])
    words = (settings("server", "prefix", str(path), prefix=[str(program)], threads=threads, context=context).args if runtime == engines.LLAMA else
             [sys.executable, str(script), "--model", str(path), "--threads", threads, "--context", context])
    return ["taskset", "-c", conditions["cpusAllowedList"], *words], engines.engine_env(runtime, program)


def capture(directory, plan, file, task, conditions, device, thinking, asset, engine, max_wait, now, start, patience=0, previous=None):
    """One start of an engine: a record of each of its runs. start: what the records keep of its place among the others. patience: gate()'s."""
    program, version = engine
    # the caller's serve every cell; no second model guesses ahead (llama_server, litertlm_package_bench.py)
    conditions = dict(conditions, speculativeDecoding=False, **start)
    runtime = file["runtime"]
    path = matrix.artifact_path(plan / "models", file)
    prompt = "-prompt-text" if conditions.get("nativePrompt") == "text" else ""
    log = directory / f"{compare_screen.side(file)}-{task}{prompt}-{start['start']}{'-again' if start['repeated'] else ''}.log"
    cpus = conditions["cpusAllowedList"]
    wait = functools.partial(gate, max_wait, now, conditions["cpuThreads"], start["startPlace"] == 1, patience)
    cmd, env = engine_command(runtime, program, path, conditions)
    if runtime == engines.LLAMA:
        runs = llama_runs(cmd, env, task, thinking, log, wait, cpus)
        sampler = "greedy"
        conditions["promptCache"] = False
        instrument = program.name
    else:
        weights = cpu_weights.Launch(cache_for(file, asset, conditions.get("nativePrompt")), previous)
        cmd += ["--cache-dir", str(weights.directory)]
        if conditions.get("nativePrompt") == "text":
            cmd += ["--native-prompt", "text"]
        runs = litert_runs(cmd, env, log, wait, cpus, conditions["contextTokens"], file.get("fixed_context"))
        sampler = "engine-default"
        instrument = INSTRUMENT.name
    if task == NATIVE:
        # Synthetic tokens on both sides: the benchmark has no sampler to match, so what each engine used is recorded
        # apart from "sampler", which compare.py pairs text rows by.
        conditions.update(syntheticPromptTokens=1024, nativeSampler=sampler)
    if task == TEXT:
        conditions.update(sampler=sampler, promptVersion=gen_task_prompts.VERSIONS[task], chatTemplate="jinja",
                          thinking="template-default" if thinking is None else thinking)
    model = dict(id=file["model_id"], file=file["file"], hfRepoId=file["repo"],
                 quantization=compare.bit_label(file["bits"]), bits=file["bits"], sha256=file["sha256"])
    if "revision" in file:
        model["hfRevision"] = file["revision"]
    records = []
    for i, (metrics, reply, launch, reads, cold) in enumerate(runs, 1):
        check_metrics(metrics, task)
        if not cold:  # LiteRT-LM loads the file in the time of its first run
            try:
                compare_starts.check_clock(metrics, launch["runSeconds"])
            except ValueError as exc:  # a computer that stood still, or an engine that reads its clock wrongly
                launch = dict(launch, clockApart=str(exc))
        metrics.update(coldRun=cold, prefillTokensPerSecond=metrics["promptTokensPerSecond"],
                       contextTokensConfigured=launch["contextTokens"])
        if conditions.get("nativePrompt") == "text":
            metrics["harnessStamp"] = "+text-prompt"
        record = dict(schemaVersion=1, id=str(uuid.uuid4()), platform=RECORD_PLATFORM, device=device,
                      timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      runtime=runtime, engineVersion=version, engineArtifact="sha256:" + asset["artifact_sha256"],
                      task=task, model=model, metrics=metrics,
                      conditions=dict(conditions, **launch, run=i, runs=RUNS, warm=not cold,
                                      outputTokenBudget=conditions["maxOutputTokens"]),  # as a phone's record names it
                      provenance=dict(campaign=directory.name, rawLog=log.name, instrument=instrument, memoryReads=reads))
        if task == TEXT:
            # text-check-rule: the runner's own screen, as the Android runner stamps it (build_summary reads it)
            text = reply or ""
            record["outputSample"] = text
            record["conditions"]["textCheck"] = text_check(text)
            record["conditions"]["textOutputSHA256"] = hashlib.sha256(text.encode()).hexdigest()
        records.append(record)
    if len(records) != RUNS or len({r["metrics"]["promptTokenCount"] for r in records}) != 1:
        raise ValueError(f"{task}: incomplete runs or inconsistent prefill counts")
    if runtime == engines.LITERT:
        try:
            weights.finish(log, records, preparing=start["start"] == 0)
        except ValueError as exc:
            raise StartDied(str(exc).rstrip(".")) from exc
    with log.with_suffix(".jsonl").open("x") as stream:
        for record in records:
            print(json.dumps(record, allow_nan=False), file=stream)
    return records


def run(args):
    root = matrix.comparison_root(args.campaign)
    plan, raw, _ = compare.locations(args.campaign, True)
    directory = matrix.write_target(raw / args.campaign, root)
    if args.cells.resolve() != (plan / "compare.cells").resolve():
        raise ValueError("use the campaign's staged compare.cells")
    manifest = json.loads((directory / "compare.json").read_text())
    if manifest.get("platform") != PLATFORM:
        raise ValueError(f"{directory}: not a {PLATFORM} comparison")
    program_names.log_beside(directory)
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    rows = read_cells(args.cells)
    cells = [(rt, mid, task) + prompt_key(opts) for _, rt, mid, task, opts in rows]
    expected = {tuple(c) for c in manifest["requested_cells"]}
    if (len(set(cells)) != len(cells) or set(cells) != expected
            or any(cell[:2] not in files for cell in cells)):
        raise ValueError("the cells do not match the campaign manifest")
    with matrix.run_lock(plan, args.campaign):
        if any(directory.glob("*.jsonl")) or any(log.name != compare_screen.LOG for log in directory.glob("*.log")):
            raise ValueError("campaign already contains records")
        try:
            measure(args, directory, plan, manifest, files, rows)
        finally:
            matrix.remove_staged(plan / "models")
    print(f"=== campaign dir: {directory} ===", flush=True)


def turns(starts, tasks, busy):
    """The starts of the plan, then once more each round in which the machine was busy, with both engines, so that the two
    keep their turns: (place of the cell, number of the start, again). The caller fills `busy` with (place, number)."""
    yield from ((place, number, False) for place, number in starts)
    rounds = {(tasks[place], number) for place, number in busy}
    yield from [(place, number, True) for place, number in starts if (tasks[place], number) in rounds]


def cache_for(file, asset, native_prompt=None):
    return cpu_weights.folder(asset["tag"], asset["artifact_sha256"], file["sha256"], native_prompt)


def measure(args, directory, plan, manifest, files, rows):
    cells = [(rt, mid, task) + prompt_key(opts) for _, rt, mid, task, opts in rows]
    tasks, busy = [cell[2] for cell in cells], []
    verified = verify_staged(manifest, plan)
    runtimes = sorted({cell[0] for cell in cells})
    releases = engines.releases()
    for rt in runtimes:
        if releases.get(rt) != manifest["engines"].get(rt):
            raise ValueError(f"{rt}: release changed since preparation")
    device, conditions = machine()
    lengths = {task: int(opts["context-tokens"]) for *_, task, opts in rows}
    conditions["contextTokens"] = lengths.get(NATIVE, CONTEXT)
    print(device, conditions, flush=True)
    hashes = {}
    with tempfile.TemporaryDirectory() as temp:
        binaries = {rt: engines.install(rt, releases[rt], Path(temp)) for rt in runtimes}
        asked, previous = [], {}
        for (rt, _), file in sorted(files.items()):
            path = matrix.artifact_path(plan / "models", file)
            how = conditions
            if rt == engines.LITERT:
                modes = dict.fromkeys(opts.get("native-prompt") for _, engine, mid, _, opts in rows
                                      if (engine, mid) == (rt, file["model_id"]))
                for mode in modes:
                    directory_for_weights = cache_for(file, releases[rt], mode)
                    cpu_weights.remember(directory_for_weights, compare.source_of(file) / file["file"])
                    if cpu_weights.missing(directory_for_weights, path):
                        cpu_weights.require_space(file["bytes"], compare.SPARE_BYTES)
                        print(cpu_weights.NOTE, flush=True)
                        warmup = dict(conditions, nativePrompt="text") if mode == "text" else conditions
                        records = capture(directory, plan, file, NATIVE, warmup, device, manifest.get("thinking"),
                                          releases[rt], binaries[rt], args.max_wait, args.now,
                                          dict(start=0, starts=manifest["starts"], repeated=False, startPlace=0), previous=previous)
                        hashes.update({r["id"]: file["sha256"] for r in records})
                    else:
                        previous[directory_for_weights] = cpu_weights.snapshot(directory_for_weights)
                    how = dict(conditions, weights=directory_for_weights)
            asked.append(ask(directory, file, binaries[rt][0], path, how, manifest.get("thinking")))
        if any(asked):
            raise ValueError(f"no usable answers: {' '.join(filter(None, asked))}")
        left_out = too_long(directory, files, cells)
        for cell, why in left_out.items():
            print(f"=== LEFT OUT {' / '.join(cell)}: {why} ===", flush=True)
        starts = [(place, number) for place, number in plan_starts(tasks, manifest["starts"]) if cells[place] not in left_out]
        patience = iter([] if manifest["starts"] < STARTS else [FOR_AN_ORDER[0]])
        for i, (place, number, again) in enumerate(turns(starts, tasks, busy), 1):
            _, rt, mid, task, opts = rows[place]
            prompt = " native-prompt=text" if prompt_key(opts) else ""
            print(f"=== CELL {rt} / {mid} / {task}{prompt} runs={RUNS} start={number}{' again' if again else ''} ===", flush=True)
            if i > 1:
                time.sleep(int(opts.get("cooldown", PAUSE)) - LOOK_EVERY)  # gate() looks for the rest of the pause
            try:
                launch_conditions = dict(conditions, contextTokens=lengths[task])
                if opts.get("native-prompt") == "text":
                    launch_conditions["nativePrompt"] = "text"
                records = capture(directory, plan, files[rt, mid], task, launch_conditions, device,
                                  manifest.get("thinking"), releases[rt], binaries[rt], args.max_wait, args.now,
                                  dict(start=number, starts=1 if task == TEXT else manifest["starts"], repeated=again, startPlace=i),
                                  0 if task == TEXT or manifest["starts"] < STARTS else next(patience, FOR_AN_ORDER[1]), previous=previous)
            except StartDied as exc:
                print(f"start failed: {exc}", flush=True)
                with (directory / "FAILURES.txt").open("a") as stream:  # the report prints its lines (compare.print_failures)
                    print(f"{compare_screen.column(files[rt, mid])} {task}, start {number}{', the repeat' if again else ''}: {exc}.", file=stream)
                if not args.now:
                    busy.append((place, number))
                continue
            how = [record["conditions"] for record in records]
            if failed := sum(one.get("textCheck", {}).get("status") == "FAIL" for one in how):
                print(f"answers failed the text check: {failed} of {len(how)}", flush=True)
            if why := why_busy(how):
                print(f"busy start: {why}", flush=True)
            if apart := clock_apart(how):
                print(f"start not used: {apart}", flush=True)
            if (why or apart) and not args.now:
                busy.append((place, number))
            hashes.update({r["id"]: verified[rt, mid] for r in records})
    if verify_staged(manifest, plan) != verified:
        raise ValueError("comparison artifacts changed during capture")
    with (directory / "artifact_hashes.json").open("x") as stream:
        json.dump(hashes, stream, indent=2)


# ---------------------------------------------------------------- the report
# One start of an engine. cell: (runtime, model, task). runs: {number of the run: its row}. row: the start's own numbers, or
# None (compare_starts.start_row). why: what kept the machine busy (why_busy). apart: its speeds do not fit the clock (clock_apart)
Start = namedtuple("Start", "cell number again place runs row why apart", defaults=("",))
# What a comparison's records say. counts: {cell: its starts that count}. planned: {cell: how many starts it was to have}.
# marked: --now measured on a busy machine, so every start is shown and none is a result. answers: each engine's answers to the
# short questions (compare_starts.answers_kept). left_out: {cell: why it was not measured} (too_long); the manifest here is without them.
# files: files_by_cell.
Results = namedtuple("Results", "manifest records requested refused starts counts planned marked answers left_out files text_failed")


def read_starts(records):
    """{(cell, number, again): Start}, in the order they ran."""
    found = {}
    for row, record in records:
        how = record["conditions"]
        key = compare.record_cell(row), how.get("start", 1), bool(how.get("repeated"))
        found.setdefault(key, {})[how["run"]] = build_summary.as_csv_row(row), how
    places = compare_starts.start_places({key: {n: row.get("timestamp") for n, (row, _) in runs.items()} for key, runs in found.items()})
    starts = {}
    for key, place in places.items():
        runs = dict(sorted(found[key].items()))
        rows, hows = {run: row for run, (row, _) in runs.items()}, [how for _, how in runs.values()]
        starts[key] = Start(*key, place, rows, compare_starts.start_row(rows), why_busy(hows), clock_apart(hows))
    return starts


def read_results(directory, manifest):
    records = [(dict(row, context_tokens=NOT_KNOWN) if record["conditions"].get("contextRead") is False else row, record)
               for row, record in compare.comparison_rows(directory, manifest, matrix.captured_hashes(directory))]
    requested, starts = compare.requested_cells(manifest), read_starts(records)
    # Without the long text a file's answers are checked by the short questions alone, like LiteRT-LM's here.
    files = files_by_cell(manifest)
    left_out = too_long(directory, files, requested)
    manifest = dict(manifest, requested_cells=[cell for cell in requested if cell not in left_out])
    refused = compare.refused_cells(compare.requested_cells(manifest), records)
    marked = bool(manifest.get("now")) and any(start.why for start in starts.values())
    planned = {cell: 1 if cell[2] == TEXT else manifest.get("starts", 1) for cell in requested}
    counts = {cell: [] for cell in requested}
    for task in compare.TASKS:
        cells = [cell for cell in requested if cell[2] == task]
        for number in range(1, max((planned[cell] for cell in cells), default=0) + 1):
            # A round that ran twice counts with the pass in which more engines have a start that counts.
            passes = [[start for cell in cells if (start := starts.get((cell, number, again))) and start.row
                       and cell not in refused and not start.apart and (marked or not start.why)] for again in (False, True)]
            for start in max(passes, key=len):
                counts[start.cell].append(start)
    failed = compare.failed_replies((row, record) for row, record in records if record["conditions"]["run"] in compare_starts.COUNTED)
    return Results(manifest, records, requested, refused, starts, counts, planned, marked, compare_starts.answers_kept(directory),
                   left_out, files, failed & set(requested))


def lacking_cells(found):
    """The cells with fewer starts that count than planned."""
    return [cell for cell in found.requested if len(found.counts[cell]) < found.planned[cell]]


def unanswered(file, answers, name):
    """Why nobody knows that an engine's file answers as it should, or None."""
    if (mine := compare_screen.side(file)) not in answers:
        return f"{name} was not asked the four short questions"
    why = compare_starts.wrong_answer(answers[mine], {})
    return why and f"{name}: {why}"


def short_text_reply(found):
    """compare_starts.short_reply of the runs of the long text that count."""
    for (cell, _, _), start in found.starts.items():
        for number, row in start.runs.items():
            if cell[2] == TEXT and number in compare_starts.COUNTED:
                if why := compare_starts.short_reply(engine_name(found, cell), float(row["gen_tokens"])):
                    return why
    return None


def told_reply(pair, cells, found):
    """What the replies to the long text say against an order of these two of the table's cells (compare.told_apart), in words."""
    apart = compare.told_apart(pair, compare.reply_words(found.records), cells)
    return apart and f"{engine_name(found, apart[0])}: {apart[1]}"


def engine_name(found, cell):
    """What a sentence calls a side of the comparison: the engine, with its file where it has two."""
    return compare_screen.with_file(compare_screen.NAMES[cell[0]], found.files[cell[:2]])


def slower_and_slower(starts, name):
    """A line when an engine wrote or read slower from each start to the next, by more than the limit in all."""
    if any(start.place is None for start in starts):
        return
    starts = sorted(starts, key=lambda start: start.place)
    for doing, metric in (("reading the prompt", "prefill_tps"), ("writing the answer", "decode_tps")):
        read = [float(start.row[metric]) for start in starts]
        if len(read) >= STARTS and read == sorted(set(read), reverse=True) and read[-1] < read[0] * (1 - compare_starts.MEDIANS_APART):
            yield (f"{name} got slower from start to start at {doing}: "
                   f"{', '.join(f'{speed:.0f}' for speed in read)} tok/s. A processor that gets warm lowers its clock. Let the "
                   "computer cool down, then measure again.")


NOT_KNOWN = "not known"  # in place of a context length that LiteRT-LM's log does not name


def contexts(rows):
    """The context lengths the engines made for these rows: "2048", or each engine with its own."""
    made = {}
    for row in rows:
        made.setdefault(row["runtime"], set()).add(str(row["context_tokens"]))
    if len(set().union(*made.values())) == 1:
        return str(*set().union(*made.values()))
    return ", ".join(f"{' and '.join(sorted(lengths))} ({runtime})" for runtime, lengths in sorted(made.items()))


def side_for(found, cell, name=""):
    starts = found.counts[cell]
    return compare_starts.Side(cell[0], [start.row for start in starts], "", found.files[cell[:2]], True,
                               [start.place for start in starts], name, [start.runs for start in starts])


def order_of(found, one, other, cells):
    """(may these two be ranked, the lines that say which is faster or why neither is), on the engines' own benchmark. cells: every side
    that ran it. Two files of one engine are called by their names, two engines by theirs."""
    pair = one, other
    names = [found.files[cell[:2]]["name"] if one[0] == other[0] else engine_name(found, cell) for cell in pair]
    if found.marked:
        return False, [f"{' / '.join(names)}: {compare_screen.NOT_A_RESULT}"]
    a, b = (side_for(found, cell, name) for cell, name in zip(pair, names))
    # Under these the numbers cannot be set against each other, however often an engine starts.
    made, once = contexts(a.runs + b.runs), found.manifest.get("starts", 1) < STARTS
    apart = short_text_reply(found) or told_reply(pair, cells, found) or (
        compare_starts.NO_CONTEXT if NOT_KNOWN in made else None if made.isdigit() else f"their context lengths are {made}")
    if once and not apart:
        first, wrote = (statistics.median(compare_starts.speeds(a, reading) or [math.nan]) / statistics.median(
            compare_starts.speeds(b, reading)) for reading in (True, False))
        return False, [f"{' / '.join(names)}: {first:.2f}x up to the first token, decode {wrote:.2f}x", compare_starts.ONE_START]
    why = apart if once else (
        next(filter(None, (unanswered(found.files[cell[:2]], found.answers, name) for cell, name in zip(pair, names))), None)
        or compare_starts.no_order(a, b, "machine", len([cell for cell in found.requested if cell[2] == NATIVE])) or apart)
    if why:
        return False, [f"On the CPU, no order between {' and '.join(names)}: {why}."]
    sides = [(cell[0], dict(render_leaderboard.arm_row([row for start in found.counts[cell] for row in start.runs.values()]), own_run=True),
              compare.warm_arm([start.row for start in found.counts[cell]])) for cell in pair]
    asked = [("On the CPU", RECORD_PLATFORM, NATIVE, sides, metric, names) for metric in ("prefill_tps", "decode_tps")]
    lines = [compare.faster_line(*speed) for speed in asked]
    if one[0] == other[0]:
        lines += compare.small_gain(asked)
    if apart := model_bits.differences(a.file["bits"], b.file["bits"]):
        which = f"The files of {' and '.join(names)}" if len(cells) > 2 else "The two files"
        lines.append(f"{which} do not store all weights with the same bits: {'; '.join(apart)}.")
    kept_apart = any(" no order at " in line and f": {compare_starts.NEAR} (" not in line for line in lines)   # by more than the numbers themselves
    return not kept_apart, lines


def orders(found):
    """(may the sides be ranked, for each two of them the lines that say which is faster or why neither is): the two files of one engine
    first, then LiteRT-LM against llama.cpp."""
    if any(cell[2] == NATIVE for cell in found.text_failed):
        return False, [[compare.NO_TEXT_ORDER]]
    cells = [cell for cell in found.requested if cell[2] == NATIVE and found.counts[cell]]
    pairs = [(one, other) for n, one in enumerate(cells) for other in cells[n + 1:] if one[0] == other[0]]
    pairs += [(one, other) for one in cells for other in cells if (one[0], other[0]) == (engines.LITERT, engines.LLAMA)]
    said = [order_of(found, *pair, cells) for pair in pairs]
    return bool(said) and all(ranked for ranked, _ in said), [lines for _, lines in said]


def engines_line(found):
    """The engine versions the records name, and what this checkout would run instead."""
    ran = {row["runtime"]: row["engine_version"] for row, _ in found.records if row["engine_version"]}
    now = {runtime: release["tag"] for runtime, release in engines.releases().items() if ran.get(runtime) not in (None, release["tag"])}
    return f"Engines: {mac_program.text(ran) or 'not named'}." + (f" This checkout expects {mac_program.text(now)}." if now else "")


def stopped(directory, manifest):
    """The one line about a comparison that ended before its last measurement, or None."""
    if (directory / "artifact_hashes.json").is_file():
        return None
    done = {path.stem.removesuffix("-again") for path in directory.glob("*.jsonl") if not path.stem.endswith("-0")}
    planned = plan_starts([cell[2] for cell in compare.requested_cells(manifest)], manifest.get("starts", 1))
    return f"stopped after {len(done)} of {len(planned)} measurements; there is no report"


@profile_next.closes
def report(directory, manifest):
    """Whether all checks passed, the tables of one comparison and the lines under them. A number is the median of the starts
    that count."""
    if why := stopped(directory, manifest):
        raise ValueError(why)
    found = read_results(directory, manifest)
    files = found.files
    mark = f" ({compare_screen.NOT_A_RESULT})" if found.marked else ""
    told, answer = compare.reply_words(found.records), ()
    checks = checked(found)
    print("\n" + "\n".join(compare_screen.verdict(planned_rows(found), checks, sum(again for _, _, again in found.starts), orders(found)[0], "table",
                                                  "starts", found.manifest.get("starts", 1) < STARTS)))
    for task in (NATIVE, TEXT):  # first the table with both engines
        rows = [row for row, _ in found.records if row["task"] == task]
        if not rows:
            continue
        alone = f", {compare_screen.NAMES[engines.LLAMA]} only" if task == TEXT else ""
        print(f"\n{manifest['base']} {manifest['set']} | {RECORD_PLATFORM} {rows[0]['device']} | {task}{alone} | ctx={contexts(rows)} | "
              f"prompt={rows[0]['prompt_version'] or 'default'} | {directory.name}{mark}")
        print("| Runtime | Warm prefill tok/s | Prefill spread % | First token ms | Warm decode tok/s | Decode spread % | Starts "
              "| Text check | File | Bits |")
        print("|---|---:|---:|---:|---:|---:|---:|---|---|---|")
        whole, shown = {}, []
        for cell in sorted(cell for cell in found.requested if cell[2] == task):
            ran = [row for start in found.starts.values() if start.cell == cell for row in start.runs.values()]
            if not ran:
                continue
            file, arm = files[cell[:2]], compare.warm_arm(ran)
            whole[" ".join(cell[:2] + cell[3:])] = arm
            text, tail = compare.text_label(arm, flags=True), f"{file['ref']} | {compare.bit_label(file['bits'])} |"
            name = " ".join((compare_screen.column(file), *cell[3:]))
            if cell in found.refused:
                text = compare.refused_text_label(arm, task, found.refused[cell])
                print(f"| {name} | — | — | — | — | — | 0 | {text} | {tail}")
                continue
            counts = found.counts[cell]
            if not counts:
                lost = "busy" if any(start.why for start in found.starts.values() if start.cell == cell) else "—"
                print(f"| {name} | {lost} | — | {lost} | {lost} | — | 0 | {text} | {tail}")
                continue
            words = render_leaderboard.note_beside(render_leaderboard.beside_words(compare.with_replies(arm, cell, told, starts=True), "warm"))
            arm = compare.warm_arm([start.row for start in counts])
            prefill, decode = compare.marked_speeds(arm, arm["warm"], compare_screen.rough_speeds(arm, "starts"))
            shown.append(arm)
            spreads = [compare.number(arm[name]) if len(counts) > 1 else "—" for name in ("prefill_spread", "spread")]
            first = compare_starts.first_token_ms(compare_starts.Side(cell[0], [start.row for start in counts], "", file, True, ()))
            wait = statistics.median(first) if first else None
            print(f"| {name}{mark} | {prefill} | {spreads[0]} | "
                  f"{render_leaderboard.marked_value(arm, wait, compare.number(wait))} | {decode}{words} | {spreads[1]} | "
                  f"{len(counts)} | {text}{render_leaderboard.sampler_detail(arm)} | {tail}")
        compare.print_table_notes(shown)
        compare.print_left_out(whole)
        compare.print_slower_forms("linux", task, {name: (name.split(" ")[0], arm) for name, arm in whole.items()})
        if task == TEXT and any(cell[2] == task for cell in found.text_failed):
            print(compare.NO_TEXT_ORDER)
        if task == NATIVE:
            pairs = orders(found)[1]
            said = list(dict.fromkeys(line for lines in pairs for line in lines))
            answer = tuple(pairs[0]) if pairs else ()     # the last line says no more than what was asked: which of the two files is faster
            print("\n".join(said))
            if compare_starts.reading_named(said):
                print(compare_starts.TO_THE_FIRST_TOKEN)
    print()
    notes(directory, found)
    return checks._replace(found=answer)


def planned_rows(found):
    """The comparison's measurements, one for each file and task."""
    return [compare_screen.Measurement(f"linux {' '.join(cell)} runs={RUNS}", found.files[cell[:2]]) for cell in found.requested]


def checked(found):
    """What the records say against the numbers (compare_screen.checked), of a number of several starts."""
    problems = {**compare.speed_problems(found.manifest, found.records), **found.left_out}
    told = compare.reply_words(found.records)
    arms = {cell: compare.with_replies(compare.warm_arm([start.row for start in starts]), cell, told, starts=True)
            for cell, starts in found.counts.items() if starts}
    runs = {cell: min(len(start.runs) for start in found.starts.values() if start.cell == cell)
            for cell in {start.cell for start in found.starts.values()}}
    rows = planned_rows(found)
    more = compare_starts.few([(row.subject(), len(found.counts[row.key]), found.planned[row.key]) for row in rows
                               if row.key in lacking_cells(found) and row.key not in problems
                               and row.key not in found.text_failed and found.refused.get(row.key) != compare.TEXT_FAILED], len(rows))
    checks = compare_screen.checked(rows, arms, problems, runs, busy=found.marked, more=more, passes="starts", text_failed=found.text_failed)
    return checks._replace(text_failed=compare.text_failure_lines(found.text_failed, found.files))


def notes(directory, found):
    """The lines under the tables."""
    column = {cell: compare_screen.column(found.files[cell[:2]]) for cell in found.requested}
    for (cell, number, again), start in found.starts.items():
        if start.apart or start.why and not found.marked:
            words = (f"Not counted: {column[cell]}, {cell[2]}, start {number}: {start.apart}." if start.apart else
                     compare_starts.not_counted(column[cell], cell[2], number, start.why, "machine"))
            print(words + (" This start is a repeat." if again else " It ran once more." if (cell, number, True) in found.starts else ""))
    compare.print_failures(directory)
    if not found.marked:
        for (cell, number, again), start in found.starts.items():
            if not start.row:
                failed = any((row["text_check"] or "").startswith("FAIL") for row in start.runs.values())
                print(f"Not counted: {column[cell]}, {cell[2]}, start {number}. "
                      f"{'An answer failed the text check' if failed else 'A run is missing or ended badly'}.")
        for cell, starts in found.counts.items():
            for line in slower_and_slower(starts, engine_name(found, cell)):
                print(line)
    compare.print_named(found.files.values())
    native = [side_for(found, cell) for cell in found.requested if cell[2] == NATIVE]
    turned = len(native) > 1 and all(compare_starts.took_turns(a, b, len(native)) for a, b in itertools.combinations(native, 2))
    what = "file" if any(file.get("name") for file in found.files.values()) else "engine"
    print(compare_starts.foot(found.manifest.get("starts", 1) if turned else 1, what))
    if found.manifest.get("starts", 1) >= STARTS and any(cell[2] == TEXT and cell not in found.left_out for cell in found.requested):
        print(f"{TEXT} ran in one start: only one engine reads a text on Linux, so there is nobody to take turns with.")
    how, ran = {}, {}      # the conditions of each engine, and of each of LiteRT-LM's files, in the benchmark where it ran
    for row, record in found.records:
        how.setdefault(row["runtime"], record["conditions"])
        if row["task"] == NATIVE:
            how[row["runtime"]] = record["conditions"]
            if row["runtime"] == engines.LITERT:
                ran[row["runtime"], row["model_id"]] = record["conditions"]
    if how and all(one.get("cpuThreads") for one in how.values()):
        print("CPU threads: " + ", ".join(f"{runtime} {one['cpuThreads']}" for runtime, one in sorted(how.items())) + ".")
    asked = {compare_screen.column(file): file for file in found.files.values() if compare_screen.side(file) in found.answers}
    for line in compare_starts.answer_lines({name: found.answers[compare_screen.side(file)] for name, file in asked.items()},
                                            {name: unanswered(file, found.answers, name) for name, file in asked.items()}):
        print(line)
    for runtime in sorted({cell[0] for cell in found.requested} - {cell[0] for cell in found.requested if cell[2] == TEXT}):
        print(f"{runtime}: on Linux it runs the benchmark task only, so nothing else of its answers is checked.")
    for runtime in sorted(cell[0] for cell in found.left_out):
        print(f"{runtime}: it did not get the long text, so nothing else of its answers is checked.")
    replies = {compare_screen.column(found.files[row["runtime"], row["model_id"]]): record for row, record in found.records
               if row["task"] == TEXT and record["conditions"]["run"] == compare_starts.COUNTED[0]}
    for line in compare_starts.answer_starts({runtime: record.get("outputSample") or "" for runtime, record in replies.items()}):
        print(line)
    for runtime, record in replies.items():
        if doubt := record_truth.reply_whole(record_truth.Run("", record, reply=record.get("outputSample"))):
            print(f"{runtime}'s answer to that text is not whole: {doubt}.")
        elif (tokens := record["metrics"]["generatedTokenCount"]) < BUDGET:
            print(f"{runtime} ended that answer after {tokens} tokens. The task asks for more than fits into {BUDGET}.")
    samplers = {runtime: one["nativeSampler"] for runtime, one in how.items() if one.get("nativeSampler")}
    if samplers:
        print("Sampler of the benchmark task: " + ", ".join(f"{runtime} {name}" for runtime, name in sorted(samplers.items())) + ".")
    if any(one.get("engineCache") for one in ran.values()):
        print(cpu_weights.NOTE)
    for cell, litert in sorted(ran.items()):
        if taken := (litert.get("cpuLibraries") or {}).get("decode"):
            (first, (took, of)), *rest = taken.items()
            counts = [f"{first} took {took} of the {of} operations", *(f"{name} {n} of the rest" for name, (n, _) in rest)]
            print(f"{engine_name(found, cell)} on the CPU ran {' and '.join(taken)}. In the log's count for writing the answer, {', '.join(counts)}.")
    print(engines_line(found))


def show_report(directory, manifest, screen):
    """The report, where the log is, and what the comparison ends with -> the exit code, on Linux."""
    return screen.report([], lambda: report(directory, manifest))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cells", type=Path)
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--max-wait", type=int, default=MAX_WAIT,
                        help="seconds to wait for a quiet host before each launch")
    parser.add_argument("--now", action="store_true", help="wait for nothing; records of a busy host say so")
    args = parser.parse_args(argv)
    try:
        run(args)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, http.client.HTTPException,
            tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"run_linux_cpu: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, matrix.terminate)  # through every `finally`: the engine, the staged links, the unpacked files
    sys.exit(main())

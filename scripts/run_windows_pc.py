"""The Windows arm of compare.py: `.\\bench.cmd compare` typed on the PC that is measured. Plan, run and report in one go.

LiteRT-LM runs from its Python package on the CPU and on the GPU: the package's own benchmark, and its chat API for the
text prompt (scripts/litertlm_package_bench.py). llama.cpp runs its release server on the CPU and on the GPU, through
CUDA where that build finds a GPU and through Vulkan elsewhere. Each engine has three counted starts for a task, the two in
turns: A B, B A, A B. A start holds four runs of the task, and the median of the last three is its number.

On the CPU LiteRT-LM keeps its weight cache. The launch that writes it comes before all turns and does not count.
The model files are read where they are, with nothing copied or linked. The records stay in the private comparison cache
in the user's folder: the shared summary and page do not read them. What the terminal shows names no folder of the user,
so that it can be pasted into an issue.
"""
from collections import Counter, defaultdict, namedtuple
import datetime
import functools
import hashlib
import http.client
from http.client import HTTPException
import itertools
import json
from engine_settings import reported, settings
import math
import os
from pathlib import Path
import re
import socket
import statistics
import subprocess
from subprocess import Popen
import sys
import time
import uuid

import answer_check
from bench_common import atomic_write, prompt_of_record
import bench_setup
import build_summary
import compare
import compare_screen
import cpu_weights
from compare_starts import (
    COUNTED, NO_CONTEXT, NUMBER, ONE_START, RUNS, STARTS, TO_THE_FIRST_TOKEN, ClockApart, Side, answer_lines, answer_starts,
    answers_kept, check_clock, few, foot, in_turns, judged_answers, missed, no_order, not_counted, not_known, not_run,
    reading_named, said, start_places, start_row, took_turns, wrong_answer)
import gen_task_prompts
import model_bits
import model_list
import no_winner
import program_names
import render_leaderboard
import run_flags
import run_linux_cpu
import run_mac_matrix as matrix
import windows_engines as engines
import windows_pc

sys.path.insert(0, str(matrix.REPO))
from android.bench import parsers  # noqa: E402

PLATFORM = "windows"
TEXT, NATIVE = compare.TASKS   # in this order: without a reply that passed the check, a file has no speed on either
CONTEXT, BUDGET = run_linux_cpu.CONTEXT, run_linux_cpu.BUDGET
# llama-server reads the synthetic prompt before it writes, as LiteRT-LM does; llama-bench writes into an empty context
HARNESS = {"litert-lm": "compare-windows", "llama.cpp": "compare-windows+llama-server"}
NO_LOG = "the log of a start is gone or does not say how much of LiteRT-LM's model ran there"
REPEATS = 2            # so many rounds of a task that the PC was busy in run once more
RUNTIMES = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp"}
# the names the Windows records of this repository have
LITERT_CPU, LITERT_GPU, LLAMA_CPU = "litert-lm-cpu", "litert-lm-gpu", "llama.cpp"
LLAMA_GPU = {engines.LLAMA_CUDA: "llama.cpp-cuda", engines.LLAMA_VULKAN: "llama.cpp-gpu"}
LITERT_THREADS = 4     # LiteRT-LM's own default. Without --threads llama.cpp takes its own too, one per core
PAUSE_SECONDS = 15     # between two starts, so that one engine's heat is not the next one's
PAUSE_HEAVY_SECONDS = 60
START_SECONDS = 600    # a server that has not loaded its model by then has failed
RUN_SECONDS = 3600
SAMPLERS = {"engine-default": "by its own default, which the model file can set", "greedy": "always the likeliest one"}
# what a CPU library of LiteRT-LM says it took of the graph that writes the answer
# The graph that writes the answer; some models look up their embeddings in a small graph of its own (decode_embedder), mostly on the CPU.
TAKEN = re.compile(r"Replacing (\d+) out of (\d+) node\(s\) with delegate \((\w+)\) node.* for subgraph \d+ \(decode(?!\w*embedder)\w*\)")
CPU_LIBRARIES = {"YNNPackDelegate": "YNNPACK", "TfLiteXNNPackDelegate": "XNNPACK"}
SOFTWARE_GPU = re.compile(r"adapterType=CPU|Microsoft Basic Render|SwiftShader|llvmpipe", re.I)
NOT_RUN = (ValueError, KeyError, OSError, subprocess.SubprocessError, HTTPException)  # one start fails, not the rest


class TextTooLong(ValueError):
    """The long text and its reply do not fit the context together, which no other start changes. In the words of the Linux route
    (run_linux_cpu.too_long)."""

    def __init__(self, tokens, context):
        super().__init__(f"this model's tokenizer makes {tokens:,} tokens of it, and only {context - BUDGET:,} leave room for the reply")


def command_line(args, *extra):
    """The command as the person types it in PowerShell or cmd."""
    words = ["compare", args.model, "--set", args.set]
    for file in args.file:
        words += ["--file", file]
    if args.quick:
        words.append("--quick")
    if getattr(args, "native_prompt", None) == "text":
        words += ["--native-prompt", "text"]
    if args.threads:
        words += ["--threads", str(args.threads)]
    return r".\bench.cmd " + subprocess.list2cmdline([*words, *extra])


# ---------------------------------------------------------------- plan
def choose_files(args):
    """(model, the LiteRT-LM and llama.cpp files of these bits)."""
    _, model, known = compare.resolve_model(args.model, args.file)
    local = compare.overrides(args.file, args.set, list(RUNTIMES))
    if twice := next((runtime for runtime, own in local.items() if len(own) > 1), None):
        raise ValueError(f"--file names two files for {compare_screen.NAMES[twice]}. On a Windows PC a comparison takes one file of an engine")
    files, compiled = [], None
    for file in compare.select_files(model, known, args.set, local, PLATFORM):
        if file["runtime"] not in RUNTIMES:
            print(f"{file['runtime']}: does not run on Windows; left out")
            continue
        if "local" in file:
            file["repo"] = file["model_id"] = f"local/{Path(file['local']).stem}"
            file["ref"] = Path(file["local"]).name  # what the report shows
        else:
            compiled = model_list.compiled_ids() if compiled is None else compiled
            file["model_id"] = model_list.catalog_id(file, compiled)
        if file["runtime"] == "litert-lm" and (length := run_linux_cpu.fixed_context(file)):
            file["fixed_context"] = length
        files.append(file)
        print(f"{file['runtime']}: {file['ref']} ({file['set']}; {compare.bit_label(file['bits'])})")
    if len(files) < 2:
        raise compare.too_few(model, args.set, list(RUNTIMES), PLATFORM)
    if fixed_for(files) and fixed_for(files) < no_winner.NEEDED:
        raise ValueError(f"LiteRT-LM's file is made for {fixed_for(files):,} tokens, and a run needs {no_winner.NEEDED:,}. Choose another "
                         "file with --file, or other bits with --set")
    return model, files


def fixed_for(files):
    """The context length LiteRT-LM's file was made for, whatever is asked for (run_linux_cpu.fixed_context); None when it takes any."""
    return next((file["fixed_context"] for file in files if file.get("fixed_context")), None)


def context_of(start):
    """The context length of a start: the same for both engines, so the one LiteRT-LM's file was made for, when it is made for one."""
    return start.get("fixed") or CONTEXT


def require_memory(files):
    total, free = windows_pc.memory()
    for file in files:
        if file["bytes"] > compare.MEMORY_SHARE * total:
            raise ValueError(f"{file['ref']} is {file['bytes'] / 1e9:.1f} GB, more than {compare.MEMORY_SHARE:.0%} of "
                             f"this PC's memory ({total / 1e9:.1f} GB)")
    largest = max(file["bytes"] for file in files)
    if largest > free:
        return [f"The largest model file has {largest / 1e9:.1f} GB and {free / 1e9:.1f} GB of memory are free. "
                "Close programs and measure again."]
    return []


def fetch(files, args):
    """Download the model files that are not here. The files that are complete stay when a download stops."""
    again = command_line(args, "--fetch")
    for file in compare.missing_models(files, None):
        print(f"Fetching {file['ref']} ({bench_setup.megabytes(file['bytes'])})", flush=True)
        try:
            compare.fetch_published(file)
        except (OSError, HTTPException) as exc:
            if getattr(exc, "errno", None) in bench_setup.FULL:
                raise ValueError(f"The disk is full: free some space, then run {again} again.") from exc
            raise ValueError(bench_setup.network_reason(exc, file["ref"], again)) from exc


def ready_engines():
    """The engines setup put into this checkout, each file checked against the list it came with."""
    found = engines.present()
    needed = [name for name in (engines.LITERT, engines.LLAMA_CPU, engines.LLAMA_VULKAN) if name not in found]
    if needed:
        raise ValueError(f"the programs are not here yet: run {engines.SETUP}, then this command again")
    for engine in found.values():
        broken = bench_setup.damaged(engine.folder)
        if broken:
            raise ValueError(f"{engine.folder} is damaged ({broken}): delete that folder, then run {engines.SETUP}")
    return found


def llama_gpu(found):
    """(engine name, its GPUs) of the fastest llama.cpp build that finds a GPU: CUDA, else Vulkan. (None, []) without."""
    for name in (engines.LLAMA_CUDA, engines.LLAMA_VULKAN):
        devices = engines.devices(found[name]) if name in found else []
        if devices:
            return name, devices
    return None, []


def plan_starts(found, facts, rounds, threads=None, fixed=None):
    """[{file, runtime, engine, task, on, number, threads, fixed}], in the order they run, and a line for each engine that is left out.
    One task is measured to its end before the next one. The two engines run back to back on the same processor, and the
    one that goes first changes with every round. LiteRT-LM's first GPU start comes before llama.cpp's: it names the GPU
    it takes."""
    gpu_build, devices = llama_gpu(found)
    notes = []
    gpu = bool(devices or windows_pc.real_gpus(facts))
    if not gpu:
        notes.append("No GPU was found: the CPU only.")
    elif not devices:
        notes.append("llama.cpp finds no GPU: its Vulkan build needs the driver of the GPU's maker. LiteRT-LM's GPU "
                     "numbers have nothing to stand beside.")
    pairs = {"GPU": [("litert-lm", LITERT_GPU, engines.LITERT)] * gpu +
                    [("llama.cpp", LLAMA_GPU.get(gpu_build), gpu_build)] * bool(devices),
             "CPU": [("litert-lm", LITERT_CPU, engines.LITERT), ("llama.cpp", LLAMA_CPU, engines.LLAMA_CPU)]}
    starts = [{"file": file, "runtime": runtime, "engine": engine, "task": task, "on": on, "number": number,
               "threads": threads if on == "CPU" else None, "fixed": fixed}  # None: the engine's own default; no fixed context
              for task in (TEXT, NATIVE) for number in range(1, rounds + 1) for on, pair in pairs.items()
              for file, runtime, engine in in_turns(pair, number)]
    return starts, devices, notes


def prepare(args):
    """compare.py --device windows: the exit code."""
    if not windows_pc.here():
        raise ValueError("windows: type this on the Windows PC itself (docs/compare.md, On a Windows PC)")
    if args.now:
        raise ValueError("--now is not for a Windows PC: a start waits a short while for a quiet PC, then runs all the same")
    if args.verbose:
        raise ValueError("--verbose is not for a Windows PC: what the engines print is in the .log files beside the records")
    if args.threads is not None and not 1 <= args.threads <= os.cpu_count():
        raise ValueError(f"--threads: this PC runs 1 to {os.cpu_count()} threads at a time, not {args.threads}")
    end = time.monotonic() + 60 * args.minutes if args.minutes else None
    model, files = choose_files(args)

    def plan_caches(engine, fetch=False):
        # The long text uses the original cache even when the native benchmark reads text.
        def text_cache(file):
            return cache_for(file, engine, "text")
        return compare.cpu_cache_plan(files, lambda f: cache_for(f, engine), args.dry_run and not fetch, fetch=fetch,
                                      extra_cache=text_cache if getattr(args, "native_prompt", None) == "text" else None)

    if args.fetch:
        plan_caches(engines.engines()[engines.LITERT], fetch=True)
        fetch(files, args)
        print(f"All model files are here. Next, measure: {command_line(args)}")
        if not (args.quick or args.threads):
            print(f"Add --threads {min(8, os.cpu_count() or 8)} to that line to hear which engine is faster on the CPU too.")
        return 0
    notes = require_memory(files)
    found = ready_engines()
    builds = plan_caches(found[engines.LITERT])
    facts = windows_pc.powershell("facts")
    rounds = 1 if args.quick else STARTS
    starts, devices, left_out = plan_starts(found, facts, rounds, args.threads, fixed_for(files))
    if getattr(args, "native_prompt", None) == "text":
        for start in starts:
            if start["file"] == "litert-lm" and start["task"] == NATIVE:
                start["nativePrompt"] = "text"
    rows = [start for start in starts if start["number"] == 1]
    for line in left_out:
        print(line)
    for start in rows:
        print(f"  {start['runtime']} on the {start['on']}: {start['task']}")
    often = "once" if args.quick else f"{rounds} times, the engines in turns"
    print(f"{len(starts)} starts: each line above {often}. A start runs its task {RUNS} times. {NUMBER}")
    print(compare.cpu_cache_line(builds))
    if not (args.quick or args.threads):
        print("On the CPU each engine takes its own number of threads. Unless the two are the same, no engine is called faster "
              "there. --threads N gives both N.")
    if args.dry_run:
        print("\n".join(windows_pc.describe(facts)))
        print(f"Nothing was measured. To measure: {command_line(args)}")
        return 0
    missing = compare.missing_models(files, None)
    if missing:
        raise ValueError("model files are missing or incomplete:\n" +
                         "\n".join(f"  {file['ref']}" for file in missing) + f"\nRun {command_line(args, '--fetch')}")
    notes += windows_pc.warnings(facts)
    for note in notes:
        print(f"Warning: {note}")
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower())[:32].strip("-.")  # Windows takes paths of 260 letters
    campaign = f"{datetime.date.today()}-compare-{slug}-{args.set}-{uuid.uuid4().hex[:8]}-{PLATFORM}"
    directory = compare.locations(campaign, True)[1] / campaign
    sources = {file["runtime"]: file for file in files}
    manifest = {"platform": PLATFORM, "base": model["base"], "set": args.set, "thinking": model.get("thinking"),
                "engines": {name: {"tag": found[name].tag, "sha256": [a["sha256"] for a in found[name].assets]}
                            for name in sorted({start["engine"] for start in starts})},
                "pc": facts, "warnings": notes, "left_out": left_out, "starts": rounds, "threads": args.threads, "asks": True, "not_run": [],
                "anchor": None, "dropped": [], "files": [], "requested_cells": []}
    for start in rows:
        file = dict(sources[start["file"]], runtime=start["runtime"], capture_sha256=sources[start["file"]]["sha256"])
        if file not in manifest["files"]:
            manifest["files"].append(file)
        manifest["requested_cells"].append([start["runtime"], file["model_id"], start["task"], *prompt_of_record({"conditions": start})])
    directory.mkdir(parents=True)
    program_names.log_beside(directory)
    (directory / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    try:
        with windows_pc.awake():
            measure(directory, manifest, starts, sources, found, devices, end)
    except KeyboardInterrupt:
        print(f"\ncompare: stopped. What was measured stays in {shown(directory)} in your user folder. To see it: "
              f".\\bench.cmd compare --report {campaign}", file=sys.stderr)
        return 130
    print(f"\nRecords, in your user folder: {shown(directory)}")
    print(f"This report again: .\\bench.cmd compare --report {campaign}")
    return compare.report(directory, False)


def shown(path):
    """A path under the user's folder without that folder, whose name is often a person's."""
    return path.relative_to(Path.home().resolve())


def without_folders(text):
    """A line for the terminal or FAILURES.txt with the user's folder and this checkout shortened. A path inside an
    OSError has its backslashes doubled."""
    for folder, short in ((matrix.REPO, "<checkout>"), (Path.home().resolve(), "~"), (Path.home(), "~")):
        for form in (str(folder), str(folder).replace("\\", "\\\\"), folder.as_posix()):
            text = re.sub(re.escape(form), lambda _: short, text, flags=re.I)
    return text


# ---------------------------------------------------------------- the engines
def model_path(file):
    """The model file to load, checked: a file of the person's own, or the published one in its cache."""
    if "local" in file:
        path = Path(file["local"])
        if answer_check.content_key(path) != file["sha256"]:
            raise ValueError(f"{path} changed since it was read")
        return path
    source = compare.published_source(file)
    if source is None:
        raise ValueError(f"{file['ref']}: the model file changed or is gone")
    return source / file["file"]


def start_engine(command, engine, model, log, gate):
    """The engine's process with its output in the log, and what the records keep of its start. It runs in the model's
    folder and gets the file's bare name: no letter of the path can go wrong on the way into the engine."""
    before = gate.wait()
    process = Popen([str(word) for word in command], env=engines.environment(engine), cwd=model.parent,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    return process, {"hostBefore": before, "engineQos": windows_pc.full_speed(process)}


def end(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def ended_badly(process, log):
    """The one line for an engine that stopped by itself."""
    code = process.returncode
    lines = [line for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    shown = f"0x{code & 0xFFFFFFFF:08X}" if not 0 <= code < 256 else code
    return ValueError(f"it ended with code {shown}{f': {lines[-1].strip()[:200]}' if lines else ''} (log: {log.name})")


def litert_device(output, start):
    """The launch's own evidence of where the model ran and with which context, for the records. ValueError when it ran elsewhere."""
    asked, fixed = context_of(start), start.get("fixed")
    made, source = run_linux_cpu.made_context(output, asked, fixed)
    if made not in (None, asked):
        raise ValueError(f"LiteRT-LM made a context of {made} tokens, not {asked}")
    if start["on"] == "CPU":
        return run_linux_cpu.launch_checks(output, asked, fixed)
    evidence = parsers.litert_backend_conditions(output, "gpu", None, side=True)
    lines = evidence.get("backendRegistered") or []
    if evidence.get("backendOffReason"):
        raise ValueError(f"LiteRT-LM did not run on the GPU: {evidence['backendOffReason']}")
    adapters = [line.split(": ", 1)[1] for line in lines if line.startswith("Selected adapter: ")]
    if not adapters:
        raise ValueError("LiteRT-LM named no GPU it runs on")
    if SOFTWARE_GPU.search(adapters[-1]):
        raise ValueError(f"LiteRT-LM found no real GPU, only {adapters[-1].split(',')[0]}")
    return {"backendRegistered": lines, "gpuAdapter": adapters[-1], "gpuName": adapters[-1].split(",")[0].strip(),
            "contextRead": made is not None, "contextReadFrom": source}


def litert_runs(engine, model, start, thinking, log, gate, ask=False):
    """(the runs of one start, the answers to the short questions or why there are none) from one process, for the benchmark
    or the text prompt. The CPU keeps its weight cache. The GPU still runs without a cache."""
    # In a virtual environment python.exe only starts the real one, which would miss full_speed.
    python = sys._base_executable if sys.prefix != sys.base_prefix else sys.executable
    command = [python, run_linux_cpu.INSTRUMENT, "--model", model.name, "--backend", start["on"].lower(),
               "--context", context_of(start), "--decode", BUDGET, "--runs", RUNS]
    if start["task"] == NATIVE:
        command += ["--prefill", 1024]
        if start.get("nativePrompt"):
            command += ["--native-prompt", "text"]
    else:
        prompt = log.with_suffix(".prompt.txt")
        prompt.write_bytes(run_linux_cpu.PROMPT.encode())
        command += ["--prompt-file", prompt]
        if thinking is not None:
            command += ["--thinking", "on" if thinking else "off"]
    if ask:
        command.append("--ask")
    if start["on"] == "CPU":
        command += ["--threads", start.get("threads") or LITERT_THREADS, "--cache-dir", start["weights"]]
    with log.open("xb") as stream:
        process, launch = start_engine(command, engine, model, stream, gate)
        try:
            process.wait(timeout=RUN_SECONDS)
        finally:
            end(process)
    if process.returncode:
        raise ended_badly(process, log)
    # The engine writes its log to the same file; a line of results starts where its mark is.
    mark, answers = run_linux_cpu.RUN_MARK, "LITERTLM_ANSWERS "
    output = log.read_text(encoding="utf-8", errors="replace").replace(mark, "\n" + mark).replace(answers, "\n" + answers)
    metrics = list(run_linux_cpu.litert_results(output, RUNS))
    launch.update(litert_device(output, start), **reported(output, mark))
    if start["on"] == "CPU":
        launch["threads"] = start.get("threads") or LITERT_THREADS
    printed = [json.loads(line[len(mark):]) for line in output.splitlines() if line.startswith(mark)]
    texts = [json.loads(line[len(answers):]) for line in output.splitlines() if line.startswith(answers)]
    texts = texts[-1] if texts else "it printed no answers"
    if isinstance(texts, list):  # they come without a reason why they ended: one of as many tokens as the limit was cut
        texts = [(text, tokens >= answer_check.LIMIT) for text, tokens in texts]
    return ([(row, line.get("reply"), dict(launch, runSeconds=line["seconds"], hostDuring=windows_pc.others(
                 *line.get("processor", (None, None))))) for row, line in zip(metrics, printed)], texts)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def request(port, route, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=RUN_SECONDS)
    try:
        if payload is None:
            connection.request("GET", route)
        else:
            connection.request("POST", route, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        data = json.load(response)
        if response.status == 503 and route == "/health":
            return None
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and error.get("type") == "exceed_context_size_error" and error.get("n_prompt_tokens"):
            raise TextTooLong(error["n_prompt_tokens"], error.get("n_ctx") or CONTEXT)
        if response.status != 200:
            raise ValueError(f"{route} answered {response.status}: {data}")
        return data
    finally:
        connection.close()


def llama_evidence(text, start, device):
    """Where the server says the model runs, for the records. ValueError when that is not the device it was given."""
    lines = parsers.llama_backend_lines(text)
    found = {}
    if start["on"] == "CPU":
        counts = re.search(r"system_info: n_threads = (\d+) \(n_threads_batch = (\d+)\)", text)  # writing, reading
        threads, asked = sorted(set(map(int, counts.groups()))) if counts else [], start.get("threads")
        if asked and threads != [asked]:
            raise ValueError(f"llama.cpp ran with {' and '.join(map(str, threads)) or 'an unknown number of'} threads, not {asked}")
        found["threads"] = threads[0] if len(threads) == 1 else None
        return found
    if not parsers.llama_backend_registered(lines, device.id, device.id, "llama-server"):
        raise ValueError(f"llama.cpp did not put the whole model on {device.name}")
    return dict(found, backendRegistered=lines, ggmlDevice=device.id, gpuName=device.name)


def short_question(port, question, record):
    """(the answer of a server, whether the limit cut it), greedy and without thinking, as answer_check.py asks."""
    body = settings("request", "answers", question, answer_check.LIMIT)
    record.update(body.record)
    choice = request(port, body.endpoint, body.options)["choices"][0]
    return choice["message"].get("content") or "", choice.get("finish_reason") == "length"


def llama_runs(engine, model, start, device, thinking, log, gate, ask=False):
    """(the runs of one start, the answers to the short questions or why there are none): requests to one server, the first
    one cold."""
    body = run_linux_cpu.llama_plan(start["task"], thinking)
    route, payload = body.endpoint, body.options
    port = free_port()
    plan = settings("server", "pc", model.name, "127.0.0.1", port, start.get("threads"), context_of(start),
                    device.id if start["on"] == "GPU" else None)
    command = engines.llama_server(engine, *plan.args)
    runs, texts = [], None
    with log.open("xb") as stream:
        process, launch = start_engine(command, engine, model, stream, gate)
        try:
            deadline = time.monotonic() + START_SECONDS
            while True:
                if process.poll() is not None:
                    raise ended_badly(process, log)
                try:
                    if request(port, "/health"):
                        break
                except (ConnectionError, TimeoutError, HTTPException):
                    pass
                if time.monotonic() > deadline:
                    raise ValueError(f"it did not load the model in {START_SECONDS} s (log: {log.name})")
                time.sleep(0.2)
            launch.update(llama_evidence(log.read_text(encoding="utf-8", errors="replace"), start, device))
            launch["engineSettings"] = {**plan.record, **body.record}
            timings = []
            for _ in range(RUNS):
                before, began = windows_pc.processor_times(process), time.perf_counter()  # monotonic() goes in steps of 16 ms
                response = request(port, route, payload)
                seconds = time.perf_counter() - began
                during = windows_pc.others(before, windows_pc.processor_times(process))
                timings.append(response["timings"])
                runs.append((*run_linux_cpu.llama_result(start["task"], response),
                             dict(launch, runSeconds=seconds, hostDuring=during)))
            # read behind the runs: each of them names the context again
            made = set(re.findall(r"n_ctx_slot = (\d+)", log.read_text(encoding="utf-8", errors="replace")))
            if made != {str(context_of(start))}:
                raise ValueError(f"llama.cpp made a context of {', '.join(sorted(made)) or 'unknown'} tokens, "
                                 f"not {context_of(start)}")
            if ask:
                try:
                    answers = plan.record.copy()
                    texts = [short_question(port, question, answers) for question, _ in answer_check.QUESTIONS]
                    stream.write(("\nANSWER_SETTINGS " + json.dumps({"engineSettings": answers}) + "\n").encode())
                except NOT_RUN as exc:
                    texts = str(exc) or type(exc).__name__
        except ConnectionError as exc:
            process.wait(timeout=10)  # the server went away in the middle of a request
            raise ended_badly(process, log) from exc
        finally:
            end(process)
        stream.write(("\n" + "\n".join(map(json.dumps, timings)) + "\n").encode())
    return runs, texts


# ---------------------------------------------------------------- the runs
def same_gpu(name, device):
    def plain(text):
        return re.sub(r"\((r|tm)\)|\W+", " ", text.lower()).split()
    return plain(name) == plain(device.name)


def records_of(start, file, engine, runs, manifest, log, device):
    """One record per run, in the shape run_linux_cpu.py writes."""
    task, thinking, records = start["task"], manifest["thinking"], []
    conditions = {"backend": start["on"].lower(), "contextTokens": context_of(start), "maxOutputTokens": BUDGET,
                  "speculativeDecoding": False}  # litertlm_package_bench.py, llama_runs
    if start["file"] == "llama.cpp":
        sampler, instrument = "greedy", "llama-server"
        conditions["promptCache"] = False
    else:
        sampler, instrument = "engine-default", run_linux_cpu.INSTRUMENT.name
    if task == NATIVE:
        # Synthetic tokens on both sides: what each engine used is recorded, and there is no text to sample alike.
        conditions.update(syntheticPromptTokens=1024, nativeSampler=sampler)
        if start.get("nativePrompt"):
            conditions["nativePrompt"] = "text"
    else:
        conditions.update(sampler=sampler, promptVersion=gen_task_prompts.VERSIONS[task], chatTemplate="jinja",
                          thinking="template-default" if thinking is None else thinking)
    model = {"id": file["model_id"], "file": file["file"], "hfRepoId": file["repo"], "bits": file["bits"],
             "quantization": compare.bit_label(file["bits"]), "sha256": file["sha256"]}
    if "revision" in file:
        model["hfRevision"] = file["revision"]
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()     # one time for all runs of a start: they belong together
    for number, (metrics, reply, launch) in enumerate(runs, 1):
        if task == TEXT and metrics["promptTokenCount"] > context_of(start) - BUDGET:
            raise TextTooLong(metrics["promptTokenCount"], context_of(start))
        run_linux_cpu.check_metrics(metrics, task, context_of(start))
        if number in COUNTED:
            check_clock(metrics, launch["runSeconds"])
        cold = number == 1
        record = {"schemaVersion": 1, "id": str(uuid.uuid4()), "platform": PLATFORM, "device": device,
                  "timestamp": now,
                  "runtime": start["runtime"], "engineVersion": engine.tag,
                  # the file's name too: by it methodology/fastest-forms.tsv knows the maker's own package from a build of ours
                  "engineArtifact": f"{engine.assets[0]['artifact']} sha256:{engine.assets[0]['sha256']}", "task": task, "model": model,
                  "metrics": dict(metrics, coldRun=cold, harnessStamp=HARNESS[start["file"]] + ("+text-prompt" if start.get("nativePrompt") else ""),
                                  prefillTokensPerSecond=metrics["promptTokensPerSecond"],
                                  contextTokensConfigured=context_of(start)),
                  "conditions": dict(conditions, **launch, run=number, runs=RUNS, warm=not cold, start=start["number"],
                                     starts=manifest["starts"], repeated=start.get("repeated", False),
                                     engineBuild=engine.assets[0]["artifact"]),
                  "provenance": {"campaign": log.parent.name, "rawLog": log.name, "instrument": instrument}}
        # what build_summary.beside_cores_of reads: the leaderboard's rule on other programs beside a start
        record["conditions"]["busyCoresBeforeLaunch"] = windows_pc.cores((launch.get("hostBefore") or {}).get("cpuPercent"), manifest["pc"])
        if not cold:
            record["conditions"]["passState"] = render_leaderboard.FULL_PASS
        if task == TEXT:
            record["conditions"].update(countedPass=RUNS, iterationIndex=number)     # of four passes, 2 to 4 count (bench_common.launch_rows)
            record["outputSample"] = reply or ""
            record["conditions"]["textCheck"] = run_linux_cpu.text_check(reply or "")
            record["conditions"]["textOutputSHA256"] = hashlib.sha256((reply or "").encode()).hexdigest()
        records.append(record)
    if len(records) != RUNS or len({r["metrics"]["promptTokenCount"] for r in records}) != 1:
        raise ValueError(f"{task}: incomplete runs, or runs with different prompt lengths")
    return records


def turns(starts, busy):
    """The starts in their order. Behind the last one of a task, the rounds of it that the PC was busy in, or that do not fit
    the clock, run once more, with both engines, so that the two keep their turns: the processor that lacks fewer rounds
    first, and REPEATS of them at most. What is left of those goes to rounds that count and had so much beside them that they take
    the order away ("beside" in the start), where all of a processor's fit: one that stays takes the order away all the same. The
    caller fills `busy` as it goes."""
    for _, planned in itertools.groupby(starts, key=lambda start: start["task"]):
        planned = list(planned)
        yield from planned
        rounds = {(start["on"], start["number"]): start.get("beside", False)
                  for start in sorted(busy, key=lambda start: not start.get("beside"))}     # one lost start makes a lost round
        lost, heard = ([one for one, counts in rounds.items() if counts == beside] for beside in (False, True))
        lacking, too = Counter(on for on, _ in lost), Counter(on for on, _ in heard)
        again = sorted(lost, key=lambda one: lacking[one[0]])[:REPEATS]
        for on in sorted(too, key=too.get):
            if len(again) + too[on] <= REPEATS and lacking[on] <= sum(one[0] == on for one in again):
                again += [one for one in heard if one[0] == on]
        if again:
            print("".join([f"Rounds that do not count: {len(lost)}. " if lost else "",
                           f"Rounds with other programs beside them: {len(heard)}. " if heard else "",
                           f"Run once more, with both engines: {len(again)}."]), flush=True)
        yield from [dict(start, repeated=True) for one in again for start in planned if (start["on"], start["number"]) == one]
        busy.clear()


def in_time(end, now, took, runtime):
    """Whether another start of this engine ends before `end`: it takes as long as its longest one so far did, or as the
    longest of all when it had none. took: {runtime: the seconds of each start}."""
    return end is None or now + max(took.get(runtime) or itertools.chain(*took.values()), default=0) <= end


def failed(directory, start, reason):
    reason = without_folders(" ".join(reason.split()))
    print(f"  failed: {reason}", flush=True)
    with (directory / "FAILURES.txt").open("a", encoding="utf-8") as stream:
        again = " (repeat)" if start.get("repeated") else ""
        stream.write(f"{start['runtime']} {start['task']}, start {start['number']}{again}: {reason}\n")


def left_out(manifest, task):
    """Why a task is not measured, or None: only the long text can be (TextTooLong)."""
    return manifest.get("text_too_long") if task == TEXT else None


def keep(directory, manifest):
    with atomic_write(directory / "compare.json", "w", encoding="utf-8") as stream:
        stream.write(json.dumps(manifest, indent=2) + "\n")


def cache_for(file, engine, native_prompt=None):
    return cpu_weights.folder(engine.tag, engine.assets[0]["sha256"], file["sha256"], native_prompt)


def measure(directory, manifest, starts, sources, found, devices, end=None):
    """Run every start until `end`. One that fails leaves its reason in FAILURES.txt and the next one runs."""
    gate, facts = windows_pc.QuietGate(), manifest["pc"]
    device, hashes, busy, asked = windows_pc.device(facts), {}, [], set()
    gpu, gpu_used = devices[0] if devices else None, False
    paths = {runtime: model_path(file) for runtime, file in sources.items()}
    # the same rest before every start, whichever engine comes next
    pause = PAUSE_HEAVY_SECONDS if max(f["bytes"] for f in sources.values()) > model_list.HEAVY_BYTES else PAUSE_SECONDS
    began = ended = time.monotonic()
    begun, took = [], defaultdict(list)
    previous, extra = {}, []
    # Prefer the native task for a cache build. Text tasks may need the default cache too.
    for first in sorted(starts, key=lambda s: s["task"] != NATIVE):
        if first["runtime"] != LITERT_CPU or left_out(manifest, first["task"]):
            continue
        weights = cache_for(sources[engines.LITERT], found[engines.LITERT], first.get("nativePrompt"))
        if weights in previous:
            continue
        cpu_weights.remember(weights, paths[engines.LITERT])
        previous[weights] = cpu_weights.snapshot(weights)
        if cpu_weights.missing(weights, paths[engines.LITERT]):
            extra.append(dict(first, task=NATIVE, number=0))
    if extra:
        cpu_weights.require_space(len(extra) * sources[engines.LITERT]["bytes"], compare.SPARE_BYTES)
    for start in itertools.chain(extra, turns(starts, busy)):
        file, engine, runtime = sources[start["file"]], found[start["engine"]], start["runtime"]
        preparing = start["number"] == 0
        if left_out(manifest, start["task"]):
            continue
        if preparing and end is not None:
            # No measured duration yet. Allow a full benchmark before the first round.
            if ended + run_linux_cpu.start_seconds(file["bytes"], start.get("threads") or LITERT_THREADS) > end:
                break
        if not in_time(end, ended, took, runtime):
            break
        if len(begun) - len(extra) == len(starts) // manifest["starts"] / 2 and len(starts) > 8:
            to_go = [one for one in starts if one not in begun and not left_out(manifest, one["task"])]
            print(f"About {(ended - began) / 60 * len(to_go) / len(begun):.0f} minutes to go.", flush=True)
        if begun:
            time.sleep(max(0, pause - (time.monotonic() - ended)))
        begun.append(start)
        most = math.inf
        if manifest["starts"] >= STARTS and facts.get("logicalProcessors"):     # with --quick nobody is called faster
            most = render_leaderboard.cores_beside("windows", start["on"])
            gate.for_an_order(100 * most / facts["logicalProcessors"], run_linux_cpu.FOR_AN_ORDER[len(begun) > 1])
        turn = "weight cache" if preparing else "again" if start.get("repeated") else f"{starts.index(start) + 1}/{len(starts)}"
        print(f"[{turn}] {runtime} on the {start['on']}: {start['task']}", flush=True)
        prompt = "-prompt-text" if start.get("nativePrompt") == "text" else ""
        log = directory / (f"{runtime}-{'text' if start['task'] == TEXT else 'native'}{prompt}-{start['number']}"
                           f"{'-again' if start.get('repeated') else ''}.log")
        path, since = paths[start["file"]], ended
        # once for each engine and processor, behind the timed runs of the first task
        ask = runtime not in asked and (start["task"] == TEXT or bool(left_out(manifest, TEXT)))
        try:
            if start["file"] == "litert-lm":
                if runtime == LITERT_CPU:
                    weights = cache_for(file, engine, start.get("nativePrompt"))
                    cache = cpu_weights.Launch(weights, previous)
                launch_start = dict(start, weights=weights) if runtime == LITERT_CPU else start
                runs, texts = litert_runs(engine, path, launch_start, manifest["thinking"], log, gate, ask)
            else:
                gpu_used = gpu_used or start["on"] == "GPU"
                runs, texts = llama_runs(engine, path, start, gpu, manifest["thinking"], log, gate, ask)
            ended = time.monotonic()
            after = gate.after()
            runs = [(metrics, reply, dict(launch, hostAfter=after)) for metrics, reply, launch in runs]
            records = records_of(start, file, engine, runs, manifest, log, device)
            if runtime == LITERT_CPU:
                cache.finish(log, records, preparing)
        except TextTooLong as exc:
            ended = time.monotonic()
            manifest["text_too_long"] = str(exc)
            busy.clear()
            keep(directory, manifest)
            rest = sum(not left_out(manifest, one["task"]) for one in starts)
            print(f"  Left out: the long text. {str(exc)[0].upper()}{str(exc)[1:]}. The {rest} starts of the benchmark run.", flush=True)
            continue
        except NOT_RUN as exc:
            ended = time.monotonic()
            failed(directory, start, str(exc))
            if not preparing and isinstance(exc, ClockApart) and not start.get("repeated"):  # a moment in which the PC stood still is enough for it
                busy.append(start)
            continue
        if ask and isinstance(texts, str):  # the next start of this task asks again
            failed(directory, start, f"no answers to the short questions: {texts}")
        elif ask:
            asked.add(runtime)
            kept = {"ref": file["ref"], "runtime": start["file"], "sha256": file["sha256"], "on": "Windows",
                    "backend": start["on"].lower(), "engine": engine.tag, "token_limit": answer_check.LIMIT,
                    "answers": judged_answers(texts), "conditions": reported(log.read_text(errors="replace"), "ANSWER_SETTINGS ")}
            (directory / f"{runtime}.answers.json").write_text(
                json.dumps(kept, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        took[runtime].append(ended - since)
        launch = busiest([runs[number - 1][2] for number in COUNTED])
        if runtime == LITERT_GPU and not gpu_used:
            # The GPU LiteRT-LM took is the one llama.cpp gets, when its build lists it, and then keeps.
            gpu = next((d for d in devices if same_gpu(launch["gpuName"], d)), gpu)
        if not preparing and not start.get("repeated"):
            if windows_pc.busy(launch):
                busy.append(start)
            elif (beside({number: how for number, (_, _, how) in enumerate(runs, 1)}, facts)[0] or 0) >= most:
                busy.append(dict(start, beside=True))
        with log.with_suffix(".jsonl").open("x", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(record, allow_nan=False) + "\n")
        hashes.update({record["id"]: file["sha256"] for record in records})
        with atomic_write(directory / "artifact_hashes.json", "w", encoding="utf-8") as stream:
            json.dump(hashes, stream, indent=2)
    manifest["not_run"] = [[start["runtime"], start["task"], start["number"]] for start in starts
                           if start not in begun and not left_out(manifest, start["task"])]
    if manifest["not_run"]:
        print(f"The time is up: {len(manifest['not_run'])} of {len(starts)} starts did not run.", flush=True)
    try:
        same = {runtime: model_path(file) for runtime, file in sources.items()} == paths
    except (OSError, ValueError):
        same = False
    if not same:
        manifest["refused"] = "a model file changed while it was measured, so there is no result: run the command again"
    if manifest["not_run"] or not same:
        keep(directory, manifest)


# ---------------------------------------------------------------- the report
def number(value):
    return "-" if value is None or not math.isfinite(value) else f"{value:.2f}"


def report(directory, manifest):
    """The tables of one comparison, then what a reader has to know of this PC -> what the records say against the numbers
    (compare_screen.Checks). Every median is arm_row's. A start that the PC was busy in does not count: its numbers stay in its
    records, and a row without another start says "busy"."""
    if manifest.get("refused"):
        raise ValueError(manifest["refused"])
    records = [(row, record) for row, record in compare.comparison_rows(directory, manifest, matrix.captured_hashes(directory))
               if not left_out(manifest, row["task"])]
    manifest = dict(manifest, requested_cells=[cell for cell in manifest["requested_cells"] if not left_out(manifest, cell[2])])
    requested = compare.requested_cells(manifest)
    # A word repeated by every engine belongs to the model. Decide before excluding failed starts.
    build_summary.mark_the_models_word([row for row, _ in records])
    model_word = {(row["runtime"], row["model_id"]) for row, _ in records if run_flags.BY_THE_MODEL in run_flags.row_flags(row)}
    refused, told = compare.refused_cells(requested, records), compare.reply_words(records)
    text_failed = compare.failed_replies((row, record) for row, record in records
                                         if record["conditions"].get("run") in COUNTED) & set(requested)
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    rounds = manifest.get("starts", 1)  # a comparison made before this field had one start
    starts = starts_of(records, manifest["pc"])
    counting = counting_starts(starts)
    turns_seen = []
    every = defaultdict(list)
    for row, _ in records:
        every[compare.record_cell(row)].append(dict(build_summary.as_csv_row(row), **ALONE))
    kept, gone = answers_kept(directory), logs_gone(directory, records)
    wrong = {runtime: wrong_answer(answers, kept.get(LITERT_CPU if runtime == LITERT_GPU else LLAMA_CPU, {})
                                   if runtime not in (LITERT_CPU, LLAMA_CPU) else {}) for runtime, answers in kept.items()}
    facts, problems, arms, short = manifest["pc"], compare.speed_problems(manifest, records), {}, {}
    print("\n" + "\n".join([*windows_pc.describe(facts), *(manifest.get("left_out") or [])]))
    for task in (TEXT, NATIVE):
        cells = [cell for cell in requested if cell[2] == task]
        if not cells:
            continue
        print(f"\n{manifest['base']} {manifest['set']} | {PLATFORM} {facts.get('model') or 'PC'} | {task} | ctx={fixed_for(manifest['files']) or CONTEXT}"
              f" | {directory.name}")
        print("| Runtime | Runs on | Warm prefill tok/s | Prefill spread % | Warm decode tok/s | Decode spread % | Warm n | "
              "Text check | File | Bits |")
        print("|---|---|---:|---:|---:|---:|---:|---|---|---|")
        sides, settings, passes = {}, {}, {}
        for cell in cells:
            runtime, mid, _, *prompt = cell
            name = " ".join((runtime, *prompt))
            mine = [start for start in starts.values() if start.cell == cell]
            file, how = files[runtime, mid], [start.how for start in mine]
            tail = f"{file['ref']} | {compare.bit_label(file['bits'])}"
            threads = f", {how[0]['threads']} threads" if how and how[0].get("threads") else ""
            gpu = " and ".join(sorted({one["gpuName"] for one in how if one.get("gpuName")}))
            where = (gpu or "GPU") if is_gpu(cell) else f"CPU{threads}"
            why = wrong.get(runtime)
            if manifest.get("asks") and mine and runtime not in kept:
                why = "no number: it did not answer the short questions"
            if why:
                print(f"| {name} | {where} | - | - | - | - | 0 | {why} | {tail} |")
                problems[cell] = why.removeprefix("no number: ")
                continue
            whole = render_leaderboard.arm_row(every[cell]) if every[cell] else None
            if whole is None or cell in refused:
                own = whole and (refused.get(cell) == compare.TEXT_FAILED or task == TEXT and whole["text_checked_n"])
                why = compare.text_label(whole, flags=True) if own else refused.get(cell, "no number: it did not run")
                print(f"| {name} | {where} | - | - | - | - | 0 | {why} | {tail} |")
                if refused.get(cell) != compare.TEXT_FAILED:
                    problems.setdefault(cell, compare.UNFINISHED)
                continue
            check = compare.text_label(whole, flags=True) if task == TEXT else "no text"
            if lost := missed(kept.get(runtime, {})):
                check += f"; {bits_word(manifest)} file, wrong answer to {len(lost)} of {len(kept[runtime])} short questions"
            # arm_row reads prefill in a platform's headline regime, which is cold for the text rows of the Windows
            # column; without a platform it pools what it is given, here the runs that count.
            quiet = [start for start in mine if not start.why]
            valid = {which: start for (of, which), start in sorted(counting.items()) if of == cell}
            counts = [dict(start.row, platform="", **ALONE) for start in valid.values()]
            used = {route(runtime, one) if is_gpu(cell) else one.get("threads") for one in how}
            settings[runtime] = used.pop() if len(used) == 1 else None
            sides[runtime] = Side(runtime, counts, gpu, file, all(judged(start) for start in mine),
                                  [start.place for start in valid.values()],
                                  launches=[dict(zip(COUNTED, start.runs[-len(COUNTED):])) for start in valid.values()])
            if len(counts) < rounds:
                short[cell] = len(counts)
            if not counts:
                lost = "-" if quiet else "busy"
                print(f"| {name} | {where} | {lost} | - | {lost} | - | 0 | {check} | {tail} |")
                continue
            passes[runtime] = render_leaderboard.arm_row([row for start in valid.values() for row in start.runs])
            arm = arms[cell] = compare.with_replies(compare.warm_arm(counts), cell, told, starts=True)
            words = render_leaderboard.beside_words(compare.with_replies(passes[runtime], cell, told, starts=True), "warm")
            if task == NATIVE and cell[:2] in model_word:
                words = "; ".join(filter(None, (words, run_flags.MODEL_WORDS)))
            words = render_leaderboard.note_beside(words)
            prefill, decode = compare.marked_speeds(arm, arm["warm"], compare_screen.rough_speeds(arm, "starts"), task)
            spreads = [number(arm[name]) if len(counts) > 1 else "-" for name in ("prefill_spread", "spread")]
            print(f"| {name} | {where} | {prefill} | {spreads[0]} | {decode}{words} | {spreads[1]} | {arm['warm_n']} | {check} | {tail}{render_leaderboard.sampler_detail(arm)} |")
        compare.print_table_notes(passes.values())
        if rounds < STARTS:
            print(ONE_START)
        else:
            unread = {start.cell[0] for start in starts.values() if start.how.get("contextRead") is False}
            elsewhere = {on: NO_CONTEXT if runtime in unread else NO_LOG if runtime in gone else next(
                filter(None, map(not_comparable, litert_logs(directory, records, runtime))), None)
                         for on, runtime in (("GPU", LITERT_GPU), ("CPU", LITERT_CPU))}
            shown = {cell[0]: cell for cell in cells if cell[0] in sides}
            for first, others in ((LITERT_CPU, (LLAMA_CPU,)), (LITERT_GPU, LLAMA_GPU.values())):
                for other in others:
                    if first in shown and other in shown:
                        turns_seen.append(took_turns(sides[first], sides[other]))
            lines = list(orders(task, sides, settings, facts, elsewhere, lambda *pair: compare.told_apart(  # noqa: B023 (called at once)
                [shown[runtime] for runtime in pair], told, shown.values()), {  # noqa: B023
                    runtime: (runtime, arm, arms[shown[runtime]]) for runtime, arm in passes.items()},
                broken={cell[0] for cell in text_failed if cell[2] == task}))
            print("".join(f"{line}\n" for line in lines), end="")
            if reading_named(lines):
                print(TO_THE_FIRST_TOKEN)
    print()
    notes(directory, manifest, records, starts, bool(turns_seen) and all(turns_seen) and not short)
    replies = {row["runtime"]: record["outputSample"] for row, record in records
               if row["task"] == TEXT and record["conditions"]["run"] == COUNTED[0]}
    for line in (*answer_starts(replies), *answer_lines(kept, wrong, functools.partial(eight_bits, directory, manifest))):
        print(line)
    rows = [compare_screen.Measurement(f"{PLATFORM} {' '.join(cell)} runs={RUNS}") for cell in requested]
    more = few([(row.subject(), short[row.key], rounds) for row in rows if row.key in short and row.key not in problems], len(rows))
    more += [f"The log of {count} start{'s' * (count > 1)} of {compare_screen.named(runtime)} is gone or does not say how much of the model "
             "ran there." for runtime, count in gone.items()]
    if short and any(start.why for start in starts.values()):
        more.append("The PC was busy. Close other programs, then type the compare line again.")
    if why := left_out(manifest, TEXT):
        more.insert(0, f"No engine has a speed on the long text: {why}.")
    unread = sum(not judged(start) for start in starts.values())
    doubts = [*(manifest.get("warnings") or []),
              *([f"How busy the PC was could not be read for {unread} of {len(starts)} starts."] if unread else [])]
    checks = compare_screen.checked(rows, arms, problems, dict.fromkeys(arms, RUNS), more=more, passes="starts", text_failed=text_failed)
    return checks._replace(notes=[*checks.notes, *doubts], text_failed=compare.text_failure_lines(text_failed, files),
                           found=(ONE_START if rounds < STARTS else "Under each table stands which engine is faster, or why neither is called so.",))


def is_gpu(cell):
    return cell[0] == LITERT_GPU or cell[0] in LLAMA_GPU.values()


# a summary row that stands for itself, not for one of the passes of its start (bench_common.launch_rows)
ALONE = {"counted_pass": "", "launch_pass": ""}
# A start: its one summary row (None: a run that counts has no number), the conditions of its busiest run that counts, and
# why the PC was busy then. place: which start it was, in the order they ran. runs: the row of each run.
Start = namedtuple("Start", "cell row how why place runs")


def busiest(conditions):
    """Of the runs that count, the conditions of the worst one: the one that other programs took most from when that was too
    much, else one that nobody could read."""
    def worst(how):
        during = how.get("hostDuring") or {}
        share = during.get("othersCpuPercent")
        return during.get("quiet") is False, share is None, share or 0
    return max(conditions, key=worst)


def beside(ran, facts):
    """(how many cores other programs kept busy beside a start, which look says it: the column beside_read): just before it or while it
    ran, whichever is more. The start's number is the middle one of the runs that count, so the middle one of what ran beside those runs
    goes with it: two of the three have to be disturbed before either moves. ran: {run: its conditions}. ("", "") when nobody could read it."""
    during = [share for number in COUNTED if (share := (ran.get(number, {}).get("hostDuring") or {}).get("othersCpuPercent")) is not None]
    before = (next(iter(ran.values())).get("hostBefore") or {}).get("cpuPercent")
    looks = (before, build_summary.BESIDE_LOOK), (statistics.median(during) if during else None, build_summary.BESIDE_PASSES)
    return max(((cores, read) for share, read in looks if (cores := windows_pc.cores(share, facts)) is not None), default=("", ""))


def starts_of(records, facts):
    """{raw log: Start} of a comparison, in the order they ran."""
    runs, found = defaultdict(dict), {}
    for row, record in records:
        cell = compare.record_cell(row)
        runs[record["provenance"]["rawLog"], cell][record["conditions"]["run"]] = row, record["conditions"]
    places = start_places({key: {n: row.get("timestamp") for n, (row, _) in ran.items()} for key, ran in runs.items()})
    for (log, cell), place in places.items():
        ran = dict(sorted(runs[log, cell].items()))
        cores, read = beside({number: how for number, (_, how) in ran.items()}, facts)
        rows = {number: dict(build_summary.as_csv_row(row), beside_cores=str(cores), beside_read=read) for number, (row, _) in ran.items()}
        how = busiest([ran[number][1] for number in COUNTED if number in ran] or [ran[max(ran)][1]])
        found[log] = Start(cell, start_row(rows), how, windows_pc.busy(how), place, list(rows.values()))
    return found


def counting_starts(starts):
    """{(cell, which of its starts): the Start that counts}. A round that ran once more counts once, with the same try for both engines, so
    that the two keep their turns: the try in which both have a number, else the one with less beside it, else the repeat."""
    rounds = defaultdict(lambda: defaultdict(dict))
    for start in starts.values():
        if not start.why and start.row:
            rounds[start.cell[2], is_gpu(start.cell), start.how.get("start", 1)][bool(start.how.get("repeated"))][start.cell] = start
    found = {}
    for (*_, number), tries in rounds.items():
        for _, ran in sorted(tries.items(), key=lambda one: (
                len(one[1]), -max(float(start.row["beside_cores"] or 0) for start in one[1].values()), one[0])):
            found.update({(cell, number): start for cell, start in ran.items()})
    return found


def judged(start):
    """Whether anybody could tell if the PC was busy. On the GPU that takes the GPU's own load."""
    return start.why is not None and not (
        is_gpu(start.cell) and (start.how.get("hostBefore") or {}).get("gpuPercent") is None)


def route(runtime, how):
    """The way an engine takes to the GPU."""
    if runtime != LITERT_GPU:
        return {"llama.cpp-cuda": "CUDA", "llama.cpp-gpu": "Vulkan"}[runtime]
    below = re.search(r"backend=([^,]+)", how.get("gpuAdapter") or "")
    return f"WebGPU on {below[1].strip()}" if below else "WebGPU"


def orders(task, sides, settings, facts, elsewhere, replies, numbers, broken=frozenset()):
    """The lines under a table: which engine is faster, the CPU beside the CPU and the GPU beside the same GPU. settings: {runtime: its
    threads on the CPU, or its route to the GPU}. elsewhere: not_comparable of LiteRT-LM's starts on each. replies:
    compare.told_apart of two runtimes. numbers: {runtime: a side of compare.faster_line}. broken: the runtimes with a reply
    that failed the text check on this task: another start does not mend that."""
    for litert, others, on in ((LITERT_GPU, LLAMA_GPU.values(), "GPU"), (LITERT_CPU, (LLAMA_CPU,), "CPU")):
        for other in others:
            if litert not in sides or other not in sides:
                continue
            a, b = sides[litert], sides[other]
            if (on == "GPU" and len(windows_pc.real_gpus(facts)) != 1 and not (
                    a.gpu and b.gpu and same_gpu(a.gpu, engines.Device("", b.gpu, 0, 0)))):
                yield f"On the GPU, no order: {litert} ran on {a.gpu}, {other} on {b.gpu}."
                continue
            why = compare.TEXT_ORDER_REASON if broken & {litert, other} else no_order(a, b) or elsewhere[on]
            if on == "CPU":
                why = why or uneven(other, settings[litert], settings[other])
            elif not (settings[litert] and settings[other]):
                why = why or "the starts of one engine did not all take the same way to the GPU"
            if not why and (apart := replies(litert, other)):
                why = f"{compare_screen.called(apart[0][0])}: {apart[1]}"
            if why:
                yield f"On the {on}, no order between LiteRT-LM and {compare_screen.called(other)}: {why}."
                continue
            # The threads decide much of a CPU's speed, and the route much of a GPU's: they stand in the sentence, which people
            # quote alone.
            mine, theirs = settings[litert], settings[other]
            how = (f", with {mine} thread{'s' * (mine > 1)} each" if on == "CPU" else
                   f" (LiteRT-LM through {mine}, llama.cpp through {theirs})")
            for metric in compare_screen.DOING:
                yield compare.faster_line(f"On the {on}{how}", PLATFORM, task, (numbers[litert], numbers[other]), metric,
                                          [compare_screen.called(litert), compare_screen.called(other)])
            apart = model_bits.differences(a.file["bits"], b.file["bits"])
            if apart:
                yield f"The two files on the {on} do not store all weights with the same bits: {'; '.join(apart)}."


def bits_word(manifest):
    return f"{manifest['set'][1]}-bit"


def eight_bits(directory, manifest, runtime, question):
    """What the 8-bit file of the same model and engine said to a question that a smaller file got wrong: on this PC, when it
    was compared here, else in the stored check of this repository. "" without either."""
    if manifest["set"] == "w8":
        return ""
    found = []
    for path in directory.parents[2].glob(f"*/raw/*/{runtime}.answers.json") if len(directory.parents) > 2 else []:
        try:
            its = json.loads((path.parent / "compare.json").read_text(encoding="utf-8"))
            if (its["platform"], its["base"], its["set"]) == (PLATFORM, manifest["base"], "w8"):
                found.append((path.stat().st_mtime, answers_kept(path.parent)[runtime][question]))
        except (OSError, ValueError, KeyError):
            continue
    if found:
        _, answer = max(found, key=lambda pair: pair[0])
        return f" On this PC the 8-bit file said {said(answer)}, which is {'right' if answer['right'] else 'wrong too'}."
    engine = "litert-lm" if runtime.startswith("litert") else "llama.cpp"
    for file in next((m["files"] for m in model_list.load()["models"] if m["base"] == manifest["base"]), []):
        check = (file.get("answers") or {}).get("cpu") or {}
        if (file["runtime"], file["set"]) != (engine, "w8") or not check.get("record"):
            continue
        try:
            stored = json.loads((matrix.REPO / check["record"]).read_text(encoding="utf-8"))["answers"]
            answer = next(one for one in stored if one["question"] == question)
        except (OSError, ValueError, KeyError, StopIteration):
            continue
        right = answer_check.judge(answer["text"], answer["expects"])
        return (f" The 8-bit file {file['repo']}/{file['file']} said {said(answer)}, which is "
                f"{'right' if right else 'wrong too'} (this repository's check on a CPU, {check['on']}, {check['date']}).")
    return ""


def uneven(other, litert_threads, other_threads):
    """Why two CPU speeds have no order: the engines did not run with the same number of threads. None when they did."""
    if not (litert_threads and other_threads):
        return "nobody knows how many threads each of them used"
    if litert_threads != other_threads:
        return (f"LiteRT-LM ran with {litert_threads} threads and {other} with {other_threads}, each engine's own default. "
                "`--threads N` gives both the same number")
    return None


def logs_gone(directory, records):
    """{runtime: how many of its starts have no log any more, or one without the lines that count}: LiteRT-LM's log alone says how much of
    the model ran where it should."""
    logs = {(row["runtime"], directory / record["provenance"]["rawLog"]) for row, record in records if row["runtime"] in (LITERT_GPU, LITERT_CPU)}
    return dict(Counter(runtime for runtime, log in sorted(logs) if not (log.is_file() and taken_by(log))))


def litert_logs(directory, records, runtime):
    logs = {directory / record["provenance"]["rawLog"] for row, record in records if row["runtime"] == runtime}
    return sorted(log for log in logs if log.is_file())


def taken_by(log):
    """{CPU library or GPU path: (operations it took, of how many)} of the graph that writes the answer, from LiteRT-LM's
    log."""
    taken = {}
    for took, of, delegate in TAKEN.findall(log.read_text(encoding="utf-8", errors="replace")):
        taken.setdefault(CPU_LIBRARIES.get(delegate, delegate), (int(took), int(of)))
    return taken


def not_comparable(log):
    """Why LiteRT-LM's speed gets no order, from its log: most of the graph ran in slow code, not in the CPU libraries or on the GPU."""
    taken = taken_by(log)
    gpu = {name: counts for name, counts in taken.items() if name not in CPU_LIBRARIES.values()}
    counts = list((gpu or taken).values())
    took, of = sum(n for n, _ in counts), counts[0][1] if counts else 0
    return (f"LiteRT-LM's {'GPU path' if gpu else 'CPU libraries'} took {took} of the {of} operations for writing the answer"
            if 2 * took < of else None)


def cpu_libraries(log):
    """Which of its two CPU libraries LiteRT-LM ran, in its log's own numbers. None when the log does not say."""
    taken = taken_by(log)
    if not taken:
        return None
    (first, (took, of)), *rest = taken.items()
    counts = [f"{first} took {took} of the {of} operations", *(f"{name} {n} of the rest" for name, (n, _) in rest)]
    return (f"LiteRT-LM on the CPU ran {' and '.join(taken)}. In the log's count for writing the answer, "
            f"{', '.join(counts)}.")


def notes(directory, manifest, records, starts, turned):
    """The lines under the tables."""
    again = {(start.cell, start.how["start"]) for start in starts.values() if start.how.get("repeated")}
    programs = set()
    for start in starts.values():
        if start.why:
            number = start.how.get("start", 1)
            repeated = (" This start is a repeat." if start.how.get("repeated") else
                        " It ran once more." if (start.cell, number) in again else "")
            print(not_counted(start.cell[0], start.cell[2], number, start.why, "PC") + repeated)
            programs |= {program["name"] for program in (start.how.get("hostBefore") or {}).get("programs") or []}
    for (cell, number), start in sorted(counting_starts(starts).items()):
        tries = [one for one in starts.values() if (one.cell, one.how.get("start", 1)) == (cell, number) and not one.why and one.row]
        if len(tries) > 1 and cell[0] in (LITERT_GPU, LITERT_CPU):
            print(f"Ran once more: start {number} on {cell[2]}, both engines on the {'GPU' if is_gpu(cell) else 'CPU'}. Other programs "
                  f"ran beside it. The quieter try counts, which was the {'second' if start.how.get('repeated') else 'first'}.")
    if program_names.OTHER in programs:
        print(f"The names of the other programs are in {program_names.LOCAL_LOG}, beside the records on this PC.")
    if "vmmemWSL" in programs:
        print("WSL is Linux on Windows. `wsl --shutdown` stops it, with everything that runs in it.")
    for line in not_run(manifest.get("not_run") or []):
        print(line)
    failures = directory / "FAILURES.txt"
    if failures.is_file():
        for line in failures.read_text(encoding="utf-8").splitlines():
            once_more = any(line.startswith(f"{cell[0]} {cell[2]}, start {number}: ") for cell, number in again)
            print(f"Failed: {line}{'. It ran once more.' if once_more else ''}")
    text = any(cell[2] == NATIVE and "native-prompt=text" in cell[3:] for cell in compare.requested_cells(manifest))
    print((f"In {NATIVE}, LiteRT-LM read a text (native-prompt=text) and llama.cpp synthetic tokens. No reply is kept, so there is no text to check." if text
           else f"{NATIVE} has a prompt of synthetic tokens, so there is no text to check.") + (
        "" if left_out(manifest, TEXT) else f" {TEXT} asks a question. Its text check looks for empty, looping and off-topic replies. "
                                            "It does not judge whether the answer is right."))
    print(foot(manifest.get("starts", 1) if turned else 1))
    if any(row["runtime"] == LITERT_CPU and record["conditions"].get("engineCache") for row, record in records):
        print(cpu_weights.NOTE)
    samplers = {("LiteRT-LM" if row["runtime"].startswith("litert") else "llama.cpp"):
                SAMPLERS.get(how.get("nativeSampler") or how.get("sampler")) for row, record in records
                for how in [record["conditions"]]}
    if samplers and all(samplers.values()):
        print("How the next token is picked: " + ", ".join(f"{name} {how}" for name, how in sorted(samplers.items())) + ".")
    asked = manifest.get("threads")
    print(f"Threads on the CPU: {asked} for each engine, as asked." if asked else "Threads on the CPU: each engine's own default.")
    for line in sorted({cpu_libraries(log) for log in litert_logs(directory, records, LITERT_CPU)} - {None}):
        print(line)
    on_gpu = [taken_by(log) for log in litert_logs(directory, records, LITERT_GPU)]
    for took, of in sorted({counts for taken in on_gpu for counts in taken.values()}):
        print(f"LiteRT-LM on the GPU: {took} of the {of} operations for writing the answer ran there.")
    tags = manifest["engines"]
    names = {engines.LITERT: "LiteRT-LM {} (its Python package)", engines.LLAMA_CPU: "llama.cpp {} (CPU)",
             engines.LLAMA_CUDA: "llama.cpp {} (CUDA)", engines.LLAMA_VULKAN: "llama.cpp {} (Vulkan)"}
    print("Engines: " + ", ".join(names[name].format(tags[name]["tag"]) for name in names if name in tags))
    print("Do not compare these numbers with the Windows records of this repository. Their LiteRT-LM is another build, and "
          "their benchmark rows of llama.cpp come from another program, llama-bench.")
    for note in manifest.get("warnings") or []:
        print(f"Warning: {note}")
    for line in not_known([(start.cell[0], start.cell[2], start.how.get("start", 1)) for start in starts.values()
                           if not judged(start)], "PC"):
        print(line)

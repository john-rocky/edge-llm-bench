#!/usr/bin/env python3
"""The Linux x86-64 CPU arm of compare.py: plan a comparison (compare.py --device linux-cpu), run it here, and print the
report. compare.py starts this file as the runner; its whole output is in compare.log beside the records.

llama.cpp runs its pinned release server with four requests in one process (one cold, three warm).
LiteRT-LM runs the pinned Python package's own benchmark (scripts/litertlm_package_bench.py), four runs in
one process (one cold, three warm), on the native-benchmark task only: for a text prompt the package reports the
speed of the last prefill turn alone, which is not the prompt's. The report's ratios are on that task.

The records stay in the private comparison cache: the shared summary, page and session text screen
do not read Linux records. The runner stamps its own text check on every text run, as the Android
runner does (parsers.text_integrity).
"""
import argparse
import datetime
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import re
import shlex
import signal
import socket
import subprocess
from subprocess import Popen, run as run_cli
import sys
import tarfile
import tempfile
import time
import uuid
import zipfile

import answer_check
import cell_gate
import compare
import compare_screen
import gen_task_prompts
import linux_engines as engines
import model_list
import run_mac_matrix as matrix
import validate_cells

sys.path.insert(0, str(matrix.REPO))
from android.bench import parsers  # noqa: E402

PLATFORM = "linux-cpu"      # the cells' platform column and compare.py's --device name
RECORD_PLATFORM = "linux"   # the records' platform
TEXT, NATIVE = compare.TASKS
PROMPT, BUDGET = gen_task_prompts.PROMPTS[TEXT]
CONTEXT = 2048
RUNS = 4
LOAD_LIMIT = 2
CELL_OPTIONS = {"runs", "context-tokens", "local", "cooldown"}
INSTRUMENT = Path(__file__).resolve().with_name("litertlm_package_bench.py")
RUN_MARK = "LITERTLM_RUN "  # the prefix of the instrument's one line per run


# ---------------------------------------------------------------- planning (compare.py --device linux-cpu)
def make_cells(model, files, campaign):
    """(cells text, its cells). LiteRT-LM runs the native benchmark only (the module's docstring says why)."""
    compiled = None
    for file in files:
        if "local" in file:
            file["repo"] = f"local/{campaign}-{file['runtime']}"
            file["model_id"] = file["repo"]
            continue
        if compiled is None:
            try:
                compiled = model_list.compiled_ids()
            except FileNotFoundError as exc:
                raise ValueError(f"compiled model catalog is missing; cannot resolve the model ID for {file['ref']}") from exc
        file["model_id"] = model_list.catalog_id(file, compiled)
    rows, cells = [], []
    for task in compare.TASKS:
        for file in files:
            if (file["runtime"], task) == (engines.LITERT, TEXT):
                print(f"{engines.LITERT}: no {TEXT} row on Linux: its Python package does not report the "
                      "speed of a text prompt")
                continue
            options = ["runs=4"]
            if file["bytes"] > model_list.HEAVY_BYTES:
                options.append("cooldown=60")
            options.append(f"context-tokens={CONTEXT}")
            if "local" in file:
                options.append("local=1")
            rows.append(" ".join([PLATFORM, file["runtime"], file["model_id"], task, *options]))
            cells.append([file["runtime"], file["model_id"], task])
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


def write_plan(plan, raw, campaign, cells, model, files, target_set, releases, requested):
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
                "requested_cells": requested}
    (campaign_dir / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n")


def prepare(args):
    """Select each Linux runtime's same-bits file, then fetch, or stage them in the private cache, measure and report
    -> the exit code (None: 0). With or without --private: the shared summary, page and session text screen do not read
    Linux records."""
    args.private = False  # not a word the reader has to type
    _, model, known = compare.resolve_model(args.model)
    screen = compare_screen.Screen(args.verbose)
    with screen.planning():
        return plan_and_run(args, model, known, screen)


def plan_and_run(args, model, known, screen):
    local = compare.overrides(args.file, args.set)
    releases = engines.releases()
    unsupported = sorted(local.keys() - releases.keys())
    if unsupported:
        raise ValueError(f"no verified Linux CPU arm for {unsupported}")
    files, chosen = [], compare.select_files(model, known, args.set, local, PLATFORM)
    left_out = compare.left_out(model, args.set, chosen)
    for file in chosen:
        if file["runtime"] in releases:
            files.append(file)
        else:
            print(f"{file['runtime']}: no Linux CPU arm; left out")
            left_out.append((file["runtime"], "it is not measured on Linux"))
    for file in files:
        print(f"{file['runtime']}: {file['ref']} ({file['set']}; {compare.bit_label(file['bits'])})")
    if not files:
        raise ValueError(f"{args.set}: no file for a runtime with a Linux CPU arm")
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
    label = f"compare-{slug}-{args.set}"
    campaign = f"{datetime.date.today()}-{label}-{uuid.uuid4().hex[:8]}-{PLATFORM}"
    plan, raw, _ = compare.locations(campaign, True)
    cells, requested = make_cells(model, files, campaign)
    screen.plan(model, args.set, files, left_out, {file["runtime"]: releases[file["runtime"]]["tag"] for file in files},
                cells, f"on this CPU: {cpu_name()}" if on_linux() else "")
    if not args.dry_run:
        if not on_linux():
            raise ValueError(f"{PLATFORM} measures on Linux x86-64 only; use --dry-run here")
        if engines.LITERT in {file["runtime"] for file in files}:
            engines.require_python(compare.bench_command(args))
    if args.fetch:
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
            screen.say(f"All model files are here.\nTo measure: {compare.bench_command(args)}")
            return None
        if missing:
            raise ValueError(compare.not_here(missing, args))
    command = [sys.executable, "-u", str(Path(__file__).resolve()), str(plan / "compare.cells"), "--campaign", campaign]
    print(f"Run (on a host no other job uses): {shlex.join(command)}")
    if args.dry_run:
        screen.dry_run(None, "", compare.bench_command(args), True)
        return None
    with compare.ended_by_signals():
        try:
            write_plan(plan, raw, campaign, cells, model, files, args.set, releases, requested)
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
                or (rt, task) == (engines.LITERT, TEXT) or opts.get("runs") != str(RUNS) or opts.get("context-tokens") != str(CONTEXT)
                or set(opts) - CELL_OPTIONS):
            raise ValueError(f"{path}:{number}: unsupported {PLATFORM} comparison cell: {line}")
        rows.append((plat, rt, mid, task, opts))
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
    device = dict(systemName="Linux", systemVersion=platform.release(), modelIdentifier=cpu_name(),
                  processorCount=len(allowed), physicalCores=sum(map(len, sockets.values())),
                  sockets=len(sockets))
    conditions = dict(cpuThreads=len(cpus), cpuSocket=package, backend="cpu",
                      cpusAllowedList=",".join(map(str, cpus)), contextTokens=CONTEXT,
                      maxOutputTokens=BUDGET)
    return device, conditions


def busy_cores():
    """Catch a job that just started, before the one-minute load shows it."""
    def busy_ticks():
        fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        return sum(int(fields[i]) for i in (0, 1, 2, 5, 6, 7))

    start = time.monotonic()
    before = busy_ticks()
    time.sleep(1)
    return (busy_ticks() - before) / os.sysconf("SC_CLK_TCK") / (time.monotonic() - start)


def gate(max_wait):
    """Launch only on a quiet host; the load before each launch goes into its records."""
    deadline, waiting = time.monotonic() + max_wait, False
    while True:
        busy = busy_cores()
        load = os.getloadavg()
        print(f"load average {load[0]:.2f} {load[1]:.2f} {load[2]:.2f}, busy cores {busy:.2f}", flush=True)
        if load[0] <= LOAD_LIMIT and busy <= LOAD_LIMIT:
            return dict(loadAverage=load, busyCoresBeforeLaunch=round(busy, 3),
                        launchTime=datetime.datetime.now(datetime.timezone.utc).isoformat())
        if time.monotonic() >= deadline:
            raise ValueError(f"the host stayed busy for {max_wait}s (load or busy cores above {LOAD_LIMIT})")
        if not waiting:
            waiting = True
            print(f"waiting for a quiet machine: its load is {max(load[0], busy):.1f} and has to be {LOAD_LIMIT} or less. It "
                  f"waits up to {max_wait // 60} minutes.", flush=True)
        time.sleep(10)


def request(sock, route, payload=None):
    connection = http.client.HTTPConnection("localhost", timeout=600)
    try:
        connection.sock = socket.socket(socket.AF_UNIX)
        connection.sock.settimeout(600)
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


def llama_request(task, thinking):
    options = dict(temperature=0, cache_prompt=False, stream=False)
    if task == NATIVE:
        # Raw token IDs bypass tokenization and chat templating. Decode on the filled context.
        return "/completion", dict(options, prompt=[1] * 1024, n_predict=BUDGET, ignore_eos=True)
    if thinking is not None:
        options["chat_template_kwargs"] = {"enable_thinking": thinking}
    return "/v1/chat/completions", dict(options, messages=[dict(role="user", content=PROMPT)],
                                        max_tokens=BUDGET)


def llama_result(task, response):
    t = response["timings"]
    if t.get("cache_n") or response.get("truncated"):
        raise ValueError("prompt cached or truncated")
    metrics = dict(promptTokenCount=t["prompt_n"], generatedTokenCount=t["predicted_n"],
                   promptTokensPerSecond=t["prompt_per_second"],
                   decodeTokensPerSecond=t["predicted_per_second"])
    reply = (response["choices"][0]["message"]["content"] or "") if task == TEXT else None
    return metrics, reply


def llama_runs(argv, env, task, thinking, log, max_wait):
    route, payload = llama_request(task, thinking)
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        sock = Path(temp) / "server.sock"
        cmd = [*argv, "--host", str(sock), "--offline", "--device", "none", "-ngl", "0",
               "-np", "1", "-c", str(CONTEXT), "--no-warmup", "--no-cache-prompt",
               "--cache-ram", "0", "--no-context-shift", "--jinja", "--reasoning-format", "none"]
        launch = gate(max_wait)
        server = Popen(cmd, env=env, cwd=temp, stdout=stream, stderr=subprocess.STDOUT)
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
                raise ValueError(f"server failed to start, see {log}")
            for i in range(RUNS):
                response = request(sock, route, payload)
                print(json.dumps(response["timings"]), file=stream, flush=True)
                metrics, reply = llama_result(task, response)
                yield metrics, reply, launch, i == 0
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def launch_checks(output):
    """The launch's own log lines: every model signature the engine named was taken by a CPU delegate
    (parsers.litert_backend_conditions). Returns the YNNPACK evidence the records carry."""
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
    return {key: evidence[key] for key in ("ynnpackRequested", "ynnpackMode", "ynnpackLines") if key in evidence}


def litert_results(output):
    """One metrics dict per run, from the counts and speeds the engine reported (litertlm_package_bench.py)."""
    rows = [json.loads(line[len(RUN_MARK):]) for line in output.splitlines() if line.startswith(RUN_MARK)]
    if len(rows) != RUNS:
        raise ValueError(f"LiteRT-LM printed {len(rows)} runs, {RUNS} were asked for")
    for row in rows:
        yield dict(promptTokenCount=row["last_prefill_token_count"],
                   promptTokensPerSecond=row["last_prefill_tokens_per_second"],
                   generatedTokenCount=row["last_decode_token_count"],
                   decodeTokensPerSecond=row["last_decode_tokens_per_second"],
                   firstTokenLatencyMS=row["time_to_first_token_in_second"] * 1000)


def litert_runs(argv, env, log, max_wait):
    """Four runs of the package's own benchmark in one process, which reads and writes no weight cache."""
    cmd = [*argv, "--context", str(CONTEXT), "--prefill", "1024", "--decode", str(BUDGET), "--runs", str(RUNS)]
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        launch = gate(max_wait)
        result = run_cli(cmd, env=env, cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, timeout=3600)
        stream.write(result.stdout)
    if result.returncode:
        raise ValueError(f"LiteRT-LM exit {result.returncode}, see {log}")
    launch = dict(launch, **launch_checks(result.stdout))
    for i, metrics in enumerate(litert_results(result.stdout)):
        yield metrics, None, launch, i == 0


def text_check(text):
    """parsers.text_integrity, with the loop screen session_check.reply_rules adds for the Mac and iPhone
    replies (cell_gate.degenerate at 0.5): a loop on one line has no repeated lines to count."""
    verdict = parsers.text_integrity(text)
    if cell_gate.degenerate(text, 0.5) and "text-repetition-loop" not in verdict["flags"]:
        verdict = dict(verdict, status="FAIL", flags=[*verdict["flags"], "text-repetition-loop"])
    return verdict


def check_metrics(metrics, task):
    for field in ("promptTokensPerSecond", "decodeTokensPerSecond"):
        value = metrics.get(field)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"missing or invalid {field}")
    p, d = metrics.get("promptTokenCount"), metrics.get("generatedTokenCount")
    if not (type(p) is int and type(d) is int and 0 < d <= BUDGET and 0 < p <= CONTEXT - BUDGET):
        raise ValueError(f"invalid counts {p}x{d}")
    if task == NATIVE and (p, d) != (1024, BUDGET):
        raise ValueError(f"expected 1024x{BUDGET}, got {p}x{d}")
    # The 1K text prompt is over 1,024 tokens with a chat template (a 2026-12-22 Mac record of Qwen3.5-0.8B: 1,359); fewer than
    # 1,024 means the engine did not get it (a dropped user turn, android/bench/testdata/litert-lm/README.md).
    if task == TEXT and p < 1024:
        raise ValueError(f"a {p}-token prompt for the 1K text task")


def capture(directory, plan, file, task, conditions, device, thinking, asset, engine, max_wait):
    program, version = engine
    conditions = dict(conditions)  # the caller's serve every cell
    runtime = file["runtime"]
    path = matrix.artifact_path(plan / "models", file)
    log = directory / f"{runtime}-{task}.log"
    pinned = ["taskset", "-c", conditions["cpusAllowedList"]]
    threads = str(conditions["cpuThreads"])
    env = engines.engine_env(runtime, program)
    if runtime == engines.LLAMA:
        cmd = [*pinned, str(program), "-m", str(path), "-t", threads, "-tb", threads]
        runs = llama_runs(cmd, env, task, thinking, log, max_wait)
        sampler = "greedy"
        conditions["promptCache"] = False
        instrument = program.name
    else:
        cmd = [*pinned, sys.executable, str(INSTRUMENT), "--model", str(path), "--threads", threads]
        runs = litert_runs(cmd, env, log, max_wait)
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
    for i, (metrics, reply, launch, cold) in enumerate(runs, 1):
        check_metrics(metrics, task)
        metrics.update(coldRun=cold, prefillTokensPerSecond=metrics["promptTokensPerSecond"],
                       contextTokensConfigured=CONTEXT)
        record = dict(schemaVersion=1, id=str(uuid.uuid4()), platform=RECORD_PLATFORM, device=device,
                      timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      runtime=runtime, engineVersion=version, engineArtifact="sha256:" + asset["artifact_sha256"],
                      task=task, model=model, metrics=metrics,
                      conditions=dict(conditions, **launch, run=i, runs=RUNS, warm=not cold),
                      provenance=dict(campaign=directory.name, rawLog=log.name, instrument=instrument))
        if task == TEXT:
            # text-check-rule: the runner's own screen, as the Android runner stamps it (build_summary reads it)
            text = reply or ""
            record["outputSample"] = text
            record["conditions"]["textCheck"] = text_check(text)
            record["conditions"]["textOutputSHA256"] = hashlib.sha256(text.encode()).hexdigest()
        records.append(record)
    if len(records) != RUNS or len({r["metrics"]["promptTokenCount"] for r in records}) != 1:
        raise ValueError(f"{task}: incomplete runs or inconsistent prefill counts")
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
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    rows = read_cells(args.cells)
    cells = [(rt, mid, task) for _, rt, mid, task, _ in rows]
    expected = {tuple(c) for c in manifest["requested_cells"]}
    if (len(set(cells)) != len(cells) or set(cells) != expected
            or any((rt, mid) not in files for rt, mid, _ in cells)):
        raise ValueError("the cells do not match the campaign manifest")
    with matrix.run_lock(plan, args.campaign):
        if any(directory.glob("*.jsonl")) or any(log.name != compare_screen.LOG for log in directory.glob("*.log")):
            raise ValueError("campaign already contains records")
        try:
            measure(args, directory, plan, manifest, files, rows)
        finally:
            matrix.remove_staged(plan / "models")
    print(f"=== campaign dir: {directory} ===", flush=True)


def measure(args, directory, plan, manifest, files, rows):
    cells = [(rt, mid, task) for _, rt, mid, task, _ in rows]
    verified = verify_staged(manifest, plan)
    runtimes = sorted({rt for rt, _, _ in cells})
    releases = engines.releases()
    for rt in runtimes:
        if releases.get(rt) != manifest["engines"].get(rt):
            raise ValueError(f"{rt}: release changed since preparation")
    device, conditions = machine()
    print(device, conditions, flush=True)
    hashes = {}
    with tempfile.TemporaryDirectory() as temp:
        binaries = {rt: engines.install(rt, releases[rt], Path(temp)) for rt in runtimes}
        for i, (_, rt, mid, task, opts) in enumerate(rows):
            print(f"=== CELL {rt} / {mid} / {task} runs={RUNS} ===", flush=True)
            if i:
                time.sleep(int(opts.get("cooldown", 0)))
            records = capture(directory, plan, files[rt, mid], task, conditions, device,
                              manifest.get("thinking"), releases[rt], binaries[rt], args.max_wait)
            hashes.update({r["id"]: verified[rt, mid] for r in records})
    if verify_staged(manifest, plan) != verified:
        raise ValueError("comparison artifacts changed during capture")
    with (directory / "artifact_hashes.json").open("x") as stream:
        json.dump(hashes, stream, indent=2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cells", type=Path)
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--max-wait", type=int, default=3600,
                        help="seconds to wait for a quiet host before each launch")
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

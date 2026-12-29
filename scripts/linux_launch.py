"""The launches of the weekly Linux list (run_linux_week.py): one process of an engine with four runs in it, on a machine that is not
used for this list alone. ./bench compare on Linux has launches of its own (run_linux_cpu.py): each engine starts three times, in turns.

llama.cpp runs its pinned release server with four requests in one process (one cold, three warm).
LiteRT-LM runs its pinned Python package (scripts/litertlm_package_bench.py), four runs in one process (one cold, three
warm): its own benchmark, or a chat reply on one engine. It keeps the CPU weight cache. The launch that writes it does not count.

Every text run is stamped with a text check, as the Android runner does (parsers.text_integrity).

Other work may run on the host: a launch starts only after QUIET_READINGS readings without other work, everything that is not
the engine is read while each run lasts (Watch), and a launch is set aside and repeated when the prefill or the decode of
one of its runs had more than OTHERS_LIMIT cores of other work beside it, or the engine could use other CPUs than the
record says.
"""
from collections import Counter
import datetime
import hashlib
import http.client
import json
from engine_settings import reported, settings
import math
import os
from pathlib import Path
import platform
import re
import statistics
from subprocess import Popen
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import compare
import cpu_weights
import gen_task_prompts
import linux_engines as engines
from litertlm_timing import first_times
import run_linux_cpu
from run_linux_cpu import INSTRUMENT, RECORD_PLATFORM, RUN_MARK, request
import run_mac_matrix as matrix
import stored_reply
import which_unit

sys.path.insert(0, str(matrix.REPO))
from android.bench import parsers  # noqa: E402

TEXT, NATIVE = compare.TASKS
BUDGET = gen_task_prompts.PROMPTS[TEXT][1]
CONTEXT = 2048
RUNS = 4
# metrics.harnessStamp, the way of measuring: another word whenever what follows measures in another way (test_linux_launch.py)
LLAMA_STAMP = "2026-12-linux-alone-v4"
STAMP = LLAMA_STAMP + "+cpu-weight-cache"
OTHERS_LIMIT = 0.5   # cores all other work on the host may use: before a launch, and as the mean over each phase of a run
PHASE_SECONDS = 1.0  # a shorter phase is judged on the second that ends with it: a reading takes half of one
COVERED = 0.75       # of a phase the readings have to cover before it counts as watched
QUIET_READINGS = 3   # one-second readings in a row at or under it before a launch
WATCH_SECONDS = 0.5  # between two readings while an engine runs
LAUNCHES = 3         # tries of a launch before it is marked disturbed
SET_ASIDE = ".quarantine-busy-host-"  # + the try's number, after the name of each file of a disturbed launch
LAUNCH_S = 3600      # an engine that is still at work then is ended
WITH_ME = ("setpriv", "--pdeathsig", "KILL")   # before an engine's command: it ends when this runner does, however that ends


class HostBusy(ValueError):
    """Other work kept the host busy for the whole wait before a launch: no later cell would be measured alone."""


class Disturbed(ValueError):
    """Other work ran beside a run: the launch does not count."""


def machine():
    """run_linux_cpu.machine(), with the system's build and distribution: a change of either can change the speeds."""
    device, conditions = run_linux_cpu.machine()
    try:
        distribution = platform.freedesktop_os_release().get("PRETTY_NAME")
    except OSError:
        distribution = None
    return dict(device, systemBuild=platform.version(), systemDistribution=distribution), conditions


def host_ticks():
    """Clock ticks all CPUs spent on work so far (/proc/stat: user, nice, system, irq, softirq, steal)."""
    fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
    return sum(int(fields[i]) for i in (0, 1, 2, 5, 6, 7))


def process_ticks(pid):
    """Clock ticks of a process with all its threads, ended ones too; None when it is gone."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] in "ZX" else int(fields[11]) + int(fields[12])


def program_ticks(proc=Path("/proc")):
    """One look at /proc. A start tick tells two uses of the same process number apart."""
    found = {}
    try:
        for folder in proc.iterdir():
            if not folder.name.isdecimal() or int(folder.name) == os.getpid():
                continue
            try:
                line = (folder / "stat").read_bytes()
                head, fields = line.rsplit(b")", 1)
                name = head.partition(b"(")[2]
                if not re.fullmatch(rb"[\w.+-]{1,15}", name):
                    continue   # only a short command name, even if a process changed its own name
                fields = fields.split()
                found[int(folder.name), int(fields[19])] = name.decode("ascii"), int(fields[11]) + int(fields[12])
            except (OSError, IndexError, ValueError):
                continue   # gone or unreadable
    except OSError:
        pass
    return found


def log_busiest(before, engine):
    """Report CPU time by program on this host alone. A new process started at zero."""
    ticks = Counter()
    for key, (name, now) in program_ticks().items():
        if key[0] != engine:
            used = now - before.get(key, (None, 0))[1]
            if used > 0:
                ticks[name] += used
    if ticks:
        print("Busiest other programs: " + ", ".join(name for name, _ in ticks.most_common(3)), flush=True)


def busy_cores():
    """Cores in use now; this runner sleeps while it reads, so they are all other work's."""
    start, before = time.monotonic(), host_ticks()
    time.sleep(1)
    return (host_ticks() - before) / os.sysconf("SC_CLK_TCK") / (time.monotonic() - start)


def gate(max_wait):
    """Launch only on a quiet host. The load average is recorded and not judged: it still counts the launch before."""
    deadline, waiting = time.monotonic() + max_wait, False
    quiet = 0
    while True:
        busy = busy_cores()
        load = os.getloadavg()
        quiet = quiet + 1 if busy <= OTHERS_LIMIT else 0
        if quiet == QUIET_READINGS:
            print(f"quiet: {busy:.2f} cores in use, load average {load[0]:.2f}", flush=True)
            return dict(loadAverage=load, busyCoresBeforeLaunch=round(busy, 3),
                        launchTime=datetime.datetime.now(datetime.timezone.utc).isoformat())
        if not quiet:
            if time.monotonic() >= deadline:
                raise HostBusy(f"the host stayed busy for {max_wait}s (more than {OTHERS_LIMIT} cores of other work)")
            if not waiting:
                waiting = True
                print(f"waiting for a quiet machine: other work uses {busy:.1f} cores and at most {OTHERS_LIMIT} may be in use. It "
                      f"waits up to {max_wait // 60} minutes.", flush=True)
            time.sleep(5)


class Watch:
    """The cores everything but the engine and this runner uses while the engine runs, the CPUs the engine may run on, and
    their clock."""

    def __init__(self, pid, cpus=()):
        self.pid, self.readings, self.stop, self.wake = pid, [], threading.Event(), threading.Event()
        self.disturbed = False
        self.cpus, self.moved = {int(cpu) for cpu in cpus}, []
        self.clocks = [Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq") for cpu in cpus]
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.wake.set()
        self.thread.join()

    def mark(self):
        """A run has just ended: take a reading now, so that its end is covered."""
        self.wake.set()

    def reading(self):
        return time.monotonic(), host_ticks(), process_ticks(self.pid), time.process_time()

    def elsewhere(self):
        """Whether the engine may run on other CPUs than its records name: the host can change them at any time."""
        try:
            return bool(self.cpus) and os.sched_getaffinity(self.pid) != self.cpus
        except ProcessLookupError:   # it has just ended
            return False

    def clock(self):
        try:
            return statistics.median(int(path.read_text()) for path in self.clocks) / 1000 if self.clocks else None
        except (OSError, ValueError):
            return None

    def watch(self):
        tick = os.sysconf("SC_CLK_TCK")
        before = self.reading()
        while not self.stop.is_set():
            self.wake.wait(WATCH_SECONDS)
            self.wake.clear()
            now = self.reading()
            if before[2] is None or now[2] is None:   # the engine ended inside this reading: no verdict from it
                return
            seconds = now[0] - before[0]
            if self.elsewhere():
                self.moved.append((before[0], now[0]))
            others = ((now[1] - before[1]) - (now[2] - before[2])) / tick - (now[3] - before[3])
            self.readings.append((before[0], now[0], max(0.0, others / seconds), self.clock()))
            before = now

    def reach(self, moment):
        """Wait for the reading that ends after the moment, or for the end of the watch."""
        while self.thread.is_alive() and not (self.readings and self.readings[-1][1] >= moment):
            time.sleep(0.05)

    def between(self, start, end):
        """(mean cores of other work from start to end, the part of that time the readings cover); None: no reading."""
        found = [(min(end, b) - max(start, a), others) for a, b, others, _ in list(self.readings) if min(end, b) > max(start, a)]
        length = sum(part for part, _ in found)
        return (sum(part * others for part, others in found) / length if found else None), length / (end - start)

    def during(self, start, end, metrics):
        """The record's conditions for a run from start to end. Its two speeds are published apart, so each phase is judged on
        its own time: the decode ends with the run, the prefill where the decode begins. notAlone says why a run does not count."""
        decode = end - metrics["generatedTokenCount"] / metrics["decodeTokensPerSecond"]
        prefill = decode - metrics["promptTokenCount"] / metrics["promptTokensPerSecond"]
        seen, why = {}, []
        first = self.readings[0][0] if self.readings else start   # no engine before it
        for name, word, a, b in (("Prefill", "prefill", prefill, decode), ("Decode", "decode", decode, end)):
            mean, covered = self.between(min(a, max(b - PHASE_SECONDS, first)), b)
            seen[f"othersCores{name}"] = None if mean is None else round(mean, 3)
            if covered < COVERED:
                why.append(f"the readings cover {covered:.0%} of the {word}")
            elif round(mean, 3) > OTHERS_LIMIT:
                why.append(f"{mean:.2f} cores of other work beside the {word}")
        if any(b > prefill and a < end for a, b in self.moved):   # not the load: it begins before taskset has done its work
            why.append("the engine was allowed other CPUs than its record names")
        if why:
            self.disturbed = True
        # a reading cut short by mark() is too coarse for a peak
        whole = [(others, clock) for a, b, others, clock in list(self.readings)
                 if min(end, b) > max(start, a) and b - a >= WATCH_SECONDS / 2]
        mean, _ = self.between(start, end)
        clocks = [clock for _, clock in whole if clock is not None]
        return dict(othersCores=None if mean is None else round(mean, 3), **seen,
                    othersCoresPeak=round(max(others for others, _ in whole), 3) if whole else None,
                    **({"cpuMHzMedian": round(statistics.median(clocks))} if clocks else {}),
                    **({"notAlone": "; ".join(why)} if why else {}))


class Limit:
    """Ends an engine that is still at work at `until` (time.monotonic), LAUNCH_S after its start at the latest."""

    def __init__(self, process, until):
        self.process, self.fired, now = process, False, time.monotonic()
        self.minutes = max(0, min(LAUNCH_S, until - now)) / 60
        self.timer = threading.Timer(self.minutes * 60, self.end)
        self.timer.start()

    def end(self):
        self.fired = True
        self.process.kill()

    def check(self):
        if self.fired:
            raise ValueError(f"the engine was still at work after {self.minutes:.0f} minutes and was ended")


def llama_plan(task, thinking):
    if task == NATIVE:
        return settings("request", "native", None, BUDGET)
    return settings("request", "text", *gen_task_prompts.PROMPTS[task], thinking)


def llama_request(task, thinking):
    plan = llama_plan(task, thinking)
    return plan.endpoint, plan.options


def llama_result(task, response):
    t = response["timings"]
    if t.get("cache_n") or response.get("truncated"):
        raise ValueError("prompt cached or truncated")
    metrics = dict(promptTokenCount=t["prompt_n"], generatedTokenCount=t["predicted_n"],
                   promptTokensPerSecond=t["prompt_per_second"],
                   decodeTokensPerSecond=t["predicted_per_second"],
                   firstTokenLatencyMS=t["prompt_ms"])   # its prompt clock stops when the first token is picked
    if task == NATIVE:
        return metrics, None
    choice = response["choices"][0]
    if choice.get("finish_reason"):     # "stop": the model ended its reply, "length": the token budget did
        metrics["stopReason"] = choice["finish_reason"]
    return metrics, choice["message"]["content"] or ""


def llama_runs(argv, env, task, thinking, log, max_wait, cpus=(), until=math.inf):
    body = llama_plan(task, thinking)
    route, payload = body.endpoint, body.options
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        sock = Path(temp) / "server.sock"
        plan = settings("server", "linux", prefix=argv, host=sock, context=str(CONTEXT))
        cmd = plan.args
        launch = gate(max_wait)
        before = program_ticks()
        launch["engineSettings"] = {**plan.record, **body.record}
        server = Popen(cmd, env=env, cwd=temp, stdout=stream, stderr=subprocess.STDOUT)
        limit = Limit(server, until)
        watch = Watch(server.pid, cpus)
        watch.thread.start()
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
                start = time.monotonic()
                response = request(sock, route, payload)
                end = time.monotonic()
                watch.mark()
                print(json.dumps(response["timings"]), file=stream, flush=True)
                metrics, reply = llama_result(task, response)
                check_metrics(metrics, task)
                watch.reach(end)
                yield metrics, reply, dict(launch, **watch.during(start, end, metrics)), i == 0
        except (OSError, ValueError, http.client.HTTPException):
            limit.check()
            raise
        finally:
            limit.timer.cancel()
            watch.__exit__()
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        if watch.disturbed:
            log_busiest(before, server.pid)


def launch_checks(output):
    """The launch's own log lines: every model signature the engine named was taken by a CPU delegate
    (parsers.litert_backend_conditions). Returns what the records say of its two kernel libraries: YNNPACK's lines, and
    cpuKernels, "ynnpack" where it took a part of the model."""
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
    return {key: evidence[key] for key in ("ynnpackRequested", "ynnpackMode", "ynnpackLines", "cpuKernels") if key in evidence}


def litert_results(output):
    """(metrics, reply or None) of each run, from the counts and speeds the engine reported (litertlm_package_bench.py)."""
    rows = [json.loads(line[len(RUN_MARK):]) for line in output.splitlines() if line.startswith(RUN_MARK)]
    if len(rows) != RUNS:
        raise ValueError(f"LiteRT-LM printed {len(rows)} runs, {RUNS} were asked for")
    clock = rows[0]["init_time_in_second"]   # the engine's clock, which starts with its loading
    for row in rows:
        metrics = dict(promptTokenCount=row["last_prefill_token_count"],
                       promptTokensPerSecond=row["last_prefill_tokens_per_second"],
                       generatedTokenCount=row["last_decode_token_count"],
                       decodeTokensPerSecond=row["last_decode_tokens_per_second"],
                       firstTokenLatencyMS=row["time_to_first_token_in_second"] * 1000)
        timed, _, clock = first_times(row, "reply" in row, clock)
        if "reply" in row and ("prefillTurns" not in timed or "firstTextLatencyMS" not in timed):
            raise ValueError("LiteRT-LM did not report the prompt passes and both chat times")
        metrics.update(timed)
        yield metrics, row.get("reply")


def litert_runs(argv, env, log, max_wait, cpus=(), until=math.inf, task=NATIVE, thinking=None):
    """Four runs of the package in one process, with the CPU weight cache kept."""
    asked, budget = (["--prefill", "1024"], BUDGET) if task == NATIVE else (["--prompt", gen_task_prompts.PROMPTS[task][0]],
                                                                          gen_task_prompts.PROMPTS[task][1])
    if task != NATIVE and thinking is not None:
        asked += ["--thinking", str(thinking).lower()]
    cmd = [*argv, "--context", str(CONTEXT), *asked, "--decode", str(budget), "--runs", str(RUNS)]
    with tempfile.TemporaryDirectory() as temp, log.open("x") as stream:
        launch = gate(max_wait)
        before = program_ticks()
        process = Popen(cmd, env=env, cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                        errors="replace")
        limit = Limit(process, until)
        try:
            # The instrument prints a run's line when the run ends; the load belongs to the first run's time.
            with Watch(process.pid, cpus) as watch:
                output, ends = [], [time.monotonic()]
                for line in process.stdout:
                    if line.startswith(RUN_MARK):
                        ends.append(time.monotonic())
                        watch.mark()
                    output.append(line)
                    stream.write(line)
                process.wait()
        finally:
            limit.timer.cancel()
            process.kill()
            process.wait()
    limit.check()
    output = "".join(output)
    if process.returncode:
        raise ValueError(f"LiteRT-LM exit {process.returncode}, see {log}")
    launch = dict(launch, **reported(output, RUN_MARK), **launch_checks(output))
    for i, (metrics, reply) in enumerate(litert_results(output)):
        check_metrics(metrics, task)
        yield metrics, reply, dict(launch, **watch.during(ends[i], ends[i + 1], metrics)), i == 0
    if watch.disturbed:
        log_busiest(before, process.pid)


def text_check(text):
    """parsers.text_integrity, with the tables' own rule for a reply that goes round in circles (stored_reply.repeats): a loop on
    one line has no repeated lines to count. The tables let such a run keep its number and put the reason beside it."""
    verdict, loop = parsers.text_integrity(text), "text-repetition-loop"
    if stored_reply.repeats(text) and loop not in verdict["flags"]:
        verdict = dict(verdict, status="FAIL", flags=[*verdict["flags"], loop])
    return verdict


def check_metrics(metrics, task):
    for field in ("promptTokensPerSecond", "decodeTokensPerSecond"):
        value = metrics.get(field)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"missing or invalid {field}")
    p, d = metrics.get("promptTokenCount"), metrics.get("generatedTokenCount")
    budget = BUDGET if task == NATIVE else gen_task_prompts.PROMPTS[task][1]
    if not (type(p) is int and type(d) is int and 0 < d <= budget and 0 < p <= CONTEXT - budget):
        raise ValueError(f"invalid counts {p}x{d}")
    if task == NATIVE and (p, d) != (1024, BUDGET):
        raise ValueError(f"expected 1024x{BUDGET}, got {p}x{d}")
    # The 1K text prompt is over 1,024 tokens with a chat template (a 2026-12-22 Mac record of Qwen3.5-0.8B: 1,359); fewer than
    # 1,024 means the engine did not get it (a dropped user turn, android/bench/testdata/litert-lm/README.md).
    if task == TEXT and p < 1024:
        raise ValueError(f"a {p}-token prompt for the 1K text task")


def capture_alone(directory, stem, *args, **until):
    """The records of the first launch that ran alone. A disturbed launch keeps its files under another name, which
    no reader of records takes. With until=: all of them are over at that time.monotonic."""
    number = 0
    for attempt in range(1, LAUNCHES + 1):
        records = launch(directory, stem, *args, **until)
        why = [r["conditions"]["notAlone"] for r in records if "notAlone" in r["conditions"]]
        if not why:
            return records
        paths = [directory / (stem + suffix) for suffix in (".log", ".jsonl")]
        number += 1
        while any(p.with_name(p.name + SET_ASIDE + str(number)).exists() for p in paths):
            number += 1
        for path in paths:
            path.rename(path.with_name(path.name + SET_ASIDE + str(number)))
        print(f"{stem}: launch {attempt} of {LAUNCHES} set aside, {len(why)} of {len(records)} runs not alone ({' | '.join(why)})",
              flush=True)
    raise Disturbed(f"{stem}: none of {LAUNCHES} launches ran alone; the last one: {why[0]}")


def launch(directory, stem, runtime, arm, path, model, task, conditions, device, thinking, asset, engine, max_wait, until=math.inf, preparing=False):
    """One process of an engine, RUNS runs in it: their records, written to <stem>.jsonl beside its <stem>.log."""
    program, version = engine
    # the caller's serve every cell; no helper model guesses ahead (llama_runs, litertlm_package_bench.py)
    conditions = dict(conditions, speculativeDecoding=False)
    log = directory / f"{stem}.log"
    cpus = conditions["cpusAllowedList"].split(",")
    pinned = [*WITH_ME, "taskset", "-c", conditions["cpusAllowedList"]]
    threads = str(conditions["cpuThreads"])
    env = engines.engine_env(runtime, program)
    if runtime == engines.LLAMA:
        cmd = settings("server", "prefix", str(path), prefix=[*pinned, str(program)], threads=threads).args
        runs = llama_runs(cmd, env, task, thinking, log, max_wait, cpus, until)
        sampler = "greedy"
        conditions["promptCache"] = False
        instrument = program.name
    else:
        cmd = [*pinned, sys.executable, str(INSTRUMENT), "--model", str(path), "--threads", threads]
        weights = cpu_weights.Launch(cpu_weights.folder(version, asset["artifact_sha256"], model["sha256"],
                                                        conditions.get("nativePrompt")))
        cmd += ["--cache-dir", str(weights.directory)]
        if conditions.get("nativePrompt") == "text":
            cmd += ["--native-prompt", "text"]
        runs = litert_runs(cmd, env, log, max_wait, cpus, until, task, thinking)
        sampler = "engine-default"
        instrument = INSTRUMENT.name
    if task == NATIVE:
        # Synthetic tokens on both sides: the benchmark has no sampler to match, so what each engine used is recorded
        # apart from "sampler", which compare.py pairs text rows by.
        conditions.update(syntheticPromptTokens=1024, nativeSampler=sampler)
    else:
        conditions.update(sampler=sampler, chatTemplate="jinja", maxOutputTokens=gen_task_prompts.PROMPTS[task][1],
                          thinking="template-default" if thinking is None else thinking)
        if task in gen_task_prompts.VERSIONS:
            conditions["promptVersion"] = gen_task_prompts.VERSIONS[task]
    unit = which_unit.this_computer()
    records = []
    for i, (metrics, reply, alone, cold) in enumerate(runs, 1):
        metrics.update(coldRun=cold, prefillTokensPerSecond=metrics["promptTokensPerSecond"],
                       contextTokensConfigured=CONTEXT, harnessStamp=STAMP if runtime == engines.LITERT else LLAMA_STAMP)
        if conditions.get("nativePrompt") == "text":
            metrics["harnessStamp"] += "+text-prompt"
        record = dict(schemaVersion=1, id=str(uuid.uuid4()), platform=RECORD_PLATFORM, device=device,
                      timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      runtime=arm, engineVersion=version, engineArtifact="sha256:" + asset["artifact_sha256"],
                      task=task, model=model, metrics=metrics,
                      conditions=dict(conditions, **alone, run=i, runs=RUNS, warm=not cold,
                                      outputTokenBudget=conditions["maxOutputTokens"]),  # as a phone's record names it
                      provenance=dict(campaign=directory.name, rawLog=log.name, instrument=instrument))
        if unit:
            record["unit"] = unit
        if task != NATIVE:
            # text-check-rule: the runner's own screen, as the Android runner stamps it (build_summary reads it)
            text = reply or ""
            record["outputSample"] = text
            record["conditions"]["textCheck"] = text_check(text)
            record["conditions"]["textOutputSHA256"] = hashlib.sha256(text.encode()).hexdigest()
        records.append(record)
    if len(records) != RUNS or len({r["metrics"]["promptTokenCount"] for r in records}) != 1:
        raise ValueError(f"{task}: incomplete runs or inconsistent prefill counts")
    if runtime == engines.LITERT:
        weights.finish(log, records, preparing)
    part = directory / f"{stem}.jsonl.part"   # the records' own name says that the launch is whole
    part.write_text("".join(json.dumps(record, allow_nan=False) + "\n" for record in records))
    part.rename(directory / f"{stem}.jsonl")
    return records

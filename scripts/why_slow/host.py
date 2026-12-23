"""The same question for a row of this computer: a Mac or a Linux machine.

Each side is launched as its row was: the Mac through the command scripts/bench_matrix_mac.sh prints for the row, Linux
through scripts/run_linux_cpu.py's own functions. The first launch is the control, the second runs under a sampler:

  Mac    Instruments' Time Profiler (`xctrace`, comes with Xcode), else `sample` in slices of a second. Neither runtime's
         Mac library prints times per operation: the runner uses the engines' C API, which has no profiling call.
  Linux  `perf`, where the machine lets this user record (kernel.perf_event_paranoid at 2 or below).
"""
import gzip
import json
import os
import platform
import queue
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import rows as rows_mod
from rows import ROOT, CannotProfile

PARANOID = "/proc/sys/kernel/perf_event_paranoid"
MATRIX = os.path.join(ROOT, "scripts", "bench_matrix_mac.sh")


def sides_for(record, beside, all_rows):
    """The row, then one record per --beside: a runtime's name or another row's name on the same machine."""
    records = [record]
    for text in beside:
        if rows_mod.ARM.match(text) or text in {r["runtime"] for r in all_rows}:
            text = rows_mod.beside_runtime(record, text, all_rows)[1]
        records.append(rows_mod.record_of(text, all_rows)[0])
    out = []
    for n, rec in enumerate(records):
        if rec["device"].get("systemName") != record["device"].get("systemName"):
            raise CannotProfile("a row beside this one has to be of the same machine")
        runtime, backend, _ = rows_mod.arm(rec["runtime"])
        model = rec["model"]
        if backend is None and rec["device"].get("systemName") == "macOS":
            backend = "gpu"          # the Mac runner's default for every runtime
        out.append({"key": "abcdefgh"[n], "label": f"{rec['runtime']} {rec['engineVersion'][:12]}", "arm": rec["runtime"], "runtime": runtime,
                    "backend": backend or "cpu", "engine": rec["engineVersion"], "modelId": model["id"],
                    "file": os.path.basename(model.get("file") or model.get("primaryFile") or model["id"]), "task": rec["task"], "record": rec})
    return rows_mod.say_models(out)


def metrics_speeds(metrics):
    """A record's metrics -> {"prefill": {tokens, tps, ms}, "decode": ...}."""
    out = {}
    for phase, tps, tokens in (("prefill", "promptTokensPerSecond", "promptTokenCount"),
                               ("decode", "decodeTokensPerSecond", "generatedTokenCount")):
        if metrics.get(tps):
            n = metrics.get(tokens)
            out[phase] = {"tokens": n, "tps": metrics[tps], "ms": n / metrics[tps] * 1000 if n else None}
    return out


class Keep:
    """The launches' files, under the names report.load reads."""

    def __init__(self, out):
        self.out, self.phone, self.legs = out, os.path.join(out, "phone"), []

    def path(self, name):
        os.makedirs(self.phone, exist_ok=True)      # not before the first launch: a run that was refused is not in the way of the next one
        return os.path.join(self.phone, name)

    def add(self, kind, side, command, output, code, speeds, stacks=None, why=None):
        """stacks = (suffix report.STACKS knows, the sampler's text or bytes)."""
        name = f"{len(self.legs) + 1:02d}-{kind}-{side['key']}"
        with open(self.path(name + ".log"), "w", encoding="utf-8") as fh:
            fh.write(f"LEG {name} {kind}\nCOMMAND {command}\n===ENGINE_OUTPUT===\n{output}\nEXIT_CODE={code}\n")
        with open(self.path(name + ".speeds.json"), "w", encoding="utf-8") as fh:
            json.dump(speeds, fh)
        if stacks:
            suffix, data = stacks
            with gzip.open(self.path(name + suffix), "wb") as fh:
                fh.write(data.encode() if isinstance(data, str) else data)
        if why:
            with open(self.path(name + ".skipped"), "w", encoding="utf-8") as fh:
                fh.write(why)
        self.legs.append({"name": name, "kind": kind, "side": side["key"], "phase": None, "tokens": None, "command": command})

    def save(self, sides, unit):
        with open(os.path.join(self.out, "legs.json"), "w", encoding="utf-8") as fh:
            json.dump({"sides": [{k: v for k, v in s.items() if k not in ("record", "command", "argv")} for s in sides], "legs": self.legs}, fh, indent=1)
        with open(self.path("unit.txt"), "w", encoding="utf-8") as fh:
            fh.writelines(f"{k}: {v}\n" for k, v in unit.items())


# ---- Mac -------------------------------------------------------------------------------------------------------------

def cells_line(side):
    """The row as a line of a cells file (matrices/README.md), one run a launch."""
    record = side["record"]
    context = record.get("metrics", {}).get("contextTokensConfigured") or record.get("conditions", {}).get("contextTokens")
    ynnpack = rows_mod.arm(side["arm"])[2]
    return " ".join(["mac", side["runtime"], side["modelId"], side["task"], "runs=1"] +
                    ([f"context-tokens={context}"] if isinstance(context, int) else []) +
                    ([f"backend={rows_mod.arm(side['arm'])[1]}"] if rows_mod.arm(side["arm"])[1] else []) +
                    (["ynnpack=1"] if ynnpack else []))


def mac_command(side, yardstick=None):
    """The row's command, from the runner that measured it: bench_matrix_mac.sh --dry-run."""
    with tempfile.TemporaryDirectory() as tmp:
        cells = os.path.join(tmp, "why.cells")
        with open(cells, "w", encoding="utf-8") as fh:
            fh.write(cells_line(side) + "\n")
        env = dict(os.environ, **({"YS_BIN": os.path.abspath(yardstick)} if yardstick else {}))
        done = subprocess.run([MATRIX, "run", cells, "--dry-run"], capture_output=True, text=True, env=env)
    lines = [line for line in done.stdout.splitlines() if line.startswith("DRY-RUN ") and " run --runtime " in line]
    if len(lines) != 1:
        said = "; ".join((done.stdout + done.stderr).strip().splitlines()[-3:])
        raise CannotProfile(f"{side['label']}: the Mac runner starts no yardstick for this row ({said})")
    argv = shlex.split(lines[0].removeprefix("DRY-RUN "))
    argv = argv[:argv.index("--output")]
    if not os.access(argv[0], os.X_OK):
        raise CannotProfile(f"{argv[0]}: not built (scripts/build_yardstick_mac.sh), or name one with --yardstick")
    return argv


def last_record(path):
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
        return json.loads(lines[-1])
    except (OSError, ValueError, IndexError):
        return {}


def lines_of(stream):
    """The lines of a running process as a queue, so that a wait for one can end."""
    q = queue.Queue()

    def pump():
        for line in stream:
            q.put(line)
        q.put(None)
    threading.Thread(target=pump, daemon=True).start()
    return q


def wait_line(q, words, seconds):
    """The lines up to the first that has one of `words`; (found, text)."""
    text, end = "", time.monotonic() + seconds
    while True:
        try:
            line = q.get(timeout=max(0.01, end - time.monotonic()))
        except queue.Empty:
            return False, text
        if line is None:
            return False, text
        text += line
        if any(w in line for w in words):
            return True, text


def instruments(process, limit):
    """Record a process that stands still, let it go once the recorder runs -> the time-profile table (XML)."""
    folder = tempfile.mkdtemp(prefix="why-trace-")
    trace, table = os.path.join(folder, "why.trace"), os.path.join(folder, "table.xml")
    recorder = subprocess.Popen(["xcrun", "xctrace", "record", "--template", "Time Profiler", "--time-limit", f"{limit}s",
                                 "--output", trace, "--attach", str(process.pid)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        started, text = wait_line(lines_of(recorder.stdout), ("Ctrl-C to stop",), 60)
        os.kill(process.pid, signal.SIGCONT)
        if not started:
            recorder.kill()
            process.wait(timeout=limit)
            raise CannotProfile("xctrace did not start recording: " + " ".join(text.split())[-200:])
        process.wait(timeout=limit)
        recorder.wait(timeout=180)
        done = subprocess.run(["xcrun", "xctrace", "export", "--input", trace, "--xpath",
                               '/trace-toc/run[@number="1"]/data/table[@schema="time-profile"]', "--output", table],
                              capture_output=True, text=True, timeout=600)
        if done.returncode or not os.path.isfile(table):
            raise CannotProfile("xctrace export: " + done.stderr.strip()[-200:])
        with open(table, "rb") as fh:
            return fh.read()
    finally:
        if recorder.poll() is None:
            recorder.kill()
            recorder.wait()
        recorder.stdout.close()
        # a trace holds the process's whole environment, keys included: it never stays
        shutil.rmtree(folder, ignore_errors=True)


def slices(process, limit):
    """`sample` a second at a time until the process ends -> its reports, one after another."""
    os.kill(process.pid, signal.SIGCONT)
    texts, end = [], time.monotonic() + limit
    with tempfile.TemporaryDirectory(prefix="why-sample-") as folder:
        while process.poll() is None and time.monotonic() < end:
            path = os.path.join(folder, f"{len(texts)}.txt")
            subprocess.run(["sample", str(process.pid), "1", "1", "-mayDie", "-file", path], capture_output=True)
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    texts.append(fh.read())
    return "\f".join(texts)


def mac_launch(argv, limit, sampler=None):
    """(output, exit code, the record it wrote, stacks or None, why not or None)."""
    with tempfile.TemporaryDirectory(prefix="why-run-") as folder:
        record, log = os.path.join(folder, "record.jsonl"), os.path.join(folder, "log.txt")
        stacks = why = None
        with open(log, "w", encoding="utf-8") as fh:
            process = subprocess.Popen(argv + ["--output", record], stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            try:
                if sampler:
                    os.kill(process.pid, signal.SIGSTOP)
                    try:
                        stacks = sampler(process, limit)
                    except (CannotProfile, OSError, subprocess.SubprocessError) as e:
                        why = str(e)
                        if process.poll() is None:
                            os.kill(process.pid, signal.SIGCONT)
                code = process.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                process.kill()
                code = process.wait()
                why = why or f"it was ended after {limit} seconds (--limit)"
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        with open(log, encoding="utf-8", errors="replace") as fh:
            return fh.read(), code, last_record(record), stacks, why


def mac(sides, args, keep):
    has_xcode = shutil.which("xcrun") and subprocess.run(["xcrun", "--find", "xctrace"], capture_output=True).returncode == 0
    sampler, suffix = (instruments, ".timeprofile.xml.gz") if has_xcode else (slices, ".sample.txt.gz")
    given = dict(zip((s["key"] for s in sides), args.yardstick or []))
    for side in sides:
        side["argv"] = mac_command(side, given.get(side["key"]))
    if args.dry_run:
        return
    for kind in ("warm", "control", "functions"):
        for side in sides:
            time.sleep(0 if kind == "warm" else args.cool)
            output, code, record, stacks, why = mac_launch(side["argv"], args.limit, sampler if kind == "functions" else None)
            ran = record.get("engineVersion")
            if kind == "control" and ran and ran != side["engine"]:
                side["note"] = f"this Mac's build has {ran}, the row ran {side['engine']}"
                side["label"] = side["label"].replace(side["engine"][:12], ran[:12], 1)
            keep.add(kind, side, shlex.join(side["argv"]), output, code, metrics_speeds(record.get("metrics", {})),
                     (suffix, stacks) if stacks else None, why)
    keep.save(sides, {"model": platform.machine(), "macOS": platform.mac_ver()[0], "sampler": "xctrace Time Profiler" if has_xcode else "sample"})


# ---- Linux -----------------------------------------------------------------------------------------------------------

def perf_allowed():
    """None, or why `perf` records nothing for this user, with the setting that changes it. This program sets nothing."""
    if not shutil.which("perf"):
        return "`perf` is not installed (Debian and Ubuntu: linux-tools-$(uname -r))"
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run(["perf", "record", "-o", os.path.join(tmp, "try.data"), "-e", "cpu-clock:u", "-F", "100", "--", "true"],
                              capture_output=True, text=True)
    if done.returncode == 0:
        return None
    try:
        with open(PARANOID, encoding="utf-8") as fh:
            level = fh.read().strip()
    except OSError:
        level = "unknown"
    return (f"this machine lets no user record (kernel.perf_event_paranoid is {level}). Its owner can allow it until the next start with "
            "`sudo sysctl kernel.perf_event_paranoid=2`. Neither engine's Linux build has CPU timers of its own")


def linux(sides, args, keep):
    import phone
    import run_linux_cpu as runner
    refused = perf_allowed()
    if refused and not args.dry_run:
        raise CannotProfile(refused)
    given = dict(zip((s["key"] for s in sides), args.model_file or []))
    releases = runner.engines.releases()
    try:
        _, conditions = runner.machine()
    except ValueError as e:
        raise CannotProfile(str(e)) from None
    threads, cpus = str(conditions["cpuThreads"]), conditions["cpusAllowedList"]
    pinned = ["taskset", "-c", cpus]

    def wait():
        return runner.gate(600, cores=conditions["cpuThreads"])

    runner.RUNS = 2          # one cold run and the one that is read: the last one, as the samples are read from the end
    with tempfile.TemporaryDirectory(prefix="why-engines-") as tmp:
        for side in sides:
            asset = releases.get(side["runtime"])
            if not asset or asset["tag"] != side["engine"]:
                raise CannotProfile(f"{side['label']}: the Linux builds on record are " + ", ".join(f"{k} {v['tag']}" for k, v in releases.items()))
            model = side["record"]["model"]
            path = phone.own_model({"modelId": model["id"], "repo": model.get("hfRepoId"), "file": side["file"], "modelSha256": model.get("sha256"), "modelBytes": None}, given.get(side["key"]))
            if not path:
                raise CannotProfile(f"{side['label']}: {side['file']} is not on this computer: --model-file <path>")
            if args.dry_run:        # says what would run; the engine is not downloaded for that
                program = runner.Path(f"llama-{asset['tag']}") / "llama-server"
            else:
                folder = runner.Path(tmp) / side["key"]
                folder.mkdir()
                program, _ = runner.engines.install(side["runtime"], asset, folder)
                side["env"] = runner.engines.engine_env(side["runtime"], program)
            side["argv"] = pinned + ([str(program), "-m", path, "-t", threads, "-tb", threads] if side["runtime"] == runner.engines.LLAMA
                                     else [sys.executable, str(runner.INSTRUMENT), "--model", path, "--threads", threads])
        if args.dry_run:
            return refused
        for kind in ("control", "functions"):
            for side in sides:
                time.sleep(args.cool)
                data = os.path.join(tmp, f"{side['key']}.data")
                record = ["perf", "record", "-o", data, "-e", "cpu-clock:u", "-F", str(args.freq), "--call-graph", "dwarf,16384", "--"]
                argv = (record if kind == "functions" else []) + side["argv"]
                log = runner.Path(tmp) / f"{side['key']}-{kind}.log"
                metrics, why = {}, None
                try:
                    if side["runtime"] == runner.engines.LLAMA:
                        for metrics, _, _, _ in runner.llama_runs(argv, side["env"], side["task"], None, log, wait, cpus):
                            pass
                    else:
                        for metrics, _, _, _ in runner.litert_runs(argv, side["env"], log, wait, cpus):
                            pass
                except (ValueError, OSError) as e:
                    why = str(e)
                stacks = None
                if kind == "functions" and not why:
                    done = subprocess.run(["perf", "script", "-i", data, "-F", "comm,tid,time,period,event,ip,sym,dso"], capture_output=True, text=True)
                    if done.returncode:
                        why = "perf script: " + done.stderr.strip()[-200:]
                    else:
                        stacks = (".perf.txt.gz", done.stdout)
                keep.add(kind, side, shlex.join(argv), log.read_text(errors="replace") if log.exists() else "", 1 if why else 0,
                         metrics_speeds(metrics), stacks, why)
    for side in sides:
        side.pop("env", None)
    keep.save(sides, {"model": conditions["cpusAllowedList"], "kernel": platform.release(), "event": "cpu-clock:u"})


def check(sides):
    """The launcher of this computer's rows, or CannotProfile."""
    system = sides[0]["record"]["device"].get("systemName")
    here, run = {"macOS": ("Darwin", mac), "Linux": ("Linux", linux)}.get(system, (None, None))
    if not run:
        raise CannotProfile(f"a row of {system or 'an unnamed system'}: `profile` runs on Android, macOS and Linux. For an iPhone, "
                            "skills/profile-litert-lm-system/SKILL.md attaches Instruments over USB")
    if platform.system() != here:
        raise CannotProfile(f"this row was measured on {system}: run this on such a machine")
    return run


# what the page of a row of this computer can answer, said before the run
SAYS = {"macOS": "On a Mac the page says which functions the time went to. Which operations it went to is known for Android rows only.",
        "Linux": "On Linux the page says which functions the time went to, for LiteRT-LM only which library. Which operations it went to is known "
                 "for Android rows only."}


def end_cleanly():
    """A signal ends the program the ordinary way: the engine and the recorder stop, and the temporary folders go."""
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, lambda number, frame: sys.exit(128 + number))


def main(sides, args, out):
    """Run the launches of the sides on this computer into `out`."""
    end_cleanly()
    run = check(sides)
    print(SAYS[sides[0]["record"]["device"]["systemName"]], flush=True)
    keep = None if args.dry_run else Keep(out)
    first = run(sides, args, keep)
    if args.dry_run:
        for side in sides:
            print(f"{side['label']}: control and profile of: {shlex.join(side['argv'])}")
        print(f"would be kept in {out}")
        if first:
            print(f"First, on this computer: {first}")

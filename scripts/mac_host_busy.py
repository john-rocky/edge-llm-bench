#!/usr/bin/env python3
"""What else keeps a Mac busy beside a launch, for the records of that launch, and what the readings of a comparison saw.

Two readings. `busyOthers` names the programs that `ps` shows at 20 % of a core or more just before the start. A program that
lives for a moment is in no such list, so what it says is a lower bound. `hostLoad` is the
kernel's own count of the time of all processors, so every program is in it: for one second before the launch, and, less what the
engine used itself, while the counted pass ran (`pass`; `launch` where a program makes one pass and ends). The app and yardstick
write `pass` themselves (HostLoad in ios/BenchmarkApp/Sources/Benchmark/EngineClock.swift). `hostGpu` is the same question for
the GPU: how long it worked for programs other than the engine, from macOS's own totals before and after. It is "at least so
much": the time of a program that ended in between is lost. It holds sums and counts, no program's name.
"""
import argparse
from collections import Counter
import functools
import json
import math
import os
import re
from pathlib import Path
import stat
import statistics
import subprocess
import sys
import time

from bench_common import atomic_write
from cloud_week import quiet_mac
import program_names

LOOK = 1.0      # seconds before a launch over which the whole machine is read


@functools.cache
def _mac():
    return quiet_mac.Mac()


def host_ticks():
    """The time that all processors together spent in user, system, idle and nice since the start of the Mac, in ticks of 1/100 s; None on
    another system, or where macOS does not say. It starts no process."""
    try:
        return _mac().ticks()
    except (OSError, AttributeError):
        return None


def own_seconds():
    """The processor time of this process so far: that of an engine that runs in it."""
    import resource     # not on Windows, where the tests import this file
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime


def moment(own=None):
    """One end of a window (between): now, the ticks of the machine, and the processor seconds that the engine has used, None = it does not run."""
    return time.monotonic(), host_ticks(), own


def between(first, last):
    """What kept the processors busy from one moment to the next, as conditions.hostLoad holds it; None where macOS did not say."""
    seconds = last[0] - first[0]
    if first[1] is None or last[1] is None or seconds <= 0:
        return None
    ticks = {name: (new - old) % 2 ** 32 for name, old, new in zip(("user", "system", "idle", "nice"), first[1], last[1])}
    busy = (ticks["user"] + ticks["system"] + ticks["nice"]) / quiet_mac.TICKS / seconds
    load = {"seconds": round(seconds, 3), "busyCores": round(busy, 3)}
    if first[2] is not None and last[2] is not None:
        engine = (last[2] - first[2]) / seconds
        load.update(engineCores=round(engine, 3), othersCores=round(max(busy - engine, 0), 3))
    return {**load, "ticks": ticks, "loadAverage": [round(x, 2) for x in os.getloadavg()]}


def before_launch(seconds=LOOK):
    """The whole machine over the last second before a launch, {"beforeLaunch": ...}; {} where macOS does not say. Read it before any list of
    processes: `ps` is work too."""
    first = moment()
    if first[1] is None:
        return {}
    time.sleep(seconds)
    load = between(first, moment())
    return {"beforeLaunch": load} if load else {}


OTHERS = 6      # cores that other programs use beside a pass, from which on it counts as disturbed
GPU_PERCENT = 10  # Only 7 of 1,225 launches on main with readings reached this share. Drawing the screen stays below it.
EXTRA = 300     # seconds that this may add to one run: the waits, also those in vain, the rests and the launches made again


def disturbed(records):
    """One shared GPU reading suffices. For cores, count at least half the passes with usable clocks."""
    votes = []
    for r in records:
        try:
            gpu = r["conditions"]["hostGpu"]
            share = next((v for key in ("pass", "launch") if type(v := (gpu.get(key) or {}).get("othersGpuPercent")) in (float, int)), 0)
            if GPU_PERCENT <= share < math.inf:
                return True
        except (AttributeError, KeyError, TypeError):
            pass
        try:
            load = r["conditions"]["hostLoad"]
            w = load.get("pass", load.get("launch"))
            busy, engine, other = w["busyCores"], w["engineCores"], w["othersCores"]
        except (AttributeError, KeyError, TypeError):
            continue
        if all(type(x) in (float, int) and math.isfinite(x) for x in (busy, engine, other)) and busy > 0 and busy >= engine:
            votes.append(other >= OTHERS)
    return bool(votes) and sum(votes) * 2 >= len(votes)


def wait_quiet(most):
    """Wait for three quiet seconds in a row. The time to read the GPU counts against the deadline."""
    begin = time.monotonic()
    deadline = begin + most
    quiet = 0
    gpu = gpu_moment(deadline=deadline) if most >= LOOK else None
    while quiet < 3:
        if time.monotonic() + LOOK > deadline:
            return None
        first = moment()
        time.sleep(LOOK)
        load = between(first, moment())
        share = gpu_between(gpu, gpu := gpu_moment(deadline=deadline))
        quiet = quiet + 1 if load and load["busyCores"] < 4 and (not share or share["othersGpuPercent"] < GPU_PERCENT) else 0
    end = time.monotonic()
    return end - begin if end <= deadline else None


def judge(output, offset, out, repeat=True, takes=0):
    """One launch = what stands behind `offset` in the row's file, `takes` = the seconds that another one takes with its rest. True: other programs
    disturbed it, the Mac is quiet now, its records lie in <row>.jsonl.busy, which nothing counts, and the caller makes it again. In every other
    case it stays where it is, also when this look itself fails."""
    try:
        raw = output.read_bytes()[offset:] if output.is_file() else b""
        records = [json.loads(line) for line in raw.splitlines() if line.strip() and not line.startswith(b"YARDSTICK_")]
        if not disturbed(records):
            return False
        name, log = output.relative_to(out), out / "session_provenance.txt"
        waited = None
        if repeat and os.getenv("BUSY_RETRY") != "0":
            this_run = log.read_bytes()[int(os.environ["BENCH_BUSY_FROM"]):]
            spent = sum(map(int, re.findall(rb"^BUSY_(?:RETRY|WAIT) .* (\d+) s$", this_run, re.M)))
            aside = output.with_suffix(".jsonl.busy")
            if output.is_symlink() or aside.is_symlink():
                raise ValueError(f"symbolic link for {name}")
            most = min(180, EXTRA - spent - takes)
            waited = wait_quiet(most)
            if waited is None and most > 0:
                with log.open("a") as stream:
                    print(f"BUSY_WAIT {name} {math.ceil(most)} s", file=stream)
        repeat = waited is not None
        if repeat:
            with aside.open("ab") as stream:
                stream.write(raw)
            line = f"BUSY_RETRY {name} {math.ceil(waited + takes)} s"
        else:
            log = out / "FLAGGED.txt"
            line = f"BUSY {name} {records[0].get('timestamp', '?')} other programs used at least six cores or 10% of GPU time"
        with log.open("a") as stream:
            print(line, file=stream)
        print(line, flush=True)
        if repeat:
            os.truncate(output, offset)  # Cut last so a failed check leaves the launch in place.
        return repeat
    except Exception as exc:
        print(f"busy check for {output.name}: {exc}", file=sys.stderr)


def busy_others(exclude_pids=(), log=None):
    """Return other processes at >= 20% CPU, excluding the given process trees, each as "<name>:<percent>%" with a name
    a record may hold (program_names.py; the exact ones go to `log`, else to the file program_names.log_beside named)."""
    output = subprocess.run(["ps", "-Ao", "pcpu=,pid=,ppid=,comm="],
                            capture_output=True, text=True, errors="replace", check=True, timeout=10,
                            env=dict(os.environ, LC_ALL="C")).stdout
    processes = []
    for line in output.splitlines():
        if line.strip():
            pc, pid, ppid, command = line.split(None, 3)
            processes.append((float(pc), int(pid), int(ppid), command))
    if not processes:
        raise ValueError("ps returned no processes")

    # Include descendants even when their parents are below the CPU threshold.
    excluded = set(exclude_pids) | {os.getpid()}
    while True:
        children = {pid for _, pid, ppid, _ in processes if ppid in excluded} - excluded
        if not children:
            break
        excluded.update(children)
    return program_names.shares([(os.path.basename(command), pc) for pc, pid, _, command in sorted(processes, reverse=True)
                                 if pc >= 20.0 and pid not in excluded], log)


STEADY = 0.85  # of the measurements: a program beside so many of them, and at least three, is a state of the Mac


def beside_runs(records):
    """What the readings of a comparison's records say, in lines for its screen: first the programs that were there all along,
    then the others. A measurement has one reading or, where each run is a process of its own, one a run: its largest counts."""
    seen = {}  # {measurement: {program: cores}}
    for record in records:
        others = (record.get("conditions") or {}).get("busyOthers")
        if not isinstance(others, list):
            continue
        cores = Counter()
        for one in others:
            if found := re.fullmatch(r"(.+):([\d.]+)%", str(one)):
                cores[found[1]] += float(found[2]) / 100
        here = seen.setdefault((record.get("runtime"), (record.get("model") or {}).get("id"), record.get("task")), Counter())
        for name in cores:
            here[name] = max(here[name], cores[name])
    beside = {}
    for cores in seen.values():
        for name, took in cores.items():
            beside.setdefault(name, []).append(took)
    if not beside:
        return []
    steady = {name: statistics.median(took) for name, took in beside.items() if len(took) >= max(3, STEADY * len(seen))}
    lines = ["Other programs beside the measurements (one look just before each start; only what took 20 % of a core or more):"]
    if steady:
        names = ", ".join(f"{name} ({cores:.1f})" for name, cores in sorted(steady.items(), key=lambda x: (-x[1], x[0])))
        lines.append(f"  during the whole comparison: about {sum(steady.values()):.1f} cores, taken by {names}")
    single = sorted((-max(took), name, len(took)) for name, took in beside.items() if name not in steady)
    if single:
        lines.append("  beside some of them: " + ", ".join(f"{name} (up to {-cores:.1f} cores, {count} of {len(seen)})"
                                                          for cores, name, count in single))
    return lines


def gpu_moment(exclude_pids=(), *, deadline=None):
    """One end of a window (gpu_between): now, and {client of the GPU: the seconds it has used so far} without the given process trees. A
    client's number is never given twice while the Mac runs. {} where macOS does not say. Never inside a timed pass: it runs `ps` and `ioreg`."""
    try:
        mac = _mac()
        say = mac.say if deadline is None else functools.partial(mac.say, deadline=deadline)
        table = say("ps", "-Axo", "pid=,ppid=,time=,comm=")
        own = set().union(*(quiet_mac.process_table(table, pid)[1] for pid in {os.getpid(), *exclude_pids}))
        clients = quiet_mac.gpu_table(say("ioreg", "-r", "-c", "AGXDeviceUserClient", "-w0"), own)
    except (OSError, AttributeError, ValueError):
        clients = {}
    return time.monotonic(), {client: used for client, (used, _) in clients.items()}


def gpu_between(first, last):
    """What other programs used of the GPU from one moment to the next, as conditions.hostGpu holds it; None where macOS did not say.
    A client that has gone takes nothing off: its last seconds are not known (`gone`)."""
    seconds = last[0] - first[0]
    if not first[1] or not last[1] or seconds <= 0:
        return None
    used = [more for client, total in last[1].items() if (more := total - first[1].get(client, 0)) > 0]
    return {"seconds": round(seconds, 3), "othersGpuSeconds": round(sum(used), 4), "othersGpuPercent": round(100 * sum(used) / seconds, 2),
            "clients": len(used), "gone": len(first[1].keys() - last[1].keys())}


def gpu_use():
    """How busy the GPU is now, all programs together, in percent, by macOS's own word (`Device Utilization %`); None where it does not say."""
    try:
        found = re.findall(r'"Device Utilization %"\s*=\s*(\d+)', _mac().say("ioreg", "-r", "-d", "1", "-c", "IOAccelerator", "-w0"))
    except (OSError, AttributeError):
        return None
    return max(map(int, found), default=None)


def gpu_before_launch():
    use = gpu_use()
    return {} if use is None else {"beforeLaunch": {"deviceUtilizationPercent": use}}


def annotate_records(output, look, offset=0, exclude_pids=()):
    """Merge the look before a launch into records appended at or after the byte offset: {"busyOthers": [...], "hostLoad": {...},
    "hostGpu": {...}, "gpuMoment": [...]}, or the list of programs alone. gpuMoment is no part of a record: the GPU is read once more here, and
    the difference is. What a record says itself of the time of its pass stays."""
    look = look if isinstance(look, dict) else {"busyOthers": look}
    busy, load, gpu = look.get("busyOthers"), look.get("hostLoad") or {}, look.get("hostGpu") or {}
    beside = gpu_between(look["gpuMoment"], gpu_moment(exclude_pids)) if look.get("gpuMoment") else None
    if beside:
        gpu = {**gpu, "launch": beside}
    if not isinstance(busy, list) or not all(isinstance(p, str) for p in busy):
        raise ValueError("busyOthers must be a JSON list of strings")
    if not isinstance(load, dict) or not isinstance(gpu, dict):
        raise ValueError("hostLoad and hostGpu must be JSON objects")
    change_records(output, "conditions", {"busyOthers": busy}, offset, {"hostLoad": load, "hostGpu": gpu})


def merge_conditions(output, found, offset=0):
    """Put these conditions into every record appended at or after the byte offset."""
    change_records(output, "conditions", found, offset)


def change_records(output, part, words, offset=0, beneath=None):
    """Put `words` into the object `part` of every record appended at or after the byte offset. Each object of `beneath` goes under what
    the record says itself in it."""
    if not output.exists():
        return
    raw = output.read_bytes()
    if not 0 <= offset <= len(raw):
        raise ValueError("invalid JSONL byte offset")
    if len(raw) == offset:
        return
    if offset and raw[offset - 1:offset] != b"\n":
        raise ValueError("JSONL byte offset is not at a line boundary")

    with atomic_write(output, "wb") as fh:
        os.fchmod(fh.fileno(), stat.S_IMODE(output.stat().st_mode))
        fh.write(raw[:offset])
        lines = raw[offset:].splitlines(keepends=True)
        for i, line in enumerate(lines):
            try:
                record = json.loads(line)
            except ValueError:
                if i == len(lines) - 1 and not line.endswith(b"\n"):
                    # Preserve a partial write left by a timed-out launch.
                    fh.write(line)
                    continue
                raise
            old = record.get(part) or {}
            record[part] = {**old, **words, **{key: {**read, **(old.get(key) or {})} for key, read in (beneath or {}).items() if read}}
            fh.write(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")


def main():
    if sys.argv[1:2] == ["judge"]:
        file, offset, out, repeat, takes = sys.argv[2:]     # exit 75: make the launch again
        return 75 if judge(Path(file), int(offset), Path(out), int(repeat), float(takes)) else 0
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("exclude_pids", type=int, nargs="*")
    snapshot.add_argument("--log", help=f"where the exact names go ({program_names.LOCAL_LOG} of the run's folder)")
    merge = commands.add_parser("merge")
    merge.add_argument("output", type=Path)
    merge.add_argument("look", type=json.loads)
    merge.add_argument("--offset", type=int, default=0)
    merge.add_argument("--exclude", type=int, nargs="*", default=[], metavar="PID", help="the same process trees as for the snapshot")
    first = commands.add_parser("first-ever", help="metrics.firstEver of the records of one launch: did it write the engine's weight cache?")
    first.add_argument("output", type=Path)
    first.add_argument("built", choices=("true", "false"))
    first.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.command == "snapshot":
            load, use = before_launch(), gpu_before_launch()        # first, for the reads below are work too
            print(json.dumps({"busyOthers": busy_others(args.exclude_pids, args.log), **({"hostLoad": load} if load else {}), **({"hostGpu": use} if use else {}),
                              "gpuMoment": gpu_moment(args.exclude_pids)}))
        elif args.command == "first-ever":
            change_records(args.output, "metrics", {"firstEver": args.built == "true"}, args.offset)
        else:
            annotate_records(args.output, args.look, args.offset, args.exclude)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"mac_host_busy: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

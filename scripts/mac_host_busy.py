#!/usr/bin/env python3
"""Read pre-launch CPU load, annotate the JSONL records from one launch, and say what the readings of a comparison saw."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import statistics
import subprocess
import sys

from bench_common import atomic_write
import program_names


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


def annotate_records(output, busy, offset=0):
    """Merge the reading into records appended at or after the byte offset."""
    if not isinstance(busy, list) or not all(isinstance(p, str) for p in busy):
        raise ValueError("busyOthers must be a JSON list of strings")
    merge_conditions(output, {"busyOthers": busy}, offset)


def merge_conditions(output, found, offset=0):
    """Put these conditions into every record appended at or after the byte offset."""
    change_records(output, "conditions", found, offset)


def change_records(output, part, words, offset=0):
    """Put `words` into the object `part` of every record appended at or after the byte offset."""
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
            record[part] = {**(record.get(part) or {}), **words}
            fh.write(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("exclude_pids", type=int, nargs="*")
    snapshot.add_argument("--log", help=f"where the exact names go ({program_names.LOCAL_LOG} of the run's folder)")
    merge = commands.add_parser("merge")
    merge.add_argument("output", type=Path)
    merge.add_argument("busy", type=json.loads)
    merge.add_argument("--offset", type=int, default=0)
    first = commands.add_parser("first-ever", help="metrics.firstEver of the records of one launch: did it write the engine's weight cache?")
    first.add_argument("output", type=Path)
    first.add_argument("built", choices=("true", "false"))
    first.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.command == "snapshot":
            print(json.dumps(busy_others(args.exclude_pids, args.log)))
        elif args.command == "first-ever":
            change_records(args.output, "metrics", {"firstEver": args.built == "true"}, args.offset)
        else:
            annotate_records(args.output, args.busy, args.offset)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"mac_host_busy: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

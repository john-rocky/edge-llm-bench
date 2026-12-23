#!/usr/bin/env python3
"""Read pre-launch CPU load and annotate the JSONL records from one launch."""
import argparse
import json
import os
from pathlib import Path
import stat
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


def annotate_records(output, busy, offset=0):
    """Merge the reading into records appended at or after the byte offset."""
    if not isinstance(busy, list) or not all(isinstance(p, str) for p in busy):
        raise ValueError("busyOthers must be a JSON list of strings")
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
            record["conditions"] = {**(record.get("conditions") or {}), "busyOthers": busy}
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
    args = parser.parse_args()
    try:
        if args.command == "snapshot":
            print(json.dumps(busy_others(args.exclude_pids, args.log)))
        else:
            annotate_records(args.output, args.busy, args.offset)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"mac_host_busy: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

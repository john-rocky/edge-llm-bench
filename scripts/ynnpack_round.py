#!/usr/bin/env python3
"""Start a round of isolated YNNPACK comparisons on one phone."""
import argparse
import csv
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

import hold_eta
import other_repository
import published_devices
import ynnpack_onoff as report

ROOT = report.ROOT
LIMITS = {"s26": "28.5", "pixel11pro": "33.0"}      # degrees C of the battery at which a speed launch on the CPU may start
COOLING = {"s26": 15, "pixel11pro": 10}      # minutes kept free for that wait: the job's estimate knows it only from launches on record
BUSY = 3


def clock(text):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", text):
        raise argparse.ArgumentTypeError("use HH:MM for the local release time")
    return text


def last_line(ledger, offset, phone, suffix, result):
    if ledger.exists():
        with ledger.open(encoding="utf-8") as stream:
            stream.seek(offset)
            for row in reversed(list(csv.reader(stream, delimiter="\t"))):
                if len(row) >= 7 and row[2] == phone and row[6] == str(result.returncode) and (
                        suffix in row[3] or not row[3]):
                    return f"{row[5]} {row[4]}" if result.returncode == BUSY else f"{row[4]} {row[5]}"
    tail = result.stdout.splitlines()
    return tail[-1] if tail else f"exit {result.returncode}"


def start(args, path, pin, log):
    match = report.LIST.fullmatch(path.name)
    suffix = f"yn-{match['tag']}-{uuid4().hex[:12]}"
    folder = log / "ynnpack" / suffix
    folder.mkdir(parents=True)
    manifest = folder / "compare.json"
    manifest.write_text(json.dumps(dict(purpose=report.PURPOSE, phone=args.phone, list=path.name, version=pin)) + "\n")
    text = path.read_text()
    pinned = re.sub(r"(engine-build=)v[\d.]+(?=-pregpu\b|\s|$)", lambda m: m[1] + pin, text)
    if pinned != text:
        path = folder / path.name
        path.write_text(pinned)
    command = [sys.executable, str(ROOT / "scripts/dashboard_job.py"), args.phone, "--cells", str(path),
               "--suffix", suffix, "--release-by", args.release_by, "--comparison", str(manifest), "--once"]
    command += [flag for flag, on in (("--no-post", args.no_post), ("--dry-run", args.dry_run)) if on]
    ledger = log / "ledger.tsv"
    offset = ledger.stat().st_size if ledger.exists() else 0
    env = dict(os.environ, BENCH_COOL_START_C=LIMITS[args.phone], BENCH_COOL_REGIME="warm", BENCH_WARM_REST="120",
               GATE_RETRY="0")      # the sides are compared in turns: one that ran again after the last round would stand alone
    result = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    said = last_line(ledger, offset, args.phone, suffix, result)
    print(match["tag"], said, end=" BUSY\n" if result.returncode == BUSY and not said.endswith("BUSY") else "\n", flush=True)
    return result.returncode


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("phone", choices=LIMITS)
    cli.add_argument("--release-by", required=True, type=clock)
    cli.add_argument("--no-post", action="store_true")
    cli.add_argument("--dry-run", action="store_true")
    args = cli.parse_args(argv)
    now = datetime.now()
    end = datetime.combine(now.date(), datetime.strptime(args.release_by, "%H:%M").time())
    end += timedelta(days=end < now.replace(second=0, microsecond=0)) - timedelta(minutes=COOLING[args.phone])
    start_by = end - timedelta(minutes=1)      # at its last minute the job would read `end` as tomorrow's
    if now >= start_by:
        print(f"{args.phone}: too little time before {args.release_by} BUSY")
        return BUSY
    args.release_by = f"{end:%H:%M}"
    pins = report.read_object(ROOT / "android/engine-pins.json")
    pin = pins.get("android_pins", {}).get("litert-lm")
    if not pin or any(pin + build not in pins.get("litert-lm", {}) for build in ("", "-pregpu")):
        print(f"{args.phone} {pin}: missing pinned side builds in android/engine-pins.json")
        return 0
    route = other_repository.route(ROOT)
    if route and args.phone in route.keys and route.lost:
        print(route.lost)
        return 5
    repo = route.path if route and args.phone in route.keys else ROOT
    if repo == ROOT and not (args.no_post or args.dry_run) and published_devices.pattern().search(args.phone):
        print(f"{args.phone}: its results are not published here. Name a checkout for them in other_repository, or use --no-post")
        return 5
    dev = report.read_object(ROOT / "ops/dashboard-v1/schedule.json")["devices"][args.phone]
    log = ROOT / "logs/dashboard-job"
    paths = sorted((ROOT / "matrices").glob(f"ynnpack-onoff-v1-{args.phone}-*-android.cells"))
    history = hold_eta.history(log, args.phone)
    stages = hold_eta.plan_stages([("matrix", str(p), p.name) for p in paths], dev, args.phone, history, root=ROOT)
    estimate = hold_eta.Sitting(lengths=history)
    seconds = {stage.tag: estimate.start_length(stage) for stage in stages}
    tried, capped = set(), set()
    while datetime.now() < start_by:
        done = report.measured(repo, ROOT, args.phone, pin)
        if args.no_post and repo != ROOT:
            done |= report.measured(ROOT, ROOT, args.phone, pin)
        there = report.attempts(repo, args.phone, pin)
        here = report.attempts(ROOT, args.phone, pin) if repo != ROOT else {}
        debt = [(len(there.get(p.name, set()) | here.get(p.name, set())), seconds[p.name], p)
                for p in paths if p.name not in done]
        for tries, _, path in debt:
            if tries >= 2 and path not in capped:
                print(f"{report.LIST.fullmatch(path.name)['tag']} {pin}: left after two incomplete sittings")
                capped.add(path)
        next_list = min((entry for entry in debt if entry[0] < 2 and entry[2] not in tried), default=None)
        if next_list is None or datetime.now() >= start_by:
            break
        _, _, path = next_list
        code = start(args, path, pin, log)
        if code in (BUSY, 2) or not 0 <= code < 128 or args.dry_run:      # ended by a signal: the round was told to stop
            return code
        tried.add(path)
    return 0

if __name__ == "__main__":
    sys.exit(main())

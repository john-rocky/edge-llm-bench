#!/usr/bin/env python3
"""Write the whole-machine lines of devices/beside-cost.tsv. With --check, fail if they would change.

Count each pass against the quiet middle of its own row. A launch can have passes in two ranges,
but counts only once in each. The first token goes by the prompt line.
"""
import argparse
import collections
import csv
import json
import os
import statistics
import sys

import bench_common
import render_leaderboard as board
from bench_common import LOAD_READ, cores_beside, in_cells

SUMMARY = os.path.join(board.ROOT, "results", "summary", "device-runs.csv")
TRIAL = os.path.join(board.ROOT, "results", "trials", "2026-12-29-other-work-whole-mac-cpu", "passes.tsv")
Pass = collections.namedtuple("Pass", "launch cores reply prompt tokens")


def one_pass(launch, cores, reply, prompt, tokens):
    return Pass(launch, float(cores), board.fnum(reply), board.fnum(prompt), int(tokens))


def rows(summary, trial):
    """One file per model in each set of the trial. The sampler comparison is in the trial alone after in_cells."""
    found = collections.defaultdict(list)
    for r in trial:
        if r["cold"] == "0" and r["others_cores"]:
            # The sampler trial names the setting in each source file, before the launch number.
            source, _, _ = r["launch"].rpartition("#")
            key = ("Mac16,9", r["engine"], r["threads"], r["set"], r["version"], r["model"], source, r["task"])
            found[key].append(one_pass(r["launch"], r["others_cores"], r["reply_tps"], r["prompt_tps"], r["prompt_tokens"]))
    files = collections.defaultdict(list)
    for r in in_cells(r for r in summary if r["platform"] == "mac"):
        if not bench_common.drafter_of(r["runtime"]) and board.place("mac", r["runtime"]) == "CPU":
            key = (r["device"], board._engine(r["runtime"]), r["cpu_threads"] or "default", r["campaign"],
                   r["engine_version"], r["model_id"], r["model_file"], r["context_tokens"], r["task"])
            files[key, r["source"]].append(r)
    for (key, source), runs in files.items():
        for i, (_, launch) in enumerate(bench_common._places(runs)):
            for n, r in launch:
                if (n <= 4 and r["cold_run"] == "False" and r["beside_read"] == LOAD_READ and r["beside_cores"] and r["prompt_tokens"]
                        and board._counts(r)):
                    found[key].append(one_pass((source, i), r["beside_cores"], r["decode_tps"], r["prefill_tps"], r["prompt_tokens"]))
    return found


def losses(runs, quiet, number):
    """Yield (pass, loss in %, reference). A launch used in place of quiet cannot measure a loss against itself."""
    alone = [p for p in runs if p.cores < quiet]
    least = None
    if not alone:
        by_launch = collections.defaultdict(list)
        for p in runs:
            by_launch[p.launch].append(p)
        alone = min(by_launch.values(), key=lambda group: max(p.cores for p in group))
        if max(p.cores for p in alone) >= 3.5:
            return
        least = alone[0].launch
    speeds = [v for p in alone if (v := getattr(p, number)) and v > 0]
    if len(speeds) < (1 if least is not None else 2):
        return
    middle = statistics.median(speeds)
    for p in runs:
        speed = getattr(p, number)
        if p.launch != least and speed and speed > 0 and quiet <= p.cores < 9:
            yield p, max(0, 100 * (middle / speed - 1)), "least load" if least is not None else "quiet"


def within(values):
    """The loss that nineteen of twenty passes stay within; below twenty passes the largest one. The largest of all would grow with every week,
    and a runtime that is measured more often would get more room than the others."""
    return sorted(values)[-(-19 * len(values) // 20) - 1]


def costs(groups, sources=None):
    quiet = cores_beside("mac", "CPU", LOAD_READ)
    bands = collections.defaultdict(list)
    for key, runs in groups.items():
        for number in ("reply", "prompt"):
            for p, loss, ref in losses(runs, quiet, number):
                low, high = (quiet, 4) if p.cores < 4 else (4, 6) if p.cores < 6 else (6, 9)
                task = "any" if number == "reply" else "1K and longer" if p.tokens >= 1000 else "short chat"
                bands[(*key[:3], number, task, low, high)].append(((key, p.launch), loss, ref, p))
    for (machine, engine, threads, number, task, low, high), band in sorted(bands.items()):
        launches, values, refs, passes = zip(*band)
        cost = within(values)
        if sources is not None and len(set(launches)) >= board.BESIDE_LAUNCHES:
            i = values.index(cost)
            key, launch = launches[i]
            if isinstance(launch, tuple):
                launch = f"{os.path.basename(launch[0])} #{launch[1] + 1}"
            sources[machine, engine, threads, number, task, str(low), str(high)] = (
                f"{os.path.basename(key[3])} {key[5]} {key[-1]}, launch {launch}, {passes[i].cores:g} cores, {getattr(passes[i], number):g} tokens/s")
        yield {"platform": "mac", "machine": machine, "engine": engine, "threads": threads, "number": number, "task": task,
               "cores_from": low, "cores_to": high, "launches": len(set(launches)), "passes": len(values),
               "median_pct": f"{statistics.median(values):.1f}", "cost_pct": f"{cost:.1f}",
               "from": " and ".join(sorted(set(refs))), "reading": LOAD_READ}


def count(own=False, sources=None):
    trial = []
    if not own and os.path.isfile(TRIAL):
        with open(TRIAL, encoding="utf-8", newline="") as fh:
            trial = list(csv.DictReader(fh, delimiter="\t"))
    with open(SUMMARY, encoding="utf-8", newline="") as summary:
        return list(costs(rows(csv.DictReader(summary), trial), sources))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write", action="store_true", help="write the table (also the default without options)")
    parser.add_argument("--own", action="store_true", help="count only this folder's machines")
    parser.add_argument("--sources", action="store_true", help="name the passes that set the lines")
    args = parser.parse_args()
    path = board.BESIDE_COST_TSV
    with open(path, encoding="utf-8", newline="") as fh:
        old = fh.readlines()
    columns = next(line for line in old if not line.startswith("#")).rstrip().split("\t")
    readings = ("\t" + LOAD_READ, "\tprograms") if args.own else ("\t" + LOAD_READ,)
    new = [line for line in old if not line.rstrip().endswith(readings)]
    sources = {}
    counted = count(args.own, sources)
    if counted and not args.sources:
        writer = csv.DictWriter(sys.stdout, counted[0], delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(counted)
    for r in counted:
        if r["launches"] >= board.BESIDE_LAUNCHES:
            new.append("\t".join(str(r[k]) for k in columns) + "\n")
    if args.sources:
        for key, source in sources.items():
            print("SOURCE", json.dumps([*key, source]))
    if args.check and new != old:
        sys.exit("Run python3 scripts/count_beside_cost.py to update devices/beside-cost.tsv")
    if new != old and (args.write or not (args.own or args.sources)):
        with bench_common.atomic_write(path, encoding="utf-8", newline="") as fh:
            fh.writelines(new)


if __name__ == "__main__":
    main()

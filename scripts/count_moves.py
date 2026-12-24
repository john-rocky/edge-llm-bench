#!/usr/bin/env python3
"""How far do two measurements of ONE version lie apart? scripts/data/version_moves.json, the ground of changed.py's limit.

  python3 scripts/count_moves.py [--root DIR] [--until YYYY-MM-DD]     # print the counts
  python3 scripts/count_moves.py --write                               # and write the file
  python3 scripts/count_moves.py --check                               # count again up to the file's own day; exit 1 = a difference

Two measurements are alike when the device, the runtime's version and binaries, the model file (by its content where the
records have it, else by name, quantization and commit), the task text, context, method and every recorded setting are the
same. Each is held against the next one of the same night (it began less than changed.NEW_NIGHT hours later) and against the
next one of another night (within 21 days). Per device, processor, prompt length and speed the file has the number of
comparisons and the size (changed.swing), in percent, of every one whose runs do not overlap (3 or more counted runs on each
side): with one version, every one of them is a false alarm. The nearest count with changed.MIN_PAIRS comparisons is taken: the
same night before the next one, for each runtime and for all runtimes. What the rule cannot see stands beside it: the second
measurement of each comparison made slower by 10 and by 20 percent, and how many of the comparisons the rule then calls slower on
one night (`seen`), and how many lie apart by more than each of the two nights that decide has to show (`apart`: changed.MORE_NIGHTS
percent, or the place's own limit where that is over changed.RESTLESS).

Where a side has fewer than 3 counted runs, changed.thin asks for a change that two runs of one version hardly ever show. That
limit is counted here too, for each kind of machine (changed.MACHINES), processor and each of prompt speed, reply speed and peak
memory (`thin`):
every measurement and the next one of another night, each cut down to two of its counted runs, every choice of two. A pair of
measurements counts once: with the share of its choices whose runs do not overlap and whose medians lie apart by more than the
limit. The limit is the smallest whole percent (a swing) that no more than changed.THIN_WRONG of the pairs pass, twice
changed.ONE_NIGHT at least. A kind of machine with fewer pairs than one wrong one could be counted in has no limit of its own.

A phone of the device lab counts under its own name ("... (DDP ...)"), apart from the bench's own phone of that model: it is
another unit of the model each time.

Reads results/summary/device-runs.csv, the admission of the sessions and the raw records the rows name. The counted runs are
render_leaderboard.arm_row's: each run is given to it alone (of a Windows launch of several passes the row that stands for it,
bench_common.launch_rows), so no second selection is written here. Not a CI check: the
file keeps its day while the records grow. Count again after a new device, and about once a month.
"""
import argparse
import collections
import csv
import datetime
import itertools
import json
import math
import os
import re
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import changed  # noqa: E402
import measured_files  # noqa: E402
import run_flags  # noqa: E402
from bench_common import launch_rows  # noqa: E402
from build_summary import keyed_jsonl  # noqa: E402
from regression_watch import load_admission  # noqa: E402
from render_dashboard import ctx_key  # noqa: E402
from render_leaderboard import arm_row, headline_regime, run_values  # noqa: E402

SETTINGS = ("engineCommand engineBuild cpuAffinity cpusAllowedList chatMode chatTemplate contextTokens contextBudget "
            "contextTokensAllocated cpuKernels cpuThreads enableYnnpack ynnpackRequested ynnpackMode ggmlDevice gpuAccelerator "
            "kvAllocation outputTokenBudget maxOutputTokens sampler thinking ubatch threads flashAttn hexagonOpPoll mlxModelClass "
            "mlxPrefillSplit instrument nativeBenchmark runs trials executionProvider providerOptions pauseBetweenRunsSeconds").split()
MOMENT = datetime.datetime(2026, 1, 1)      # one measurement alone is one night, whatever its hour
METRICS = (("prefill", "prefill_tps"), ("decode", "decode_tps"))
THIN_METRICS = (*METRICS, ("memory", "mem_peak_mb"))


def timestamp(row):
    """The instant of a run; one without an offset is UTC. None where it cannot be read."""
    try:
        at = datetime.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=datetime.timezone.utc)


def compared(row):
    """The weekly measurements and the Windows laptop's. Out: the Windows measurements that were made to compare two settings,
    and a lab phone's run that does not say so in its device."""
    name = os.path.basename(row["campaign"])
    return (("ddp" not in name or "(DDP" in row["device"]) and ("dashboard" in name or row["platform"] == "windows" and "gpuwait" not in name)
            and bool(row["engine_version"]) and bool(row["decode_tps"] or row["prefill_tps"]) and timestamp(row) is not None)


def cell(r):
    """One configuration at one version: what two measurements must share before their records are asked (alike)."""
    return (r["platform"], r["device"], r["runtime"], r["engine_version"], r["engine_artifact"], r["model_id"], r["task"],
            ctx_key(r["context_tokens"]), r["prompt_version"], r["harness_stamp"], "_beside" in os.path.basename(r["source"]))


class Records:
    """The raw record a summary row was made from."""
    def __init__(self, root):
        self.root, self.files = root, {}

    def of(self, row):
        source = row["source"]
        if source not in self.files:
            path = os.path.join(self.root, source)
            if source.endswith((".jsonl", ".jsonl.attempt1")):
                self.files[source] = keyed_jsonl(path)
            else:
                with open(path, encoding="utf-8") as fh:
                    self.files[source] = json.load(fh)
        found = self.files[source]
        return found[row["source_record"]] if source.endswith((".jsonl", ".jsonl.attempt1")) else found


def command(text):
    """A recorded command without the dated folder of the job that ran it (the Windows laptop's), which is no setting, and
    without run_cell.GUESSING_OFF's words: they name the default the runs before them had."""
    text = text and re.sub(r" (?:--speculative_decoding=off|--spec-type none)(?= |$)", "", text)
    return text and re.sub(r"\\jobs\\[^\\]+\\", r"\\jobs\\", text)


def alike(rows, records):
    """What must be the same on both sides of a comparison: every recorded setting of the runs, and their model file."""
    settings, files = set(), set()
    for r in rows:
        rec = records.of(r)
        cond, model = rec.get("conditions") or {}, rec.get("model") or {}
        d = {k: cond.get(k) for k in SETTINGS}
        d["engineCommand"] = command(d["engineCommand"])
        d["launches"] = [command(x.get("engineCommand")) for x in cond.get("launches") or []]
        if isinstance(d["nativeBenchmark"], dict):          # what the run measured stands in it too
            d["nativeBenchmark"] = {k: v for k, v in d["nativeBenchmark"].items() if "easur" not in k}
        settings.add(json.dumps(d, sort_keys=True))
        files.add(measured_files.model_sha256(model.get("sha256")) or (os.path.basename(r["model_file"] or ""), r["quantization"] or "", rec.get("modelRevision") or ""))
    return tuple(sorted(settings)), tuple(sorted(map(str, files)))


def as_side(values):
    return dict(median=statistics.median(values), low=min(values), high=max(values), n=len(values)) if values else None


def side(rows):
    """{speed or memory: dict(median, low, high, n) of the counted runs, or None}, and the runs themselves ("runs"). Which run
    counts is render_leaderboard's (run_values); the regime is the one the whole measurement headlines. Nothing where llama.cpp
    loaded another build's CPU library in one of them: that is no measurement of this version."""
    if run_flags.parts_words(map(run_flags.row_flags, rows)):
        return dict(dict.fromkeys(metric for metric, _ in THIN_METRICS), runs={metric: [] for metric, _ in THIN_METRICS})
    whole = arm_row(rows)
    regime = headline_regime(rows[0]["platform"], rows[0]["task"], whole)
    values = run_values(rows, regime)
    out = {}
    for (metric, column), key in zip(THIN_METRICS, ("prefill", "warm" if regime == "warm" else "cold_median", "mem_peak")):
        found = values[column]
        # the number is the middle one of its launches, each the middle of its passes: not always the median of all runs
        if not (min(found) <= whole[key] <= max(found) if found and whole[key] else not found and not whole[key]):
            raise ValueError(f"{rows[0]['campaign']} {rows[0]['model_id']}: the counted runs do not give arm_row's {metric}")
        out[metric] = dict(as_side(found), median=whole[key]) if found else None
    return dict(out, runs={metric: values[column] for metric, column in THIN_METRICS})


def measurements(root, until=None):
    """(configuration at one version, its measurements, oldest first), for every configuration measured more than once."""
    admitted, records = load_admission(root), Records(root)
    groups = collections.defaultdict(lambda: collections.defaultdict(list))
    with open(os.path.join(root, "results", "summary", "device-runs.csv"), newline="") as fh:
        for r in csv.DictReader(fh):
            if admitted.get(r["campaign"], True) and compared(r) and (not until or r["timestamp"][:10] <= until):
                groups[cell(r)][r["campaign"]].append(r)
    for key, by_campaign in groups.items():
        if len(by_campaign) > 1:
            found = [dict(at=min(map(timestamp, rows)), alike=alike(rows, records), side=side(rows)) for rows in by_campaign.values()]
            yield key, sorted(found, key=lambda m: m["at"])


def count(every):
    """measurements() -> (device, processor, runtime or None, prompt, speed) -> {when: [(older side, newer side)]}"""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for (platform, device, arm, _, _, _, task, *_), found in every:
        for speed, _ in METRICS:
            counted = [m for m in found if m["side"][speed] and m["side"][speed]["n"] >= changed.MIN_RUNS]
            for i, a in enumerate(counted):
                later = [(m, (m["at"] - a["at"]).total_seconds() / 3600) for m in counted[i + 1:] if m["alike"] == a["alike"]]
                for when, low, high in (("one night", 0, changed.NEW_NIGHT), ("next night", changed.NEW_NIGHT, 24 * 21)):
                    b = next((m for m, hours in later if low <= hours < high), None)
                    for who in (changed.runtime(arm), None) if b else ():
                        out[device, changed.processor(platform, arm), who, changed.prompt(task), speed][when].append((a["side"][speed], b["side"][speed]))
    return out


def thin_pairs(every):
    """measurements() -> (kind of machine, processor, metric) -> [(older runs, newer runs)] of each measurement and the next one of
    another night"""
    out = collections.defaultdict(list)
    for (platform, _, arm, *_), found in every:
        for metric, _ in THIN_METRICS:
            counted = [m for m in found if len(m["side"]["runs"][metric]) >= changed.THIN_RUNS]
            for i, a in enumerate(counted):
                later = (m for m in counted[i + 1:] if m["alike"] == a["alike"]
                         and changed.NEW_NIGHT <= (m["at"] - a["at"]).total_seconds() / 3600 < 24 * 21)
                b = next(later, None)
                if b:
                    where = changed.MACHINES[platform], changed.processor(platform, arm), metric
                    out[where].append((a["side"]["runs"][metric], b["side"]["runs"][metric]))
    return out


def thin_moves(older, newer):
    """[(the swing of a choice of two runs a side whose runs do not overlap, its part of the pair)]"""
    a, b = ([as_side(c) for c in itertools.combinations(runs, changed.THIN_RUNS)] for runs in (older, newer))
    return [(changed.swing(x, y), 1 / (len(a) * len(b))) for x in a for y in b if changed.apart(x, y, changed.THIN_RUNS)]


def thin_limits(pairs_of):
    out = []
    for (machine, processor, metric), pairs in sorted(pairs_of.items()):
        if len(pairs) * changed.THIN_WRONG < 1:
            continue
        moves = sorted((move for pair in pairs for move in thin_moves(*pair)), reverse=True)
        passed, limit = 0.0, 2 * changed.ONE_NIGHT
        for size, part in moves:
            passed += part
            if passed > changed.THIN_WRONG * len(pairs) + 1e-9:
                limit = max(limit, math.ceil(round(size, 6)))
                break
        out.append(dict(machine=machine, processor=processor, metric=metric, pairs=len(pairs), limit=int(limit)))
    return out


def slowed(one, percent):
    return dict(one, **{k: one[k] * (1 - percent / 100) for k in ("median", "low", "high")})


def places(counted):
    out = []
    for (device, on, who, prompt, speed), by_when in sorted(counted.items(), key=lambda x: tuple(map(str, x[0]))):
        for when in ("one night", "next night"):
            pairs = by_when.get(when, [])
            if len(pairs) >= changed.MIN_PAIRS:
                fell = sorted((math.ceil(changed.swing(x, y) * 10) / 10 for x, y in pairs if changed.apart(x, y)),
                              reverse=True)
                limit = changed.move_limit(len(pairs), fell)
                each = limit if limit > changed.RESTLESS else changed.MORE_NIGHTS
                seen, lie = {}, {}
                for loss in (10, 20):
                    slower = [(x, slowed(y, loss)) for x, y in pairs]
                    seen[str(loss)] = sum(changed.judged([(MOMENT, x, y)], limit)["sign"] < 0 for x, y in slower)
                    lie[str(loss)] = sum((changed.says(x, y, each) or 0) < 0 for x, y in slower)
                out.append(dict(device=device, processor=on, runtime=who, prompt=prompt, metric=speed, counted=when,
                                pairs=len(pairs), sizes=fell, seen=seen, apart=lie))
                break
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT, help="the checkout whose records are counted (default: this one)")
    ap.add_argument("--until", help="the last day (UTC) to count; without it the newest record's")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    kept = json.loads(changed.MOVES.read_text(encoding="utf-8")) if args.check else None
    until = kept["until"] if kept else args.until
    if not until:
        with open(os.path.join(args.root, "results", "summary", "device-runs.csv"), newline="") as fh:
            until = max(r["timestamp"][:10] for r in csv.DictReader(fh))
    every = list(measurements(args.root, until))
    found, thin = places(count(every)), thin_limits(thin_pairs(every))
    print("device, processor, runtime, prompt, speed: comparisons (counted), runs apart, over 1 %, over 5 %, limit of one night | "
          "a real loss of 10 and of 20 % is called on one night in; of 20 % on two nights in about")
    for p in found:
        limit = max(changed.ONE_NIGHT, changed.move_limit(p["pairs"], p["sizes"]))
        print(f"{p['device']}, {p['processor']}, {p['runtime'] or 'all'}, {p['prompt']}, {p['metric']}: {p['pairs']} ({p['counted']}), "
              f"{len(p['sizes'])}, {sum(s > 1 for s in p['sizes'])}, {sum(s > 5 for s in p['sizes'])}, {limit:g} % | "
              + ", ".join(f"{100 * n / p['pairs']:.0f} %" for n in p["seen"].values()) + f"; {100 * (p['apart']['20'] / p['pairs']) ** 2:.0f} %")
    print("fewer than 3 counted runs on a side: kind of machine, processor, what: pairs, limit | a loss past")
    for p in thin:
        print(f"{p['machine']}, {p['processor']}, {p['metric']}: {p['pairs']}, {p['limit']:g} % | "
              f"{changed.least(p['limit'], -1, 2 * changed.ONE_NIGHT):.1f} %")
    if args.check:
        same = (found, thin) == (kept["places"], kept["thin"])
        print("PASS" if same else "FAIL the file does not hold what the records give")
        return 0 if same else 1
    if args.write:
        lines, few = (",\n".join("  " + json.dumps(p) for p in entries) for entries in (found, thin))
        changed.MOVES.write_text(f'{{\n "schema": 1,\n "until": {json.dumps(until)},\n "thin": [\n{few}\n ],\n "places": [\n{lines}\n ]\n}}\n',
                                 encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

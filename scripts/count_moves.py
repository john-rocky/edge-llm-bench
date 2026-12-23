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
one night (`seen`), and how many lie apart by more than changed.MORE_NIGHTS percent, which each of several nights has to show
(`apart`).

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
import json
import math
import os
import re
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
from render_leaderboard import arm_row, headline_regime  # noqa: E402

SETTINGS = ("engineCommand engineBuild cpuAffinity cpusAllowedList chatMode chatTemplate contextTokens contextBudget "
            "contextTokensAllocated cpuKernels cpuThreads enableYnnpack ynnpackRequested ynnpackMode ggmlDevice gpuAccelerator "
            "kvAllocation outputTokenBudget maxOutputTokens sampler thinking ubatch threads flashAttn hexagonOpPoll mlxModelClass "
            "mlxPrefillSplit instrument nativeBenchmark runs trials executionProvider providerOptions pauseBetweenRunsSeconds").split()
MOMENT = datetime.datetime(2026, 1, 1)      # one measurement alone is one night, whatever its hour
METRICS = (("prefill", "prefill_tps"), ("decode", "decode_tps"))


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
        # Newer records say the number of CPU threads and who chose it, older ones of the same run say nothing or "engine
        # default". The number is left out where what sets it is compared already: the engine's own choice goes with its
        # build, the bench's with the command. It stays where nothing else holds it (a model folder's, which an overlay
        # changes; the app's rule, whose records have no command).
        by = cond.get("threadsChosenBy")
        if d["threads"] == "engine default" or by == "engine" or by == "bench" and (d["engineCommand"] or d["launches"]):
            d["threads"] = None
        if isinstance(d["nativeBenchmark"], dict):          # what the run measured stands in it too
            d["nativeBenchmark"] = {k: v for k, v in d["nativeBenchmark"].items() if "easur" not in k}
        settings.add(json.dumps(d, sort_keys=True))
        files.add(measured_files.model_sha256(model.get("sha256")) or (os.path.basename(r["model_file"] or ""), r["quantization"] or "", rec.get("modelRevision") or ""))
    return tuple(sorted(settings)), tuple(sorted(map(str, files)))


def side(rows):
    """{speed: dict(median, low, high, n) of the counted runs, or None}. A run counts when arm_row, given that run alone,
    has its number; the regime is the one the whole measurement headlines. No speed where llama.cpp loaded another build's CPU library
    in one of them: that is no measurement of this version."""
    if run_flags.parts_words(map(run_flags.row_flags, rows)):
        return dict.fromkeys(speed for speed, _ in METRICS)
    whole = arm_row(rows)
    regime = headline_regime(rows[0]["platform"], rows[0]["task"], whole)
    ones = [arm_row([r]) for r in launch_rows(rows) if r["cold_run"] == ("False" if regime == "warm" else "True")]
    out = {}
    for speed, _ in METRICS:
        key = speed if speed == "prefill" else "warm" if regime == "warm" else "cold_median"
        values = [a[key] for a in ones if a[key]]
        # the number is the middle one of its launches, each the middle of its passes: not always the median of all runs
        if not (min(values) <= whole[key] <= max(values) if values and whole[key] else not values and not whole[key]):
            raise ValueError(f"{rows[0]['campaign']} {rows[0]['model_id']}: the counted runs do not give arm_row's {speed}")
        out[speed] = dict(median=whole[key], low=min(values), high=max(values), n=len(values)) if values else None
    return out


def measurements(root, until=None):
    """(configuration at one version, its measurements, oldest first), for every configuration measured more than once."""
    admitted, records = load_admission(root), Records(root)
    groups = collections.defaultdict(lambda: collections.defaultdict(list))
    with open(os.path.join(root, "results", "summary", "device-runs.csv"), newline="") as fh:
        for r in csv.DictReader(fh):
            if admitted.get(r["campaign"], True) and compared(r) and (not until or r["timestamp"][:10] <= until):
                key = (r["platform"], r["device"], r["runtime"], r["engine_version"], r["engine_artifact"], r["model_id"], r["task"],
                       ctx_key(r["context_tokens"]), r["prompt_version"], r["harness_stamp"], "_beside" in os.path.basename(r["source"]))
                groups[key][r["campaign"]].append(r)
    for key, by_campaign in groups.items():
        if len(by_campaign) > 1:
            found = [dict(at=min(map(timestamp, rows)), alike=alike(rows, records), side=side(rows)) for rows in by_campaign.values()]
            yield key, sorted(found, key=lambda m: m["at"])


def count(root, until=None):
    """(device, processor, runtime or None, prompt, speed) -> {when: [(older side, newer side)]}"""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for (platform, device, arm, _, _, _, task, *_), found in measurements(root, until):
        for speed, _ in METRICS:
            counted = [m for m in found if m["side"][speed] and m["side"][speed]["n"] >= changed.MIN_RUNS]
            for i, a in enumerate(counted):
                later = [(m, (m["at"] - a["at"]).total_seconds() / 3600) for m in counted[i + 1:] if m["alike"] == a["alike"]]
                for when, low, high in (("one night", 0, changed.NEW_NIGHT), ("next night", changed.NEW_NIGHT, 24 * 21)):
                    b = next((m for m, hours in later if low <= hours < high), None)
                    for who in (changed.runtime(arm), None) if b else ():
                        out[device, changed.processor(platform, arm), who, changed.prompt(task), speed][when].append((a["side"][speed], b["side"][speed]))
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
                seen, lie = {}, {}
                for loss in (10, 20):
                    slower = [(x, slowed(y, loss)) for x, y in pairs]
                    seen[str(loss)] = sum(changed.verdict([(MOMENT, x, y)], limit)["sign"] < 0 for x, y in slower)
                    lie[str(loss)] = sum(changed.apart(x, y) < 0 and changed.percent(x, y) < -changed.MORE_NIGHTS for x, y in slower)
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
    found = places(count(args.root, until))
    print("device, processor, runtime, prompt, speed: comparisons (counted), runs apart, over 1 %, over 5 %, limit of one night | "
          "a real loss of 10 and of 20 % is called on one night in; of 20 % on two nights in about")
    for p in found:
        limit = max(changed.ONE_NIGHT, changed.move_limit(p["pairs"], p["sizes"]))
        print(f"{p['device']}, {p['processor']}, {p['runtime'] or 'all'}, {p['prompt']}, {p['metric']}: {p['pairs']} ({p['counted']}), "
              f"{len(p['sizes'])}, {sum(s > 1 for s in p['sizes'])}, {sum(s > 5 for s in p['sizes'])}, {limit:g} % | "
              + ", ".join(f"{100 * n / p['pairs']:.0f} %" for n in p["seen"].values()) + f"; {100 * (p['apart']['20'] / p['pairs']) ** 2:.0f} %")
    if args.check:
        same = found == kept["places"]
        print("PASS" if same else "FAIL the file does not hold what the records give")
        return 0 if same else 1
    if args.write:
        lines = ",\n".join("  " + json.dumps(p) for p in found)
        changed.MOVES.write_text(f'{{\n "schema": 1,\n "until": {json.dumps(until)},\n "places": [\n{lines}\n ]\n}}\n', encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

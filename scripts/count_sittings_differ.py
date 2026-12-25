#!/usr/bin/env python3
"""Count how far one and the same row differs from itself between two sets of runs, and write devices/sittings-differ.json.

    scripts/count_sittings_differ.py                 print what would change against the stored table
    scripts/count_sittings_differ.py --write         write the table
    scripts/count_sittings_differ.py --tables DIR    write the long tables (every cell, the updates, what was left out) into DIR

Two sets of runs make a pair when device, engine, its version and build, model file, context length, wording and token count of the prompt and the harness are
the same. A pair whose records name two different checksums or revisions of the model file is left out. Compared are the medians of two passes or more. Runs
since SINCE; without runs that failed the text check or built a cache, without the first passes of a Mac and an iPhone, without phones of a lab and without the
CPUs of phones, which are never compared across sets of runs.

What is no difference between two sets of runs, and takes no part in a cell's value:
  - runs from before a repair of this benchmark (devices/repairs.tsv): both sides of a pair have to be measured the way it measures today;
    `wide` = the largest difference with those runs in: the line for an order that has such a run on one side. A repair with `moved` gives no such line;
  - pairs across an update of the device's system (methodology/device-systems.tsv): two states of the device. They have a table of their own.

The value of a cell (a device, place, task, state and metric with FEWEST pairs or more), in % of the smaller number:
  - fewer than MANY pairs: the largest difference;
  - MANY pairs or more: the difference that 99 of 100 pairs stay under, where every program weighs the same. Only programs with FEWEST pairs or more count
    there: a single pair of one program among 80 would otherwise weigh more than the one in a hundred that is allowed.
The largest difference alone can only grow with every new set of runs. Both stand in the table (`largest`), with the number of pairs and programs and the day.
"""
import argparse
import collections
import csv
import datetime
import glob
import itertools
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render_leaderboard as board  # noqa: E402

SINCE, FEWEST, MANY, SHARE = "2026-10-01", 5, 100, 0.99
DOC = ("How far one and the same row was from itself in two sets of runs, in % of the smaller number: what a gap between two numbers of different sets of runs has "
       "to exceed (methodology/fairness-rules.md same-state-rule). Counted by scripts/count_sittings_differ.py over the runs since {since} in "
       "results/summary/device-runs.csv; its help says what makes a pair. A pair's two sides are both from after every repair of this benchmark (devices/repairs.tsv) "
       "and from one state of the device's system (methodology/device-systems.tsv). The value is the largest difference, and from {many} pairs on the one that 99 of 100 "
       "pairs stay under, with every program weighing the same; `largest` holds the largest beside it. `wide` = the largest with the runs from before a repair in it: it "
       "counts where one side of an order is such a run, but never for a repair that changed the number itself (`moved` in devices/repairs.tsv). state: first = the first "
       "pass of a process, counted = a later one. pairs = the fewest of the row's metrics. task_ms = the time of the whole task, from both speeds, with one length for "
       "all sets of runs of a program. A device, place, task, state or metric that is not here has fewer than {fewest} pairs: no order between two sets of runs. Read by "
       "scripts/render_leaderboard.py.")
METRICS = ("decode_tps", "prefill_tps", "ttft_ms", "task_ms")
KEY = ("runtime", "engine_version", "engine_artifact", "model_id", "model_file", "context_tokens", "prompt_version", "prompt_tokens", "harness_stamp")
# sets of runs that say of themselves that they are no measurement
CHECKS = {"2026-10-09-iphone18pro-pin-check-ios": "its NOTES.md: a check, not a measurement campaign"}



def true(text):
    return (text or "").strip().lower() in ("true", "1", "yes")


def number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def place(platform, runtime):
    if "cpu" in runtime or "xnnpack" in runtime:
        return "CPU"
    if runtime.endswith("-ane") or "npu" in runtime:
        return "NPU"
    if "igpu" in runtime:
        return "integrated GPU"
    if platform in ("android", "linux", "windows") and not any(w in runtime for w in ("gpu", "cuda", "vulkan", "webgpu")):
        return "CPU"
    return "GPU"


def phone_cpu(row):
    return row["platform"] in ("android", "ios") and place(row["platform"], row["runtime"]) == "CPU"


def state(row):
    """`first` or `counted`, None = a run that takes no part."""
    first, platform = true(row["cold_run"]), row["platform"]
    if row["timestamp"] < SINCE or "(DDP" in row["device"] or row["text_check"].startswith("FAIL") or true(row["first_ever"]) and not first:
        return None
    if first and platform in ("mac", "ios"):
        return None
    return "first" if first else "counted"


def reckoned(row):
    """The time to the first token that LiteRT-LM on Android and Windows stores in steps of 10 ms, from its two rates."""
    if not row["runtime"].startswith("litert-lm") or row["platform"] not in ("android", "windows"):
        return None
    prompt, reply, tokens = (number(row[k]) for k in ("prefill_tps", "decode_tps", "prompt_tokens"))
    return 1e3 * (tokens / prompt + 1 / reply) if prompt and reply and tokens else None


def middle(values):
    values = [v for v in values if v]
    return statistics.median(values) if len(values) >= 2 else None


def whole_task(runs):
    """A function: run -> time of the whole task in ms, with one length for all sets of runs of a program, so that a shorter reply is no faster task."""
    prompt, reply = (statistics.median([v for v in (number(r[k]) for some in runs.values() for r in some) if v] or [0]) for k in ("prompt_tokens", "gen_tokens"))

    def time(row):
        p, d = number(row["prefill_tps"]), number(row["decode_tps"])
        return 1e3 * (prompt / p + reply / d) if p and d and prompt and reply else None
    return time


def systems_of(path):
    """A reader of methodology/device-systems.tsv: row -> (system version, build, patch) of the device on the day of the run, or None = the table does not know."""
    lines = collections.defaultdict(list)
    if os.path.exists(path):
        with open(path, newline="") as file:
            for line in csv.DictReader((t for t in file if not t.startswith("#")), delimiter="\t"):
                lines[line["device"]].append(line)

    def system(row):
        day, got = row["timestamp"][:10], None
        for line in lines.get(row["device"], []):
            if line["first_day"] <= day:
                same_day = got and line["first_day"] == day and got["last_day"] >= day      # the day of the update itself: the run's own version decides
                if not same_day or line["os_version"] == row["os_version"].split(" (")[0].removeprefix("Version ").strip():
                    got = line
        return got and (got["os_version"], got.get("os_build", ""), got["security_patch"])
    return system


Pair = collections.namedtuple("Pair", "apart program earlier later before after older system")


def all_pairs(rows, revisions, system=lambda row: None):
    """{(device, place, task, state, metric): [Pair]}. `older` = the repair that one side is older than; `system` = (before, after) where the system changed."""
    sets = collections.defaultdict(lambda: collections.defaultdict(list))
    for row in rows:
        kind, name = state(row), os.path.basename(row["campaign"].rstrip("/"))
        if kind and name not in CHECKS:
            cell = row["device"], place(row["platform"], row["runtime"]), row["task"], kind
            sets[cell, tuple(row[k] for k in KEY)][name].append(row)
    found = collections.defaultdict(list)
    for (cell, program), runs in sets.items():
        marks = {name: [{r.get("model_sha256", "") for r in some} - {""}, revisions(name, some[0]) - {""}] for name, some in runs.items()}
        start = {name: min(r["timestamp"] for r in some) for name, some in runs.items()}
        older = {name: next((b for b in map(board.before_repair, some) if b), "") for name, some in runs.items()}
        stood = {name: system(min(some, key=lambda r: r["timestamp"])) or (some[0]["os_version"], "") for name, some in runs.items()}
        time = whole_task(runs)
        for metric in METRICS:
            ways = [{n: middle([time(r) if metric == "task_ms" else number(r[metric]) for r in some]) for n, some in runs.items()}]
            if metric == "ttft_ms":
                ways.append({n: middle([reckoned(r) for r in some]) for n, some in runs.items()})
            for a, b in itertools.combinations(sorted(runs, key=lambda n: (start[n], n)), 2):
                if any(len(x) == len(y) == 1 and x != y for x, y in zip(marks[a], marks[b])):
                    continue        # two files under one name
                apart = [100 * (max(w[a], w[b]) / min(w[a], w[b]) - 1) for w in ways if w[a] and w[b]]
                if apart and ways[0][a] and ways[0][b]:
                    found[(*cell, metric)].append(Pair(max(apart), program, a, b, ways[0][a], ways[0][b], older[a] or older[b],
                                                       None if stood[a] == stood[b] else (stood[a], stood[b])))
    return found


def pairs(rows, revisions, system=lambda row: None):
    """The pairs that count, without the CPUs of phones: {(device, place, task, state, metric): [(difference in %, the program)]}."""
    return kept_pairs(all_pairs([r for r in rows if not phone_cpu(r)], revisions, system))


def kept_pairs(found):
    kept = {cell: [(p.apart, p.program) for p in some if not p.older and not p.system] for cell, some in found.items()}
    return {cell: some for cell, some in kept.items() if some}


def of_a_hundred(found):
    """What SHARE of the pairs stay under, every program with FEWEST pairs or more weighing the same; None = there is no such program."""
    count = collections.Counter(program for _, program in found)
    some = sorted((apart, 1 / count[program]) for apart, program in found if count[program] >= FEWEST)
    whole, run = sum(w for _, w in some), 0
    for apart, weight in some:
        run += weight
        if run >= SHARE * whole - 1e-9:
            return apart
    return None


def value(found):
    """(the value of a cell, the largest difference), None = too few pairs."""
    if len(found) < FEWEST:
        return None
    largest = max(apart for apart, _ in found)
    usual = of_a_hundred(found) if len(found) >= MANY else None
    return largest if usual is None else usual, largest


def repairs():
    return board._repairs(board.REPAIRS_TSV)


def widest(found):
    """The largest difference of each cell with the runs from before a repair, where that repair is not shown to have changed the number."""
    moved = {repair["name"] for repair in repairs() if repair["moved"] == "yes"}
    kept = {cell: [p.apart for p in some if not p.system and p.older not in moved] for cell, some in found.items()}
    return {cell: max(some) for cell, some in kept.items() if some}


def table(found, day, wide={}):
    rows = collections.OrderedDict()
    for (device, where, task, kind, metric), some in sorted(found.items()):
        got = value(some)
        if got is None or task == "short-chat" and metric == "prefill_tps":     # too few prompt tokens for a speed
            continue
        row = rows.setdefault((device, where, task, kind), {"device": device, "place": where, "task": task, "state": kind, "pairs": len(some),
                                                             "programs": 0, "counted": day, "largest": {}, "wide": {}})
        row[metric], row["largest"][metric] = round(got[0], 1), round(got[1], 1)
        row["wide"][metric] = round(max(wide.get((device, where, task, kind, metric), 0), got[1]), 1)
        row["pairs"], row["programs"] = min(row["pairs"], len(some)), max(row["programs"], len({p for _, p in some}))
    return list(rows.values())


WORDS = {"decode_tps": "reply speed", "prefill_tps": "prompt speed", "ttft_ms": "first token", "task_ms": "whole task"}


def named(pair):
    program = f"{pair.program[0]} {pair.program[1][:18]} {pair.program[3]}"
    return f"{program}: {pair.before:.4g} ({pair.earlier}) and {pair.after:.4g} ({pair.later})"


def long_tables(found, folder, head):
    """OWN_DIFFERENCE.tsv, OWN_DIFFERENCE_UPDATES.tsv, OWN_DIFFERENCE_LEFT_OUT.tsv."""
    one, wide = lambda v: "" if v is None else f"{v:.1f}", widest(found)
    with open(os.path.join(folder, "OWN_DIFFERENCE.tsv"), "w") as file:
        file.write("".join(f"# {line}\n" for line in head))
        file.write("device\tplace\ttask\tstate\tnumber\tmodels\tpairs_of_one_program\tprograms\tmiddle_pct\tlargest_pct\t99_of_100_each_program_alike_pct\t"
                   "the_value_pct\twith_a_run_from_before_a_repair_pct\tpairs_left_out_before_a_repair\tpairs_left_out_across_an_update\tthe_largest_pair\n")
        for (device, where, task, kind, metric), some in sorted(found.items()):
            kept = [p for p in some if not p.older and not p.system]
            both = [(p.apart, p.program) for p in kept]
            got, top = value(both), max(kept, default=None)
            file.write("\t".join([device, where, task, kind, WORDS[metric], "all", str(len(kept)), str(len({p.program for p in kept})),
                                  one(statistics.median(p.apart for p in kept) if kept else None), one(top and top.apart), one(of_a_hundred(both)),
                                  one(got and got[0]), one(got and max(wide[device, where, task, kind, metric], got[1])), str(sum(bool(p.older) for p in some)), str(sum(bool(p.system) and not p.older for p in some)),
                                  named(top) if top else ""]) + "\n")
    lines = collections.defaultdict(list)
    for (device, where, task, kind, metric), some in found.items():
        for p in some:
            if p.system and not p.older:
                lines[device, " ".join(filter(None, p.system[0])) + " -> " + " ".join(filter(None, p.system[1])), where, task, kind, WORDS[metric]].append(p)
    with open(os.path.join(folder, "OWN_DIFFERENCE_UPDATES.tsv"), "w") as file:
        file.write("device\tupdate\tplace\ttask\tstate\tnumber\tpairs\tprograms\tmiddle_pct\tlargest_pct\tafter_over_before_middle\tthe_largest_pair\n")
        for key, some in sorted(lines.items()):
            top = max(some)
            file.write("\t".join([*key, str(len(some)), str(len({p.program for p in some})), one(statistics.median(p.apart for p in some)), one(top.apart),
                                  f"{statistics.median(p.after / p.before for p in some):.3f}", named(top)]) + "\n")
    gone = collections.defaultdict(list)
    for (device, where, task, kind, metric), some in found.items():
        for p in some:
            if p.older:
                gone[p.older, device, where, task, kind, WORDS[metric]].append(p)
    days = {r["name"]: (r["day"], r["what"]) for r in repairs()}
    with open(os.path.join(folder, "OWN_DIFFERENCE_LEFT_OUT.tsv"), "w") as file:
        file.write("repair\tday\tuntil_then\tdevice\tplace\ttask\tstate\tnumber\tpairs\tmiddle_pct\tlargest_pct\tthe_largest_pair\n")
        for key, some in sorted(gone.items()):
            top = max(some)
            file.write("\t".join([key[0], *days[key[0]], *key[1:], str(len(some)), one(statistics.median(p.apart for p in some)), one(top.apart), named(top)]) + "\n")


def revisions_of(raw):
    """A reader of the model file's revisions from the stored records: (set of runs, row) -> set."""
    known = collections.defaultdict(set)
    for path in glob.iglob(os.path.join(raw, "**", "*.json*"), recursive=True):
        with open(path, errors="replace") as file:
            text = file.read()
        if '"modelRevision"' not in text:
            continue
        for part in [text] if path.endswith(".json") else text.splitlines():
            try:
                record = json.loads(part)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("modelRevision") and isinstance(record.get("model"), dict):
                name = os.path.relpath(path, raw).split(os.sep)[0]
                known[name, record.get("runtime"), record["model"].get("id"), record.get("task")].add(record["modelRevision"])
    return lambda name, row: known.get((name, row["runtime"], row["model_id"], row["task"]), set())


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=root, help="the repository (default: this one)")
    ap.add_argument("--write", action="store_true", help="write devices/sittings-differ.json")
    ap.add_argument("--own", action="store_true", help="use the recorded system for a device outside the repository")
    ap.add_argument("--sources", action="store_true", help="name the pairs that set the lines")
    ap.add_argument("--tables", metavar="DIR", help="write the long tables into DIR")
    ap.add_argument("--more", metavar="CSV", action="append", default=[], help="rows of a set of runs that is not in the summary yet")
    a = ap.parse_args()
    csv.field_size_limit(10 ** 9)
    path = os.path.join(a.root, "devices", "sittings-differ.json")
    systems = os.path.join(a.root, "methodology", "device-systems.tsv")
    if not os.path.exists(systems):
        ap.error(f"{systems} is missing: pairs across an update of a device could not be told from the others")
    with open(path) as file:
        stored = json.load(file)
    rows = []
    for name in [os.path.join(a.root, "results", "summary", "device-runs.csv"), *a.more]:
        with open(name, newline="") as file:
            rows += list(csv.DictReader(file))
    with open(systems, newline="") as file:
        silent = {r["device"] for r in rows if r["timestamp"] >= SINCE and "(DDP" not in r["device"]} - {line["device"] for line in csv.DictReader(file, delimiter="\t")}
    if silent and not a.own:
        ap.error(f"{systems} has no line for {', '.join(sorted(silent))}")
    revisions, system, day = revisions_of(os.path.join(a.root, "results", "raw")), systems_of(systems), datetime.date.today().isoformat()
    every = all_pairs(rows, revisions, system)
    phones = {r["device"] for r in rows if phone_cpu(r)}
    counted = kept_pairs({k: v for k, v in every.items() if k[0] not in phones or k[1] != "CPU"})
    new = table(counted, day, widest(every))
    key = lambda r: (r["device"], r["place"], r["task"], r["state"])
    before, after = ({key(r): r for r in some} for some in (stored["rows"], new))
    moved = {r["name"] for r in repairs() if r["moved"] == "yes"}
    for k in sorted(set(before) | set(after)):
        for m in METRICS:
            was, now = (some.get(k, {}).get(m) for some in (before, after))
            if was != now:
                r = after.get(k, {})
                print(*k, m, f"{was} -> {now}", f"largest {r.get('largest', {}).get(m)}, {r.get('pairs')} pairs, {r.get('programs')} programs", sep=" | ")
            if a.sources and now is not None:
                for label, size in (("", now), ("before repair", after[k]["wide"][m])):
                    pair = next(p for p in every[(*k, m)] if not p.system and (not p.older or label and p.older not in moved) and round(p.apart, 1) == size)
                    print("SOURCE", json.dumps([*k, m, label, named(pair)]))
    if a.tables:
        head = [f"How far one program differs from itself between two sets of runs, in % of the smaller number. Counted {day} by scripts/count_sittings_differ.py.",
                "LEFT OUT, do not put back (the numbers: OWN_DIFFERENCE_LEFT_OUT.tsv): runs from before a repair of this benchmark:",
                *(f"  - {r['name']}, {r['day']}: {r['what']}." for r in repairs()),
                "LEFT OUT too: pairs across an update of the device's system (OWN_DIFFERENCE_UPDATES.tsv).",
                "with_a_run_from_before_a_repair_pct: the line for an order where one side is older than a repair; it is the largest difference with those runs in.",
                "the_value_pct is empty = fewer than five pairs: no value. CPUs of phones stand here to be seen only; no order there goes across two sets of runs."]
        long_tables(every, a.tables, head)
    if a.write and (not a.sources or [dict(r, counted=day) for r in stored["rows"]] != new):
        with open(path, "w") as file:
            json.dump({**stored, "_doc": DOC.format(since=SINCE, many=MANY, fewest=FEWEST), "rows": new}, file, indent=1)
            file.write("\n")


if __name__ == "__main__":
    main()

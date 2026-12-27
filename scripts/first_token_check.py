#!/usr/bin/env python3
"""Compare LiteRT-LM's first-token estimates with measured passes held out of the estimates."""
import argparse
import collections
from contextlib import contextmanager
import csv
from decimal import Decimal
from functools import cache
import re
import statistics
import sys

from bench_common import logical_model, text_prompt
import cpu_weights
import first_steps
import prompt_clock as clock
from render_leaderboard import pass_state


def device_file(row):
    """The file on this device."""
    return row["device"], row.get("model_file") or ""


def same_kind(row):
    return (*device_file(row), row["runtime"], row.get("engine_version"), row["task"], pass_state(row))


ROUNDS = {"run": id, "kind": same_kind, "file": device_file, "device": lambda row: row["device"]}
STAGES = {clock.ALIKE: "alike runs", clock.AT_MOST: "own bound", clock.SAME_FILE: "same file", clock.USUAL: "usual step"}
MEASUREMENTS = ("first_step_ms", "first_step_in_reply_ms", "first_step_warm_ms")
LOW, HIGH = Decimal("0.90"), Decimal("1.10")
GROUP = ("stage", "platform", "processor", "task", "pass", "pass_state")
ANDROID_LAUNCH = re.compile(r"_iter[0-9]+[.]json$")


def starts_of(rows):
    """The process start of each row. Windows may start two launches in the same recorded second."""
    starts, seen = {}, {}
    for row in rows:
        device, source = row["device"], row.get("source") or ""
        when, turn = row.get("timestamp"), row.get("launch_pass")
        if row["platform"] == "android" and ANDROID_LAUNCH.search(source):
            start = device, ANDROID_LAUNCH.sub("", source)
        elif row["platform"] == "windows" and turn and when:
            key = device, source, when, text_prompt(row)
            n, passes = seen.setdefault(key, (0, set()))
            if turn in passes:
                n, passes = seen[key] = (n + 1, set())
            passes.add(turn)
            start = (*key, n)
        else:
            start = device, source, row.get("source_record") or when or id(row)
        starts[id(row)] = start
    return starts


def group(row, stage):
    before = {"True": "first", "False": "later"}.get(row.get("cold_run"), "unknown")
    return stage, row["platform"], clock.processor(row), row["task"], before, pass_state(row) or "unknown"


def stage_of(row, steps):
    """Which step supplied the estimate in shown_first_token."""
    if clock._by_a_clock(row):
        return "late clock"
    if not all(clock._number(row.get(k)) for k in ("prefill_tps", "prompt_tokens")):
        return "missing prompt inputs"
    _, how = clock._untimed_step(row, steps, whole=True)
    return STAGES.get(how, "engine sum")


def measured(row):
    """A timed first step with the independent engine sum needed to hide it."""
    return (clock.is_litert(row) and row.get("ttft_how") == clock.TIMED and not clock._by_a_clock(row)
            and clock._number(row.get("first_step_ms")) and clock._number(row.get("ttft_ms")) and clock.engine_sum(row))


def number(value):
    return None if value in ("", None) else Decimal(str(value))


class Trial(collections.namedtuple("Trial", "stage truth value least most")):
    """One estimated time and its range at the precision of the summary."""

    @property
    def ratio(self):
        return self.value / self.truth

    @property
    def below(self):
        return self.least > self.truth

    @property
    def above(self):
        return self.most is not None and self.truth > self.most


def trial(row, raw, steps):
    """Read the estimate from the usual summary code after hiding all measured step columns."""
    target = dict(raw, **dict.fromkeys(MEASUREMENTS, ""))
    cols = clock.first_token_columns(target, steps)
    value = number(cols.get("ttft_ms", target["ttft_ms"]))
    return Trial(stage_of(target, steps), number(row["ttft_ms"]), value,
                 number(cols.get("ttft_least_ms", value)), number(cols.get("ttft_most_ms", value)))


def lookups(rows):
    """Passes that can teach the estimate something, grouped as FirstSteps reads them."""
    inputs = collections.defaultdict(list)
    for row in rows:
        raw = clock.by_the_engine(row)
        if not cpu_weights.excluded(raw) and (clock._number(raw.get("first_step_ms")) or clock.own_bound(raw)):
            inputs[row["device"], row["runtime"]].append((id(row), raw))
    return inputs


@contextmanager
def usual_steps(lines):
    """Use the round's rebuilt table while the summary code makes its estimates."""
    stored = clock.first_steps
    clock.first_steps = lambda: lines
    try:
        yield
    finally:
        clock.first_steps = stored


def trials(rows, calibration):
    """(Summary row number, pass, one result per round) for each pass that can be checked."""
    litert = [row for row in rows if clock.is_litert(row)]
    tested = [(i, row, clock.by_the_engine(row), {}) for i, row in enumerate(rows, 2) if measured(row)]
    inputs = lookups(litert)
    model = cache(logical_model)
    indexed = {ident: raw for batch in inputs.values() for ident, raw in batch}

    @cache
    def relevant(device, runtime, file, name):
        # A median needs the file, and a longest step needs the model.
        return tuple(ident for ident, row in inputs[device, runtime]
                     if row.get("model_file") == file or model(row.get("model_id") or "") == name)

    @cache
    def trained(ids):
        return clock.FirstSteps((indexed[ident] for ident in ids), pass_state, model)

    for round_name, key in ROUNDS.items():
        hidden, batches = collections.defaultdict(list), collections.defaultdict(list)
        for row in litert:
            hidden[key(row)].append(row)
        for item in tested:
            batches[key(item[1])].append(item)
        for group_key, batch in batches.items():
            held = hidden[group_key]
            absent = {id(row) for row in held}
            lines = calibration.table(without=held)
            with usual_steps(lines):
                for _, row, raw, found in batch:
                    ids = relevant(row["device"], row["runtime"], row.get("model_file"), model(row.get("model_id") or ""))
                    steps = trained(tuple(ident for ident in ids if ident not in absent))
                    found[round_name] = trial(row, raw, lambda: steps)
    return [(line, row, found) for line, row, _, found in tested]


SCORES = ("runs", "starts", "median_ratio", "off_over_10_share", "too_short", "too_short_share",
          "outside_range", "below_least", "above_most", "open_upper", "passes")


def scores(batch, starts):
    """The agreement of one group with its measurements and the number of process starts."""
    ratios = [got.ratio for _, got in batch]
    runs = len(ratios)
    starts = len({starts[id(row)] for row, _ in batch})
    middle = statistics.median(ratios)
    short = sum(ratio < LOW for ratio in ratios)
    off = short + sum(ratio > HIGH for ratio in ratios)
    below = sum(got.below for _, got in batch)
    above = sum(got.above for _, got in batch)
    passed = runs >= 50 and starts >= 30 and Decimal("0.97") <= middle <= Decimal("1.03") and off * 10 <= runs and short * 20 <= runs
    return (runs, starts, middle, Decimal(off) / runs, short, Decimal(short) / runs, below + above, below, above,
            sum(got.most is None for _, got in batch), passed)


def checked(rows, found):
    """The grouped scores in each round."""
    starts = starts_of(row for row in rows if clock.is_litert(row))
    groups = collections.defaultdict(list)
    for _, row, results in found:
        for round_name, got in results.items():
            groups[round_name, group(row, got.stage)].append((row, got))
    return {(round_name, key): scores(groups[round_name, key], starts)
            for round_name in ROUNDS for key in sorted(key for name, key in groups if name == round_name)}


def estimates(rows, checks):
    """Count all summary estimates and those with a passing group of the same kind."""
    training = (clock.by_the_engine(row) for row in rows)
    full = clock.FirstSteps(training, pass_state, logical_model)
    passed = {(round_name, key) for (round_name, key), score in checks.items() if score[-1]}
    counts = collections.defaultdict(collections.Counter)
    for row in rows:
        if row.get("ttft_how") != clock.ESTIMATE:
            continue
        key = group(row, stage_of(clock.by_the_engine(row), lambda: full))
        count = counts[key[:2]]
        rounds = [name for name in ROUNDS if (name, key) in passed]
        count["estimates"] += 1
        count["any_round"] += bool(rounds)
        count.update(rounds)
    return counts


def formatted(value):
    if isinstance(value, Decimal):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value


def write(fh, heading, rows):
    writer = csv.writer(fh, delimiter="\t", lineterminator="\n")
    writer.writerow(heading)
    writer.writerows(map(formatted, cells) for cells in rows)


def run_rows(found):
    """One line a measured pass, with the estimates of each round side by side."""
    for line, row, results in found:
        truth = results["run"].truth
        yield (line, *[row.get(k, "") for k in ("source", "source_record", "timestamp", "launch_pass", "device", "runtime", "model_file", "engine_version")],
               *group(row, "")[1:], truth,
               *(value for got in results.values() for value in (got.stage, got.value, got.least, got.most)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tsv", metavar="FILE", help="write the scores of each checked group")
    ap.add_argument("--runs", metavar="FILE", help="write each measured pass and its four estimates")
    args = ap.parse_args(argv)
    rows = first_steps.summary()
    found = trials(rows, first_steps.Calibration(rows))
    checks = checked(rows, found)
    counts = estimates(rows, checks)
    totals = sum(counts.values(), collections.Counter())
    print(f"Of {totals['estimates']:,} estimated first tokens in the summary, {totals['any_round']:,} have a matching group that passes "
          f"in at least one round ({totals['run']:,} with one run held out, {totals['kind']:,} with its kind held out, "
          f"{totals['file']:,} with its file on that device held out, and {totals['device']:,} with its device held out).")
    print()
    count_fields = ("estimates", "any_round", *ROUNDS)
    write(sys.stdout, ("stage", "platform", *count_fields),
          ((*key, *(count[k] for k in count_fields)) for key, count in sorted(counts.items())))
    print()
    heading = ("round", *GROUP, *SCORES)
    grouped = [(name, *key, *score) for (name, key), score in checks.items()]
    write(sys.stdout, heading, grouped)
    if args.tsv:
        with open(args.tsv, "w", newline="", encoding="utf-8") as fh:
            write(fh, heading, grouped)
    if args.runs:
        names = ("csv_row", "source", "source_record", "timestamp", "launch_pass", "device", "runtime", "model_file", "engine_version")
        with open(args.runs, "w", newline="", encoding="utf-8") as fh:
            write(fh, (*names, *GROUP[1:], "measured_ms",
                       *(f"{name}_{field}" for name in ROUNDS for field in ("stage", "estimate_ms", "least_ms", "most_ms"))), run_rows(found))
    below = [(line, name, got) for line, _, results in found for name, got in results.items() if got.below]
    print(f"\nThe lower end exceeded the measured first token in {len(below):,} of {len(found) * len(ROUNDS):,} comparisons "
          f"of {len(found):,} measured runs.")
    for line, name, got in below:
        print(f"  device-runs.csv row {line}, {name} held out, {got.least} ms lower end, {got.truth} ms measured")
    return int(bool(below))


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Make methodology/first-steps.tsv again from the timings in results/.

Use the engine version and devices named by the table. Give each model one vote from the middle of its passes.
For the first GPU pass, also read the start-up timing from each launch's log.
The reply column reads the part considered timed by prompt_clock._inside. The other column reads the whole step.
The lowest and highest values are the ends of the models' middle values.
"""
import argparse
import collections
import contextlib
import csv
import datetime
from decimal import Decimal, InvalidOperation
import os
import re
import statistics
import sys

import cpu_weights
import new_records
from build_summary import _log_first_steps, file_records, iter_device_records, platform_of, raw_log_of, record_arm, session_rejected_of, two_forms_of
import prompt_clock
from bench_common import DEVICE_DISPLAY, atomic_write, in_cells
from render_leaderboard import pass_state

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY = os.path.join(ROOT, "results", "summary", "device-runs.csv")
RAW = os.path.join(ROOT, "results", "raw")
TABLE = os.path.join(ROOT, "methodology", "first-steps.tsv")
KIND = ("device", "processor", "pass", "task")
SIZES = ("whole", "whole_lowest", "whole_highest", "in_reply", "in_reply_lowest", "in_reply_highest")
FIELDS = (*KIND, "unit", *SIZES, "models", "measured on")
PHONE = "Galaxy S26"
LAPTOP = "Stealth 16 AI+ B3WI (Core Ultra 9 386H / RTX 5080 Laptop)"
LONG = "long-context-1024-gen256"
NATIVE = "native-benchmark-1024x256"


def summary(path=SUMMARY, numbers=None):
    """The summary, one dictionary for each pass."""
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if numbers is not None:
        numbers.update((id(row), n) for n, row in enumerate(rows, 2))
    return in_cells(rows)


def pass_kind(row):
    """First or later in the process, with a separate kind for a new engine."""
    if pass_state(row) == prompt_clock.NEW_ENGINE:
        return "new engine"
    return {"True": "first", "False": "later"}.get(row.get("cold_run"), "")


def kind(line):
    return tuple(line[field] for field in KIND)


def bound_only(line):
    """The lines that describe a limit taken from another clock."""
    return line["device"].startswith(("iPhone", "Mac "))


def source_matches(line, row, before=None):
    """Which timed passes the line is based on, including the sources of a general line."""
    device, place, state, task = kind(line)
    name = DEVICE_DISPLAY.get(row.get("device"), row.get("device") or "")
    phone = row.get("platform") == "android" and name.split(" (")[0] == PHONE
    laptop = row.get("platform") == "windows" and name == LAPTOP
    if place != prompt_clock.processor(row) or state != (before or pass_kind(row)):
        return False
    if device:
        return (phone if device == PHONE else name == device) and row.get("task") == task
    if place == "integrated GPU":
        return laptop and (not task or row.get("task") == task)
    if place == "GPU" and not task:
        return (phone or laptop) and prompt_clock._is_forced(row)
    return phone and row.get("task") == (task or LONG)


def middle_by_model(samples):
    """The middle, lowest and highest of the models' own middle values."""
    models = collections.defaultdict(list)
    for model, value in samples:
        if value is not None:
            models[model].append(value)
    middles = [statistics.median(values) for values in models.values()]
    return (statistics.median(middles), min(middles), max(middles)) if middles else (None,) * 3


def version(line):
    """The release named by the source of a table line."""
    return re.search(r"\bv(\d+\.\d+\.\d+)\b", line["measured on"])[1]


def first_gpu(line):
    return line["processor"] in ("GPU", "integrated GPU") and line["pass"] == "first"


def launch_log(row, raw):
    """Find the log named by this summary row's original record."""
    source = row.get("source") or ""
    if not source.startswith("results/raw/"):
        return None, {}
    path = os.path.join(raw, source.removeprefix("results/raw/"))
    if not os.path.isfile(path):
        return None, {}
    records = file_records(path)
    record = records.get(row.get("source_record") or "", {})
    return raw_log_of(path, record), record.get("conditions") or {}


def launches_without_rows(rows, raw):
    """The record beside a LiteRT-LM log can identify a launch absent from the summary."""
    seen = {(row.get("source"), row.get("source_record") or "") for row in rows}
    forms = {}
    for path, record, key in iter_device_records([raw], with_source_key=True, exclude_comparisons=True,
                                                  accept=lambda p: os.path.basename(p).startswith("litert-lm")):
        source = "results/raw/" + os.path.relpath(path, raw)
        if (source, key) in seen:
            continue
        model, metrics = record.get("model") or {}, record.get("metrics") or {}
        row = {"source": source, "source_record": key, "platform": platform_of(record), "runtime": record_arm(record) or "",
               "device": (record.get("device") or {}).get("modelIdentifier"), "task": record.get("task"), "timestamp": record.get("timestamp") or "",
               "engine_version": record.get("engineVersion") or "", "model_id": model.get("id"), "model_file": model.get("file"),
               "cold_run": str(metrics.get("coldRun")), "decode_tps": metrics.get("decodeTokensPerSecond")}
        if prompt_clock.is_litert(row) and prompt_clock.processor(row) in ("GPU", "integrated GPU"):
            row["beside"], row["session_rejected"] = two_forms_of(path, record, forms, raw_dirs=[raw]), session_rejected_of(path, forms)
            yield row


def first_gpu_runs(rows, raw):
    """One first pass per launch. Each pass names the summary rows of its launch."""
    launches = collections.defaultdict(list)
    for row in rows:
        path, conditions = launch_log(row, raw) if raw else (None, {})
        key = (row["source"], row.get("launch_index") or row.get("source_record")) if row.get("source") else id(row)
        if path:
            key = os.path.realpath(path)
        launches[key].append((row, path, conditions))
    for group in launches.values():
        firsts = [row for row, _, _ in group if pass_kind(row) == "first"]
        origins = {id(row) for row, _, _ in group}
        if first := next((row for row in firsts if prompt_clock._number(row.get("first_step_ms")) is not None), None):
            yield first, origins
            continue
        row, path, conditions = group[0]
        if not path:
            continue
        steps = _log_first_steps(path)
        # A later pass may have been timed by itself. A shared log or a recorded warm-up identifies the first pass.
        measured = (conditions.get("nativeBenchmark") or {}).get("measuredIteration") or 0
        if not steps or (not firsts and len(steps) < 2 and measured < 2):
            continue
        rate = (conditions.get("warmupIteration") or {}).get("decodeTokensPerSecond")
        yield {**(firsts[0] if firsts else row), "first_step_ms": steps[0].get("firstStepMS"),
               "first_step_in_reply_ms": steps[0].get("firstStepInReplyMS"),
               "decode_tps": firsts[0].get("decode_tps") if firsts else rate,
               "first_step_log": "results/raw/" + os.path.relpath(path, raw)}, origins


def model_file(row):
    return row.get("model_file") or row["model_id"]


def prompt_graphs(runs):
    """Files with a step below 1 ms every time for this kind of pass."""
    files = collections.defaultdict(list)
    for row in runs:
        files[model_file(row)].append(row)
    return {name: rows for name, rows in files.items() if all(float(row["first_step_ms"]) < 1 for row in rows)}


def measured_on(line, runs, raw):
    """The number of timed passes, their sources and the release."""
    logs = sum(bool(r.get("first_step_log")) for r in runs)
    source = f"{len(runs) - logs} from the summary and {logs} from start-up logs" if first_gpu(line) and raw else "summary only"
    devices = {DEVICE_DISPLAY.get(row["device"], row["device"]) for row in runs}
    tasks = ""
    if not line["task"]:
        tasks = {"CPU": " of the 1K text", "GPU": " of a fixed length"}.get(line["processor"], "")
    return f"{len(runs)} timed runs ({source}){tasks} on {', '.join(sorted(devices))}, v{version(line)}"


def utc_day(stamp):
    """Whole seconds suffice for the UTC day, even on Python 3.9."""
    match = isinstance(stamp, str) and re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?(Z|[+-][0-9]{2}:[0-5][0-9])", stamp)
    if not match:
        raise ValueError
    at = datetime.datetime.fromisoformat(match[1] + match[2].replace("Z", "+00:00"))
    return at.astimezone(datetime.timezone.utc).date()


class Calibration:
    """The measured samples of every line, ready to recount with some passes held out."""

    def __init__(self, rows, lines=None, raw=None):
        self.lines = list(prompt_clock.first_steps() if lines is None else lines)
        self.raw = raw
        self.samples = collections.defaultdict(list)
        rows = list(rows)
        timed = [(line, version(line)) for line in self.lines if not bound_only(line)]
        first = collections.defaultdict(list)
        for row in rows:
            if not prompt_clock.is_litert(row) or cpu_weights.excluded(row):
                continue
            release = (row.get("engine_version") or "").removeprefix("v")
            for line, wanted in timed:
                if release != wanted:
                    continue
                is_first = first_gpu(line)
                if source_matches(line, row, "first" if is_first else None):
                    if is_first:
                        first[kind(line)].append(row)
                    else:
                        self._add(line, row, {id(row)})
        gpu_first = [(line, wanted) for line, wanted in timed if first_gpu(line)]
        if raw and gpu_first:
            for row in in_cells(launches_without_rows(rows, raw)):
                for line, wanted in gpu_first:
                    if row["engine_version"].removeprefix("v") == wanted and source_matches(line, row, "first"):
                        first[kind(line)].append(row)
        for line, _ in timed:
            for row, origins in first_gpu_runs(first.get(kind(line), ()), raw):
                self._add(line, row, origins)

        self.ids = {key: set().union(*(sample[0] for sample in samples)) for key, samples in self.samples.items()}
        self.full = {kind(line): self._count(line, self.samples[kind(line)]) for line in self.lines}

    def _add(self, line, row, origins):
        whole = prompt_clock._number(row.get("first_step_ms"))
        model = row.get("model_id")
        rate = prompt_clock._number(row.get("decode_tps"))
        if whole is None or whole < 0 or not model or (line["unit"] == "steps" and not rate):
            return
        reply = prompt_clock._inside(row)
        scale = rate / 1e3 if line["unit"] == "steps" else 1
        self.samples[kind(line)].append((origins, row, model, whole * scale, None if reply is None else reply * scale))

    def _count(self, line, samples):
        """A line, its contributing passes and the files that give a token in the prompt."""
        if bound_only(line):
            return dict(line), (), {}
        graphs = prompt_graphs(row for _, row, _, _, _ in samples)
        samples = [sample for sample in samples if model_file(sample[1]) not in graphs]
        if not samples:
            return None, (), graphs
        whole = middle_by_model((model, value) for _, _, model, value, _ in samples)
        reply = middle_by_model((model, value) for _, _, model, _, value in samples)
        digits = 0 if line["unit"] == "ms" else 2
        sizes = {field: "" if value is None else f"{value:.{digits}f}" for field, value in zip(SIZES, whole + reply)}
        runs = [row for _, row, _, _, _ in samples]
        return {**line, **sizes, "models": str(len({model for _, _, model, _, _ in samples})),
                "measured on": measured_on(line, runs, self.raw)}, runs, graphs

    def moved_since(self, line, today=None):
        """The first day from which on the runs so far give another value than the ones written down for the line, for the field that has done so the longest."""
        today = today or datetime.datetime.now(datetime.timezone.utc).date()
        full, runs, _ = self.full[kind(line)]
        away = differences(line, full, self.raw)[1]
        missing = sorted(field for field in away if not full or not full[field])
        if missing:
            print(f"{kind_text(line)}: the runs no longer give {', '.join(missing)}")
            return None
        counted = {id(r) for r in runs}
        dated, since, bad = [], "", False
        for sample in self.samples[kind(line)]:
            row = sample[1]
            if id(row) not in counted or (sample[-1] is None and not away.intersection(SIZES[:3])):
                continue
            stamp = row.get("timestamp")
            try:
                day = utc_day(stamp)
                if day > today:
                    raise ValueError
            except (ValueError, OverflowError):
                print(f"{kind_text(line)}: missing, invalid or future date {stamp!r} in "
                      f"{row.get('source') or model_file(row)} {row.get('source_record') or ''}")
                bad = True
                continue
            dated.append((day.isoformat(), sample))
        if bad:
            return None
        for day in sorted({d for d, _ in dated}, reverse=True):
            new = self._count(line, [s for d, s in dated if d <= day])[0]
            away &= {field for field in differences(line, new, self.raw)[1] if new[field]} if new else set()
            if not away:
                break
            since = day
        return since or None

    def recount_with_graphs(self, without=()):
        """(Stored line, new line, its passes, files timed with the prompt) for each kind."""
        hidden = {id(row) for row in without}
        for line in self.lines:
            key = kind(line)
            if hidden.isdisjoint(self.ids.get(key, ())):
                counted = self.full[key]
            else:
                counted = self._count(line, [sample for sample in self.samples[key] if hidden.isdisjoint(sample[0])])
            yield line, *counted

    def recount(self, without=()):
        """(Stored line, new line, its passes) for each kind."""
        for line, new, runs, _ in self.recount_with_graphs(without):
            yield line, new, runs

    def table(self, without=()):
        return [dict(new) for _, new, _ in self.recount(without) if new is not None]


def table(rows, without=(), raw=None):
    """The calibration lines. Pass the original row objects in without to hold them out, and raw to read start-up logs."""
    return Calibration(rows, raw=raw if raw and os.path.isdir(raw) else None).table(without)


def kind_text(line):
    device, place, before, task = kind(line)
    when = "pass on a new engine" if before == "new engine" else f"{before} pass"
    return f"{device or 'Any device'}, {place}, {when}, {task or 'any task'}"


# The six step values, models and runs, as stored and as counted now.
DIFFERENCES = {
    (PHONE, "GPU", "first", NATIVE): (
        "210 188 246 205 179 245 5 33", "238 188 283 235 179 279 16 102",
        "The stress runs used four prompt lengths. Today's count uses this length and includes the lab and later campaigns."),
    (PHONE, "GPU", "first", LONG): (
        "257 194 341 223 172 329 15 105", "251 194 362 223 172 307 15 131",
        "The first 105 passes come from December 19 to 23. Today's count also covers later text sessions."),
    (PHONE, "GPU", "first", "short-chat"): (
        "249 208 309 217 205 306 7 78", "248 208 304 217 204 300 7 129",
        "The first 78 passes come from December 19 to 23. Today's count also covers later chat sessions."),
    ("", "CPU", "first", ""): (
        "1.37 1.08 9.74 1.21 0.91 9.66 14 112", "1.31 1.08 10.46 1.22 0.86 10.39 13 125",
        "The early 112 passes give a reply low of 0.87. Today's count also covers later 1K text sessions, and leaves out one that does not count."),
    ("", "CPU", "first", "short-chat"): (
        "3.48 1.33 23.17 3.46 1.10 22.98 7 54", "3.05 1.67 23.17 3.03 1.48 22.98 7 74",
        "The first 54 passes come from December 20 to 24. Today's count also covers later chat sessions."),
    ("", "CPU", "later", ""): (
        "1.11 0.98 1.46 0.97 0.89 1.15 14 112", "1.10 0.98 1.48 0.99 0.89 1.17 13 125",
        "The first 112 passes come from December 20 to 24. Today's count also covers later text sessions, and leaves out one that does not count."),
    ("", "GPU", "later", ""): (
        "1.83 1.16 3.14 1.37 0.92 2.39 12 171", "1.55 0.98 2.66 1.33 0.79 2.38 16 355",
        "Today's count includes the lab phone and more fixed-length passes on the phone and laptop."),
    ("", "GPU", "later", LONG): (
        "1.64 1.26 13.16 1.07 0.96 1.42 15 111", "1.64 1.26 12.26 1.09 0.67 1.42 15 131",
        "The early 111 passes give a reply low of 0.67. Today's count also covers later 1K text sessions."),
    ("", "integrated GPU", "later", ""): (
        "1.16 1.08 1.58 1.15 1.07 1.47 5 174", "1.13 1.08 1.46 1.11 1.07 1.37 5 234",
        "Today's count includes the laptop's later two-pass sessions."),
}
SUMMARY_ONLY = {(PHONE, "GPU", "first", NATIVE): (
    "125 38 212 119 35 204 2 10", "The summary has first passes from the two stress sessions and the lab phone.")}


def damaged_number():
    """Check timed and hand-entered numbers before the recount loses the source lines."""
    with open(TABLE, newline="", encoding="utf-8") as fh:
        data = csv.reader(fh, delimiter="\t", strict=True)
        header = None
        try:
            for fields in data:
                if not fields or fields[0].startswith("#"):
                    continue
                if header is None:
                    header = fields
                    continue
                line = dict(zip(header, fields))
                where = f"methodology/first-steps.tsv line {data.line_num}"
                if len(fields) != len(header):
                    return f"{where}: wrong number of columns"
                for key in (*SIZES, "models", "measured on"):
                    value = line[key]
                    if key == "measured on":
                        if bound_only(line):
                            continue
                        value = value.partition(" ")[0]
                    if key in ("models", "measured on"):
                        if not value.isdecimal():
                            return f"{where}: invalid {key} {value!r}"
                    elif value or key == "whole":
                        if not Decimal(value).is_finite():
                            raise InvalidOperation
        except InvalidOperation:
            return f"{where}: invalid {key} {value!r}"
        except csv.Error as error:
            return f"methodology/first-steps.tsv line {data.line_num}: {error}"


def figures(line):
    if line is None:
        return ("",) * (len(SIZES) + 2)
    return (*(line[key] for key in (*SIZES, "models")), line["measured on"].split()[0])


def close(counted, expected):
    return counted == expected or bool(counted and expected and abs(Decimal(counted) - Decimal(expected)) <= abs(Decimal(expected)) / 10)


def differences(old, new, raw):
    """(The changed fields in words, the fields whose value lies more than a tenth away both from the stored one and from the one written down for it, whether a
    count has fallen by more than a tenth, and why the values differ). The counts grow with the records."""
    stored, counted = figures(old), figures(new)
    expected = DIFFERENCES.get(kind(old))
    if expected:
        was, want, reason = expected
        if not raw and kind(old) in SUMMARY_ONLY:
            want, reason = SUMMARY_ONLY[kind(old)]
        was, want = was.split(), want.split()
    else:
        was, want, reason = stored, stored, ""
    words, moved, fallen = [], set(), False
    for field, a, b, x, y in zip((*SIZES, "models", "runs"), stored, counted, was, want):
        if Decimal(a or "0") != Decimal(x or "0"):
            y = a
        if field in ("models", "runs"):
            known = 10 * int(b or 0) >= 9 * int(y or 0)
            fallen |= not known
        else:
            known = close(b, y) or close(b, a)
            moved |= set() if known else {field}
        if a != b or not known:
            expected_value = f" (expected {y or 'blank'})" if not known else ""
            words.append(f"  {field}: {a or 'blank'} -> {b or 'blank'}{expected_value}")
    return words, moved, fallen, reason


def check_line(old, new, raw):
    """Print each difference. True when one of them is not known."""
    words, moved, fallen, reason = differences(old, new, raw)
    if words:
        status = "Changed" if moved or fallen else "Known difference"
        print(f"{kind_text(old)}. {status}. {new['measured on'] if new else 'No timed runs'}")
        if reason:
            print(f"  {reason}")
        print("\n".join(words))
    return bool(moved) or fallen


def show_run(row, numbers):
    if log := row.get("first_step_log"):
        print(f"  {log} (first pass)")
    else:
        print(f"  device-runs.csv row {numbers[id(row)]}\t" + "\t".join(row.get(k, "") for k in ("source", "source_record", "timestamp", "launch_pass")))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="show the differences and check them against the known ones")
    mode.add_argument("--write", action="store_true", help="write methodology/first-steps.tsv")
    mode.add_argument("--runs", action="store_true", help="show the summary rows and logs behind each line")
    args = ap.parse_args(argv)
    if args.check and (problem := damaged_number()):
        print(problem, file=sys.stderr)
        return 1
    raw = RAW if os.path.isdir(RAW) else None
    if not raw:
        print("No results/raw folder. First GPU passes are counted from the summary only.", file=sys.stderr)
    numbers = {}
    rows = summary(numbers=numbers if args.runs else None)
    count = Calibration(rows, raw=raw)
    recounted = list(count.recount_with_graphs())
    if not (args.check or args.runs):
        with open(TABLE, encoding="utf-8") as fh:
            head = [line for line in fh if line.startswith("#")]
        output = atomic_write(TABLE, encoding="utf-8", newline="") if args.write else contextlib.nullcontext(sys.stdout)
        with output as fh:
            fh.writelines(head)
            writer = csv.DictWriter(fh, FIELDS, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(new for _, new, _, _ in recounted if new is not None)
    today = datetime.datetime.now(datetime.timezone.utc).date()
    changed, moved = False, []
    notes = sys.stdout if args.check or args.runs else sys.stderr
    for old, new, runs, graphs in recounted:
        if bound_only(old):
            print(f"{kind_text(old)}. {old['measured on']}", file=notes)
        elif args.runs:
            print(f"{kind_text(old)}. {new['measured on'] if new else 'No timed runs'}")
            for row in runs:
                show_run(row, numbers)
        elif args.check and check_line(old, new, raw):
            _, fields, fallen, _ = differences(old, new, raw)
            changed |= fallen
            if fields:
                since = count.moved_since(old, today)
                if since and (not fallen or (today - datetime.date.fromisoformat(since)).days > new_records.DAYS):
                    moved.append((since, f"methodology/first-steps.tsv: {kind_text(old)}: since {since} the runs give another value than the stored one. "
                                  "Read them with scripts/first_steps.py --runs and write the reason into DIFFERENCES"))
                else:
                    changed = True
        for file, samples in sorted(graphs.items()):
            print(f"{kind_text(old)}. {file}: {len(samples)} runs with the first token in the prompt.", file=notes)
            changed |= args.check
            if args.runs:
                for row in samples:
                    show_run(row, numbers)
    if args.check:
        for words in new_records.overdue(moved, today):
            print(words)
            changed = True
        for missing in sorted(DIFFERENCES.keys() - {kind(line) for line, _, _, _ in recounted}):
            print(f"Missing line: {', '.join(part for part in missing if part)}")
            changed = True
    return int(changed)


if __name__ == "__main__":
    sys.exit(main())

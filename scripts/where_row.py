#!/usr/bin/env python3
"""A row somebody finds slow: where it stands, which records its number comes from, when it is measured next, and the command
that measures it now.

  ./bench where <model> <device> [runtime] [more words] [--all]
  ./bench where Qwen3-0.6B "Galaxy S26" litert-lm-cpu
  ./bench where results/raw/<campaign>/.../<record>.json

The words may name the model, the device, the runtime, CPU or GPU, the task and the file, in any order; every word has to
fit. A row that a list names and nobody has measured yet is found too. For a missing row, the answer names a model the bench
follows or suggests the nearest names. It reads only this checkout, including models/tracked-models.json.
No network, no phone, nothing is measured.

Exit code: 0 = found, 2 = no row, or more rows than can be shown (their names are printed), or a clone without results/summary.
"""
import argparse
import csv
import datetime
import difflib
import functools
import glob
import json
import os
import re
import shlex
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for folder in ("why_slow", "history_page", ""):
    sys.path.insert(0, os.path.join(HERE, folder))
import names  # noqa: E402
import rows as stored_rows  # noqa: E402
import run_flags  # noqa: E402
import standings  # noqa: E402
from bench_common import TEXT_KINDS, text_prompt, drafter_of, get_records, in_cells, left_out_here, left_out_records  # noqa: E402
from cloud_week import settings as cloud_settings  # noqa: E402
from reasons import reason_text  # noqa: E402
from dashboard_plan import cells_key, plan_entries, turn_began  # noqa: E402
from page import speed  # noqa: E402
from records import SPEED_TASK  # noqa: E402
from render_dashboard import arm_of, ctx_key, same_file, withdrawn_words  # noqa: E402
from validate_cells import drafter_pair, parse_exclude_on, parse_line, sampler_of  # noqa: E402
from words import day, plural, task_words  # noqa: E402

WHOLE = 4      # so many rows are told in full
NAMED = 12     # so many are named when more fit
ROW_FILE = "/tmp/row.cells"


class Row:
    """A device, a runtime, a model file, a task and a context size: one number of a table. runs = its rows of the summary (none
    when nobody measured it), lists = where the scheduled lists name it."""

    def __init__(self, platform, device, arm, model_id, file, task, context, shown_device, top1=False, text=False):
        self.platform, self.device, self.arm, self.model_id = platform, device, arm, model_id
        self.file, self.task, self.context = file, task, context
        self.runs, self.lists = [], []
        self.runtime, self.processor, self.variant = names.runtime_of(platform, arm)
        self.top1, self.text = top1, text
        if text:
            self.variant = ", ".join(filter(None, (self.variant, "text prompt")))
        if top1:
            self.variant = ", ".join(filter(None, (self.variant, "top1")))
        self.model = names.model_name(model_id)
        self.shown_device = shown_device
        parts = [self.shown_device, arm, model_id, file, task, f"ctx{context}" if context else "", "sampler=top1" if top1 else "",
                 "native-prompt=text" if text else ""]
        self.name = " ".join(p for p in parts if p)

    def fields(self, keys):
        """What the words are held against: {kind: the names of that kind}"""
        return {"device": [self.shown_device, self.device, *keys.get(self.device, ())], "runtime": [self.arm, self.runtime, self.processor] + (["top1"] if self.top1 else []),
                "model": [self.model, self.model_id, self.file], "task": [self.task, f"ctx{self.context}", self.platform] + (["native-prompt=text"] if self.text else [])}


@functools.lru_cache(maxsize=None)
def tokens(text):
    """The parts of a name that a word can ask for: 'Qwen3-0.6B-Q4_K_M.gguf' -> qwen3, 0.6b, q4, k, m, gguf; '1024x256' is also 1024 and 256."""
    parts = [t for t in re.split(r"[^\w.]+|_", re.sub(r"\.(gguf|litertlm|pte|onnx)\b", r" \1", text.lower())) if t]
    return parts + [n for t in parts if re.fullmatch(r"\d+x\d+", t) for n in t.split("x")]


def date_of(run):
    """The day of a run on this computer's calendar, which is the one the schedule counts its weeks by."""
    return datetime.datetime.fromisoformat(run["timestamp"].replace("Z", "+00:00")).astimezone().date()


def said(date, today):
    return day(date.isoformat()) if date.year != today.year else f"{date:%A} {date.day} {date:%B}"


# ---------------------------------------------------------------- the lists and the schedule

class Lists:
    """The schedule's devices and the lines of the lists they run."""

    def __init__(self, root, at=None):
        self.root, self.read, self.absent = root, {}, set()
        with open(os.path.join(root, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
            self.schedule = json.load(fh)
        self.devices = self.schedule["devices"]
        self.active = {}
        if self.schedule.get("for_now"):
            from dashboard_plan import for_now_until, schedule_at
            self.until = for_now_until(self.schedule["for_now"])
            at = at or datetime.datetime.now()
            if at < self.until:
                current = schedule_at(self.schedule, at)["devices"]
                self.active = {k: current[k] for k in self.schedule["for_now"]["devices"]}
        self.keys = {}
        for key, dev in self.devices.items():
            self.keys.setdefault(dev["identifier"], []).append(key)

    def device_name(self, identifier):
        """The name the schedule gives a device, else the one the tables use; a cloud phone says so."""
        key = next(iter(self.keys.get(identifier, ())), None)
        name = self.devices[key].get("display") if key else stored_rows.device_name(identifier)
        cloud = re.search(r"\(DDP [^)]*\)$", identifier)
        return f"{name} {cloud.group()}" if cloud and cloud.group() not in name else name

    def lines(self, path):
        """[(line number, platform, arm, model id, task, options)] of a cells file, without the lines that no runner takes"""
        if path not in self.read:
            found = []
            with open(os.path.join(self.root, path), encoding="utf-8") as fh:
                for number, raw in enumerate(fh, 1):
                    text = raw.split("#", 1)[0].strip()
                    try:
                        platform, runtime, model_id, task, opts = parse_line(text) if text else (None,) * 5
                    except ValueError:
                        continue
                    if platform and opts.get("manual") != "1":
                        found.append((number, platform, arm_of(platform, runtime, opts), model_id, task, opts))
            self.read[path] = found
        return self.read[path]

    def entries(self, key):
        """The lists a device runs: [{"cells", and what the schedule says about it}]"""
        dev = self.devices[key]
        found = list(plan_entries(dev))
        if key in self.active:
            # Keep the standing lists searchable while a temporary list takes their place.
            active = list(plan_entries(self.active[key]))
            usual, now = ({e["cells"] for e in entries} for entries in (found, active))
            found = [e if e["cells"] in usual else dict(e, temporary=True) for e in active] + [
                dict(e, resumes=True) for e in found if e["cells"] not in now]
        # the job runs the monthly lists of a device whose week is in parts, and leaves the others to a person
        found += [dict(e, every="month", by_hand=not dev.get("parts")) for e in dev.get("monthly") or []]
        if not dev.get("parts") and not dev.get("split"):
            found.insert(0, {"cells": dev.get("cells") or self.schedule["cells"]})
        for name in {e["cells"] for e in found if not os.path.isfile(os.path.join(self.root, e["cells"]))} - self.absent:
            self.absent.add(name)
            print(f"The schedule names the list {name}, and there is no such file: its rows are left out.", file=sys.stderr)
        return [e for e in found if e["cells"] not in self.absent]

    def scheduled(self):
        """Every line that the schedule runs on a device: (device key, entry, line)"""
        for key, dev in self.devices.items():
            platform = {"iphone": "ios", "ddp": "android"}.get(dev["platform"], dev["platform"])
            for entry in self.entries(key):
                for line in self.lines(entry["cells"]):
                    if line[1] == platform:
                        yield key, entry, line

    def others(self, row):
        """[(list, line number)] of the lists that no schedule runs and that name this row"""
        run = {e["cells"] for key in self.devices for e in self.entries(key)}
        found = []
        for path in sorted(glob.glob(os.path.join(self.root, "matrices", "*.cells"))):
            path = os.path.relpath(path, self.root)
            with open(os.path.join(self.root, path), encoding="utf-8") as fh:
                known = path not in run and row.model_id in fh.read()
            found += [(path, line[0]) for line in self.lines(path) if fits(line, row) and not line[5].get("exclude")] if known else []
        # the lists of the tables first; a list of one old comparison says less about today
        return sorted(found, key=lambda f: ("-onchange-" not in f[0], "ddp-weekly" not in f[0], "/dashboard-" not in f[0], f))


def fits(line, row):
    """Does a line of a list name this row?"""
    _, platform, arm, model_id, task, opts = line
    context = ctx_key(opts.get("context-tokens"))
    return ((platform, arm, model_id, task) == (row.platform, row.arm, row.model_id, row.task)
            and (opts.get("sampler") == "top1" and not opts.get("drafter")) == row.top1
            and (opts.get("native-prompt") == "text") == row.text
            and context in ("", row.context) and (not row.runs or same_file(platform, model_id, opts.get("file"), row.runs[0]["model_file"]))
            and (bool(row.runs) or os.path.basename(opts.get("file") or "") == row.file))


def load(root, lists):
    """Every row that was measured or that the schedule names."""
    table = {}
    with open(os.path.join(root, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
        for run in csv.DictReader(fh):
            if not run["timestamp"]:
                continue
            key = (run["platform"], run["device"], run["runtime"], run["model_id"], stored_rows.short_file(run), run["task"],
                   ctx_key(run["context_tokens"]))
            top1 = sampler_of(run) == "top1" and not drafter_of(run["runtime"])
            slot = (*key, top1, text_prompt(run))
            if slot not in table:
                table[slot] = Row(*key, lists.device_name(run["device"]), top1, text_prompt(run))
            table[slot].runs.append(run)
    by_line = {}
    for row in table.values():
        by_line.setdefault((row.device, row.arm, row.model_id, row.task), []).append(row)
    for key, entry, line in lists.scheduled():
        number, platform, arm, model_id, task, opts = line
        device = lists.devices[key]["identifier"]
        same = by_line.setdefault((device, arm, model_id, task), [])
        found = [row for row in same if fits(line, row)]
        if len(found) > 1:      # a line that names no context size or file measures what the newest run had
            found = [max(found, key=lambda row: max((run["timestamp"] for run in row.runs), default=""))]
        if not found:
            found = [Row(platform, device, arm, model_id, os.path.basename(opts.get("file") or ""), task,
                         ctx_key(opts.get("context-tokens")), lists.device_name(device), opts.get("sampler") == "top1" and not opts.get("drafter"),
                         opts.get("native-prompt") == "text")]
            same += found
            table[id(found[0])] = found[0]
        for row in found:
            row.lists.append((key, entry, number, opts))
    for row in table.values():      # the line that holds the row for its own sake first: not the first row of every sitting, not another version
        row.lists.sort(key=lambda x: (x[3].get("anchor") == "1", "beside" in x[3]))
    return list(table.values())


# ---------------------------------------------------------------- from words to rows

def find(args, rows, keys):
    """(the rows that fit every word, "") or ([], what to say instead)"""
    text = " ".join(args)
    source = os.path.relpath(text, ROOT) if os.path.isabs(text) else os.path.normpath(text)
    exact = [r for r in rows if r.name.lower() == text.lower() or any(run["source"] == source for run in r.runs)]
    if exact:
        return exact, ""
    wanted = {word: set(tokens(word)) for word in args if tokens(word)}
    if not wanted:
        return [], "Say at least a model and a device, for example: ./bench where Qwen3-0.6B \"Galaxy S26\""
    fields = {r: r.fields(keys) for r in rows}
    known = {r: {t for texts in kinds.values() for text in texts for t in tokens(text)} for r, kinds in fields.items()}
    hits = [r for r in rows if set().union(*wanted.values()) <= known[r]]
    if hits:
        # a phone at hand and a phone of a cloud can have one name; with "ddp" among the words only the cloud's fits
        return [r for r in hits if "(DDP " not in r.device] or hits, ""
    if text.endswith((".json", ".jsonl")):
        return [], f"results/summary/device-runs.csv holds no record {source}. After a run of your own: python3 scripts/build_summary.py"
    if note := followed(wanted, fields):
        return [], note
    in_one_name = [set(tokens(name)) for name in {name for kinds in fields.values() for texts in kinds.values() for name in texts}]
    strange = [word for word, parts in wanted.items() if not any(parts <= name for name in in_one_name)]
    if strange:
        return [], "\n".join(nearest(word, args, fields) for word in strange)
    for word in reversed(args):
        rest = set().union(*(parts for other, parts in wanted.items() if other != word))
        near = [r for r in rows if rest and rest <= known[r]]
        kind = next(((k, i) for f in fields.values() for k, texts in f.items() for i, t in enumerate(texts)
                     if wanted.get(word, {""}) <= set(tokens(t))), None)
        if near and kind:   # what stands in the place of the word in the rows that fit the others
            there = sorted({texts[kind[1]] for r in near if len(texts := fields[r][kind[0]]) > kind[1]})
            others = " ".join(w for w in args if w != word)
            return [], f"There is no row of {word} for {others}. For {others} there is: {', '.join(there[:12])}" + (" ..." if len(there) > 12 else "")
    return [], f"There is no row that fits all of: {text}. Leave a word out."


def followed(wanted, fields):
    """Recognize a listed model even when the requested device has no row for it."""
    try:
        with open(os.path.join(ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
            models = json.load(fh)["models"]
    except FileNotFoundError:
        return None
    query = set().union(*wanted.values())
    matches = []
    for model in models:
        aliases = [model.get(k, "") for k in ("name", "id", "base", "shown")]
        aliases.extend(f["repo"] for f in model.get("files", []))
        parts = max((query.intersection(tokens(alias)) for alias in aliases), key=len)
        if not parts:
            continue
        rest = query - parts
        devices = {r.device for r, kinds in fields.items() if rest <= {t for k in ("device", "runtime", "task")
                   for name in kinds[k] for t in tokens(name)}}
        if rest and not devices:
            continue
        if any(r.runs and r.device in devices and (r.model_id in aliases or r.model == model["name"]) for r in fields):
            continue
        matches.append(model["name"])
    if matches:
        where = " on this device" if any(query.intersection(tokens(name)) for f in fields.values() for name in f["device"]) else ""
        verb = "is followed but has" if len(matches) == 1 else "are followed but have"
        return f'{", ".join(matches)} {verb} not been measured{where} yet. See `./bench track`.'


def nearest(word, args, fields):
    """What to say about a word that is in no name: the names that look most like it, alone or with the word before it."""
    squeezed = {}
    for kinds in fields.values():
        for kind, texts in kinds.items():
            for text in texts:
                for name in {text, text.split("/")[-1]}:
                    squeezed.setdefault(re.sub(r"[\W_]", "", name.lower()), (kind, name))
    at = args.index(word)
    best = {}
    for tried in {word, " ".join(args[max(at - 1, 0):at + 1])}:
        bare = re.sub(r"[\W_]", "", tried.lower())
        for close in difflib.get_close_matches(bare, list(squeezed), n=4, cutoff=0.6):
            score = difflib.SequenceMatcher(None, bare, close).ratio()
            kind, name = squeezed[close]
            best[name] = max(score, best.get(name, 0))
    close = sorted(best, key=best.get, reverse=True)[:4]
    return f"No name here has \"{word}\" in it." + (f" The nearest names: {', '.join(close)}" if close else
                                                    " `cut -d, -f10 results/summary/device-runs.csv | sort -u` lists the models.")


# ---------------------------------------------------------------- what is said about a row

@functools.lru_cache(maxsize=None)
def session_of(campaign, root):
    """The SESSION.json of a campaign, {} when it has none or this clone leaves the records out."""
    try:
        with open(os.path.join(root, campaign, "SESSION.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


class Page:
    """The tables of the page of `./bench page`, built by its own code; one at a time, for the whole page takes many seconds."""

    def __init__(self, rows, lists):
        self.rows, self.lists, self.tables = rows, lists, {}
        days = [run["timestamp"][:10] for row in rows for run in in_cells(row.runs) if SPEED_TASK.match(row.task)]
        self.last_day = datetime.date.fromisoformat(max(days, default="2000-01-01"))

    def table(self, *key):
        """(platform, device, processor, task) -> (its lines, its rows)"""
        if key not in self.tables:
            runs = [{**run, "_record": run["source"], "_build": "", "_sha256": "", "_unit": ""} for row in self.rows
                    if (row.platform, row.device, row.processor, row.task) == key for run in in_cells(row.runs, all_sessions=True)]
            rejected = {run["campaign"] for run in runs if run.get("session_rejected")}       # a clone without the records has only this
            rejected |= {name for name in {run["campaign"] for run in runs} if not session_of(name, self.lists.root).get("admitted", True)}
            withdrawn = {name: why for name in rejected if (why := withdrawn_words(session_of(name, self.lists.root)))}
            for run in runs:
                if run["campaign"] in withdrawn:
                    run["_withdrawn"] = withdrawn[run["campaign"]]
                    flags = run_flags.row_flags(run)
                    if run_flags.WITHDRAWN not in flags:
                        run["run_flags"] = ",".join([run_flags.WITHDRAWN, *flags])
            lines = standings.build_lines(types.SimpleNamespace(rows=runs, rejected=rejected, withdrawn=withdrawn))
            standings.mark_standing(lines)
            since = (self.last_day - datetime.timedelta(days=standings.WEEK)).isoformat()
            last = {run["campaign"] for run in runs if run["timestamp"] >= since}
            self.tables[key] = lines, standings.build_rows(lines, last).get(key, []) + standings.build_pairs(lines, last).get(key, [])
        return self.tables[key]

    def device_words(self, device):
        """The device as the page heads its section: the name in its newest session, else the schedule's."""
        planned = [{"device_identifier": dev["identifier"], "device_display": dev.get("display")} for dev in self.lists.devices.values()]
        sittings = sorted({run["campaign"] for row in self.rows if row.device == device for run in row.runs}, reverse=True)
        newest = next((s for s in (session_of(name, self.lists.root) for name in sittings)
                       if s.get("device_identifier") == device and (s.get("device_name") or s.get("device_display"))), {})
        name, note = names.device_name(device, [*planned, newest])
        return f"{name} ({note})" if note else name

    def place(self, row):
        """What the page says about a row: None when no session of it counts, else its line, the row of the table that it belongs
        to, whether the table shows it, whether it is folded away as old, the words of the table and of the device."""
        lines, table = self.table(row.platform, row.device, row.processor, row.task)
        mine = {(run["source"], run["timestamp"]) for run in row.runs}
        line = next((x for x in lines if any((run["source"], run["timestamp"]) in mine for p in x["every"] for run in p["rows"])), None)
        if not line:
            return None
        shown = next(r for r in table if any(x["every"] is line["every"] for x in (*r["cells"].values(), *r["older"])))
        newest = max(datetime.date.fromisoformat(x["current"]["captured"]) for x in shown["cells"].values())
        if drafter_of(row.arm):     # as in the table: of the last pair that is whole, not of this half's newest run
            pairs = [pair for halves in standings.pair_cells(shown).values() for _, *pair in standings.judge.drafter_pairs(halves)]
            line = next((dict(line, current=p) for pair in pairs for p in pair if p and p["line"]["every"] is line["every"]), line)
        return types.SimpleNamespace(
            line=line, row=shown, inside=any(x["every"] is line["every"] for x in shown["cells"].values()), old=(self.last_day - newest).days > 7 * standings.STALE_WEEKS,
            heading=task_words(row.task, table)[0], device=self.device_words(row.device))


def its_records(source, *more):
    """The path of the first record, what else there is to say of them, and the command that gets them when this clone leaves them out."""
    absent = [f"This clone leaves them out: {get_records([source])}"] if left_out_records(ROOT, source) else []
    return "\n".join([source, *(x for x in more if x), *absent])


def printed(point, metric, what):
    """A speed as the page prints it, "" without one: '425 tok/s prompt', with the range where it is an estimate."""
    value, span = standings.printed(point, metric)
    large, _, small = speed(point, metric, value, span).partition("<small>") if value else ("", "", "")
    return large and f"{large} tok/s {what}" + (f" ({small[:-len('</small>')]})" if small else "")


def number_lines(row, place, today):
    """The number and the records behind it."""
    if not row.runs:
        return [("Number", "nobody has measured this row yet")]
    if not SPEED_TASK.match(row.task):
        last = max(row.runs, key=lambda r: r["timestamp"])
        return [("Number", f"the page has no table for {row.task}; last measured on {said(date_of(last), today)}"),
                ("Records", its_records(last["source"]))]
    if not place:
        return [("Number", f"none that counts: the check before the run failed in every session ({plural(len(row.runs), 'run')})")]
    now = place.line["current"]
    when = f"{said(datetime.date.fromisoformat(now['captured']), today)}, {row.runtime} {names.version_name(now['engine'])}"
    decode, prompt = (printed(now, metric, what) for metric, what in (("decode_tps", "decode"), ("prefill_tps", "prompt")))
    if decode:
        text = f"{decode}{prompt and f', {prompt}'}, from {plural(len(now['runs']), 'run')}: {when}"
    else:
        text = f"none: {standings.why_empty(now, 'decode_tps')}; {when}"
    first = min(now["rows"], key=lambda r: r["timestamp"])["source"]
    files = len({r["source"] for r in now["rows"]})
    kept = [f"and {files - 1} more in the same folder"] if files > 1 else []
    kept += [f"{len(now['runs'])} of its {len(now['rows'])} runs count"] if decode and len(now["runs"]) != len(now["rows"]) else []
    out = [("Number", text), ("Records", its_records(first, "; ".join(kept)))]
    others = [p for p in place.line["every"] if p["sitting"] != now["sitting"]]
    if others:
        first = datetime.date.fromisoformat(min(p["captured"] for p in others))
        out.append(("Others", f"{plural(len({p['sitting'] for p in others}), 'other session')} since {said(first, today)}"))
    return out


def page_line(row, place):
    if not row.runs:
        return "nowhere: a page shows measured rows only"
    if not SPEED_TASK.match(row.task):
        return f"nowhere: the page has no table for {row.task}"
    if not place:
        return "nowhere: no session of it counts"
    column, label = place.line["runtime"], f"{place.row['model']} {place.row['label']}".strip()
    helper = drafter_of(row.arm) or row.task in TEXT_KINDS
    old = f", under \"last measured more than {standings.STALE_WEEKS} weeks before the last run\"" if place.old and not helper else ""
    text = f"`./bench page` writes it. Section \"{place.device}\", part \"{row.processor}\", table \"{place.heading}\"{old}, line \"{label}\""
    if helper:
        return f'{text}, under "With and without a helper model"'
    if place.inside:
        return f"{text}, column \"{column}\""
    now = place.row["cells"].get(column, {}).get("current")
    return (f"{text}, below the table at \"commands, runs and earlier numbers\", as another model file"
            + (f": the column \"{column}\" shows {now['file'] or now['model_id']}" if now else ""))


def turn(row, key, entry, today, lists):
    """When a list has its next turn on a device, in words."""
    dev = lists.devices[key]
    slots = [s["at"] for s in lists.schedule.get("slots", []) if s.get("only") == key] or \
        [s["at"] for s in lists.schedule.get("slots", []) if not s.get("only")]
    nights = f"The nights start at {' and '.join(sorted(set(slots)))}" + (
        " and put it into this Mac's queue, so it can also run in the day." if dev.get("queue") else ".")
    if entry.get("resumes"):
        return f"in the standing schedule from {lists.until:%d %B %H:%M}. {nights}"
    if entry.get("temporary"):
        return f"on the temporary schedule until {lists.until:%d %B %H:%M}. {nights}"
    if dev.get("own_rounds") is True:
        return "no date here: this device runs rounds of its own (`./bench cloud-week` on it)."
    if dev.get("auto") is False:
        return f"no date: this device is measured by hand only (`./bench dashboard-job {key}` runs its list)."
    if entry.get("by_hand"):
        return "once a month, when a person starts it: `python3 scripts/long_inputs.py` says what is due, with its command."
    if dev["platform"] == "ddp":
        last = max((date_of(r) for r in row.runs), default=None)
        every = f"every {dev['interval_days']} days"
        after = f"from {said(last + datetime.timedelta(days=dev['interval_days']), today)} on, {every}" if last else f"{every}, at the next night"
        return f"{after}, where the switch ddp_weekly is on (ops/autopilot/; a cloud phone is billed). {nights}"
    monday = today - datetime.timedelta(days=today.weekday())
    began = turn_began(entry, monday)
    after = monday + datetime.timedelta(days=7)
    while turn_began(entry, after) != after:
        after += datetime.timedelta(days=7)
    span = "month" if entry.get("every") == "month" else "week"
    files = {cells_key(f, lists.root) for f in (entry["cells"], *(entry.get("rungs") or []), lists.schedule["cells"])}
    for run in sorted(row.runs, key=lambda r: r["timestamp"], reverse=True):
        if date_of(run) < began:
            break
        session = session_of(run["campaign"], lists.root)
        if run.get("session_rejected"):
            continue
        # a clone without the records has no SESSION.json: there the campaign's name has to do for the list
        if session.get("admitted", True) and (cells_key(session["cells"], lists.root) in files if session.get("cells")
                                              else f"-dashboard-v1-{key}-" in run["campaign"]):
            by_name = "" if session or not left_out_records(lists.root, run["source"]) else \
                ", going by the name of that session: this clone leaves out which list it ran"
            return f"in the {span} that begins on {said(after, today)}; this {span} it was measured on {said(date_of(run), today)}{by_name}. {nights}"
    # docs/dashboard-recurring-job-v1.md, "A week that does not hold every run"
    spare = entry in (dev.get("extra_cells") or []) and not entry.get("every_week")
    return (f"this {span}, by {said(after - datetime.timedelta(days=1), today)}"
            + ("; what the nights have no room for is among the first of the next week" if spare else "") + f". {nights}")


def left_out(key, opts):
    """Why a line of a list is not run on a device, None when it is."""
    code = opts.get("exclude") or (parse_exclude_on(opts["exclude-on"]).get(key) if opts.get("exclude-on") else None)
    if code:
        why = reason_text(code, explain=True)
        return f"This list skips the row. {why[:1].upper()}{why[1:]}."


def next_lines(row, today, lists):
    if row.lists:
        # every sitting starts with the same row; the list that holds it for its own sake says more
        own = [x for x in row.lists if x[3].get("anchor") != "1"]
        out = []
        for key, entry, number, opts in [x for x in own if "beside" not in x[3]][:2] or row.lists[:1]:
            when = left_out(key, opts) or turn(row, key, entry, today, lists)
            start = "" if own else "\nEvery sitting on this device starts with this row."
            out.append(("Next", f"{when}{start}\nList: {entry['cells']}, line {number}"))
        return out
    others = lists.others(row)
    key = next(iter(lists.keys.get(row.device, ())), None)
    who = "no date: no schedule runs this row" + ("" if key else ", and none measures this device") + "; a person starts it."
    if not others:
        return [("Next", f"{who} No list runs it.")]
    path, number = others[0]
    if "-onchange-" in path:
        who += " It is due when its model enters the list and when a runtime's version changes."
    if path in cloud_settings.LISTS.values() and row.platform in ("android", "ios"):
        cloud = re.search(r"\(DDP ([^)]*)\)$", row.device)
        if cloud and cloud.group(1) in cloud_settings.DEFAULTS["devices"]:
            who = "with the next week on cloud phones if your settings include this row (docs/cloud-week.md)."
        else:
            who = "no date. The default cloud week does not rent this phone."
    return [("Next", f"{who}\nList: {path}, line {number}" + (f"; {plural(len(others) - 1, 'other list')} too" if len(others) > 1 else ""))]


def now_line(row, lists):
    """The command that measures this one row now."""
    if row.lists:
        key, entry, number, opts = row.lists[0]
        if why := left_out(key, opts):
            return why
        path = entry["cells"]
    else:
        key, entry = next(iter(lists.keys.get(row.device, ())), None), {}
        path, number = next(iter(lists.others(row)), (None, None))
    cloud = re.search(r"\(DDP ([^)]*)\)$", row.device)
    take = f"sed -n {number}p {path} > {ROW_FILE}\n" if path else ""
    if path and drafter_of(row.arm):
        pairs = {n: drafter_pair(*line) for n, *line in lists.lines(path) if line[-1].get("drafter")}
        both = ";".join(f"{n}p" for n, pair in pairs.items() if pair == pairs[number])
        take = f"sed -n '{both}' {path} > {ROW_FILE}\n"
    elif path and any(n == number and (o.get("sampler") or o.get("native-prompt")) and o.get("turns") for n, *_, o in lists.lines(path)):
        # A single launch has no partner to take turns with.
        take = f"sed -n '{number}s/[[:space:]]turns=[^[:space:]]*//p' {path} > {ROW_FILE}\n"
    if row.platform == "windows":
        return take + "windows/README.md has the steps: a Windows row runs over SSH"
    if not path or cloud and row.platform != "android":
        if cloud:
            return "`./bench cloud-week` with this phone in its settings (docs/cloud-week.md; billed)"
        if row.runs and row.platform in ("android", "linux"):
            return f"`./bench profile {shlex.quote(stored_rows.name_of(row.runs[0]))}` runs it again, first without a profiler"
        return "write a line for it into a file of your own (matrices/README.md), then `./bench matrix <file>`"
    dev = lists.devices.get(key) or {}
    env = {} if cloud else dict(dev.get("env") or {})
    if entry.get("extra_catalog"):
        env["BENCH_EXTRA_CATALOG"] = entry["extra_catalog"]
    if row.platform == "android" and not cloud and dev.get("cpu_mask") is not None:
        env["BENCH_CPU_MASK"] = dev["cpu_mask"]
    if row.platform == "ios":
        env["BENCH_UDID"] = "<the phone's id>"
    before = "".join(f"{k}={v if v.startswith('<') else shlex.quote(v) if v else ''} " for k, v in env.items())
    after = f" --ddp {cloud.group(1)} --dry-run\nwithout --dry-run it runs, billed to your Cloud project" if cloud else ""
    return f"{take}{before}./bench matrix {ROW_FILE}{after}"


def mac_profile(row, lists):
    """Newest profile of the model on this Mac. Older profile-only campaigns have no speed rows."""
    guide = "skills/profile-litert-lm-system/SKILL.md"
    if row.runtime != "LiteRT-LM":
        return guide
    campaigns = {os.path.basename(run["campaign"]) for run in row.runs}
    macs = {d["identifier"] for d in lists.devices.values() if d["platform"] == "mac"}
    models = {tuple(tokens(name)) for name in (row.model, row.model_id.split("/")[1] if "/" in row.model_id else row.model_id)}
    for path in sorted(glob.glob(os.path.join(lists.root, "results/raw/*/profiles/PROFILE.md")), reverse=True):
        folder = os.path.dirname(os.path.dirname(path))
        campaign = os.path.basename(folder)
        if not os.path.isfile(path):
            continue
        if campaign not in campaigns:
            match = re.fullmatch(r"\d{4}-\d{2}-\d{2}-(.+)-profile-mac", campaign, re.I)
            if not match or tuple(tokens(match[1])) not in models:
                continue
            device = session_of(folder, lists.root).get("device")
            if device:
                if device != row.device and device not in lists.keys.get(row.device, ()):
                    continue
            elif macs != {row.device}:
                continue
        return os.path.relpath(path, lists.root)
    return guide


def describe(row, page, today, lists):
    head = f"{row.model} on {row.shown_device}, {row.runtime}{f' ({row.variant})' if row.variant else ''}, {row.processor}"
    detail = [row.file or row.model_id, row.task, f"context {int(row.context):,}" if row.context else ""]
    place = page.place(row) if row.runs and SPEED_TASK.match(row.task) else None
    lines = [*number_lines(row, place, today), ("Page", page_line(row, place)), *next_lines(row, today, lists), ("Now", now_line(row, lists))]
    if any(r["decode_tps"] for r in row.runs) and row.platform in ("android", "mac", "linux"):
        why = mac_profile(row, lists) if row.platform == "mac" else f"./bench profile {shlex.quote(stored_rows.name_of(row.runs[0]))}"
        lines.append(("Why slow", why))
    out = [head, "  " + ", ".join(d for d in detail if d), ""]
    for label, text in lines:
        for i, part in enumerate(text.split("\n")):
            out.append(f"  {label if not i else '':<9} {part}")
    return "\n".join(out)


def main(argv=None, today=None):
    parser = argparse.ArgumentParser(prog="bench where", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("words", nargs="+", metavar="word", help="model, device, runtime, task, file; or one record file")
    parser.add_argument("--all", action="store_true", help="tell every row that fits in full")
    args = parser.parse_args(argv)
    now = datetime.datetime.combine(today, datetime.time()) if today else datetime.datetime.now()
    today = now.date()
    absent = left_out_here(os.path.join(ROOT, "results", "summary", "device-runs.csv"), root=ROOT)
    if absent:
        print(f"bench: {absent}", file=sys.stderr)
        return 2
    lists = Lists(ROOT, now)
    every = load(ROOT, lists)
    rows, instead = find(args.words, every, lists.keys)
    if not rows:
        print(instead)
        return 2
    rows.sort(key=lambda r: (not any(x[3].get("anchor") != "1" and not x[3].get("exclude") for x in r.lists),
                             -max((date_of(run).toordinal() for run in r.runs), default=0), r.name))
    live = [r for r in rows if r.lists]
    # Keep the scheduled files of the same task together when the list names more than one.
    tasks = {(r.device, r.arm, r.model_id, r.task, r.context) for r in live}
    shown = rows if args.all or len(rows) <= WHOLE else live if len(tasks) <= WHOLE and len(live) <= NAMED else []
    page = Page(every, lists)
    if shown:
        print("\n\n".join(describe(row, page, today, lists) for row in shown))
    rest = [r for r in rows if r not in shown]
    if rest:
        print(("\n" + f"{plural(len(rest), 'more row')} of these words, which no schedule runs:") if shown else
              f"{len(rows)} rows fit. Add a word, or name one (the ones the schedule runs come first):")
        for row in rest[:NAMED]:
            last = max((date_of(run) for run in row.runs), default=None)
            print(f"  ./bench where {shlex.quote(row.name)}\n      " + (f"last measured on {said(last, today)}" if last else "not measured yet")
                  + (", in a list the schedule runs" if row.lists else ""))
        if len(rest) > NAMED:
            print(f"  ... and {len(rest) - NAMED} more: --all tells every row")
    return 0 if shown else 2


if __name__ == "__main__":
    sys.exit(main())

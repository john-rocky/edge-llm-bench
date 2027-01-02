#!/usr/bin/env python3
"""One stored record, one word: whatever two places of the bench say of the same record has to be the same.

  python3 scripts/test_one_verdict.py            # the check, on the records up to UNTIL
  python3 scripts/test_one_verdict.py --count    # how many kinds of verdict have one deciding place, on how many two places differ; then each kind
  python3 scripts/test_one_verdict.py --show changed     # the records of one kind on which two places differ
  python3 scripts/test_one_verdict.py --write    # writes the first snapshot, then removes resolved records only

scripts/data/one_verdict_cases.md names the kinds of verdict and the function that decides each. A case here asks the surfaces that speak of one
kind (the tables, the week's page and its short text, check-against, the nightly watch, the check after a capture) about the same stored
records, by the functions that write the words there. Two different words are an error.

data/one_verdict_open.tsv holds the records on which two places still differ. That list may only get shorter: one in it that has become equal
is an error; one whose row has left the tables is none, and --write takes it out. data/one_verdict_same.tsv holds a mark for every record of
which all places said the same when the list was written. One of these that differs now is an error, and so is any record that differs in a kind
without open records. A record that is in neither file came with a new list of models or rows and with no change of the words: it is counted
as new and is no error.

The check reads the sittings that data/one_verdict_sittings.txt names, up to the day UNTIL: those that were stored when the open list was
written. A sitting that is stored later, whatever its day, is not asked, so new measurements alone never turn this check red. --now reads all
of them. To take in newer ones: set UNTIL, write the names of results/raw up to that day into the file, and put the records that the check
then names into the list.
Stdlib only, no network.
"""
import argparse
import collections
import contextlib
import csv
import datetime
import functools
import glob
import hashlib
import io
import itertools
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(HERE, "history_page"), HERE]
import answer_check  # noqa: E402
import bench_common  # noqa: E402
import build_summary  # noqa: E402
import cell_gate  # noqa: E402
import changed as change_rule  # noqa: E402
import check_against  # noqa: E402
import compare_screen  # noqa: E402
import compare_starts  # noqa: E402
import coverage_table  # noqa: E402
import digest  # noqa: E402
import exit_codes  # noqa: E402
import history  # noqa: E402
import measured_files
import names  # noqa: E402
import news  # noqa: E402
import page  # noqa: E402
import records  # noqa: E402
import regression_watch  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard  # noqa: E402
import standings  # noqa: E402
import stored_reply  # noqa: E402
from render_leaderboard import SPREAD_FLAG, device_name, fmt, fmt_bw  # noqa: E402

UNTIL = "2026-12-24"
TABLE = os.path.join(HERE, "data", "one_verdict_cases.md")
KINDS = 31
OPEN_FILE = os.path.join(HERE, "data", "one_verdict_open.tsv")
SITTINGS_FILE = os.path.join(HERE, "data", "one_verdict_sittings.txt")
SAME_FILE = os.path.join(HERE, "data", "one_verdict_same.tsv")

OLD_S26, NEW_S26 = "2026-12-14-dashboard-v1-s26-a-android", "2026-12-23-dashboard-v1-s26-a-android"


class Stored:
    """The stored records up to one day, and what the tables and the week's page make of them. Each is made once."""

    def __init__(self, until):
        self.until = until or datetime.date.today().isoformat()
        with open(SITTINGS_FILE, encoding="utf-8") as fh:
            self.sittings = set(fh.read().split()) if until else None       # None: every one
        with open(os.path.join(ROOT, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            self.rows = [r for r in reader if (r["timestamp"] or "")[:10] <= self.until and self.there(r["campaign"])]
            self.header = reader.fieldnames
        self.answers = [p for p in sorted(glob.glob(os.path.join(ROOT, "results", "answer-check", "*", "*.json")))
                        if os.path.basename(os.path.dirname(p)) <= self.until]

    def there(self, sitting):
        """Whether a sitting, by its name or its path, was stored when the open list was written."""
        return self.sittings is None or os.path.basename(sitting) in self.sittings

    @contextlib.contextmanager
    def summary(self):
        """device-runs.csv as it stood, for a program that reads the file."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "device-runs.csv")
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=self.header)
                writer.writeheader()
                writer.writerows(self.rows)
            read = render_leaderboard.load
            with mock.patch.object(render_leaderboard, "load", lambda name: [dict(r) for r in self.rows] if name == "device-runs.csv" else read(name)):
                yield path

    @functools.cached_property
    def week(self):
        """What the week's page and its short text are made of."""
        folder = records.read(os.path.join(ROOT, "results"))
        folder.rows = [r for r in folder.rows if r["timestamp"][:10] <= self.until and self.there(r["campaign"])]
        here = {r["campaign"] for r in folder.rows}
        for name, session in list(folder.sessions.items()):
            if name not in here and (str(session.get("started") or name)[:10] > self.until or not self.there(name)):
                del folder.sessions[name]
        folder.skipped, folder.failed = ([x for x in found if x["sitting"][:10] <= self.until and self.there(x["sitting"])] for found in (folder.skipped, folder.failed))
        return news.compute(folder, None, "")

    @functools.cached_property
    def lines(self):
        """{(platform, device, arm, model id, task): its lines on the week's page}"""
        out = collections.defaultdict(list)
        for line in self.week["lines"]:
            out[line["platform"], line["device"], line["arm"], line["current"]["model_id"], line["task"]].append(line)
        return out

    @functools.cached_property
    def row_of(self):
        """A question can be about one file. Use its row by size where the results page has one.
        A folded copy shares the original line's runs. A newer file of another size can make the front row recent."""
        out = {}
        for rows in self.week["tables"].values():
            for row in rows:
                # The front line may also be a copy with a mark about the file the order reads.
                for shown in (row, *row["fold"]):
                    for line in shown["cells"].values():
                        out[id(line["every"])] = shown
        return out

    @functools.cached_property
    def dashboard(self):
        """The cells of DASHBOARD.md."""
        schedule = os.path.join(ROOT, render_dashboard.DEFAULT_SCHEDULE)
        from gaps import Gaps
        today = datetime.date.fromisoformat(self.until)
        gaps = Gaps(ROOT, today)
        standing = os.path.join(ROOT, render_dashboard.DEFAULT_CELLS)
        with self.summary() as path:
            cells, _ = render_dashboard.build(standing, schedule, render_dashboard.load_schedule(schedule).get("stale_days", 10),
                                              today, summary_csv=path, cells=gaps.cells(standing, self.rows))
        for cell in cells:
            if cell["status"] == "missing":
                cell["reason"] = gaps.cell(cell)
        return cells

    @functools.cached_property
    def leaderboard(self):
        """{(platform, device, runtime with its place, model id): {column: cell}} of LEADERBOARD.md, the tables of several runtimes and those of one."""
        with self.summary():
            text = render_leaderboard.generate()
        out, platform, device, head = {}, "", "", []
        for line in text.splitlines():
            if found := re.match(r"(##|###) (.+)", line):
                platform, device, head = (found[2], "", []) if found[1] == "##" else (platform, found[2], [])
            elif line.startswith("| "):
                cells = [x.strip() for x in line.strip("|").split(" | ")]
                if "artifact" in cells and "warm tok/s" in cells:
                    head = cells
                elif head and len(cells) == len(head) and not cells[0].startswith("---"):
                    row = dict(zip(head, cells))
                    out.setdefault((platform, device, row["runtime"], row["artifact"].strip("`")), row)
        return out

    @functools.cached_property
    def watch(self):
        """What the nightly watch says of every drop: {(device, arm, model id, task, older sitting, newer sitting, number): its verdict}."""
        with self.summary() as path:
            doc = regression_watch.compute(ROOT, path, regression_watch.load_definitions(regression_watch.DEFINITIONS))
        return {(x["device"], x["arm"], x["model_id"], x["task"], x["prev_campaign"], x["campaign"], x["metric"]):
                "not compared" if x["file_changed"] else {"regression": "worse", "unjudged": "not decided"}.get(x["verdict"], "no change")
                for x in regression_watch.drop_points(doc["series"])}

    @functools.lru_cache(maxsize=None)
    def against(self, older, newer):
        """check-against on the folders of two sittings."""
        sets = [check_against.load_set(os.path.join(ROOT, "results", "raw", name), None, side) for name, side in ((older, "theirs"), (newer, "ours"))]
        return check_against.check(*sets, check_against._tolerance(None))

    @functools.cached_property
    def ours(self):
        """The rows that check-against makes of the summary: {(device, runtime, model id, task, sitting, version): [row]}"""
        with self.summary() as path:
            made = check_against.load_set(path, "device-runs", "ours", capped=True)
            check_against.collect_all(made)
        made.roots = [ROOT]
        out = collections.defaultdict(list)
        for row in made.rows:
            r = row.singles[0]["source"]
            out[r["device"], r["runtime"], r["model_id"], r["task"], os.path.basename(r["campaign"]), r["engine_version"]].append(row)
        return out

    def steps(self):
        """(name, line, number, step, check-against's row of the older side, that of the newer one) of every number of the week's page that is
        held against an older version's, where check-against has one row for each side."""
        for line in self.week["lines"]:
            for metric, steps in line["steps"].items():
                for step in steps:
                    sides = [self.ours.get((line["device"], line["arm"], p["model_id"], line["task"], p["sitting"], p["engine"]), ())
                             for p in (step["prev"], step["point"])]
                    if [len(rows) for rows in sides] == [1, 1]:
                        for (row,) in sides:
                            check_against.from_record(row)
                        name = ", ".join((line["device"], line["arm"], line["current"]["model_id"], line["file"], line["task"]))
                        yield f"{name}: {step['point']['sitting']} against {step['prev']['sitting']}", line, metric, step, sides[0][0], sides[1][0]

    def on_leaderboard(self, c):
        """The row of LEADERBOARD.md for a cell of the dashboard, or None."""
        return self.leaderboard.get((c["platform"], device_name(c["device"]), render_leaderboard.with_place(c["platform"], c["arm"]), c["model_id"]))

    def shown(self, c):
        """(the line of the week's page for a cell of the dashboard, "") or (None, why there is no such line)."""
        key = c["platform"], c["device"], c["arm"], c["model_id"], c["task"]
        # A dashboard list can ask for two different files of the same model on the same processor.
        lines = [x for x in self.lines.get(key, ()) if (c["context_tokens"] in ("", x["context"]) or not x["context"])
                 and render_dashboard.same_file(c["platform"], c["model_id"], c["file"], x["current"]["a"]["model_file"])]
        lines = [x for x in lines if run_of(x) == (c["engine"], os.path.basename(c["campaign"]))] or lines
        return (lines[0], "") if len(lines) == 1 else (None, "several rows on the week's page" if lines else "no row on the week's page")

    def cells(self):
        """(name, a cell of the dashboard, the week's line that shows the same number, "" or why there is none) of every measured cell."""
        for c in self.dashboard:
            if c["status"] == "measured":
                line, why = self.shown(c)
                if line and (run_of(line), fmt(line["current"]["decode_tps"])) != ((c["engine"], os.path.basename(c["campaign"])), fmt(c["decode_tps"])):
                    line, why = None, "another run or number on the week's page (case run)" if line["current"]["decode_tps"] else "no number on the week's page (case empty)"
                yield cell_name(c), c, line, why


def run_of(line):
    return line["current"]["engine"], line["current"]["sitting"]


def cell_name(c):
    return ", ".join(filter(None, (c["device_display"], c["arm"], c["model_id"], c["file"], c["task"], c["context_tokens"], os.path.basename(c["campaign"]))))


# ---------------------------------------------------------------- the cases: (record, {surface: its word}) of every record that two places speak of,
# (record, why) of one that is not asked

WORD = {"slower": "worse", "faster": "better", "small": "no change", "same": "no change", "open": "not decided", "unlike": "not compared"}


def changed(s):
    """Did a number change between two versions?"""
    for (device, arm, model_id, task, older, newer, metric), word in s.watch.items():
        for line in (x for (_, *key), found in s.lines.items() if key == [device, arm, model_id, task] for x in found):
            for step in line["steps"].get(metric, ()):
                if (step["prev"]["sitting"], step["point"]["sitting"]) == (older, newer):
                    yield f"{newer} against {older}: {arm}, {model_id}, {task}, {metric}", {"nightly watch": word, "week": WORD[step["verdict"]]}
    for name, key, step in ((", ".join((*key[1:], line["file"], line["context"])), metric, step) for key, found in s.lines.items() for line in found
                            for metric, steps in line["steps"].items() for step in steps if step["verdict"] in news.CALLED):
        rose = step["value"] > step["prev_value"]
        yield (f"{name}, {key}: {step['point']['sitting']} against {step['prev']['sitting']}",
               {"week": WORD[step["verdict"]], "its two numbers": "better" if rose == (standings.BETTER[key] == "higher") else "worse"})


def memory(s):
    """How much memory did a run take, and is that more than before?"""
    for name, _, metric, step, old, new in s.steps():
        field, _ = check_against.pick_memory(old, new)
        if metric == "mem_peak_mb" and field:
            yield name, {"check-against": f"{old.medians[field]:,.0f} to {new.medians[field]:,.0f} MB",
                         "week": f"{step['prev_value']:,.0f} to {step['value']:,.0f} MB"}


def file(s):
    """Did two numbers run the same model file?"""
    seen = set()
    for name, line, _, step, old, new in s.steps():
        if name in seen:        # the same two sides for another number
            continue
        seen.add(name)
        state = check_against.status("file", old, new)
        matches = measured_files.compared(step["prev"], step["point"])[0]
        yield name, {"check-against": {check_against.SAME: "the same", check_against.DIFFERS: "another"}.get(state, "not known"),
                     "week": {True: "the same", False: "another", None: "not known"}[matches]}


def empty(s):
    """Does a cell have a number, and if not, why? Where only launches count that the tables show with a note and the page leaves out, the
    difference is meant (docs/what-the-numbers-mean.md, "Which runs count")."""
    for c in s.dashboard:
        line, why = s.shown(c)
        if any(c.get(k) for k in ("ceiling_fell", "cache_launches", "login_launches")):
            why = "a number with a note, which the week's page leaves out on purpose"
        if why:
            yield cell_name(c), why if c["status"] != "missing" else "measured on neither"
            continue
        said = {"dashboard": c["decode_tps"], "week": news.regression_value(line["current"], "decode_tps")}
        row = s.on_leaderboard(c) if c["task"] == render_leaderboard.HEADLINE_TASK else None
        if row:
            said["leaderboard"] = not row["warm tok/s" if c["regime"] == "warm" else "cold tok/s"].startswith("—")
        if any(said.values()):
            yield cell_name(c), {where: "a number" if value else "none" for where, value in said.items()}
        else:
            yield cell_name(c), {"dashboard": render_dashboard.grid_text(c).removeprefix("— (").removesuffix(")"), "week": standings.why_empty(line["current"], "decode_tps")}


def number(cell):
    """The number of a cell of LEADERBOARD.md, without its notes and the mark of a build that has no release number."""
    return cell.split(" ")[0].rstrip("*")


def bandwidth(s):
    """The share of the memory bandwidth that a number uses."""
    for c in s.dashboard:
        if c["task"] != render_leaderboard.HEADLINE_TASK or c["status"] != "measured":
            continue
        row = s.on_leaderboard(c)
        if not row or "bw util" not in row:
            yield cell_name(c), "no such row or column in LEADERBOARD.md"
        elif not row["captured"].startswith(c["captured"]) or fmt(c["decode_tps"]) not in (number(row["warm tok/s"]), number(row["cold tok/s"])):
            yield cell_name(c), "another run or number in LEADERBOARD.md (case run)"
        else:
            yield cell_name(c), {"dashboard": fmt_bw(render_dashboard.bw_of(c)), "leaderboard": row["bw util"]}


def gate(reply):
    """Does the check after a capture call this reply a loop?"""
    record = {"timestamp": "", "outputSample": reply, "metrics": {"decodeTokensPerSecond": 1.0, "coldRun": True}}
    with mock.patch.object(cell_gate, "load_records", lambda *_: [record]), mock.patch.object(sys, "argv", ["cell_gate.py", "--runs", "1", "-"]), \
            contextlib.redirect_stdout(io.StringIO()) as said:
        cell_gate.main()
    return "goes round in circles" if said.getvalue().startswith("DEGENERATE") else "does not"


def loop(s):
    """Does a reply go round in circles?"""
    seen = set()
    for path, record, key in build_summary.iter_device_records(with_source_key=True):
        sitting = os.path.relpath(path, os.path.join(ROOT, "results", "raw")).split(os.sep)[0]
        if (record.get("timestamp") or "")[:10] > s.until or not s.there(sitting) or not str(record.get("task")).startswith(stored_reply.TASKS):
            continue
        _, reply, _ = stored_reply.stored(path, record)
        if reply and reply not in seen:
            seen.add(reply)
            yield f"{os.path.relpath(path, ROOT)} {key}".strip(), {"tables": "goes round in circles" if stored_reply.repeats(reply) else "does not", "check after a capture": gate(reply)}


def answers(s):
    """Can a model file be used, by its answers to the four short questions?"""
    for path in s.answers:
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        got = record.get("answers") or []
        if record.get("error") or [x.get("question") for x in got] != [q for q, _ in answer_check.QUESTIONS]:
            continue
        mine = {x["question"]: x for x in compare_starts.judged_answers(
            [(x.get("text") or "", answer_check.was_cut(record, x, want)) for x, (_, want) in zip(got, answer_check.QUESTIONS)])}
        yield os.path.relpath(path, ROOT), {"model list": "can be used" if answer_check.usable(record) else "cannot",
                                            "compare on Linux": "cannot" if compare_starts.wrong_answer(mine, {}) else "can be used"}


def old(s):
    """Is a number an old one?"""
    for name, c, line, why in s.cells():
        row = s.row_of.get(id(line["every"])) if line else None
        yield name, {"dashboard": "old" if c["stale"] else "not old", "week": "old" if page.stale(row, s.week) else "not old"} if row else why or "in no table of the week's page"


def apart(s):
    """Do the runs behind a number lie far apart?"""
    for name, c, line, why in s.cells():
        yield name, why or {"dashboard": "far apart" if c["spread_pct"] is not None and c["spread_pct"] > SPREAD_FLAG else "close",
                     "week": "far apart" if page.runs_apart(line["current"], "decode_tps") else "close"}


def busy(s):
    """Did other programs run beside a number?"""
    for name, c, line, why in s.cells():
        yield name, why or {"dashboard": "busy" if "other programs" in c["state_mark"] else "quiet", "week": "busy" if standings.load_beside(line["current"]) else "quiet"}


# how the last line of a command begins, and the exit code that belongs to it
LAST_LINES = (("Nothing new differs|no changed cell|All checks passed|Everything was measured", exit_codes.DONE),
              ("Something differs", exit_codes.TROUBLE), ("Some rows of theirs were not compared|Not all checks passed", exit_codes.NO_ANSWER),
              ("Nothing to compare|No number agrees", exit_codes.OPEN), (r"\d+ changed cells?$", exit_codes.CHANGED))


def ended(s):
    """Does the exit code of a command say what its last line says?"""
    def one(code, line):
        return {"exit code": exit_codes.MEANS[code], "last line": next(exit_codes.MEANS[of] for begins, of in LAST_LINES if re.match(begins, line))}
    for older, newer in ((OLD_S26, NEW_S26), (NEW_S26, NEW_S26)):
        result = s.against(older, newer)
        for need_all in (False, True):
            code = check_against.exit_code(result, need_all)
            yield f"check-against{' --need-all' * need_all}, {newer} against {older}", one(code, check_against.last_words(result, code))
    found = digest.changes(s.week)
    yield "digest, the newest week", one(history.exit_code(found), history.counted(found))
    for name, checks in (("every number may be used", compare_screen.Checks((), (), ())),
                         ("a rough number", compare_screen.Checks((), ("LiteRT-LM on the long text: its runs lie 7.0 % apart",), ())),
                         ("a number is missing", compare_screen.Checks(("llama.cpp has no speed below: it did not run.",), (), ()))):
        yield f"compare, {name}", one(compare_screen.exit_code(checks), compare_screen.last_line(checks))


def counted(s):
    """How many models are measured with a runtime on a device?"""
    out, head = {}, []
    for line in coverage_table.section(s.rows).split("\n## ")[0].splitlines():
        cells = [x.strip() for x in line.strip("|").split(" | ")] if line.startswith("| ") else []
        if cells and cells[0] == "Device":
            head = cells
        elif cells and head and not cells[0].startswith("---"):
            for runtime, text in zip(head[1:-1], cells[1:-1]):
                for where, n in re.findall(r"([A-Za-z ]+?) (\d+)(?:, |$)", text):
                    out[cells[0], runtime, where.strip()] = int(n)
    mine = collections.defaultdict(set)
    for line in s.week["lines"]:
        if any(p["decode_tps"] or p["prefill_tps"] for p in line["every"]):
            mine[names.device_name(line["device"], [])[0], line["family"], render_leaderboard.place(line["platform"], line["arm"])].add(line["model"])
    for key in sorted({*out, *mine}):
        yield ", ".join(key), {"summary README": f"{out.get(key, 0)} models", "week": f"{len(mine.get(key, ()))} models"}


def bits(s):
    """The bits of a model file."""
    for line in s.week["lines"]:
        p = line["current"]
        yield (", ".join((line["device"], line["arm"], p["model_id"], line["file"], line["task"], line["context"], p["sitting"])),
               {"tables": render_leaderboard.bits_words(p["a"]), "week": p["bits"]["text"]})
    # two files of one row with the same words: the note between them may not say something else
    for rows in s.week["tables"].values():
        for row in rows:
            for one, other in itertools.combinations([x for x in row["cells"].values() if x], 2):
                words = one["current"]["bits"]["text"]
                a, b = one["current"]["a"], other["current"]["a"]
                same = one["current"]["sha256"] and one["current"]["sha256"] == other["current"]["sha256"] or \
                    render_leaderboard._bits(a) is not None and render_leaderboard._bits(a) is render_leaderboard._bits(b)      # one file: no note
                if words == other["current"]["bits"]["text"] and not same:
                    apart = render_leaderboard.bits_apart(a, b)
                    yield (", ".join((one["device"], one["task"], one["current"]["model_id"], one["arm"], "beside", other["current"]["model_id"], other["arm"], other["file"])),
                           {"words beside the files": "not known" if words == "bits not known" or "mixed" in words else "the same bits",      # mixed names no width
                            "note between them": "not known" if apart is None else "different bits" if apart else "the same bits"})


def run(s):
    """Which run, of which version, stands for a runtime in a cell, and with which number?"""
    for c in s.dashboard:
        if c["status"] != "measured":
            continue
        line, why = s.shown(c)
        if why:
            yield cell_name(c), why
        else:
            both = c["decode_tps"] and line["current"]["decode_tps"]        # a cell without a number is the question of the case empty
            yield cell_name(c), {where: f"{engine} of {sitting}" + (f": {fmt(number)}" if both else "") for where, (engine, sitting), number in (
                ("dashboard", (c["engine"], os.path.basename(c["campaign"])), c["decode_tps"]), ("week", run_of(line), line["current"]["decode_tps"]))}
        if c["task"] == render_leaderboard.HEADLINE_TASK and (row := s.on_leaderboard(c)):      # which names the day and no sitting
            yield f"{cell_name(c)}, in LEADERBOARD.md", {
                "dashboard": f"{c['engine']}, {c['captured'][:10]}: {fmt(c['decode_tps'])}",
                "leaderboard": f"{row['engine']}, {row['captured'][:10]}: {number(row['warm tok/s' if c['regime'] == 'warm' else 'cold tok/s'])}"}


def processor(s):
    """On which processor did a number run?"""
    for platform, arm in sorted({(r["platform"], r["runtime"]) for r in s.rows}):
        yield f"{platform}, {arm}", {"tables": render_leaderboard.place(platform, arm), "limits of a change": change_rule.processor(platform, arm)}


def model(s):
    """Are two model ids one model?"""
    ids = {(r["model_id"], r["model_file"]) for r in s.rows}
    for one, other, where in ((names.model_name, lambda i, _: bench_common.logical_model(i), ("week", "charts and lists")),
                              (lambda i, _: bench_common.logical_model(i), names.model_name, ("charts and lists", "week"))):
        groups = collections.defaultdict(set)
        for i, f in ids:
            groups[one(i, f)].add(other(i, f))
        for name, found in sorted(groups.items()):
            yield f"{name} by the {where[0]}", {where[0]: "1 model", where[1]: f"{len(found)} model{'s' if len(found) > 1 else ''}"}


CASES = {"changed": changed, "memory": memory, "file": file, "empty": empty, "bandwidth": bandwidth, "loop": loop, "answers": answers, "old": old,
         "apart": apart, "busy": busy, "exit": ended, "counted": counted, "bits": bits, "run": run, "processor": processor, "model": model}


@functools.lru_cache(maxsize=None)
def asked(kind, until=UNTIL):
    """-> (how many records two places speak of, {record: {surface: word}} of those on which they differ, {why: how many records are not asked},
    {the records of which they say the same})"""
    names_seen, differ, left, same = collections.Counter(), {}, collections.Counter(), set()
    for record, words in CASES[kind](stored(until)):
        if isinstance(words, str):
            left[words] += 1
            continue
        names_seen[record] += 1
        name = record + (f" ({names_seen[record]})" if names_seen[record] > 1 else "")
        if len(set(words.values())) > 1:
            differ[name] = words
        else:
            same.add(name)
    return sum(names_seen.values()), differ, left, same


def open_list():
    """{kind: [the records on which two places still differ]}"""
    with open(OPEN_FILE, encoding="utf-8") as fh:
        out = collections.defaultdict(list)
        for line in fh:
            if line.strip() and not line.startswith("#"):
                kind, record = line.rstrip("\n").split("\t")
                out[kind].append(record)
    return out


def mark(record):
    return hashlib.sha256(record.encode("utf-8")).hexdigest()[:8]


def same_then():
    """{kind: the marks of the records of which every place said the same when the list was written}"""
    with open(SAME_FILE, encoding="utf-8") as fh:
        rows = [line.rstrip("\n").split("\t") for line in fh if line.strip() and not line.startswith("#")]
    return collections.defaultdict(set, {kind: set(marks.split()) for kind, marks in rows})


def not_listed(kind, until=UNTIL):
    """({record: words} that differ now and did not when the list was written, those that are in neither file)"""
    listed, then = open_list()[kind], same_then()[kind]
    apart = {record: words for record, words in asked(kind, until)[1].items() if record not in listed}
    broken = {record: words for record, words in apart.items() if mark(record) in then or not listed}
    return broken, {record: words for record, words in apart.items() if record not in broken}


@functools.lru_cache(maxsize=None)
def stored(until):
    return Stored(until)


def said(kind, record, words):
    return f"{kind}: {record}: " + ", ".join(f"{where} says {word!r}" for where, word in words.items())


def table():
    """The rows of scripts/data/one_verdict_cases.md: number, verdict, deciding function, who asks it, who else decides, case."""
    with open(TABLE, encoding="utf-8") as fh:
        rows = [[x.strip() for x in line.strip().strip("|").split(" | ")] for line in fh if re.match(r"\| \d+ \|", line)]
    return [dict(zip(("n", "verdict", "by", "asked", "also", "case"), row)) for row in rows]


def count(until=UNTIL):
    """The one line that --count begins with."""
    one = sum(1 for row in table() if row["also"] == "–")
    return f"decided in one place: {one} of {KINDS}; same record, different words: {sum(1 for kind in CASES if asked(kind, until)[1])} kinds"


def told(kind, until=UNTIL):
    n, differ, left, _ = asked(kind, until)
    new = len(not_listed(kind, until)[1])
    return f"{kind}: {n} records asked, {len(differ)} with different words" + (f", {new} of them new" if new else "") + (
        f"; {sum(left.values())} not asked: " + ", ".join(f"{k} {why}" for why, k in left.most_common()) if left else "")


class OneVerdict(unittest.TestCase):
    maxDiff = None

    checked = []

    @classmethod
    def tearDownClass(cls):
        if len(cls.checked) == len(CASES):
            print(count())
        for kind in cls.checked:
            print(told(kind))

    def check_kind(self, kind):
        """... but for those of the open list, which only gets shorter."""
        listed = open_list()
        self.assertLessEqual(set(listed), set(CASES))
        self.checked.append(kind)
        n, differ, _, same = asked(kind)
        self.assertGreater(n, 0, f"{kind}: no stored record that two places speak of; the case asks nothing any more")
        broken = [said(kind, record, words) for record, words in not_listed(kind)[0].items()]
        self.assertEqual(len(broken), 0, f"{kind}: two places differ on {len(broken)} records on which they did not, the first: {broken[:1]}")
        then, now = same_then()[kind] | set(map(mark, listed[kind])), set(map(mark, same | differ.keys()))
        self.assertGreaterEqual(len(then & now) * 2, len(then), f"{kind}: most records of the two files are not asked any more: has a name in "
                                                               "the records' names changed? Then both files have to be written anew")
        # one that is asked no more is no error: a list of the weekly runs changed, and its row left the tables
        gone = [record for record in listed[kind] if record in same]
        self.assertEqual(len(gone), 0, f"{kind}: every place says the same now of {len(gone)} records of the open list, the first: {gone[:1]}. "
                                       "Take them out: python3 scripts/test_one_verdict.py --write")

    def test_a_copy_with_a_file_mark_still_has_the_row_of_its_runs(self):
        stored = Stored.__new__(Stored)
        original = {"every": []}
        front = {"cells": {"runtime": dict(original)}, "fold": []}
        folded = {"cells": {"runtime": dict(original)}}
        stored.week = {"tables": {"table": [front]}}
        self.assertIs(stored.row_of[id(original["every"])], front)
        front["fold"].append(folded)
        del stored.row_of
        self.assertIs(stored.row_of[id(original["every"])], folded)

    def test_a_different_file_of_the_model_does_not_fill_an_empty_cell(self):
        stored = Stored.__new__(Stored)
        key = "android", "fixture", "litert-lm-gpu", "org/model", "short-chat"
        cell = dict(zip(("platform", "device", "arm", "model_id", "task"), key),
                    file="new.bin", context_tokens="", engine="v1", campaign="day")
        line = {"current": {"a": {"model_file": "org_model_old.bin"}, "engine": "v1", "sitting": "day"}, "context": ""}
        stored.lines = {key: [line]}
        self.assertIsNone(stored.shown(cell)[0])
        self.assertIs(stored.shown(dict(cell, file="old.bin"))[0], line)

    def test_a_sitting_that_is_stored_later_is_not_asked(self):
        """... whatever its day: a night that adds a known difference must not turn this check red."""
        with open(SITTINGS_FILE, encoding="utf-8") as fh:
            names = fh.read().split()
        one = Stored(UNTIL)
        self.assertTrue(any(r["campaign"].endswith(NEW_S26) for r in one.rows))
        with tempfile.TemporaryDirectory() as tmp:
            fewer = os.path.join(tmp, "sittings.txt")
            with open(fewer, "w", encoding="utf-8") as fh:
                fh.write("\n".join(x for x in names if x != NEW_S26))
            with mock.patch.dict(globals(), SITTINGS_FILE=fewer):
                later, every = Stored(UNTIL), Stored(None)
        self.assertEqual({os.path.basename(r["campaign"]) for r in one.rows} - {os.path.basename(r["campaign"]) for r in later.rows}, {NEW_S26})
        self.assertGreaterEqual(len(every.rows), len(one.rows))

    def test_exit_codes(self):
        self.assertEqual(list(exit_codes.MEANS), [0, 1, 2, 3, 10, 130])
        with open(os.path.join(ROOT, "bench"), encoding="utf-8") as fh:
            self.assertEqual(re.findall(r"(?m)^NOTHING = (\d+) ", fh.read()), [str(exit_codes.NO_ANSWER)])

    def test_the_table_names_functions_that_are_there(self):
        rows = table()
        self.assertEqual([row["n"] for row in rows], [str(n) for n in range(1, KINDS + 1)], "one row for each kind, in order")
        for row in rows:
            self.assertEqual(len(re.findall("`", row["by"])), 2, f"{row['verdict']}: one function decides")
            for path, name in re.findall(r"`([\w./]+\.py):(\w+)`", row["by"] + row["also"]):
                with self.subTest(verdict=row["verdict"], function=f"{path}:{name}"), open(os.path.join(HERE, path), encoding="utf-8") as fh:
                    self.assertRegex(fh.read(), rf"(?m)^((def|class) {name}\b|{name}\b.* = )", f"scripts/{path} has no {name}")

    def test_every_case_has_its_row(self):
        rows = {row["case"]: row for row in table() if row["case"] != "–"}
        self.assertEqual(sorted(rows), sorted(CASES))
        for kind in open_list():
            self.assertNotEqual(rows[kind]["also"], "–", f"{kind}: two places differ, so more than one decides")


# Each kind can run alone. The records and tables of the kinds in one process are still shared.
CHECK = "test_two_places_say_the_same_of_every_record"
for kind in CASES:
    setattr(OneVerdict, f"{CHECK}_{kind}", functools.partialmethod(OneVerdict.check_kind, kind))


def shorten():
    """Take the records that have become equal out of the open list. Returns the exit code: 1 where a record differs that did not."""
    listed, then = open_list(), same_then()
    # Only the very first snapshot can add differences. Even an empty open list has a companion file after that.
    first = not listed and not then
    if first:
        for kind in CASES:
            listed[kind] = sorted(asked(kind)[1])
    broken = {kind: {} if first else not_listed(kind)[0] for kind in CASES}
    with open(OPEN_FILE, encoding="utf-8") as fh:
        head = [line for line in fh if line.startswith("#")]
    with open(OPEN_FILE, "w", encoding="utf-8") as fh:
        fh.writelines(head)
        for kind in CASES:
            differ = asked(kind)[1]
            fh.writelines(f"{kind}\t{record}\n" for record in listed[kind] if record in differ)
            if gone := sum(record not in differ for record in listed[kind]):
                print(f"{kind}: {gone} taken out, {len(listed[kind]) - gone} left")
            for record in differ.keys() - set(listed[kind]):
                print("not in the list, and not added: " + said(kind, record, differ[record]))
    with open(SAME_FILE, "w", encoding="utf-8") as fh:
        fh.write("# A mark for each record of which every place said the same when the open list was written (scripts/test_one_verdict.py --write).\n")
        for kind in CASES:      # what differs now and did not stays marked: --write does not make an error good
            marks = set(map(mark, asked(kind)[3])) | then[kind] & set(map(mark, broken[kind]))
            fh.write(f"{kind}\t{' '.join(sorted(marks))}\n")
    return int(any(broken.values()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", action="store_true", help="how many kinds have one deciding place and on how many two places differ, then each kind")
    ap.add_argument("--write", action="store_true", help="initialize both empty tables or take resolved records out of the open list")
    ap.add_argument("--show", choices=sorted(CASES), action="append", help="the records of one kind on which two places differ")
    ap.add_argument("--now", action="store_true", help=f"with --count or --show: every stored record, not only those up to {UNTIL}")
    args, rest = ap.parse_known_args()
    if args.write:
        return shorten()
    if not (args.count or args.show):
        import in_parts
        if f"OneVerdict.{CHECK}" in rest:
            i = rest.index(f"OneVerdict.{CHECK}")
            rest[i:i + 1] = [f"OneVerdict.{CHECK}_{kind}" for kind in CASES]
        return in_parts.main(argv=rest, warnings="ignore")
    until = None if args.now else UNTIL
    for kind in args.show or ():
        print(told(kind, until))
        for record, words in asked(kind, until)[1].items():
            print("  " + said(kind, record, words))
    if args.count:
        print("\n".join([count(until), *(told(kind, until) for kind in CASES)]))


if __name__ == "__main__":
    sys.exit(main())

"""The rows of a list that came home without a number or with too few runs, each once, with the reason: "not_run" in a payload run's SESSION.json.

    {"row": the row as its cells file has it, "cell": its name, "why": one of the words below, "said": the reason in words,
     "again": when it is due again: "week", until a session has it; "once", one more try; "no"}

    why               the row                                                             again    session check
    no-model          did not start: its model is not on the phone                        no       excused
    no-file           did not start: its model file is not on this host                   week     excused
    file-too-large    did not start: its model file is above the size limit this bench    no       excused
                      sets for the phone (models/tracked-models.json)
    no-tool           did not start: the engine it starts is not on the phone             week     excused
    program-too-old   did not start: the program (on a phone the app) does not know an    no       excused
                      option of the row. The next week's list asks again; on the Mac this
                      week's too, when its program knows it (weekly_mac/once_more.py for a
                      rung, dashboard_job.part_sessions for a part without rungs)
    release-left-out  of a newer release beside the pinned one, which was left out        no       excused
    battery-stop      left out: the phone's battery was too warm for a row with battery-max=,     no       excused, counted
                      or no time was left for it (SESSION.json left_out)                             when recorded
    gate-deferred     ran; its gate re-run was not made: no room before release_by, or    week     excused, counted
                      the list was cut before it (then its runs are on record)                     when recorded
    no-number         has no number, and nothing says why, or the app did not answer      once     missing
    few-runs          has a number, from fewer runs than its line asks for                once     counted

A row with two reasons has the first of this table, and is due again when one of them says so. A row of a newer release
(beside=) is never due again alone, whatever the reason: its number says something only beside the pinned row's of the same
session. A Mac's row whose file is not here is due with the next week's list, not again in this one ("no"). A word this table
does not have counts as excused, and the session check calls it by its name. A row that the runner
skipped (CELL_SKIP: excluded, by hand) is in no list: a run that expected it all the same has it missing.

scripts/dashboard_job.py makes the list after the run (rows_not_run) out of what the runners write: GATE_DEFERRED.txt and
SKIPPED.txt. Everybody else reads it here: which rows are due again (dashboard_job.week_rerun), which ones the session check
excuses (session_check.py `partial`), what the ledger says of them. "recorded": true marks a row that has a record all the
same (its launch ended without a number, or its release was left out after a launch): it counts among the cells with records.
"""
import collections
import re

from bench_common import METAL_ARM, drafter_of, plain_arm
from validate_cells import METAL_BUILD

NO_MODEL, NO_FILE, TOO_LARGE, NO_TOOL, TOO_OLD, LEFT_OUT, TOO_WARM, DEFERRED, NO_NUMBER, FEW_RUNS = REASONS = (
    "no-model", "no-file", "file-too-large", "no-tool", "program-too-old", "release-left-out", "battery-stop", "gate-deferred", "no-number", "few-runs")
WEEK, ONCE, NO = "week", "once", "no"
AGAIN = {NO_MODEL: NO, NO_FILE: WEEK, TOO_LARGE: NO, NO_TOOL: WEEK, TOO_OLD: NO, LEFT_OUT: NO, TOO_WARM: NO, DEFERRED: WEEK, NO_NUMBER: ONCE, FEW_RUNS: ONCE}
SKIPPED = "skipped"         # skip_lines' word for a row that is in no list
WITHOUT_PROMPT = "program-without-native-prompt"        # the runners' reason=, where their program does not know --native-prompt
NO_ANSWER = "app-did-not-answer"    # the iPhone runner's: nobody knows whether the app has the option
NAMED = {WITHOUT_PROMPT: TOO_OLD, NO_ANSWER: NO_NUMBER, TOO_OLD: TOO_OLD,
         "program-without-mlx-drafter": TOO_OLD, "program-without-litert-drafter": TOO_OLD}
TEXT = "-prompt-text"       # after the name of a row that asks LiteRT-LM for a text

FILE_LINE = re.compile(r"^(CELL_NO_FILE|CELL_TOO_LARGE) (\S+(?:\s+\S+){3}.*?) \| (.+)$")
GATE_LINE = re.compile(r"^GATE_DEFERRED (.*?) verdict=(\S+(?: [\d.]+)?) (.*?): row=(.*)$")
SKIP_LINE = re.compile(r"^(CELL_SKIP|CELL_LEFT_OUT|SKIPPED) (?:(?:ios|android|mac|windows) )?(\S+) (\S+) (\S+)"
                       r"((?: [\w-]+=\S*)*)(.*)$")


def entry(row, cell, why, said):
    """One row of the list."""
    words = (row or "").split()
    never = any(word.startswith("beside=") for word in words) or why == NO_FILE and words[:1] == ["mac"]
    return {"row": row, "cell": cell, "why": why, "said": said, "again": NO if never else AGAIN[why]}


def gate_lines(lines):
    """The entries of GATE_DEFERRED.txt: the rows whose gate re-run was left for later, and
    those the runner did not start because the phone lacks their engine (verdict NO_TOOL)."""
    out = []
    for m in filter(None, map(GATE_LINE.match, lines)):
        if m[4].strip():
            none = m[2] == "NO_TOOL"
            out.append(entry(m[4].strip(), m[1], NO_TOOL if none else DEFERRED, m[3].strip() if none else f"verdict {m[2]}"))
    return out


def file_lines(lines):
    """The entries of the CELL_NO_FILE and CELL_TOO_LARGE lines of SKIPPED.txt (`CELL_NO_FILE <the row> | <the file>`): the rows a
    runner did not start because this host lacks their model file, or because it is too large for the phone."""
    out = []
    for m in filter(None, map(FILE_LINE.match, lines)):
        words = m[2].split()
        out.append(entry(m[2], " ".join(words[1:4] + [w for w in words[4:] if w.startswith("beside=")]),
                         TOO_LARGE if m[1] == "CELL_TOO_LARGE" else NO_FILE, m[3].strip()))
    return out


def skip_lines(lines):
    """{(name, model, task, newer release or None, regime or None): [(why, words)]} of SKIPPED.txt. `name` is the runtime or
    the runtime with its processor, as the runner wrote it, and TEXT where the line says native-prompt=text. The first line of a row
    counts, and beside a reason of NAMED each further one: the app did not answer in one round and was too old in the next."""
    out = {}
    for m in filter(None, map(SKIP_LINE.match, lines)):
        options, _, reason = m[5].partition(" reason=")
        said = dict(kv.split("=", 1) for kv in options.split())
        left = m[1] == "CELL_LEFT_OUT"
        words = (f"{said['beside']}: {said.get('cause', 'left out')}" if left and "beside" in said else
                 (m[5] + m[6]).partition("reason=")[2] or (m[5] + m[6]).strip())
        name = plain_arm(m[2])
        if name == "litert-lm" and METAL_BUILD.fullmatch(said.get("engine-build", "")):
            name = METAL_ARM
        if half := drafter_of(m[2]) or said.get("drafter"):
            name += "-drafter-" + half
        if said.get("native-prompt") == "text" or m[2].endswith(TEXT):
            name += TEXT
        why = LEFT_OUT if left else NAMED.get(reason.partition(" ")[0], SKIPPED)
        there = out.setdefault((name, m[3], m[4], said.get("beside"), said.get("regime")), [])
        if not there or {why, there[0][0]} <= {*NAMED.values()}:
            there.append((why, words))
    return out


def made(rows, named, skips, out, open_rows):
    """The list of one run. `rows`: [{"row", "cell", "names" (runtime, arm), "model", "task", "beside", "regime", "anchor",
    "number", "recorded", "runs" (with a number, asked for)}] of the rows the device was to run, in their file's order; `named`:
    the entries of the lines that have the row itself, gate_lines and file_lines; `skips`: skip_lines;
    `out`: {"<runtime> <model>": why} of the models that are not on the phone; `open_rows`: whether a row without a number and
    without a reason belongs in it (a phone's weekly list; its anchor row is the admission's)."""
    listed, here = [], []
    for r in rows:
        here.append(r["row"].split())
        found = [dict(g, row=r["row"]) for g in named if g["row"].split() == here[-1]]
        skipped = False
        if not r["number"]:
            model = f"{r['names'][0]} {r['model']}"
            if model in out:
                found.append(entry(r["row"], r["cell"], NO_MODEL, out[model]))
            # a skip may leave the regime out, the line of a release that was left out names it
            for regime, why, said in ((g, *line) for g in dict.fromkeys((r["regime"], None)) for n in r["names"]
                                      for line in skips.get((n, r["model"], r["task"], r["beside"], g), ())):
                if why == LEFT_OUT and regime == r["regime"]:
                    found.append(entry(r["row"], r["cell"], LEFT_OUT, said))
                if why in NAMED.values():
                    found.append(entry(r["row"], r["cell"], why, said))
                skipped = skipped or why == SKIPPED
            if not found and not skipped and open_rows and not r["anchor"]:
                found.append(entry(r["row"], r["cell"], NO_NUMBER, "no number"))
        elif open_rows and not r["anchor"] and r["runs"][0] < r["runs"][1]:
            found.append(entry(r["row"], r["cell"], FEW_RUNS, "{} of {} runs with a number".format(*r["runs"])))
        if found:
            first = min(found, key=lambda e: REASONS.index(e["why"]))
            again = min((e["again"] for e in found), key=(WEEK, ONCE, NO).index)
            listed.append({**first, "again": again, **({"recorded": True} if r["recorded"] else {})})
    # a named row that the count has no cell of its own for is due all the same
    return listed + [{**g, "recorded": True} for i, g in enumerate(named)
                     if g["row"].split() not in here and g["row"] not in [e["row"] for e in named[:i]]]


def of(session, *why):
    """The entries of a SESSION.json, of these reasons only when some are given. A session from before the list has them
    under gate_deferred, rows_out and rows_missing. A row that two entries name is one row: the first entry counts. Two rows can
    have one name (a model's CPU and GPU row, two files of one model), so the row itself tells them apart; an entry without
    it (rows_out) is the same row as an earlier one of its name."""
    got = session.get("not_run")
    if not isinstance(got, list):
        old = {k: [d for d in session.get(k) or [] if isinstance(d, kind)] for k, kind in
               (("rows_out", dict), ("gate_deferred", dict), ("rows_missing", str))}
        deferred = [entry(d.get("row"), d.get("cell"), NO_TOOL if d.get("verdict") == "NO_TOOL" else DEFERRED,
                          f"verdict {d.get('verdict')}") for d in old["gate_deferred"]]
        if session.get("platform") == "windows":
            for item, raw in zip(deferred, old["gate_deferred"]):
                if raw.get("retry") is True:
                    item["again"] = NO if item["row"] in (session.get("carries") or []) else WEEK
        got = (deferred + [entry(d.get("row"), d.get("cell"), NO_FILE if d.get("file") else NO_MODEL, d.get("file") or d.get("why"))
                           for d in old["rows_out"]]
               + [entry(r, r, NO_NUMBER, "no number") for r in old["rows_missing"]])
    # rows with battery-max= that the phone was too warm for, or had no time for any more (dashboard_job.rows_left_out). One that was
    # stopped between its runs has a record of those that were made (run_campaign.drop_row). Each stands for itself: "llama.cpp" is the
    # name of the CPU row there, and of the GPU row too in the entries above.
    warm = [{**entry(None, d.get("cell"), TOO_WARM, str(d.get("reason"))),
             **({"recorded": True} if str(d.get("reason")).endswith("-runs-made") else {})}
            for d in session.get("left_out") or [] if isinstance(d, dict)]
    rows, seen, named = [], set(), collections.Counter()
    for d in got:
        row, cell = (d.get("row"), d.get("cell")) if isinstance(d, dict) else (None, None)
        if row and str(row) not in seen:
            seen.add(str(row))
            named[str(cell)] += 1
            rows.append(d)
        elif not row and cell and named[str(cell)]:
            named[str(cell)] -= 1
        elif not row and cell:
            rows.append(d)
    return [d for d in rows + warm if not why or d.get("why") in why]


def due(session, again=WEEK):
    """The rows, as their cells file has them, that are due again in the week: until a session has them (WEEK), or ONCE."""
    return [d["row"] for d in of(session) if d.get("again") == again and isinstance(d.get("row"), str)]


def excused(session):
    """The rows without a record that the session check counts as said."""
    return [d for d in of(session) if d.get("why") != NO_NUMBER and not d.get("recorded")]


def unsaid(session):
    """How many rows of a SESSION.json have no record and no reason: those the session check holds the session for (partial)."""
    expected, have = session.get("cells_expected"), session.get("cells_with_records")
    return max(expected - have - len(excused(session)), 0) if isinstance(expected, int) and isinstance(have, int) else 0


WORDS = {NO_MODEL: "{n} did not start",
         NO_FILE: "{n} did not start, the model file is not on this host",
         TOO_LARGE: "{n} left out, the model file is above the size limit this bench sets for the phone",
         NO_TOOL: "{n} not run, the engine was not on the phone (a pinned row is left for a later sitting this week)",
         TOO_OLD: "{n} not run, the program does not know an option of the row",
         LEFT_OUT: "{n} of a newer release left out",
         TOO_WARM: "{n} left out for the phone's battery or for want of time",
         DEFERRED: "the gate deferred {n} re-run{s} at release_by (quarantined, a pinned row is left for a later sitting this "
                   "week)"}
OWN = (NO_TOOL, DEFERRED)       # the reason says all there is to say; the others have words of their own


def text(listed, short=str):
    """`listed` in words, reason by reason, each row named."""
    parts = []
    for why in dict.fromkeys([w for w in REASONS if w in WORDS] + [str(d.get("why")) for d in listed]):
        mine = [d for d in listed if str(d.get("why")) == why]
        if mine:
            words = WORDS.get(why, f"{{n}} with the reason {why}, which this check does not know")
            parts.append(words.format(n=len(mine), s="s" if len(mine) > 1 else "") + ": " + "; ".join(
                short(d.get("cell") or d.get("row")) + ("" if why in OWN else f": {short(d.get('said'))}") for d in mine))
    return "; ".join(parts)

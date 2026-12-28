#!/usr/bin/env python3
"""Every pair of numbers that render_leaderboard.order looks at, and what it says of the pair: one JSON object per line.

  python3 scripts/pair_orders.py [--summary CSV] [--questions JSON]                        the rows of the summary, each file with its one session
  python3 scripts/pair_orders.py --cells cells.json [--summary CSV] [--questions JSON]     the numbers of a page, each from the runs it names
  python3 scripts/pair_orders.py --notes [--cells cells.json] [--summary CSV]              in place of the pairs the rows that need a word: the same keys, and
                                                                                      `notes`, the sentences beside the row (render_leaderboard.row_notes),
                                                                                      and `beside`, those that belong right below one number: {metric: [sentence]}
  python3 scripts/pair_orders.py --untold [--cells cells.json] [--summary CSV]            orders that count and leave a difference unsaid, one line each, then their number
                                                                                      (exit 1 if any). Checks the pair, why and both rows' notes
  python3 scripts/pair_orders.py --to-time [--cells cells.json] [--summary CSV]            what has to be timed in both states: one line for each device, place, runtime
                                                                                      and task of the pairs that have no order because of `unlike_states` with no
                                                                                      line. One model file of that runtime, timed there in both states, gives the line

A page that says which runtime is faster can hold itself against these lines: an order that is not here, or that points the
other way, is not one of this repository's. The keys are those of the page's cells:

  device, platform, backend, unit, model, task, metric    what the two numbers have in common (unit: "integrated GPU" or "")
  rows     the two: runtime, arm, model_id, artifact_file, context_tokens (what was asked for), context_note (words, where the file runs
           with another length or its length is not on record), engine, campaign, and value, the number the order is read
           from (a prompt speed is that of the prompt up to the first token, so it can differ from the one a table shows)
           form: which of its two public forms a runtime ran ("MLX Python mlx-lm 0.32.2"), "" where it has one
  leads    0 or 1, the better one of `rows`; null = no order
  times    how many times better its value is; null = no order
  counts   true for one order of each comparison (device, place, model, task, metric, the two runtimes and the size of their files, 4 or 8 bits), false for every other line. A runtime can stand in a
           comparison with several files, and each pair of files has its answer; whoever counts or lists orders takes the lines with true alone. The
           strongest one counts: files of the same bits before files of one size. Files of two sizes count only where no two files of one size were measured,
           for "too close" and "not known" are answers too (counted)
  depends_on_file   true where the orders of a comparison that could count name both runtimes: with one file this one is ahead, with another that one, and none counts
  kind     "same bits": the runtime is faster. "with each runtime's own file": its number is the better one, no more than that
  same     "within 5 %" (one set of runs; "within 10 %" on an Android phone's CPU) or "within 10 %" (two): the two meet every condition of an order and lie that near each other, so they
           are about the same, which is a result.
           "" = they have an order, or nobody can say yet (why)
  set      "" = the order is that of the two values. Else the older set of runs (its folder) that it was read from, the newest one where both ran with these
           files and releases, and then `times` is of the two numbers in it (render_leaderboard.read_from)
  shift    null, or where the two were not measured alike and the lead is larger than what that has made here: the largest such change of one row, in times
           (render_leaderboard.beyond_conditions); `notes` says what was not alike
  clocks   null without an order. sides gives the owner, start, stop and any conversion in row order, from the set used.
           span_pct is the full width of the ratio over the clock intervals used for the order, as a percentage of its
           lower end, null where nobody knows one end. It excludes run scatter, other conditions and checks against a second clock. The reply order uses
           point rates. reply_span_pct gives the separate width from the summary's converted reply bounds (null if open).
  unlike_states   null = the two were timed in one state. Else {"states": the two, as the rows stand, "line": what the lead has to be past, in %, "largest": the
           largest effect of that difference on record there, in %}; both null = nobody has timed a file of the runtime in the earlier state both ways there, and
           the two have no order whatever the lead (render_leaderboard.state_line). An order of such a pair stands with the words of `notes`; whoever counts
           proven orders only leaves it out
  doubt    how many times nearer the two may truly lie than they are shown, by everything that has a size (render_leaderboard.doubt); 1.05 = nothing
           but the line of an order itself. null = something has no size (why)
  step     how a page may show the two, in one word (render_leaderboard.by_numbers): "order" = the runtime is faster; "own files" = the order stands and says the
           bits of both files; "level" = about the same; "by the numbers" = no order, but one number is higher by more than the line of such a pair, the two were
           not measured under the same conditions, and nothing known could turn it; "open" = something known could turn it, or they lie too near each other.
           A number that was not measured is in no pair
  ahead_by_numbers   0 or 1 with "by the numbers", else null
  one_sitting   true: no order, and one more set of runs with both sides would decide it
  notes    unequal prompt counts for an accepted first-token order, which reply begins with reasoning when only one does, and
           what an order rests on (render_leaderboard.order_notes): the bits of two unlike files, launches and passes, other
           programs just before a launch, starting battery levels, context lengths, and what may have held the slower side back
           or helped the faster one
  why      the reasons, in words a reader can see: against any order, or against calling the runtime faster

Two numbers make a pair when device, place (CPU, GPU, NPU), model and task are the same and the arms are not. Two files of one
runtime stand side by side in the tables too: the last line on stderr counts them apart, and --one-runtime writes them out in place
of the others. A number without a value is in no pair, and neither is a trial of a setting (history_page/names.py, setting_of): it has no
column on the page. With --cells, a cell whose number has no runs in the summary is named on stderr, and so is one whose
reply speed is not the one read here; the exit code is then 1, for the lines do not cover the page. --questions: the open
questions of the page (render_leaderboard.read_questions); with --cells, the ones that each cell names (not_judged). It writes
no file and changes no number.
"""
import argparse
import collections
import csv
import itertools
import json
import math
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "scripts", "history_page")]
import record_conditions  # noqa: E402
import render_leaderboard as board  # noqa: E402
from bench_common import logical_model, in_cells  # noqa: E402
from names import setting_of  # noqa: E402
from render_dashboard import same_file  # noqa: E402

SUMMARY = os.path.join(board.SUMMARY, "device-runs.csv")
INTEGRATED = "integrated "


def model_names():
    """-> the model's name by a row's model_id: that of models/tracked-models.json, for a file that is not in the list (Core AI's, an
    export of our own) as well. "Qwen 3 0.6B" and "Qwen3-0.6B" are one model. One repository can hold files of several models
    (mlboydaisuke/edge-llm-bench-files): there the file says which one, by the list, else by its own name or its folder's. A Mac's row has the
    file in its model_id; a phone's row has the repository alone there, and `file` without the folder."""
    with open(os.path.join(ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
        files = [(f["repo"].lower(), f["file"].lower(), m.get("name") or str(m["id"])) for m in json.load(fh)["models"] for f in m["files"]]
    of_repo = collections.defaultdict(set)
    for repo, _, name in files:
        of_repo[repo].add(name)
    listed = {repo: name for repo, _, name in files if len(of_repo[repo]) == 1} | {f"{repo}/{file}": name for repo, file, name in files}
    known = {board._one_model(name): name for *_, name in files}

    def name_of(model_id, file=""):
        repo = "/".join(model_id.split("/")[:2]).lower()
        if file and model_id.lower() == repo and len(of_repo[repo]) > 1:
            alone = os.path.basename(file).lower()
            model_id = next((f"{r}/{f}" for r, f, _ in files if r == repo and os.path.basename(f) == alone), f"{model_id}/{file}")
        whole = logical_model(model_id).split(" (")[0]
        if whole == model_id and len(of_repo[repo]) > 1 and model_id.count("/") > 2:
            whole = model_id.split("/")[2]
        name = listed.get(model_id.lower()) or listed.get(repo) or whole
        return known.get(board._one_model(name), name)
    return name_of


def of_summary(rows):
    """[(what a page calls the row, its runs)], one for each device, task, arm and model file, from its one session (render_leaderboard.one_sitting), and
    one for each context length where that session ran several."""
    name_of, found = model_names(), collections.defaultdict(list)
    for r in rows:
        found[tuple(r[k] for k in ("platform", "device", "task", "runtime", "model_id", "model_file"))].append(r)
    return [({"platform": plat, "device": device, "task": task, "arm": arm, "model_id": model_id, "artifact_file": os.path.basename(file),
              "context_tokens": context, "model": name_of(model_id, file)}, runs)
            for (plat, device, task, arm, model_id, file), every in found.items()
            for context, runs in board.one_sitting(every, board.on_lab_phone(every[0])).items()]


def of_page(cells, rows):
    """The same for the cells of a page that name their runs (raw_path), each with those runs alone. A lab phone's runs can stand
    in the page's row of the phone it stands in for (stand_in). Of a list that ran Google's package and our build of a release, the runs of the
    one that the row shows (render_leaderboard.latest_session)."""
    named = collections.defaultdict(list)
    for r in rows:
        named[r["campaign"], r["runtime"], r["model_id"], r["task"]].append(r)
    for c in cells:
        if c.get("raw_path"):
            context, engines = board.fnum(c["context_tokens"]), c["engine"].split(" / ")
            its = [r for r in named[c["raw_path"], c["arm"], c["model_id"], c["task"]]
                   if (r["device"] == c["device"] or c.get("stand_in")) and same_file(c["platform"], c["model_id"], c["artifact_file"], r["model_file"])
                   and context in (None, board.fnum(r["context_tokens"])) and (r["engine_version"] in engines or not r["engine_version"])]
            yield c, board.program_rows(its)


def with_sets(numbers, rows, cells=()):
    """numbers: [(cell, arm_row result, its runs)] -> [(cell, arm_row result)], each with the other sets of runs of its row (render_leaderboard.other_sets). cells: those of
    a page; then only sets that it may show: a folder with "dashboard" in its name, or one that a cell names."""
    shown, runs, key = {c["raw_path"] for c in cells if c.get("raw_path")}, collections.defaultdict(list), ("device", "task", "runtime", "model_id")
    for r in rows:
        if not cells or "dashboard" in r["campaign"] or r["campaign"] in shown:
            runs[tuple(r[k] for k in key)].append(r)
    return [(c, {**a, "set_rows": {}, "other_sets": board.other_sets(its, runs[tuple(its[0][k] for k in key)], board.on_lab_phone(its[0]))}) for c, a, its in numbers]


def answered(numbers, rows):
    """numbers: [(cell, arm_row result, its runs)] -> the same, where a speed at a long input has what is open about its answer, as on the page
    (render_leaderboard.long_answer). One whose answer failed is left out: the page does not show it. rows: of the whole summary."""
    answers = board.long_answers(rows)
    for c, a, its in numbers:
        said = board.long_answer(its, answers)
        if said and not said["shown"]:
            continue
        if said:
            asked = a.get("open", {})
            a = dict(a, open={**asked, **{metric: {"times": None, "words": [*asked.get(metric, {}).get("words", []), *q["words"]]} for metric, q in said["open"].items()}})
        yield c, a, its


def named(question, cell, metric):
    """Does a cell of a page name this open question beside a number (metric None: beside any of its numbers)?"""
    asked = cell["not_judged"]
    return question["name"] in (asked.get(metric, []) if metric else itertools.chain(*asked.values())) and (not metric or metric in question["times"])


def files_read(numbers):
    """numbers: [(cell, arm_row result)] -> the same, where a file that an order of files with other bits does not read has the words that say it
    (render_leaderboard.read_files, own-file-rule)."""
    groups, failed, out = collections.defaultdict(dict), collections.defaultdict(set), list(numbers)
    for n, (c, a) in enumerate(numbers):
        groups[c["platform"], c["device"], c["model"], c["task"]][n] = c["arm"], a
        if a["text_fail_n"]:
            failed[c["platform"], c["device"]].add((c["arm"], board.file_of(a)))
    for (plat, device, _, task), line in groups.items():
        for n, (_, a) in board.read_files(plat, task, line, failed[plat, device]).items():
            out[n] = numbers[n][0], a
    return out


def counted(lines):
    """lines: [(line, its strength, the size of its files (_size))] of one device, place, model and task -> each line with `counts`. Files of 4 bits and files of 8 bits
    are two comparisons. In each, of the orders between two runtimes in one number, the one with the lowest strength counts, and of equals the one with the smaller
    lead. Two files of two sizes count, once, only where files of one size were not measured, whatever came out there. Where the orders that could count name both
    runtimes, the answer depends on the file: none counts, and each of them says so (`depends_on_file`). An order between two files or two forms of
    one runtime counts for none."""
    best, one_size = collections.defaultdict(list), set()
    for line, strength, size in lines:
        line["counts"] = line["depends_on_file"] = False
        names = frozenset(board.runtime_name(row["arm"]) for row in line["rows"])
        if len(names) == 2 and board.NO_RELEASE not in line.get("why", ()):
            if size is not None:
                one_size.add((line["metric"], names))
            if line["leads"] is not None:
                best[line["metric"], names, size].append((strength, line["times"], line))
    for (metric, names, size), found in best.items():
        if size is None and (metric, names) in one_size:
            continue
        if len({board.runtime_name(line["rows"][line["leads"]]["arm"]) for *_, line in found}) > 1:
            for *_, line in found:
                line["depends_on_file"] = True
        else:
            min(found, key=lambda x: x[:2])[-1]["counts"] = True
    return [line for line, *_ in lines]


def _size(two):
    """The size of the two files of a pair, 4 or 8 bits (render_leaderboard.size_class); where one of them is not known, that of the other. "" = neither is, None = two
    sizes. two: [(cell, arm_row result)]"""
    sizes = {board.size_class(a) for _, a in two} - {None}
    return None if len(sizes) > 1 else sizes.pop() if sizes else ""


def _strength(kind, two):
    """What an order between two files rests on, the strongest first: the same bits before others; and among those the two files that the comparison reads
    (render_leaderboard.read_files) before any other."""
    return kind != board.SAME_BITS, any(a.get("other_file") for _, a in two)


def _states(plat, task, two, metric):
    """`unlike_states` of a pair."""
    if not (states := board.unlike_states(plat, task, *two)):
        return None
    _, line, largest = board.state_line(plat, task, *two, metric) or (None, None, None)
    return {"states": states, "line": line, "largest": largest}


def to_time(lines):
    """lines of pairs() -> what has to be timed in both states before those without an order for that alone can have one."""
    found, order = collections.defaultdict(lambda: (set(), set(), set())), board.widths.STATES
    for line in lines:
        states = (line["unlike_states"] or {}).get("states") or [""]
        if line["leads"] is None and line["unlike_states"] and line["unlike_states"]["line"] is None and set(states) <= set(order):
            earlier, later = sorted(states, key=order.index)
            row = line["rows"][states.index(earlier)]
            two = tuple(tuple(str(r[k]) for k in ("arm", "model_id", "artifact_file", "context_tokens")) for r in line["rows"])
            for some, one in zip(found[line["device"], line["platform"], line["backend"], line["unit"], row["runtime"], line["task"], earlier, later], (line["metric"], line["model"], two)):
                some.add(one)
    for key, (metrics, models, two) in sorted(found.items()):
        yield {**dict(zip(("device", "platform", "backend", "unit", "runtime", "task", "earlier", "later"), key)), "metrics": sorted(metrics), "models": sorted(models), "pairs": len(two)}


def clocks(plat, task, two, metric):
    """The clocks of the two numbers as read, in row order. A ratio ranges from low A / high B to high A / low B; its span is None where nobody knows one end."""
    sides, width, reply = [], 1, 1
    for (arm, a), other in (two, two[::-1]):
        words = record_conditions.clock_words(plat, task, arm, board.runtime_name(arm), metric, a)
        state = board._state_effect(plat, task, (arm, a), other, metric)
        slow, fast = board.clock_ends(a, metric, None, state and state[1] > 1)
        if slow:
            low, high = sorted((slow[0], fast[0]))
            width = width * high / low if width and low and high < math.inf else None
        if metric == "decode_tps":
            ends = a["reply_bounds"]
            reply = reply * ends[1] / ends[0] if reply and ends else None
        sides.append(words)
    result = {"sides": sides, "span_pct": round(100 * (width - 1), 6) if width else None}
    if metric == "decode_tps":
        result["reply_span_pct"] = round(100 * (reply - 1), 6) if reply else None
    return result


def pair_notes(task, one, other, metric, leads):
    """Details of the two rows in the set of runs that gave the comparison."""
    names = [board.runtime_name(arm) for arm, _ in (one, other)]
    if names[0] == names[1]:
        names = ["First row", "Second row"]
    a, b = one[1], other[1]
    notes = []
    if leads is not None and metric == "ttft_ms" and a["prompt_tokens"] != b["prompt_tokens"] and not (
            a["prompt_tokens"] and b["prompt_tokens"] and board.prompts_unlike(a["prompt_tokens"], b["prompt_tokens"])):       # order_notes says that one
        notes.append(f'{names[0]} read {a["prompt_tokens"]:g} prompt tokens and {names[1]} read {b["prompt_tokens"]:g}')
    if board._one_thinks(task, a, b):
        notes.extend(f"{name} ({note})" for name, row in zip(names, (a, b)) if (note := board.thinking_note(row)))
    return notes


def untold(line, read, shown):
    """What differs in the runs read for this order, without a word in the pair or beside its two displayed rows."""
    plat, task, metric = line["platform"], line["task"], line["metric"]
    a, b = [x[1] for x in read]
    unlike = {why for why, *_ in board.unlike(plat, task, *read, metric)}
    rows = [" ".join(board.row_notes(plat, task, x, shown)).lower() for x in shown]
    pair = " ".join(line["notes"] + line["why"]).lower()
    said = " ".join([pair, *rows])
    if "not timed in the same state" in unlike and board.UNLIKE_STATES not in said and not (line.get("unlike_states") or {}).get("states"):
        yield "state"
    clocks = [record_conditions.clock_words(plat, task, arm, board.runtime_name(arm), metric, x) for arm, x in read]
    if any(clocks[0].get(k) != clocks[1].get(k) for k in ("start", "stop", "conversion")) and (line.get("clocks") or {}).get("sides") != clocks:
        yield "clock"
    counts = [board.pass_counts(x, metric) for x in (a, b)]
    if all(counts) and counts[0] != counts[1] and "one side has a single launch" not in said:
        if not all(board._launch_words(c) in said or board.runs_said(c, words) for c, words in zip(counts, rows)):
            yield "launches and passes"
    prompts = a["prompt_tokens"], b["prompt_tokens"]
    if (board.OTHER_PROMPT in unlike or metric == "ttft_ms" and all(prompts) and prompts[0] != prompts[1]) and "prompt tokens" not in said and board.OTHER_PROMPT not in said:
        yield "prompt length"
    if board.OTHER_WORDING in unlike and "version of the text" not in said and board.OTHER_WORDING not in said:
        yield "prompt wording"
    if board._one_thinks(task, a, b) and "begins with its reasoning" not in said:
        yield "reasoning"
    lengths = [board.reserved_tokens(plat, task, x) for x in read]
    if all(lengths) and lengths[0] != lengths[1] and not any(w in said for w in ("context of ", "longer context", "shorter context")):
        asked = [board.fnum(r["context_tokens"]) for r in line["rows"]]
        if asked != lengths and not (all(asked) and any("runs with" in r["context_note"] for r in line["rows"])):
            yield "context"
    # A forced benchmark need not pick tokens. A missing sampler there does not mean greedy.
    drawn = "tokens drawn at random" in unlike and a["sampled"] != b["sampled"]
    if (drawn or a["sampler_settings"] != b["sampler_settings"]) and "tokens drawn" not in said:
        if not task.startswith(board.PROTOCOL_TASK_PREFIX) or all(x["sampled"] or x["sampler_settings"] or any(
                c.get("sampler") or c.get("nativeSampler") for c in board._record_conditions(x)) for x in (a, b)):
            yield "token choice"
    heat = a["start_heat"], b["start_heat"]
    if all(heat) and heat[0] != heat[1] and not any("not recorded" in h for h in heat) and "heat at the start" not in said and "heat state" not in said:
        yield "heat"
    if plat == "ios" and "battery" not in said:
        charge = [board.start_charge(x, metric) for x in (a, b)]
        if a["start_battery"] != b["start_battery"] or None not in charge and charge[0] != charge[1]:
            yield "battery"
    loads = [board.before_launch(x, metric) for x in (a, b)]
    if board.starts_apart(loads) and "other programs" not in pair + rows[loads.index(max(loads))]:
        yield "other programs"
    if board.bits_apart(a, b) and "bits" not in said:
        yield "bits"
    for x, words in zip(read, rows):
        words = pair + " " + words
        if board._not_public(x[1]) and "published" not in words and "download" not in words:
            yield "access"
        if board._our_build(plat, x)[0] or board.form_answers.own_build(*board.form_row(plat, task, *x)):
            if "our own build" not in words and "our build" not in words:
                yield "build"


def model_label(model):
    """Keep the full catalog key for grouping. A file's bit label cannot name both sides of a pair."""
    return re.sub(r" \(Q[0-9][A-Z0-9_]*\)$", "", model)


def pairs(numbers, one_runtime=False):
    """numbers: [(cell, arm_row result)] -> the lines. one_runtime: those of one runtime with itself (two files, two forms), in place of two runtimes."""
    return (line for line, _, _ in paired_runs(numbers, one_runtime))


def paired_runs(numbers, one_runtime=False):
    """The pair as it will be printed, the two numbers it was read from and the two whose rows are shown."""
    groups = collections.defaultdict(list)
    for c, a in files_read([n for n in numbers if not setting_of(n[0]["arm"])[0]]):
        groups[c["platform"], c["device"], board.place(c["platform"], c["arm"]), c["model"], c["task"]].append((c, a))
    for (plat, device, place, model, task), line in sorted(groups.items()):
        line.sort(key=lambda n: [str(n[0][k]) for k in ("arm", "model_id", "artifact_file", "context_tokens")])
        found, runs = [], []
        for two in itertools.combinations(line, 2):
            sides = [(c["arm"], a) for c, a in two]
            alike = board.runtime_name(sides[0][0]) == board.runtime_name(sides[1][0])       # two files or two forms of one runtime
            for metric in board.SPEEDS if alike == one_runtime else ():
                values = [board.ordered_number(plat, task, one, metric) for one in sides]
                if None in values:
                    continue
                leads, kind = board.order(plat, task, *sides, metric) or (None, "")
                *read, older = board.read_from(plat, task, *sides, metric)
                runs.append((read, sides))
                far = board.beyond_conditions(plat, task, *read, metric)
                its = [board.ordered_number(plat, task, one, metric) for one in read]
                times, same = None if leads is None else round(max(its) / min(its), 3), board.about_the_same(plat, task, *sides, metric)
                step, ahead, sitting = board.by_numbers(plat, task, *sides, metric)
                why = [w for w in (board.not_ranked if kind else board.why_none)(plat, task, *sides, metric) if (not far or w != far[2]) and not w.startswith(board.UNLIKE_STATES)]       # those two stand in the notes
                found.append(({"device": device, "platform": plat, "backend": place.removeprefix(INTEGRATED), "unit": place if place.startswith(INTEGRATED) else "",
                       "model": model_label(model), "task": task, "metric": metric,
                       "rows": [{"runtime": c.get("runtime") or next((n for start, n in board.ENGINES.items() if arm.startswith(start)), arm), "arm": arm,
                                 **{k: c[k] for k in ("model_id", "artifact_file", "context_tokens")}, "context_note": board.context_note(plat, (arm, a)), "engine": a["engine"], "form": board.form_name(arm, a),
                                 "campaign": os.path.basename(a["campaign"]), "value": value} for (c, a), (arm, _), value in zip(two, sides, values)],
                       "leads": leads, "times": times, "counts": False, "depends_on_file": False, "kind": kind, "same": same, "set": os.path.basename(older), "shift": far and far[3],
                       "clocks": clocks(plat, task, read, metric) if leads is not None else None,
                       "unlike_states": _states(plat, task, read, metric), "doubt": board.doubt(plat, task, *sides, metric),
                       "step": step, "ahead_by_numbers": ahead if step == "by the numbers" else None, "one_sitting": sitting,
                       "notes": board.order_notes(plat, task, *sides, metric) + pair_notes(task, *read, metric, leads),
                       "why": why}, _strength(kind, two), _size(two)))
        for pair, (read, shown) in zip(counted(found), runs):
            yield pair, read, shown


def notes(numbers):
    """numbers as in pairs() -> a line for each row that needs a word beside it."""
    groups = collections.defaultdict(list)
    for c, a in files_read(numbers):
        groups[c["platform"], c["device"], c["model"], c["task"]].append((c, a))
    for (plat, device, model, task), line in sorted(groups.items()):
        for c, a in sorted(line, key=lambda n: [str(n[0][k]) for k in ("arm", "model_id", "artifact_file", "context_tokens")]):
            if said := board.row_notes(plat, task, (c["arm"], a), [(x["arm"], b) for x, b in line]):
                yield {"device": device, "platform": plat, "model": model_label(model), "task": task,
                       **{k: c[k] for k in ("arm", "model_id", "artifact_file", "context_tokens")}, "campaign": os.path.basename(a["campaign"]), "notes": said,
                       "beside": board.notes_beside(plat, task, (c["arm"], a))}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", default=SUMMARY, help="default: results/summary/device-runs.csv")
    ap.add_argument("--cells", help="the cells.json of a page")
    ap.add_argument("--questions", help="the open questions of a page, a JSON file")
    ap.add_argument("--untold", action="store_true", help="list orders that count and leave a difference unsaid, then their number")
    ap.add_argument("--notes", action="store_true", help="the sentences beside the rows, in place of the pairs")
    ap.add_argument("--to-time", action="store_true", help="what has to be timed in both states, in place of the pairs")
    ap.add_argument("--counted", action="store_true", help="only the orders that count, with their file size class")
    ap.add_argument("--one-runtime", action="store_true", help="the pairs of one runtime with itself (two files or forms), in place of those of two runtimes")
    args = ap.parse_args(argv)
    board.use_results(os.path.dirname(os.path.dirname(os.path.abspath(args.summary))))
    with open(args.summary, encoding="utf-8", newline="") as fh:
        rows = in_cells(csv.DictReader(fh))
    questions, numbers, wrong = board.read_questions(args.questions, filters=not args.cells) if args.questions else [], [], 0
    if args.cells:
        with open(args.cells, encoding="utf-8") as fh:
            cells = json.load(fh)["cells"]
        if questions and not all("not_judged" in c for c in cells):
            sys.exit(f"{args.cells}: its cells do not name their open questions (not_judged): build the page again, or leave out --questions")
        found = of_page(cells, rows)
    else:
        found = of_summary(rows)
    for c, runs in found:
        a = board.cell_row(runs, board.on_lab_phone(runs[0])) if runs else None
        if args.cells and c["decode_tps"] is not None:
            read = a and board.ordered_number(c["platform"], c["task"], (c["arm"], a), "decode_tps")
            if read is None or abs(read - c["decode_tps"]) > 0.005:
                wrong += 1
                print(f"{c['device']} {c['task']} {c['arm']} {c['model_id']} {c['artifact_file']} {c['raw_path']}: the page has {c['decode_tps']} tok/s, "
                      + (f"these runs give {read}" if a else "the summary has no such runs"), file=sys.stderr)
        if a:
            if questions:
                a = (board.with_questions(a, c, questions, named) if args.cells
                     else board.with_questions(a, board.question_cell(c["platform"], c["task"], c["arm"], a), questions))
            numbers.append((c, a, runs))
    numbers = with_sets(answered(numbers, rows), rows, cells if args.cells else ())
    if args.counted:
        for line, _, shown in paired_runs(numbers):
            if line["counts"]:
                print(json.dumps(dict(line, size=_size(shown))))
        return int(bool(wrong))
    if args.untold:
        total = 0
        for n, (line, read, shown) in enumerate(paired_runs(numbers, args.one_runtime), 1):
            if line["counts"] and (missing := list(untold(line, read, shown))):
                print(json.dumps({"order": n, "untold": missing, **{k: line[k] for k in ("device", "model", "task", "metric")},
                                  "arms": [r["arm"] for r in line["rows"]]}, ensure_ascii=False))
                total += 1
        print(total)
        return 1 if total or wrong else 0
    found = {one: list(pairs(numbers, one)) for one in (False, True)} if not args.notes else {}
    for line in notes(numbers) if not found else to_time(found[args.one_runtime]) if args.to_time else found[args.one_runtime]:

        print(json.dumps(line, ensure_ascii=False))
    if found:
        print("; ".join(f"{len(lines)} pairs of {'one runtime with itself' if one else 'two runtimes'}, {sum(x['leads'] is not None for x in lines)} with an order, {sum(x['counts'] for x in lines)} that count"
                        for one, lines in found.items()), file=sys.stderr)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())

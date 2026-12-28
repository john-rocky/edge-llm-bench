#!/usr/bin/env python3
"""What to measure again so that more pairs of numbers get an order.

  ./bench remeasure [--why] [--device NAME] [--top N] [--results DIR] [--tsv FILE] [--cells DIR]

A pair is two numbers the page holds against each other: the runtime a row is read from and one other runtime, on one
device, processor, model and task. For every pair without an order this takes the reasons the page gives and says
whether one more session would settle them. A session here is one device, one processor and one model, every runtime
of its rows in turns, three launches each. Sessions are listed by how many pairs they give an order, then by their
minutes. "Level" counts as settled: two numbers that turn out to be within their spread of each other.

--why     under each session, its pairs and their reasons; at the end, every reason that measuring cannot settle
--tsv     write the list to this file
--cells   write one cells file a device into this folder, in the form ./bench matrix reads

Minutes are the middle time between two launches in earlier sessions, waits included, times three.

On the Windows PC a text task needs a job with --passes 4: with the default of 2 the first pass is counted, and the two
runtimes are not timed in one state. The cells file of that PC says so.
"""
import argparse
import collections
import datetime
import glob
import json
import os
import re
import statistics
import sys

from bench_common import text_prompt
from reasons import FILE_ONLY

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "history_page"))

LAUNCHES = 3
ANCHOR_MINUTES = 6
ANCHOR = {"android": "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf"}
# on a platform of render_leaderboard.SECOND_PASS_PLATFORMS a text task counts the later passes only when a launch makes four
FOUR_PASSES = "Text tasks: run this list with --passes 4 (windows/README.md). With the default of 2 the first pass is counted."

BITS_DIFFER = "the two files have different bits"
BITS_UNREAD = "the bits of a file have to be read from the file"
NO_Q4_0 = "llama.cpp's number is not from a Q4_0 file, which may be faster, and no list names one with these bits"
# a list may name a file that takes these away (with_a_file)
FILE_WORDS = (BITS_DIFFER, BITS_UNREAD, NO_Q4_0)

# (how a reason of render_leaderboard.not_ranked begins or what it holds, what more measuring does about it, in words)
# sitting = one sitting settles it. maybe = a sitting may not. read = no sitting, a file has to be read.
# cannot = no sitting changes it.
REASONS = (
    (r"the model files have different bits", "cannot", BITS_DIFFER),
    (r"the model files are not known to have the same bits", "read", BITS_UNREAD),
    (r"a model file made for one context length", "cannot", "one file is made for one context length"),
    (r"an older export of this model", "cannot", "one runtime has only an older export of the model"),
    (r"not computed at the same place", "cannot", "one number is from the CPU, the other from another processor"),
    (r"one side had a helper model|one side took the likeliest token each time", "cannot", "the two are meant to differ in this"),
    (r"no answer at this length|the only answer is from |its answer(?:: | was not checked| run ended badly)", "sitting",
     "an answer at this length that passes its check"),
    (r"the reply did not start at the same place", "sitting", "llama-bench as it runs today counts the reply after the prompt"),
    (r"the prompt had not the same number of tokens", "cannot", "each runtime puts its own chat template around the text"),
    (r"the reply had not the same number of tokens", "cannot", "the replies have different lengths"),
    (r"a reply was longer than its task allows", "sitting", "both stopped at the length the task allows"),
    (r"a reply ended before its token limit", "cannot", "the replies have different lengths"),
    (r"one side read the prompt in a step that our program set", "sitting", "run MLX with its own prompt step"),
    (r"the Mac and iPhone program of before 23 December 2026", "sitting", "both with today's program"),
    (r"one of the two phones is in a device lab", "sitting", "both on one phone"),
    (r"the size of a model file is not known", "sitting", "the runtimes in turns"),
    (r"the speeds of one side do not fit the time its runs took", "sitting", "a run whose two clocks agree"),
    (r"the launches of one side are not one build", "sitting", "one build a side"),
    (r"a build that is in no numbered release", "sitting", "a numbered release of each runtime"),
    (r"reads a long prompt too slowly on", "cannot", "the release of ONNX Runtime that runs here on phones has this fault; a newer one has to come first"),
    (r"more threads than cores", "cannot", "the runner here starts more threads than it gives cores"),
    (r"[Oo]ur own build\b", "maybe", "with the maker's own package"),
    (r"repeats one token as the prompt", "sitting", "LiteRT-LM with a text as the prompt"),
    (r"LiteRT-LM read a text on one side", "sitting", "both with a text as the prompt"),
    (r"inside one job on one phone of the lab", "sitting", "both in one job on one phone"),
    (r"clock ceiling", "sitting", "a start with a free clock, on record"),
    (r"the clock's ceiling fell", "maybe", "launches in which the clock's ceiling does not fall"),
    (r"also built the engine's file cache", "sitting", "launches after the one that builds the engine's file cache"),
    (r"reply repeats itself|reply names nothing|reply is empty|prompt did not reach", "cannot", "the reply itself is at fault"),
    (r"one side has fewer than \d+|one side has a single launch", "sitting", "three launches a side"),
    (r"not measured in turns|12 GB or more heats", "sitting", "the runtimes in turns"),
    (r"measured on different days|measured in different sessions|no more than .* apart", "sitting", "both in one session"),
    (r"clock at the start was not recorded|clock was already lowered|did not hold the processor's clock|heat state nominal",
     "sitting", "a start with a free clock, on record"),
    (r"the phone was already hot when a counted run began", "sitting", "counted runs that begin on a cool phone"),
    (r"not the same wording of the text", "sitting", "both on today's text"),
    (r"context length was not recorded", "sitting", "the context length on record"),
    (r"not the same context length", "maybe", "the list has to set one context length for both"),
    (r"not the same kind of number", "sitting", "both counted the same way"),
    (r"other programs ran beside", "sitting", "on a machine where nothing else runs"),
    (r"another program used the GPU", "sitting", "on a machine where nothing else runs"),
    (r"how busy the computer was is not known", "sitting", "runs whose records say how busy the whole computer was"),
    (r"started with less than 20 % of the battery", "sitting", "with a charged battery"),
    (r"not started on the same cores|the cores were not recorded|ran on other cores than the bench gave it", "sitting",
     "both on the same cores, on record"),
    (r"not the number of threads its maker names|the number of threads was not recorded", "sitting",
     "with the number of threads each maker names"),
    (r"number of the (?:prompt|reply)'s tokens was not recorded", "maybe",
     "both with the number of their tokens on record (llama.cpp on a phone's CPU: only with BENCH_LLAMA_LENGTHS=1)"),
    (r"one reply went round in circles", "cannot", "one model's reply repeats itself"),
    (r"the two clocks of one side's reply disagree", "sitting", "a run whose two clocks agree"),
    (r"tokens drawn at random", "sitting", "both with the most likely token at each step"),
    (r"LiteRT-LM read one repeated token here", "cannot", "a repeated token may account for its place"),
    (r"after allowing for the extra time of the side that drew its tokens", "cannot", "the lead is no larger than the time that drawing the tokens can take"),
    (r"clock in the test app was wrong", "sitting", "the fixed test app"),
    (r"still rising", "maybe", "still getting faster after the counted passes; more passes may be needed"),
    (r"Q4_0 file: not measured", "cannot", NO_Q4_0),
    (r"slowed down during its runs|did not hold its speed during its runs|the slower side lost speed from pass to pass", "maybe",
     "a run whose speed holds from pass to pass"),
    (r"the reply fell in \d+ of \d+ runs of one side", "sitting", "one more launch on a cool phone"),
    (r"the faster side leaves .* of each call out of its times", "cannot", "the lead is no larger than the time that the faster side leaves out"),
    (r"by the wall clock the faster side replies at", "cannot", "by the wall clock the lead is too small"),
    (r"the side with the higher prompt speed was not ahead with its first text", "cannot", "the two clocks disagree"),
    (r"one program has read twice as fast in one launch as in another", "cannot", "one program's own numbers lie too far apart"),
    (r"the model files are of two sizes", "cannot", "one runtime ran two files of different sizes"),
    (r"keeps? the tag of (?:a|the) thought back", "cannot", "one engine does not give out the mark that begins a thought"),
    (r"left to cool before the launches of one side only|different rests before the counted answer", "sitting", "the same rest before both"),
    (r"on one side no lead is enough here|^measured with .* on one side, and the slowest launch", "sitting", "three launches a side"),
    (r"nobody has measured what (?:that length|a longer one) costs|nobody has measured whether the longer one makes", "maybe",
     "a run at both context lengths"),
    (r"another public form of ", "maybe", "with the faster form of that runtime"),
    (r"whether anybody can download the model file", "read", "where the public file is has to be looked up"),
    (r"its own page calls it a test file", "cannot", "its own page calls it a test file"),
    (r"the model file of one side is not published", "maybe", "with a file that anybody can download"),
    (r"the file of .* is heavier: a reply step reads", "cannot", "a reply step reads more bits in one file"),
    (r"a lighter file of this model with fewer right answers", "cannot", "the lighter file gave fewer right answers than MLX's"),
    (r"a lighter file of this model .* too few right answers", "cannot", "too few right answers of MLX's file to judge the lighter one by"),
    (r"a lighter file of this model .* not asked for right answers", "cannot", "the model is made for another job than the questions (models/not-asked.tsv)"),
    (r"a lighter file of this model", "cannot", "count the right answers of both files with ./bench answers"),
    (r"a slower file of this model; the comparison reads", "cannot", "the table compares the faster file of this model"),
    (r"another form of .*; for this model the comparison reads|a slower form of .*; the comparison reads", "cannot", "the table compares the other form of this runtime"),
    (r"the comparison reads", "cannot", "the table compares another file or form of this runtime"),
    (r"the slower side started warmer", "sitting", "both started equally warm"),
    (r"reply is that of the second pass alone", "sitting", "with four passes a launch"),
)
ORDER_OF_KINDS = ("cannot", "unknown", "maybe", "read", "sitting")


def classify(why, state_settles=None):
    """One reason -> (kind, words). A state reason ("not timed in the same state") is settled only where today's runners
    would time both in one state: state_settles."""
    if why.startswith("not timed in the same state"):
        if state_settles:
            return "sitting", "both timed in one state"
        return "cannot", "today's runners count a different pass in the two (one the first, the other one after a start-up run or a full pass)"
    if why.startswith("the first token was not timed"):
        return "cannot", "the programs time the first token by different clocks"
    for pattern, kind, words in REASONS:
        if re.search(pattern, why):
            return kind, words
    return "unknown", why


def worst(kinds):
    return next(k for k in ORDER_OF_KINDS if k in kinds)


def todays_state(judge, plat, arm, task):
    """The state today's runners can time a line in, from the runners alone: on the phones' forced-length task both LiteRT-LM
    (regime=warm) and llama.cpp (llama-bench) count a pass after a full one, on Windows the text tasks count the later
    passes too when the job has --passes 4 (FOUR_PASSES); None where only an earlier sitting can say."""
    if task.startswith(judge.PROTOCOL_TASK_PREFIX) and arm.startswith(("litert-lm", "llama.cpp")) and arm != "litert-lm-npu":
        return judge.FULL_PASS
    if plat in judge.SECOND_PASS_PLATFORMS:
        return judge.FULL_PASS
    return None


def state_after(judge, point, line):
    """The state a new sitting would time this line in: todays_state, else what the newest sitting did."""
    task, plat = line["task"], line["platform"]
    return todays_state(judge, plat, line["arm"], task) or judge.headline_state(plat, task, point["a"]) or judge.pass_state(
        {"platform": plat, "runtime": line["arm"], "cold_run": "True", "task": task})


def why_missing(judge, standings, mine, line):
    """A line without a number -> [(kind, words)]: why it has none, and what would still stand against an order once it
    has one (its files' bits, the state, llama.cpp's file on a phone's CPU)."""
    one, point, task, plat = mine["current"], line["current"], line["task"], line["platform"]
    words = standings.why_empty(point, "decode_tps")
    kind = "cannot" if point["status"].startswith("text-fail") else "sitting" if point["status"].startswith("cpu-capped") else "maybe"
    out = [(kind, words)]
    apart = judge.bits_apart(one["a"], point["a"])
    if apart is None:
        out.append(("read", BITS_UNREAD))
    elif apart:
        out.append(("cannot", BITS_DIFFER))
    a, b = state_after(judge, one, mine), state_after(judge, point, line)
    if not (a and a == b):
        out.append(classify("not timed in the same state", False))
    if any(x["arm"] == "llama.cpp" and judge._on_phone_cpu(plat, x["arm"]) and "q4_0" not in x["file"].lower() for x in (mine, line)):
        out.append(("cannot", NO_Q4_0))
    return out


def listed_lines(records, folder):
    """Every line of every list in matrices/, so that a file of the same bits that no sitting has run yet can be named. Without the trials of two forms
    (forms=): their runs fill no cell."""
    out = []
    for path in sorted(glob.glob(os.path.join(records.ROOT, "matrices", "*.cells"))):
        out += records._cells(path, os.path.relpath(path, records.ROOT))
    return [c for c in out if "forms" not in c["opts"]]


def model_of(line_of_a_list, model_name):
    """The model a list's line runs. Files this repository built stand in one repo, a folder a model."""
    mid, file = line_of_a_list["model_id"], line_of_a_list["opts"].get("file", "")
    return model_name(f"{mid.split('/')[0]}/{file.split('/')[0]}" if "/" in file else mid)


def reads_text(line):
    return text_prompt(line) or any(text_prompt(r) for r in line["current"].get("rows", ()))


def asks_text(text):
    """Does the weekly list ask for a text in this line of a list (model_list.native_prompt)? The repeated token of LiteRT-LM's own benchmark gives a mixture of
    experts a number that is in no order."""
    from model_list import native_prompt
    _, runtime, model, task, *options = text.split()
    file = next((w[len("file="):] for w in options if w.startswith("file=")), "")
    return bool(native_prompt(runtime, task, f"{model}/{file}".rstrip("/")))


def same_bits_line(row, kept, replaced, judge, lists, q4_0):
    """A line for the runtime of `replaced` (same processor, model and task) with a file of the same bits as `kept`'s, where
    a new sitting would time both in one state; None where no list names one. q4_0: only a llama.cpp file of that kind."""
    from names import model_name
    task, plat = row["task"], row["platform"]
    want = state_after(judge, kept["current"], kept)
    would = todays_state(judge, plat, replaced["arm"], task) or judge.pass_state(
        {"platform": plat, "runtime": replaced["arm"], "cold_run": "True", "task": task})
    if not want or want != would or (q4_0 and not replaced["arm"].startswith("llama.cpp")):
        return None
    for c in lists:
        file = os.path.basename(c["opts"].get("file", ""))
        if not (file and c["platform"] == plat and c["arm"] == replaced["arm"] and c["task"] == task
                and ((c["opts"].get("native-prompt") == "text") == reads_text(replaced) or asks_text(c["line"]))
                and file != os.path.basename(replaced["file"]) and model_of(c, model_name) == row["model"]):
            continue
        if (q4_0 and "q4_0" not in file.lower()) or \
                judge.bits_apart(kept["current"]["a"], {"model_id": c["model_id"], "model_file": file, "model_sha256": ""}) != []:
            continue
        return c
    return None


def pairs_of(tables, standings, judge, lists=()):
    """Every pair the page shows -> [{row, mine, line, kind, reasons}], kind "ordered" where it has an order."""
    out = []
    for rows in tables.values():
        for row in rows:
            if not standings.shows(row):
                continue
            mine = row["cells"][row["against"]]
            for line in row["cells"].values():
                if not standings.compared(row, line):
                    continue
                one, other = mine["current"], line["current"]
                pair = {"row": row, "mine": mine, "line": line, "reasons": []}
                if not standings.regression_value(other, "decode_tps"):
                    pair["reasons"] = why_missing(judge, standings, mine, line)
                else:
                    verdict, found = standings.order(one, other, "decode_tps")
                    if verdict is None:
                        a, b = state_after(judge, one, mine), state_after(judge, other, line)
                        pair["reasons"] = [classify(why, bool(a) and a == b) for why, _, _ in found] or [("unknown", "no reason given")]
                pair["kind"] = worst([k for k, _ in pair["reasons"]]) if pair["reasons"] else "ordered"
                out.append(pair)
    with_a_file(out, judge, lists)
    return out


def with_a_file(pairs, judge, lists):
    """Where two files differ in bits, a file's bits were not read, or llama.cpp's is not a Q4_0 file, a list may name a
    file for one side that takes this away: measuring it gives the two runtimes an order, if nothing else stands against
    it and the page does not hold such a pair already."""
    def where(p):
        r = p["row"]
        return r["platform"], r["device"], r["processor"], r["model"], r["task"], frozenset((p["mine"]["arm"], p["line"]["arm"]))
    alike = {where(p) for p in pairs if not any(w in FILE_WORDS for _, w in p["reasons"])}
    taken = set()
    for p in pairs:
        files = {w for _, w in p["reasons"] if w in FILE_WORDS}
        rest = [r for r in p["reasons"] if r[1] not in FILE_WORDS]
        if not files or where(p) in alike or where(p) in taken or any(k != "sitting" for k, _ in rest):
            continue
        for replaced, kept in ((p["line"], p["mine"]), (p["mine"], p["line"])):
            found = same_bits_line(p["row"], kept, replaced, judge, lists, NO_Q4_0 in files)
            if found:
                taken.add(where(p))
                p["file_line"], p["kept"], p["replaced"] = found, kept, replaced
                p["reasons"] = rest + [("sitting", f"with {os.path.basename(found['opts']['file'])}, a file of the same bits")]
                p["kind"] = "sitting"
                break


def minutes_of(rows, standings):
    """(device, runtime, file, task) -> middle minutes from one launch to the next in a sitting, with fallbacks."""
    from names import file_name
    by_sitting = collections.defaultdict(list)
    for r in rows:
        if r["cold_run"] != "True":      # on the Mac and the iPhone one launch writes a record for each of its passes
            continue
        stamp = standings.instant(r["timestamp"]).replace("Z", "+00:00")
        at = datetime.datetime.fromisoformat(stamp)
        if at.tzinfo is None:
            at = at.replace(tzinfo=datetime.timezone.utc)
        by_sitting[r["campaign"]].append((at, r))
    found = collections.defaultdict(list)
    for records in by_sitting.values():
        records.sort(key=lambda x: x[0])
        for (before, _), (at, r) in zip(records, records[1:]):
            minutes = (at - before).total_seconds() / 60
            if 0.1 <= minutes <= 40:
                for key in ((r["device"], r["runtime"], file_name(r), r["task"]), (r["device"], r["runtime"], r["task"]),
                            (r["device"], r["task"]), (r["device"],)):
                    found[key].append(minutes)
    middle = {key: statistics.median(v) for key, v in found.items()}

    def minutes(line):
        for key in ((line["device"], line["arm"], line["file"], line["task"]), (line["device"], line["arm"], line["task"]),
                    (line["device"], line["task"]), (line["device"],)):
            if key in middle:
                return middle[key]
        return 5.0
    return minutes


def cells_line(line, commands, lists=()):
    """The line of a cells file for this runtime, file and task: the standing list's, else the newest list that ran it, else
    any list's, else written out. It has the prompt of the number that it replaces, a text or the repeated token; a mixture of experts always gets the
    text (asks_text), from a list's line with it before one without. The lines of a trial of two forms (forms=) are left out: their runs fill no cell."""
    point = line["current"]

    def fits(c, prompt):
        return ("forms" not in c["opts"] and c["platform"] == line["platform"] and c["arm"] == line["arm"] and c["model_id"] == point["model_id"]
                and (c["opts"].get("native-prompt") == "text") == prompt
                and c["task"] == line["task"] and os.path.basename(c["opts"].get("file", "") or line["file"]) == os.path.basename(line["file"]))
    sittings = [point["sitting"]] + sorted(commands, reverse=True)

    def listed(prompt):
        return next((c["line"] for c in lists if re.search(r"native-v1-android|protocol1024", c["file"]) and fits(c, prompt)), "") or \
            next((c["line"] for s in sittings for c in commands.get(s, []) if fits(c, prompt)), "") or \
            next((c["line"] for c in lists if fits(c, prompt)), "")
    arm, _, backend = line["arm"].rpartition("-") if line["arm"].endswith(("-gpu", "-npu", "-cpu")) else (line["arm"], "", "")
    bare = " ".join(filter(None, (line["platform"], arm, point["model_id"], line["task"], backend and f"backend={backend}", line["file"] and f"file={line['file']}",
                                  "native-prompt=text" if reads_text(line) else "")))
    return written((listed(True) or listed(False) if asks_text(bare) else listed(reads_text(line))) or bare, line)


def written(text, line):
    """A list's line as a sitting here runs it: three launches, and LiteRT-LM's counted pass after a full one on the forced-length task."""
    text = re.sub(r" (runs|anchor)=\d+| turns=\S+", "", text)
    if asks_text(text) and "native-prompt=text" not in text.split():
        text += " native-prompt=text"
    text += f" runs={LAUNCHES}"
    if (line["platform"] == "android" and line["task"].startswith("native-benchmark-") and line["arm"] in ("litert-lm", "litert-lm-cpu", "litert-lm-gpu")
            and "regime=" not in text):
        text += " regime=warm"
    return text


def sittings_of(pairs, minutes, commands, lists=()):
    """The pairs one sitting settles, grouped by (platform, device, processor, model): the lines it runs (both sides of every
    pair it settles, and of every pair of those rows that has an order now, which would be lost if one side moved to
    another day), its minutes and what it settles."""
    groups = collections.defaultdict(list)
    for p in pairs:
        r = p["row"]
        groups[r["platform"], r["device"], r["processor"], r["model"]].append(p)
    out = []
    for key, found in groups.items():
        freed = [p for p in found if p["kind"] == "sitting"]
        if not freed:
            continue
        rows = {id(p["row"]) for p in freed}
        lines, new = {}, {}
        for p in found:
            if id(p["row"]) in rows and p["kind"] in ("sitting", "ordered"):
                if "file_line" in p:      # the new file runs, not the one whose pair stays without an order
                    lines[id(p["kept"])] = p["kept"]
                    new[p["file_line"]["line"]] = p["replaced"]
                else:
                    lines.update({id(x): x for x in (p["mine"], p["line"])})
        lines = sorted(lines.values(), key=lambda x: (x["task"], x["arm"], x["file"]))
        texts = list(dict.fromkeys([cells_line(x, commands, lists) for x in lines] + [written(text, x) for text, x in new.items()]))
        lines += list(new.values())
        out.append({"platform": key[0], "device": key[1], "processor": key[2], "model": key[3], "freed": len(freed), "pairs": freed, "kind": "frees",
                    "minutes": round(LAUNCHES * sum(minutes(x) for x in lines) + 0.5),
                    "tasks": sorted({x["task"] for x in lines}), "runtimes": sorted({x["runtime"] for x in lines}), "cells": texts,
                    "settles": sorted({w for p in freed for _, w in p["reasons"]})})
    return sorted(out, key=lambda s: (s["device"], -s["freed"], s["minutes"], s["model"], s["processor"]))


FORCED_TASK = "native-benchmark-1024x256"   # the one task today's runners count alike on a phone (todays_state)


def new_pair_sittings(tables, pairs, judge, standings, lists, minutes, excluded):
    """Sittings that add a pair with an order where the page has none to free: a text task whose two numbers count
    different passes stays so however often it is run, and the forced-length task does not. One a device, processor and
    model: LiteRT-LM and llama.cpp with files of the same bits, both from lists in matrices/."""
    from names import model_name
    held, have, files = set(), set(), collections.defaultdict(set)
    for rows in tables.values():      # every model the page holds a number of, also where only one runtime has one
        for r in rows:
            if r["platform"] == "android" and r["processor"] in ("CPU", "GPU") and standings.shows(r):
                held.add((r["device"], r["processor"], r["model"]))
                files[r["device"], r["model"]].update(os.path.basename(x["file"]) for x in r["cells"].values())
    for p in pairs:
        r = p["row"]
        if r["platform"] != "android" or r["processor"] not in ("CPU", "GPU"):
            continue
        arms = (p["mine"]["arm"], p["line"]["arm"])
        if (r["task"] == FORCED_TASK and p["kind"] in ("ordered", "sitting")
                and any(a.startswith("llama.cpp") for a in arms) and any(a.startswith("litert-lm") for a in arms)):
            have.add((r["device"], r["processor"], r["model"]))
    standing = lambda c: 0 if re.search(r"native-v1-android|protocol1024", c["file"]) else 1 if "/dashboard-" in c["file"] else 2
    forced = sorted((c for c in lists if c["platform"] == "android" and c["task"] == FORCED_TASK and c["opts"].get("file")
                     and not c["opts"].get("beside")), key=lambda c: (standing(c), "engine-build" in c["opts"] and c["arm"].startswith("llama")))
    by_model = collections.defaultdict(list)
    for c in forced:
        by_model[model_of(c, model_name), c["arm"]].append(c)
    fact = lambda c: {"model_id": c["model_id"], "model_file": os.path.basename(c["opts"]["file"]), "model_sha256": ""}
    out = []
    for device, processor, model in sorted(held - have):
        gpu = "-gpu" if processor == "GPU" else ""
        # a file left out on its own does not keep the model off the device
        if any(excluded({**c, "opts": {}, "exclude_on": {k: why for k, why in c["exclude_on"].items() if why not in FILE_ONLY}}, device)
               for (name, _), found in by_model.items() if name == model for c in found):
            continue
        ours = [c for c in by_model[model, "litert-lm-gpu" if gpu else "litert-lm-cpu"] if not excluded(c, device)]
        theirs = [c for c in by_model[model, "llama.cpp" + gpu] if not excluded(c, device)
                  and (processor != "CPU" or "q4_0" in c["opts"]["file"].lower())]
        ours.sort(key=lambda c: (standing(c), os.path.basename(c["opts"]["file"]) not in files[device, model]))
        found = next(((a, b) for a in ours for b in theirs if judge.bits_apart(fact(a), fact(b)) == []), None)
        if not found:
            continue
        lines = [{"device": device, "arm": c["arm"], "file": os.path.basename(c["opts"]["file"]), "task": FORCED_TASK,
                  "platform": "android"} for c in found]
        out.append({"platform": "android", "device": device, "processor": processor, "model": model, "freed": 1, "pairs": [],
                    "kind": "new", "minutes": round(LAUNCHES * sum(minutes(x) for x in lines) + 0.5), "tasks": [FORCED_TASK],
                    "runtimes": ["LiteRT-LM", "llama.cpp"], "cells": [written(c["line"], x) for c, x in zip(found, lines)],
                    "settles": ["a new pair: the forced-length task with two files of the same bits"]})
    return out


def excluded_by(devices):
    """exclude-on= of a list's line names a device by its key in ops/dashboard-v1/schedule.json."""
    def excluded(c, device):
        if "snapdragon" in c["opts"].get("engine-build", "") and device.startswith("Pixel"):
            return True
        return any(device in json.dumps(devices.get(key, {})) or short(key) == short(device) for key in c["exclude_on"])
    return excluded


def short(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def named_devices(names, asked):
    """The devices that --device names: the one of exactly that name, else every one that holds it."""
    out = set()
    for word in map(short, asked):
        out |= {n for n in names if short(n) == word} or {n for n in names if word in short(n)}
    return out


def unread_files(pairs, judge):
    """The model files whose bits were never read, by how many pairs wait for each."""
    out = collections.Counter()
    for p in pairs:
        for line in (p["mine"], p["line"]):
            a = line["current"]["a"]
            if not judge._bits(a):
                out[f"{a['model_id']} {line['file']}"] += 1
    return out


def tsv(sittings):
    head = ("device", "rank", "kind", "pairs", "minutes", "minutes_so_far", "processor", "model", "tasks", "runtimes", "settles", "cells_lines")
    out, rank, total = ["\t".join(head)], collections.Counter(), collections.Counter()
    for s in sittings:
        rank[s["device"]] += 1
        total[s["device"]] += s["minutes"]
        out.append("\t".join(map(str, (s["device"], rank[s["device"]], s["kind"], s["freed"], s["minutes"], total[s["device"]], s["processor"],
                                       s["model"], ", ".join(s["tasks"]), ", ".join(s["runtimes"]), "; ".join(s["settles"]),
                                       " | ".join(s["cells"])))))
    return "\n".join(out) + "\n"


def cells_file(device, sittings):
    platform = sittings[0]["platform"]
    total = sum(s["minutes"] for s in sittings) + ANCHOR_MINUTES
    out = [f"# {device}: the sessions that give the most pairs an order (./bench remeasure), in this order.",
           f"# Estimate: {total} min", ""]
    if platform == "windows":
        out[-1:] = [f"# {FOUR_PASSES}", ""]
    if platform in ANCHOR:
        out += [ANCHOR[platform], ""]
    seen = set()
    for n, s in enumerate(sittings, 1):
        out.append(f"# {n}. {s['model']}, {s['processor']}: {s['freed']} pair{'s' * (s['freed'] != 1)}, about {s['minutes']} min ({'; '.join(s['settles'])})")
        out += [line for line in s["cells"] if line not in seen] + [""]
        seen.update(s["cells"])
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bench remeasure", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--why", action="store_true", help="the pairs and reasons of each session, and what measuring cannot settle")
    ap.add_argument("--device", action="append", help="a device by a part of its name (pixel8a, s26); may be given again")
    ap.add_argument("--top", type=int, default=10, help="sessions a device (default 10; 0 = all)")
    ap.add_argument("--results", help="a results folder (default: this checkout's results/)")
    ap.add_argument("--tsv", metavar="FILE")
    ap.add_argument("--cells", metavar="DIR")
    args = ap.parse_args(argv)

    import bench_common
    import news
    import records
    import standings
    import render_leaderboard as judge
    from validate_cells import load_schedule_devices
    results = os.path.abspath(args.results or os.path.join(records.ROOT, "results"))
    if not os.path.isdir(os.path.join(results, "raw")):
        why = bench_common.left_out_here(os.path.join(results, "raw"), root=records.ROOT) or f"{results} has no raw/ folder"
        print(f"bench: {why}.", file=sys.stderr)
        return 2
    data = news.compute(records.read(results))
    pairs = pairs_of(data["tables"], standings, judge, listed_lines(records, data["folder"]))
    tables = data["tables"]
    if args.device:
        names = {k[1] for k in tables}
        wanted = named_devices(names, args.device)
        if not wanted:
            print(f"bench: no such device. Devices here: {', '.join(sorted(names))}", file=sys.stderr)
            return 2
        tables = {k: v for k, v in tables.items() if k[1] in wanted}
        pairs = [p for p in pairs if p["row"]["device"] in wanted]
    minutes = minutes_of(data["folder"].rows, standings)
    lists = listed_lines(records, data["folder"])
    sittings = sittings_of(pairs, minutes, data["folder"].commands, lists)
    sittings += new_pair_sittings(tables, pairs, judge, standings, lists, minutes, excluded_by(load_schedule_devices()))
    sittings.sort(key=lambda s: (s["device"], -s["freed"], s["kind"] == "new", s["minutes"], s["model"], s["processor"]))
    rank = collections.Counter()
    listed = []
    for s in sittings:
        rank[s["device"]] += 1
        if not args.top or rank[s["device"]] <= args.top:
            listed.append(s)

    for device in sorted({p["row"]["device"] for p in pairs} | {s["device"] for s in listed}):
        mine = [p for p in pairs if p["row"]["device"] == device]
        kinds = collections.Counter(p["kind"] for p in mine)
        print(f"\n{device}: {len(mine)} pairs, {kinds['ordered']} with an order; without one: {kinds['sitting']} a session settles, "
              f"{kinds['maybe']} a session may settle, {kinds['read']} wait for a file to be read, {kinds['cannot']} measuring cannot settle"
              + (f", {kinds['unknown']} with a reason this list does not know" if kinds["unknown"] else ""))
        if any(s["platform"] == "windows" for s in listed if s["device"] == device):
            print(f"  {FOUR_PASSES}")
        total = 0
        for n, s in enumerate([s for s in listed if s["device"] == device], 1):
            total += s["minutes"]
            print(f"  {n:2}. {s['freed']:2} {'new ' if s['kind'] == 'new' else 'pair'}  {s['minutes']:4} min (so far {total:4})  {s['model']}, {s['processor']}: "
                  f"{', '.join(s['tasks'])} | {', '.join(s['runtimes'])} | {'; '.join(s['settles'])}")
            if args.why:
                for p in s["pairs"]:
                    print(f"        {p['row']['task']}: {p['mine']['runtime']} / {p['line']['runtime']}: "
                          + "; ".join(w for _, w in p["reasons"]))
    if args.why:
        for kind, title in (("cannot", "Measuring cannot settle"), ("maybe", "A session may not settle"),
                            ("read", "No session: a file has to be read"), ("unknown", "Reasons this list does not know")):
            found = [p for p in pairs if p["kind"] == kind]
            if not found:
                continue
            print(f"\n{title}: {len(found)} pairs")
            count = collections.Counter(w for p in found for k, w in p["reasons"] if k == kind)
            for words, n in count.most_common():
                print(f"  {n:4}  {words}")
            if kind == "read":
                for name, n in unread_files(found, judge).most_common():
                    print(f"        {n:4}  {name}")
    if args.tsv:
        os.makedirs(os.path.dirname(os.path.abspath(args.tsv)), exist_ok=True)
        with open(args.tsv, "w", encoding="utf-8") as fh:
            fh.write(tsv(listed))
        print(f"\nwrote {args.tsv}")
    if args.cells:
        os.makedirs(args.cells, exist_ok=True)
        for device in sorted({s["device"] for s in listed}):
            path = os.path.join(args.cells, f"remeasure-{short(device)}.cells")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(cells_file(device, [s for s in listed if s["device"] == device]))
            print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

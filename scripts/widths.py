#!/usr/bin/env python3
"""How far apart two numbers have to lie before they count as different: one width for each kind of device, processor, number and task.

Pass the device from device-runs.csv for Android. The phones listed by published_devices use methodology/widths-local.tsv
when present. All other devices use methodology/widths.tsv. An Android phone with no line uses the plain width of its processor.
Other platforms use 5 % for a missing line.

The count holds one model file against itself: the launches of one program, version, file, task and
context on one device in one session, dealt out in turn (the 1st, 3rd, 5th ... against the 2nd, 4th, 6th ...), as two files that run in turns are.
The move of a set is the larger of the two middle values over the smaller one, in percent. A set needs four launches that
the pages count, and a launch gives one number, whatever passes it made. On the GPU of an Android phone and on the Windows PC a launch that built the
engine's file cache is in the count too (WITH_THE_BUILDER; the column with_the_launch_that_built_the_cache), because few sets would be left without it.
The Windows CPU package still needs a load when caching is on. A launch that wrote the weights never counts.

When the runner made a row twice in one night, the count takes its last attempt. Pooling both would admit an unsteady row with six launches while
leaving out a steady one with three. The second attempt runs as a block after the first attempts of both engines, so the two attempts do not run in
turn in one session. The row's number still takes both attempts, and whether an unsteady row can be called faster is decided by fairness-rules.md,
16.7, no. 5.

The short chat has fewer than FEWEST sets on most devices, because a session starts it once or twice there. Those places are counted from one session to the
next: the same program, version, file and context, measured in the same way on another day (since NEXT_SINCE). That holds what changes from day to day too, so
it is rather too wide than too narrow. A place with too few of both, and one of the texts with fewer than FEWEST sets, has the widest width of its neighbours
(BESIDE) and says so. The width of a short chat is the smallest multiple of 5 % that at most one set in twenty lies past (one_in_twenty). Widths of OWN or more
stand in for no neighbour. The widths of the texts are set by hand beside their counts, and the
column `note` says why where the two are far apart. Sessions that devices/conditions-left-out.tsv or devices/disturbed-runs.tsv names are in no count.

Two numbers that were timed in two states (render_leaderboard.pass_state: in the first run of a program, say, and after a full one) lie apart by that as well. The
file has a second kind of line for them, "timed in two states": one for each device, processor, program, number, task and pair of states in which one model file
of that program, in one version, was timed both ways. A set of runs whose records do not say the file's sha256 is held against one that does only
where the file had one content over the days of both (models/public-files.tsv, public_files.one_content). width_percent is STATE_ROOM times the largest move among them, faster over slower and whichever way it went.
Both are written to one decimal after the line is worked out. largest_launches names the sets of runs of that move. A lead made smaller by it has to be an order
still (render_leaderboard.state_line). A program that nobody timed both ways there has no line, and nothing stands in for it: no other program, no other task,
no other device. The prompt speed and the time to the first word of a mixture of experts that read one repeated token (render_leaderboard.one_token_prompt) are in
no such line: they say how that model reads such a prompt, and not what the state costs.

For LiteRT-LM the line "two samplers" is the largest difference measured with the file's sampler and with top-1 in turn. Only the side
that drew can have lost time. Without a measurement there, SAMPLER_PERCENT stands in for it (§16.8).
The "two prompts" line measures how much the repeated token can help. An order or a tie of a prompt speed or a time to the first token that
comes from it holds only where it does without that gain too. It is read from LiteRT-LM's own prompt time: the first token of a table also holds the time in
which the message is made into tokens, and that is longer for a long text.

    python3 scripts/widths.py          writes the tables from results/summary/device-runs.csv
    python3 scripts/widths.py --moves  prints every move between two states behind those lines, with the sets of runs it came from
"""
import collections
import csv
import functools
import itertools
import json
import os
import re
import statistics
import sys

import prompt_clock
import published_devices
from bench_common import _alone
from validate_cells import sampler_of

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDTHS_TSV = os.path.join(ROOT, "methodology", "widths.tsv")
LOCAL_TSV = os.path.join(ROOT, "methodology", "widths-local.tsv")
PLAIN = "not counted, the plain width of the processor"
ELSEWHERE = 5.0        # %, for a place without a line
KIND = {"mac": "Mac", "ios": "iPhone", "android": "Android", "windows": "Windows PC", "linux": "Linux PC"}
NUMBER = {"decode_tps": "reply speed", "prefill_tps": "prompt speed", "ttft_ms": "time to the first word"}
PLACES = ("CPU", "GPU", "NPU", "integrated GPU")
TEXT, CHAT = "text", "short chat"
WITH_THE_BUILDER = (("Android", "GPU"), ("Windows PC", "CPU"), ("Windows PC", "GPU"))
SET = ("platform", "device", "runtime", "model_id", "model_file", "model_sha256", "task", "context_tokens", "engine_version", "engine_artifact", "campaign")
DEVICES = (("SM-S942Q", "Galaxy S26"), ("Pixel 8a (DDP akita-35)", "Pixel 8a (lab phone)"), ("SM-S942U1", "Galaxy S26 (lab phone)"), ("Mac16,9", "Mac Studio (M4 Max)"), ("Mac17,14", "Mac Studio (M5 Max)"), ("iPhone18,1", "iPhone 17 Pro"), ("iPhone19,2", "iPhone 18 Pro"))
FEWEST = 5              # sets, or steps from one session to the next, below which a place is not counted
OWN = 100               # a width of so many percent and more stands in for no neighbour that nobody has counted
NEXT_SINCE = "2026-11-01"
WAY = ("harness_stamp", "prompt_version", "cpu_mask", "cpu_threads", "run_settings")     # what two sessions have alike before a step between them counts
CHAT_SINCE = {"Windows PC": "2026-12-15"}       # the short chat is measured in another way there since then
WITHIN, NEXT, NOT_COUNTED = "in one session", "from one session to the next", "not counted, the widest of its neighbours"
BESIDE = {"Linux PC": ("Mac", "Windows PC")}    # whose lines of the same processor stand in; elsewhere the other processors of the same devices


IN_TWO_STATES = "timed in two states: "      # how_counted of the second kind of line, before the two states
STATES = ("first pass", "after a start-up run", "new engine in a used process", "after a full pass")      # render_leaderboard.pass_state, by how much had run before
TWO_SAMPLERS = "two samplers"
TWO_PROMPTS = "two prompts"
SPECIAL = (IN_TWO_STATES, TWO_SAMPLERS, TWO_PROMPTS)
SAMPLER_PERCENT = 5.0       # §16.8, where nobody has measured both ways in turn
STATE_ROOM = 1.5       # times the largest move on record: so far a lead has to go beyond it


@functools.cache
def local_phone(platform, device):
    return platform == "android" and bool(published_devices.pattern().search(device or ""))


def plain(place, number):
    if place == "CPU":
        return 10
    if place in ("GPU", "integrated GPU", "NPU"):
        return 20 if number == NUMBER["decode_tps"] else 30
    return ELSEWHERE


def device_lines(platform, device, read):
    from changed import table_for
    path = table_for(device, WIDTHS_TSV)
    if path != WIDTHS_TSV:
        return read(path)
    if local_phone(platform, device):
        return read(LOCAL_TSV) if os.path.isfile(LOCAL_TSV) else {}
    return read(WIDTHS_TSV) if platform == "android" else read()


def task_kind(task):
    return CHAT if task == "short-chat" or "-20x" in task else TEXT


def _read(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


@functools.lru_cache(maxsize=None)
def lines(path=None):
    """{(kind of device, processor, number, task): its line of the file}, the widths alone"""
    return {(r["device_kind"], r["processor"], r["number"], r["task"]): r for r in _read(path or WIDTHS_TSV) if not r["how_counted"].startswith(SPECIAL)}


@functools.lru_cache(maxsize=None)
def state_lines(path=None):
    """{(device, processor, program, number, task, the earlier state, the later one): its line of the file}"""
    return {(r["measured_on"], r["processor"], r["runtimes"], r["number"], r["task"], *r["how_counted"][len(IN_TWO_STATES):].split(", ")): r
            for r in _read(path or WIDTHS_TSV) if r["how_counted"].startswith(IN_TWO_STATES)}


def _state_program(arm, package):
    from changed import runtime
    return "Google's package for Windows" if package else runtime(arm) or arm


def state_line(platform, device, arm, metric, task, earlier, later, package=False):
    """The line for the program timed in the earlier state; None = nobody timed a file of that program both ways for this task and number on this device."""
    from render_leaderboard import place
    return device_lines(platform, device, state_lines).get((device_name(device), place(platform, arm), _state_program(arm, package), NUMBER[metric], task, earlier, later))


@functools.cache
def sampler_lines(path=None):
    return {(r["measured_on"], r["processor"], r["runtimes"], r["number"], r["task"]): float(r["width_percent"])
            for r in _read(path or WIDTHS_TSV) if r["how_counted"] == TWO_SAMPLERS}


def sampler_line(platform, device, arm, metric, task):
    """The cost in percent of drawing a token here. A measured zero counts too."""
    from changed import runtime
    from render_leaderboard import place
    key = device_name(device), place(platform, arm), runtime(arm) or arm, NUMBER[metric], task
    return device_lines(platform, device, sampler_lines).get(key, SAMPLER_PERCENT)


@functools.cache
def prompt_lines(path=None):
    return {(r["measured_on"], r["processor"], r["runtimes"], r["number"], r["task"]): float(r["width_percent"])
            for r in _read(path or WIDTHS_TSV) if r["how_counted"] == TWO_PROMPTS}


def prompt_line(platform, device, arm, metric, task, package=False):
    """The gain measured with this program on this processor of the device, 0 where nobody measured it. No other device stands in for it."""
    from render_leaderboard import place
    if metric not in ("prefill_tps", "ttft_ms"):
        return 0
    return device_lines(platform, device, prompt_lines).get((device_name(device), place(platform, arm), _state_program(arm, package), NUMBER[metric], task), 0)


def device_name(device):
    """The name of a device in this file."""
    return next((words for begins, words in DEVICES if device == begins or not begins.startswith("Mac") and device.startswith(begins)), device)


def _place(platform, runtime):
    if runtime in PLACES:
        return runtime
    from changed import processor
    return processor(platform, runtime)


def line(platform, runtime, metric, task="", device=""):
    place = _place(platform, runtime)
    table = device_lines(platform, device, lines)
    at = [(KIND.get(platform, platform), p, NUMBER[metric], task_kind(task)) for p in (place, place.split()[-1])]       # an integrated GPU has the line of the GPU
    found = next((table[k] for k in at if k in table), None)
    if found and platform == "mac" and device and device_name(device) not in found["measured_on"].split(", "):
        return None
    return found


def width(platform, runtime, metric, task="", device=""):
    """The width in percent. platform, metric and task as device-runs.csv writes them; without a task, that of a text of 1,000 tokens and more."""
    found = line(platform, runtime, metric, task, device)
    if found:
        return float(found["width_percent"])
    return plain(_place(platform, runtime), NUMBER[metric]) if platform == "android" else ELSEWHERE


def said(platform, runtime, metric, task="", device=""):
    """The width in words, with what a page has to add where nobody has measured it."""
    found = line(platform, runtime, metric, task, device)
    return f"{width(platform, runtime, metric, task, device):g} %" + ("" if found and int(found["sets"]) else ", not measured yet")


# ---------------------------------------------------------------- the count

def apart(a, b):
    return (max(a, b) / min(a, b) - 1) * 100


def move(values):
    """How far one half of the launches lies from the other, in percent."""
    return apart(statistics.median(values[::2]), statistics.median(values[1::2]))


def one_in_twenty(moves):
    """The smallest multiple of 5 % that at most one move in twenty lies past; "" without moves."""
    if not moves:
        return ""
    percent = 5
    while sum(m > percent for m in moves) > len(moves) // 20:
        percent += 5
    return percent


def launches(rows):
    """The passes of each launch, in time order. On a Mac, an iPhone and Linux a cold pass begins a launch, or every pass is one where the program is started
    anew for each. On a PC the passes of a launch have one start time. On Android each pass has a record of its own, <name>_iter<n>, and those of one launch
    have one name."""
    out, began = [], None
    for r in sorted(rows, key=lambda r: (r["timestamp"], int(r.get("launch_pass") or 0))):
        when = (r["source"], r["timestamp"])
        if r["platform"] in ("mac", "ios", "linux") and not (_alone(r) if r["platform"] == "mac" else r["runtime"].startswith("executorch")):
            new = began is None or r["cold_run"] == "True"
        elif r["platform"] == "android" and re.search(r"_iter\d+", r["source"]):
            when = re.sub(r"_iter\d+", "", r["source"])
            new = when != began
        else:
            new = when != began
        if new:
            out.append([])
        out[-1].append(r)
        began = when
    return out


def numbers(at, rows):
    """(what the page's number is the speed of, the three numbers) of these rows, as the pages read them."""
    import regression_watch as watch
    from render_leaderboard import arm_row
    a = arm_row(rows)
    regime, decode, _, _ = watch.headline(at["platform"], at["task"], a)
    return regime, {"decode_tps": decode, "prefill_tps": a["prefill"], "ttft_ms": a["ttft"]}


def left_out(root=ROOT):
    """(campaign, runtime or processor) of the sessions that count nowhere: something else took the computer, or it was a check; "*" = all of the campaign."""
    out = set()
    for name, column in (("conditions-left-out.tsv", "runtime"), ("disturbed-runs.tsv", "place")):
        with open(os.path.join(root, "devices", name), newline="", encoding="utf-8") as fh:
            out |= {(r["campaign"], r[column]) for r in csv.DictReader(fh, delimiter="\t") if r.get("number", "all") == "all"}
    return out


def sets(rows, without=frozenset()):
    """One dict for each number of each set of four launches or more, and for each step of the short chat from one session to the next.
    A row made twice gives its last attempt. without: left_out()."""
    rows = prompt_clock.as_reported(rows)
    from changed import processor, runtime
    import render_leaderboard as board
    groups, days = collections.defaultdict(list), collections.defaultdict(list)
    for r in rows:
        if r.get("made_again") == "first":
            continue
        name = os.path.basename(r["campaign"])
        if r["timestamp"] and r["engine_version"] and not without & {(name, "*"), (name, r["runtime"]), (name, processor(r["platform"], r["runtime"]))}:
            groups[tuple(r[k] or "" for k in SET), board.program(r), board.text_prompt(r)].append(r)
    for (key, mode, _), some in groups.items():
        at = dict(zip(SET, key))
        kind, place, task = KIND.get(at["platform"], at["platform"]), processor(at["platform"], at["runtime"]), task_kind(at["task"])
        day = min(r["timestamp"] for r in some)[:10]
        one = {"device_kind": kind, "processor": place, "task": task, "runtime": runtime(at["runtime"]) or at["runtime"], "file": at["model_file"].split("/")[-1], "day": day,
               "device": device_name(at["device"]), "set": os.path.basename(at["campaign"])}
        if task == CHAT and day >= NEXT_SINCE:
            days[(mode,) + key[:-1] + tuple(" / ".join(sorted({r.get(k) or "" for r in some})) for k in WAY)].append((day, numbers(at, some)[1], one))
        if task == CHAT and day < CHAT_SINCE.get(kind, ""):
            continue
        started = launches(board._allow_cache_builds(some) if (kind, place) in WITH_THE_BUILDER else some)
        if len(started) < 4:
            continue
        regime, values = numbers(at, some)[0], collections.defaultdict(list)
        for passes in started:
            same, got = numbers(at, passes)
            if same == regime:
                for metric, value in got.items():
                    if value:
                        values[metric].append(float(value))
        for metric, vs in values.items():
            if len(vs) >= 4:
                yield {**one, "how": WITHIN, "number": NUMBER[metric], "move": round(move(vs), 1),
                       "launches": " against ".join(", ".join(f"{v:.4g}" for v in half) for half in (vs[::2], vs[1::2]))}
    for some in days.values():
        some.sort(key=lambda x: x[0])
        for metric, name in NUMBER.items():
            shown = [(day, float(got[metric]), one) for day, got, one in some if got[metric]]
            for (day, a, prior), (then, b, one) in zip(shown, shown[1:]):
                if day != then:
                    yield {**one, "set": prior["set"] + " and " + one["set"], "how": NEXT, "number": name, "move": round(apart(a, b), 1), "launches": f"{a:.4g} on {day}, then {b:.4g}"}


def beside(key, table):
    """The width of a place that nobody has counted: the widest of its neighbours' under OWN, which are the other processors of the same devices or
    the same processor of the devices that BESIDE names. table: {key: line}."""
    kind, place, number, task = key
    near = [(k, place) for k in BESIDE[kind]] if kind in BESIDE else [(kind, p) for p in PLACES if p != place]
    return max((float(at["width_percent"]) for k, p in near if (at := table.get((k, p, number, task))) and float(at["width_percent"]) < OWN), default=None)


def counted(found, old):
    """Count each short chat from its group. Text widths are set by hand."""
    for key, was in old.items():
        mine = [x for x in found if (x["device_kind"], x["processor"], x["number"], x["task"]) == key]
        some = [x for x in mine if x["how"] == WITHIN]
        if len(some) < FEWEST:
            some = [x for x in mine if x["how"] == NEXT]
            some = some if len(some) >= FEWEST else []
        top = max(some, key=lambda x: (x["move"], x["day"], x["file"]), default={})
        how = some[0]["how"] if some else NOT_COUNTED
        limit = one_in_twenty([x["move"] for x in some])
        percent = was["width_percent"]
        if key[3] == CHAT:
            fallback = plain(key[1], key[2]) if key[0] == "Android" else ELSEWHERE
            percent = limit or fallback
        if some and "--sources" in sys.argv:
            source = sorted(some, key=lambda x: -x["move"])[len(some) // 20]
            print("SOURCE", json.dumps([*key, "{runtime} {set} {launches}".format(**source)]))
        past = [x for x in some if x["move"] > float(percent)]
        note = "" if key[0] == "Android" else was.get("note") or ""
        # Keep the written explanations for texts. Refresh any note made from the count.
        prefix = "The difference exceeded the text width in "
        if note.startswith(prefix):
            note = ""
        if key[3] == TEXT and limit and limit > 2 * float(percent) and not note:
            names = ", ".join(sorted({x["runtime"] for x in past}))
            note = f"{prefix}{len(past)} of {len(some)} sets ({names}). The largest difference was {top['move']:g} %."
        yield {**{k: was[k] for k in ("device_kind", "processor", "number", "task")}, "width_percent": str(percent),
               "sets": len(some), "sets_past_the_width": len(past),
               "how_counted": how, "one_in_twenty_lies_past_percent": limit, "measured_on": ", ".join(sorted({x["device"] for x in some})),
               "with_the_launch_that_built_the_cache": "yes" if how == WITHIN and key[:2] in WITH_THE_BUILDER else "",
               "runtimes": ", ".join(sorted({x["runtime"] for x in some})), "model_files": len({x["file"] for x in some}), "days": len({x["day"] for x in some}), "largest_percent": top.get("move", ""),
               **{f"largest_{k}": top.get(k, "") for k in ("file", "device", "day", "launches")}, "note": note}


def _settings(row, both=False):
    """The same LiteRT-LM file has the same default whether or not a run named it. Keep a forced pick
    apart for the state lines. Only the sampler comparison itself puts the two together."""
    settings = (row.get("run_settings") or "").split("; ")
    omit = ("sampler=",) if both else ("sampler=model file", "sampler=engine-default")
    return "; ".join(s for s in settings if not s.startswith(omit))


def state_moves(rows, without=frozenset()):
    """One dict for each move of one number between two states: one program, version, file, task and context on one device, measured in the same way but for the
    state, in two sets of runs or in one whose launches made both kinds of passes. Each set gives the number the tables show and the other pass where its launches
    made one. A set without the file's sha256 also stands against one with it, where the file had that one content over the days of both. A mixture of
    experts that read one repeated token gives its reply speed alone. without: left_out()."""
    import public_files
    rows = prompt_clock.as_reported(rows)
    import render_leaderboard as board
    alike, groups = tuple(k for k in (*SET, *WAY) if k not in ("campaign", "harness_stamp")), collections.defaultdict(lambda: collections.defaultdict(list))
    for r in rows:
        name = os.path.basename(r["campaign"])
        if r["timestamp"] and r["engine_version"] and not without & {(name, "*"), (name, r["runtime"]), (name, board.place(r["platform"], r["runtime"]))}:
            groups[tuple(_settings(r) if k == "run_settings" else r.get(k) or "" for k in alike), board.program(r), board.text_prompt(r)][name].append(r)
    by_file, sha_at = collections.defaultdict(dict), alike.index("model_sha256")
    for (key, program, text), campaigns in groups.items():
        at, timed = dict(zip(alike, key)), []
        plat, arm, task = at["platform"], at["runtime"], at["task"]
        for name, some in campaigns.items():
            day, last, a = min(r["timestamp"] for r in some)[:10], max(r["timestamp"] for r in some)[:10], board.arm_row(some)
            timed.append((board.headline_state(plat, task, a), day, name, last, {m: board.ordered_number(plat, task, (arm, a), m) for m in NUMBER}))
            warm = board._reads_warm(plat, task, a)
            if warm and any(r["cold_run"] == "True" for r in some):
                a = board.arm_row(some, first=True)
                timed.append((a["cold_state"], day, name, last, {"decode_tps": a["cold_median"], "prefill_tps": a["prefill_ordered"], "ttft_ms": a["ttft"]}))
            elif not warm and any(r["cold_run"] == "False" for r in some):
                a = board.arm_row(some, later=True)
                timed.append((a["warm_state"], day, name, last, {"decode_tps": a["warm"], "prefill_tps": a["prefill_ordered"], "ttft_ms": a["ttft"]}))
        for metric in NUMBER if timed else ():
            if board.one_token_prompt(task, arm, a, metric):
                for *_, values in timed:
                    values[metric] = None
        by_file[key[:sha_at] + key[sha_at + 1:], program, text][at["model_sha256"]] = [x for x in timed if x[0] in STATES]
    for (key, (package, _), _), contents in by_file.items():
        at = dict(zip(alike[:sha_at] + alike[sha_at + 1:], key))
        plat, arm, task = at["platform"], at["runtime"], at["task"]
        order = lambda x: (STATES.index(x[0]), *x[1:3])  # noqa: E731
        pairs = [pair for timed in contents.values() for pair in itertools.combinations(sorted(timed, key=order), 2)]
        for sha, timed in contents.items() if "" in contents else ():
            for two in itertools.product(contents[""], timed) if sha else ():
                if public_files.one_content(at["model_id"], at["model_file"], min(x[1] for x in two), max(x[3] for x in two)) == sha:
                    pairs.append(tuple(sorted(two, key=order)))
        for (one, _, name, _, before), (other, day, its, _, after) in pairs:
            for metric, number in NUMBER.items() if one != other else ():
                if before[metric] and after[metric]:
                    yield {"device_kind": KIND.get(plat, plat), "processor": board.place(plat, arm), "number": number, "task": task, "states": f"{one}, {other}", "device": device_name(at["device"]),
                           "runtime": _state_program(arm, package), "file": at["model_file"].split("/")[-1], "day": day, "move": apart(before[metric], after[metric]),
                           "launches": " against ".join(f"{v:.{0 if v >= 1000 else 1 if v >= 10 else 2}f} in {where}" for v, where in ((before[metric], name), (after[metric], its)))}


def sampler_moves(rows, without=frozenset()):
    """One file and build in one session, the two ways in turn. Compare the counted passes only."""
    rows = prompt_clock.as_reported(rows)
    import render_leaderboard as board
    from changed import runtime
    groups = collections.defaultdict(lambda: ([], []))
    for r in rows:
        stamp, arm, plat = r.get("harness_stamp") or "", r["runtime"], r["platform"]
        if not arm.startswith("litert-lm") or not (pick := sampler_of(r)):
            continue
        name = os.path.basename(r["campaign"])
        if without & {(name, "*"), (name, arm), (name, board.place(plat, arm))}:
            continue
        # The forced task records the file setting without a sampler suffix. Keep every other part of the stamp.
        alike = dict(r, run_settings=_settings(r, both=True), harness_stamp=stamp.replace("+litert-top1", "").replace("+litert-file-sampler", ""))
        file, top = groups[tuple(alike.get(k) for k in (*SET, *WAY))]
        (top if pick == "top1" else file).append(r)
    for file, top in groups.values():
        if not file or not top:
            continue
        r = file[0]
        plat, arm, task = r["platform"], r["runtime"], r["task"]
        a, b = board.arm_row(file), board.arm_row(top)
        if not a["sampler"] or board.unlike_states(plat, task, (arm, a), (arm, b)) or not board._in_turns(a, b):
            continue
        for metric, number in NUMBER.items():
            v, w = (board.ordered_number(plat, task, (arm, x), metric) for x in (a, b))
            if v and w:
                yield {"device_kind": KIND.get(plat, plat), "device": device_name(r["device"]), "processor": board.place(plat, arm),
                       "runtime": runtime(arm) or arm, "task": task, "states": "", "number": number, "move": apart(v, w),
                       "file": os.path.basename(r["model_file"]), "day": r["timestamp"][:10],
                       "launches": f"file {v:g} against top-1 {w:g} in {os.path.basename(r['campaign'])}"}


def prompt_moves(rows, without=frozenset()):
    """One file and build, the same counted state, with only the fixed-length prompt changed between turns."""
    rows = prompt_clock.as_reported(rows)
    import render_leaderboard as board
    groups = collections.defaultdict(lambda: ([], []))
    for r in rows:
        arm, plat, task = r["runtime"], r["platform"], r["task"]
        if not task.startswith(board.PROTOCOL_TASK_PREFIX) or board.engine_of(arm) != "litert-lm":
            continue
        name = os.path.basename(r["campaign"])
        if without & {(name, "*"), (name, arm), (name, board.place(plat, arm))}:
            continue
        stamp = (r.get("harness_stamp") or "").replace(board.TEXT_PROMPT, "")
        alike = dict(r, harness_stamp=stamp, run_settings=_settings(r))
        key = tuple(alike.get(k) for k in (*SET, *WAY)), board.of_package(r)
        groups[key][board.text_prompt(r)].append(r)
    for (_, package), (fill, text) in groups.items():
        if not fill or not text:
            continue
        r = fill[0]
        plat, arm, task = r["platform"], r["runtime"], r["task"]
        a, b = board.arm_row(fill), board.arm_row(text)
        if board.one_token_prompt(task, arm, a, "prefill_tps") or board.unlike_states(plat, task, (arm, a), (arm, b)) or not board._in_turns(a, b):
            continue
        own = [1000 * x["prompt_tokens"] / x["prefill"] if x["prompt_tokens"] and x["prefill"] else None for x in (a, b)]      # LiteRT-LM's own prompt times in ms
        for metric, number in NUMBER.items():
            v, w = (board.ordered_number(plat, task, (arm, x), metric) for x in (a, b))
            if not v or not w or metric != "decode_tps" and None in own:
                continue
            # As for a row's spread, take the full range of the counted passes as a percentage of their median.
            spreads = [100 * (span[1] - span[0]) / value for x, value in ((a, v), (b, w)) if (span := x["ranges"][metric])]
            said = f"repeated {v:g} against text {w:g}"
            if metric != "decode_tps":
                # Only the prompt itself can gain from the repeated token. The wait that a table prints also holds an upper bound of the first step, and
                # that bound counts the time in which the message is made into tokens.
                spreads = [100 * (span[1] - span[0]) / x["prefill"] for x in (a, b) if (span := x["shown_ranges"]["prefill_tps"])]
                said = f"LiteRT-LM's own prompt time, repeated {own[0]:.4g} ms against text {own[1]:.4g} ms"
                v = v if metric == "ttft_ms" else 1000 * a["prompt_tokens"] / v
                w = v + own[1] - own[0]
            text_faster = w > v if metric == "decode_tps" else w < v
            yield {"device_kind": KIND.get(plat, plat), "device": device_name(r["device"]), "processor": board.place(plat, arm),
                   "runtime": _state_program(arm, package), "task": task, "states": "", "how": TWO_PROMPTS, "number": number,
                   "move": 0 if text_faster else max([apart(v, w), *spreads]),
                   "file": os.path.basename(r["model_file"]), "day": r["timestamp"][:10],
                   "launches": f"{said} in {os.path.basename(r['campaign'])}"}


def states_counted(moves):
    """The largest move and its line, both written to one decimal."""
    groups = collections.defaultdict(list)
    for x in moves:
        how = IN_TWO_STATES + x["states"] if x["states"] else x.get("how", TWO_SAMPLERS)
        groups[x["device_kind"], x["device"], x["processor"], x["runtime"], x["task"], how, x["number"]].append(x)
    for (kind, device, place, name, task, how, number), some in sorted(groups.items()):
        top = max(some, key=lambda x: (x["move"], x["day"], x["file"], x["launches"]))
        yield {"device_kind": kind, "processor": place, "number": number, "task": task, "width_percent": f"{(1 if how == TWO_SAMPLERS else STATE_ROOM) * top['move']:.1f}", "sets": len(some), "sets_past_the_width": 0,
               "how_counted": how, "measured_on": device, "runtimes": name, "model_files": len({x["file"] for x in some}), "days": len({x["day"] for x in some}),
               "largest_percent": f"{top['move']:.1f}", **{f"largest_{k}": top[k] for k in ("file", "device", "day", "launches")}}


def write(stream, rows):
    if rows:
        out = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n", restval="")
        out.writeheader()
        out.writerows(rows)


def write_group(path, rows, template, without):
    """Only measured lines of this group can supply a neighbour's width. Runs marked with forms= fill no cell. They give their own lines alone."""
    from bench_common import in_cells, of_sessions_that_count
    cells, trials = in_cells(rows), of_sessions_that_count(rows)
    table = dict(zip(template, counted(list(sets(cells, without)), template)))
    measured = {key: r for key, r in table.items() if r["sets"]}
    for key, r in table.items():
        if not r["sets"] and (key[3] == CHAT or key[0] == "Android"):
            percent = beside(key, measured)
            if percent is None:
                r["how_counted"] = PLAIN
            else:
                r["width_percent"] = f"{percent:g}"
    result = [*table.values(), *states_counted(state_moves(cells, without)), *states_counted(sampler_moves(trials, without)), *states_counted(prompt_moves(trials, without))]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        write(fh, result)


def rebuild(rows, public_path, local_path, without):
    public, local = [], []
    for row in rows:
        group = local if local_phone(row["platform"], row["device"]) else public
        group.append(row)
    template = lines(public_path)
    write_group(public_path, public, template, without)
    if local:
        phones = {k: r for k, r in template.items() if k[0] == "Android"}
        write_group(local_path, local, phones, without)
    lines.cache_clear()
    state_lines.cache_clear()
    sampler_lines.cache_clear()
    prompt_lines.cache_clear()


def main(argv=None):
    from bench_common import in_cells
    with open(os.path.join(ROOT, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
        every = list(csv.DictReader(fh))
    args = sys.argv[1:] if argv is None else argv
    if "--own" in args:
        kinds = {KIND.get(r["platform"], r["platform"]) for r in in_cells(every)}
        write_group(WIDTHS_TSV, every, {k: v for k, v in lines().items() if k[0] in kinds}, left_out())
    elif "--moves" in args:
        write(sys.stdout, [dict(x, move=f"{x['move']:.1f}") for x in state_moves(in_cells(every), left_out())])
    else:
        rebuild(every, WIDTHS_TSV, LOCAL_TSV, left_out())


if __name__ == "__main__":
    main()

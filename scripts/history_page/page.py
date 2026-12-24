"""The page: one self-contained HTML file, readable without JavaScript, on a phone and in dark mode.

standings.py and news.py say what is true; this file only says it in HTML. Every text on the page is written here or in
words.py. Without a subject (--subject) it takes no side: no runtime is marked, and none is the one the others are
compared with.
"""
import collections
import datetime
import html
import json
import os
import re

import cpu_library
import digest
import fastest_forms
import records
import profile_next
import render_leaderboard as judge
from bench_common import (KNOWN_WRONG, KNOWN_WRONG_AT, KNOWN_WRONG_HEAD, build_words, bandwidth_ceiling, share_of_rows, bandwidth_utilization,
                          fmt_bw, logical_model)
import standings as S
import steps
from names import COLOURS, OTHER_COLOUR, device_name, runtime_of, same_version, shown_model, version_key, version_name
from cloud_week.settings import NOT_MEASURED
from news import CALLED, FIRST_ANSWERS
import same_way
from regression_rule import SPREAD_FLAG, unconfirmed
from words import (ANSWERS, METRIC, SHORT_RULE, change_words, day, days, few_runs, how_measured, listing, lower, not_decided_yet, number, recovered,
                   pass_words, plural, processor_of, rule_sentences, sentence, size_of, speed_name, standing_words, task_name, task_words,
                   why_no_order, with_version, cut_name, who)

HERE = os.path.dirname(os.path.abspath(__file__))
RIVALS_PER_TABLE = 3
CHANGES_SHOWN = 12
BOARD_ROWS = 4    # the numbers a side that the board at the top draws
SYSTEMS = {"android": "Android", "ios": "iOS", "mac": "macOS", "linux": "Linux"}
MARKED = None   # the runtime whose columns and lines stand out (--subject); None = none does
REPOSITORY = "https://github.com/john-rocky/edge-llm-bench"
MEMORY_PAGE = REPOSITORY + "/blob/main/methodology/memory.md#peak-memory"   # what each program's memory number counts
WORDS_PAGE = REPOSITORY + "/blob/main/docs/what-the-numbers-mean.md"
BUILD_WORDS = "more than three times as fast"       # what a reason says of llama.cpp's Snapdragon build (render_leaderboard._build_question)
BUILD_PAGE = REPOSITORY + "/tree/main/results/trials/2026-12-23-llama.cpp-files-s26-cpu"        # the runs behind it
LISTED = {}     # sitting -> the lines of the lists it ran (records.Folder.commands), for a point's file=


def esc(text):
    """Text as HTML. A number stays on one line with its % sign and with the word run."""
    text = re.sub(r"(?<=\d) (?=%|runs?\b)", "\u00a0", "" if text is None else str(text))
    return html.escape(text, quote=True)


def column(metric):
    """The name over a column of numbers. Memory's says on a page of its own what it counts."""
    name = esc(METRIC[metric][0])
    return f'<a href="{MEMORY_PAGE}">{name}</a>' if metric == "mem_peak_mb" else name


def slug(*parts):
    return re.sub(r"[^a-z0-9]+", "-", " ".join(str(p) for p in parts).lower()).strip("-")


def title(data):
    return f"{data['subject']} beside other runtimes: speed on real devices" if data["subject"] else \
        "Language models on real devices: how fast each runtime is"


def render(data, extra=""):
    """The whole document. extra = an HTML fragment for its own section before the foot."""
    global MARKED, LISTED
    MARKED, LISTED = data["subject"], data["folder"].commands
    for (_, device, processor, task), rows in data["tables"].items():
        for count, row in enumerate(rows, 1):
            row["id"] = slug(device, processor, task, count)   # the anchor of its commands and records
    for (_, device, processor, task), rows in data["pairs"].items():
        for count, row in enumerate(rows, 1):
            row["id"] = slug(device, processor, task, "helper", count)
    body = [top(data)]
    notes = [data["folder"].sessions.get(key, {}).get("list") for key in data["last"]]
    body += [f'<p>{esc(note)}</p>' for note in sorted({item["omitted"] for item in notes if isinstance(item, dict) and item.get("omitted")})]
    if data["lines"]:
        body += [stand(data), changed(data)]
        body += [device_section(data, *key) for key in devices_of(data)]
    body += [not_measured(data), failed_runs(data)]
    if extra:
        body.append(f"<section>{extra}</section>")
    body.append(foot(data))
    css, js = (open_text(name) for name in ("style.css", "script.js"))
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{esc(title(data))}</title>\n<style>\n{css}</style>\n</head>\n<body>\n<main>\n"
            + "\n".join(part for part in body if part) + f"\n</main>\n<script>\n{js}</script>\n</body>\n</html>\n")


def open_text(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return fh.read()


def device_words(data, device):
    name, note = device_name(device, data["folder"].sessions.values())
    return f"{name} ({note})" if note else name


def ran(data, line):
    """Did the last run measure this line, in its newest version or in an older one?"""
    return any(p["sitting"] in data["last"] for p in line["every"])


def devices_of(data):
    """The devices of the page, the ones of the last run first."""
    found = {}
    for (platform, device, _, _), rows in (*data["tables"].items(), *data["pairs"].items()):
        fresh = any(ran(data, line) for row in rows for line in row["cells"].values())
        found[(platform, device)] = found.get((platform, device), False) or fresh
    return sorted(found, key=lambda k: (not found[k], device_words(data, k[1])))


def processor_order(processor):
    return {"CPU": 0, "GPU": 1, "NPU": 2}.get(processor, 3)


def row_label(row):
    return f"{shown_model(row['model'])} {row['label']}".strip()


def where_words(data, row):
    """'Galaxy S26 (SM-S942Q), CPU; 1,024 tokens in, 256 tokens out'."""
    return f"{device_words(data, row['device'])}, {row['processor']}; {lower(task_words(row['task'], [row])[0])}"


def marked(runtime, *classes):
    """The class of a runtime's heading: the one the page was asked to mark (--subject) stands out."""
    classes = [c for c in (*classes, "ours" if MARKED and runtime.startswith(MARKED) else "") if c]
    return f' class="{" ".join(classes)}"' if classes else ""


def name_html(runtime):
    """A runtime's name that breaks between its words only, not at the hyphen of LiteRT-LM."""
    return " ".join(f'<span class="nb">{esc(word)}</span>' for word in runtime.split(" "))


def colour(runtime):
    """The class of a runtime's colour: its own, whichever runtime the page is about."""
    return next((css for name, css in COLOURS.items() if runtime.startswith(name)), OTHER_COLOUR)


# The head of the reply speed, where it is shown with its share of the memory's bandwidth.
BANDWIDTH_HEAD = ("Under a speed: how much of the memory's bandwidth that speed already uses (an estimate). Far below 100 %, it may still "
                  "get faster; near 100 %, hardly with the same model file and no helper model.")
A_SHARE = '<span class="share">'


def bandwidth_head(metric, under):
    """The line at the head of a reply speed where what stands under it (under) has a share; "" everywhere else. A table's
    caption is as wide as its table: without
    a width of its own the line ran past the edge of a narrow screen."""
    wide = "display:block;max-width:calc(100vw - 72px)"
    return f'<small style="{wide}">{esc(BANDWIDTH_HEAD)}</small>' if metric == "decode_tps" and A_SHARE in under else ""


def share_of_bandwidth(point, notes):
    """The line under a reply speed: the share by the function and the two tables behind the `bw` number
    (bench_common.share_of_rows; devices/memory-bandwidth.json, models/artifact-bytes.json). Where the function
    gives none, nothing stands at the number: the notes keep the reason and say it once below the table."""
    listed = next((c["opts"].get("file", "") for c in LISTED.get(point["sitting"], [])
                   if (c["arm"], c["model_id"], c["task"]) == (point["arm"], point["model_id"], point["task"])), "")
    file = point["file"] or listed
    used = share_of_rows(point["decode_tps"], point["arm"], point["model_id"], point["device"], point["platform"], point["file"],
                         point["captured"], point["sha256"], listed)
    which = (point["model_id"], os.path.basename(file))
    if used:
        notes.size(which, True)
        return f'{A_SHARE}bandwidth {esc(fmt_bw(used))}</span>'
    if "-drafter-on" in point["arm"]:
        notes.say("With a helper model one pass over the file gives several tokens, so those speeds say nothing of the bandwidth.")
    elif logical_model(point["model_id"]).endswith("(MoE)"):
        notes.say("A mixture-of-experts model reads only a part of its file for one token, so no share is given for it.")
    elif not bandwidth_ceiling(point["device"])[0]:
        notes.say("The memory bandwidth of this device is not known, so no share of it is given.")
    else:
        notes.size(which, False)
    return ""


class Notes:
    """The numbered notes under one table. The same text keeps its number; `about` is a heading several notes share."""

    def __init__(self, data=None):
        self.data = data
        self.found = []
        self.sizes = {}   # model file of a reply speed -> is the number of bytes a token reads from it recorded
        self.said = []    # what else keeps a share of the bandwidth away, one sentence each

    def size(self, which, recorded):
        self.sizes[which] = recorded and self.sizes.get(which, True)

    def say(self, text):
        if text not in self.said:
            self.said.append(text)

    def share_line(self):
        """For how many model files of the table the size is recorded, and what else keeps a share away; "" when nothing does."""
        known, files = sum(self.sizes.values()), len(self.sizes)
        count = ""
        if known < files == 1:
            count = "The size of the model file here is not recorded, so its speeds stand without a share of the memory's bandwidth."
        elif not known and files:
            count = (f"A share of the memory's bandwidth needs the size of the model file, which is not recorded for any of the "
                     f"{files} files here, so their speeds stand without one.")
        elif known < files:
            count = (f"A share of the memory's bandwidth needs the size of the model file, which is recorded for {known} of the "
                     f"{files} files here; a speed of another file stands without one.")
        return " ".join(t for t in (count, *self.said) if t)

    def mark(self, text, about=""):
        if (about, text) not in self.found:
            self.found.append((about, text))
        return f"<sup>{self.found.index((about, text)) + 1}</sup>"

    def no_order(self, row, runtime, metric):
        """The mark at a number that has no order with that of the runtime it would be compared with, or ''. The note gives
        the first reason; the entry of the model has them all (reasons_block)."""
        why = [reason for reason in S.no_order(row, runtime, metric) if reason[0] not in (judge.SAMPLER_COST, judge.NO_RELEASE)]
        if not why:
            return ""
        more = "" if len(why) == 1 else ", and other reasons: see the model's entry below"
        return self.mark(sentence(why_no_order(why[:1], row["against"], runtime) + more), f"{row['against']} and {runtime} are not ranked")

    def faster_form(self, point, metric):
        """The mark at a number whose runtime has a faster public form that is faster at this, or ''."""
        form = S.faster_form(point)
        if not form or metric not in form.gains:
            return ""
        if self.data and form.line["proof"] == fastest_forms.MAKERS:
            name = form.line["name"]
            if where := self.file_row(point, metric, name):
                return self.mark(f"The faster file is {name}. {where}", "Not measured in the fastest public form")
        return self.mark(fastest_forms.sentence(form, judge.runtime_name(point["arm"])), "Not measured in the fastest public form")

    def memory_apart(self, point, metric):
        """The mark at a memory that is compared with nothing, and why, or ''. Nothing compares it (regression_watch.compares)."""
        return self.mark(judge.MEM_APART[point["mem_apart"]]) if metric == "mem_peak_mb" and point["mem_apart"] else ""

    def file_row(self, point, metric, name):
        """Look for this exact file on the device, preferring the same test and processor."""
        found = []
        for tables in (self.data["tables"], self.data["pairs"]):
            for (_, device, processor, task), rows in tables.items():
                if device != point["device"]:
                    continue
                for row in rows:
                    for line in (*row["cells"].values(), *row["older"]):
                        p = line["current"]
                        if os.path.basename(p["file"]) != name or not S.regression_value(p, metric):
                            continue
                        test = task_words(task, [row])[0]
                        where = f"See {line['runtime']} in the {row_label(row)} row on the {digest.device(self.data, device)}, {processor}, {test}."
                        found.append((task != point["task"], p["arm"] != point["arm"], where))
        return min(found)[-1] if found else ""

    def html(self):
        groups = {}
        for count, (about, text) in enumerate(self.found, 1):
            groups.setdefault(about, []).append(f"<li><sup>{count}</sup> {esc(text)}</li>")
        line = self.share_line()
        return (f'<p class="soft">{esc(line)}</p>' if line else "") + "".join(f'<div class="notes">{f"<p>{esc(about)}:</p>" if about else ""}<ul>{"".join(found)}</ul></div>'
                       for about, found in groups.items())


# ---------------------------------------------------------------- the top

def top(data):
    out = [f"<h1>{esc(title(data))}</h1>"]
    # what the run did not do: before any number, for a reader takes the numbers below for the whole
    less = "".join(f"<li>{esc(words)}</li>" for words in data["less"])
    less = f'<div class="notes"><p>The last run measured less than was asked:</p><ul>{less}</ul></div>' if less else ""
    if not data["lines"]:
        return "\n".join(out + [f"<p>{esc(empty_reason(data))}</p>", less])
    out.append(board(data))
    fresh = [line for line in data["lines"] if ran(data, line)]
    families = sorted({line["family"] for line in fresh}, key=lambda name: (name != data["subject"], name))
    names = [f'<a href="#{slug(device)}">{esc(device_words(data, device))}</a>' for _, device in devices_of(data)
             if any(line["device"] == device for line in fresh)]
    several = len(families) > 1
    if families:
        out.append(f"<p>{esc(listing(families))}: {'programs that run' if several else 'a program that runs'} a language model on the device "
                   f"itself{', each one with the same models on the same device' if several else ''}. Last run: "
                   f"<b>{esc(days(data['first_day'], data['last_day']))}</b> on {listing(names)}.</p>")
    if data["folder"].note:
        out.append(f'<p>{esc(data["folder"].note)}</p>')
    if less:
        out.append(less)
    if cut := digest.cut_line(data):
        out.append(f'<p>{esc(cut)} <a href="#not-measured">Details</a>.</p>')
    few = digest.cases(data)
    if 1 < len(few) <= digest.FEW:
        out.append(f"<p>With {esc(task_words(S.HEAD_TASK)[0])}:</p><ul>" + "".join(f"<li>{esc(digest.case_words(data, row))}.</li>" for row in few) + "</ul>")
    else:
        out.append(f"<p>{esc(digest.headline(data))}</p>")
    same = [c for c in data["changes"]["new"] if c["same"]]
    found, unlike = [c for c in data["changes"]["new"] if not c["line"]["own"] and not c["same"]], [c["same"] for c in data["changes"]["unlike"]]
    undecided, own = data["changes"]["open"], [c for c in data["changes"]["new"] if c["line"]["own"] and not c["same"]]
    more = "".join(f' <a href="#changed">{plural(unlike.count(same), "number")} could not be compared with {what}</a>.' for same, what in AGAINST if same in unlike)
    if undecided:
        down, up = (digest.numbers([c for c in undecided if (c["pct"] < 0) is side]) for side in (True, False))
        yet = " yet" if all(c.get("waits") for c in undecided) else ""
        more += (f' <a href="#changed">{plural(digest.numbers(undecided), "number")} moved by more than {SPREAD_FLAG:g} %, but cannot be decided{yet}</a>: '
                 f"{down} for the worse, {up} for the better.")
    if few := data["changes"]["few"]:
        more += f' <a href="#changed">Cannot tell for {plural(digest.numbers(few), "number")}</a>: too few runs.'
    if same:
        more += f' <a href="#changed">{plural(len(same), "number")} fell with the same version</a>, in more than one run in a row.'
    still, gone = ([c for c in data["changes"]["still"] if not c["tell"] and c["past"] is side] for side in (False, True))
    sure = digest.numbers(digest.confirmed(data))
    than = [{"" if c["same"] else f" than {version_name(c['prev_engine'])}" for c in items} for items in (still, gone)]
    than = [found.pop() if len(found) == 1 else "" for found in than]
    for items, words, verbs in ((still, f"still worse{than[0]}, as an earlier run said", ("is", "are")),
                                (gone, f"worse{than[1]} when last measured side by side", ("was", "were")),
                                (data["changes"]["back"], "no longer what an earlier run said", ("is", "are"))):
        if count := digest.numbers(items):
            more += f' <a href="#changed">{plural(count, "number")} {verbs[count > 1]} {words}</a>.'
    sure = f'<a href="#changed"><b>{plural(sure, "number")} worse, confirmed by a second session</b></a>' if sure else ""
    if own:
        down, up = (digest.numbers([c for c in own if (c["pct"] < 0) is side]) for side in (True, False))
        more += f' <a href="#changed">Your own build against the release beside it</a>: {plural(down, "number")} worse, {up} better.'
    against = ""
    if moved := data["changes"]["moved"]:
        down, up = (digest.numbers([c for c in moved if (c["pct"] < 0) is side]) for side in (True, False))
        against += f'<a href="#changed">Your own build against the one of the run before</a>: {plural(down, "number")} lower, {up} higher. '
    if files := digest.other_files(data):
        down, up = (digest.numbers([c for c in files if (c["pct"] < 0) is side and abs(c["pct"]) > SPREAD_FLAG]) for side in (True, False))
        against += f'<a href="#changed">Another model file than before</a>: {plural(down, "number")} more than {SPREAD_FLAG:g} % lower, {up} higher. '
    if found:
        worse, better = (digest.numbers([c for c in found if (c["pct"] < 0) is side]) for side in (True, False))
        beside = digest.numbers([c for c in found if c["beside"]])
        how = ("all with both versions side by side" if all(c["beside"] for c in found) else
               "none of them with both versions side by side yet" if not beside else f"{beside} of them with both versions side by side")
        memory = worse and all(c["metric"] == "mem_peak_mb" for c in found if c["pct"] < 0)
        of_what = (", of memory" if worse == 1 else ", all of them memory") if memory else ""
        files = " and model files" if any(c.get("file") for c in found) else ""
        more = f"{more} {against}".rstrip()
        out.append(f'<p>Against older versions{files}: <a href="#changed"><b>{plural(worse, "number")} worse</b>{of_what}, {better} better</a>, {how}.'
                   f'{f" Known before: {sure}." if sure else ""}{more}</p>')
    else:
        words = digest.state(data)[0]
        first, more = (against, more) if "else" in words and not sure else ("", f"{more} {against}".rstrip())     # "nothing else" follows what it leaves out
        out.append(f'<p>{first}Against older versions: {f"{sure}; " if sure else ""}<a href="#changed">{esc(words)}</a>.{more}</p>')
    entries = (("Decode", "how fast the answer is written, in tokens per second. A token is about three quarters of a word. Higher is better."),
               ("Prompt speed", "how fast the question is read, in tokens per second. Higher is better."),
               ("First token", "the time from the question to the first piece of the answer, in milliseconds. Lower is better."),
               ("Memory", "the most the program used in a run, in MB. Lower is better. What is counted differs, so do not compare "
                          "two programs by it. Mac and iPhone: what the system charges to the program while it answers, without the "
                          "weights it reads straight from a file (a few programs on a Mac, ExecuTorch among them: what they "
                          "held in RAM, loading included). Android and Windows: what it held in RAM, loading included; on Android "
                          "part of the GPU's memory is missing. What a GPU held is a second number, never added to the first."),
               ("Bits", "how finely the model file stores each weight. Fewer bits: a smaller file, usually faster, less exact."))
    out.append('<dl class="words">' + "".join(f"<div><dt>{esc(a)}:</dt> <dd>{esc(b)}</dd></div>" for a, b in entries) + "</dl>")
    return "\n".join(out)


# ---------------------------------------------------------------- the changes of speed, as a picture

# how a row of the board is drawn: how sure it is, under its percentage, and in the key
BOARD_KINDS = {"called": ("", "a change: both versions side by side, or the same version again"),
               "between": ("on another day", "a change from an earlier day: the day may be the reason"),
               "open": ("not decided yet", "not decided yet: it waits for a second session")}


def board(data):
    """What got slower and faster, before anything else: a row a number with the two values as bars, their days, the device
    and by how much. Drawn are the changes that count, the falls an earlier run said that still stand, and what
    is told now and waits for a second session; the rest is counted. With a subject the board is the subject's own: another runtime's fall there reads as bad news for it. Speeds only, no memory."""
    found, subject = data["changes"], data["subject"]
    def of_subject(changes):
        return [c for c in changes if c["metric"] in S.SPEEDS and (not subject or c["line"]["family"] == subject)]

    items, still = (of_subject([c for c in some if not c["past"]]) for some in ((*found["new"], *found["open"]), found["still"]))
    if not items and not still:
        return ""
    sides, kinds = [], []
    for worse, way in ((True, "down"), (False, "up")):
        side = [c for c in items if (c["pct"] < 0) == worse]
        called = [c for c in side if c["verdict"] in CALLED]
        # a fall that an earlier run said and that still stands; one number is taken once
        before = digest.others([c for c in still if (c["pct"] < 0) == worse], called)
        rest = digest.others([c for c in side if c["verdict"] not in CALLED], called + before)
        waiting = [c for c in rest if c.get("tell")]
        drawn = board_numbers(called + [dict(c, before=True) for c in before] + waiting)
        shown = drawn[:BOARD_ROWS]
        kinds += [board_kind(c) for c in shown]
        certain, said_before, undecided = digest.numbers(called), digest.numbers(before), digest.numbers(rest)
        count = (f"{certain}, and {said_before} said before" if certain and said_before else str(certain) if certain else
                 f"{said_before}, said before" if said_before else "")
        if undecided:
            count = f"{count}, and {undecided} not decided" if count else f"none certain, {undecided} not decided"
        count = count or "none"
        name = f"{subject} speed {way}" if subject else f"Speed {way}"
        said = f"<ol>{''.join(board_row(data, c) for c in shown)}</ol>" if shown else ""
        if len(drawn) > len(shown):
            said += f'<p class="more"><a href="#changed">{len(drawn) - len(shown)} more</a></p>'
        left = digest.others(rest, waiting)
        first = digest.numbers([c for c in left if FIRST_ANSWERS in c["why"]])
        other = digest.numbers(digest.others(left, [c for c in left if FIRST_ANSWERS in c["why"]]))
        parts = []
        if first:
            parts.append(f"{plural(first, 'number')} of first answers after the start, which decide nothing between two days")
        if other:
            parts.append(f"{other}{' more' if first else ' numbers' if other > 1 else ' number'} that the runs do not decide")
        if parts:
            said += f'<p class="more"><a href="#changed">Not drawn: {esc("; ".join(parts))}</a>.</p>'
        sides.append(f'<div class="side {way}"><h2><span aria-hidden="true">{"▼" if worse else "▲"}</span> {esc(name)}: {count}</h2>{said}</div>')
    key = " &nbsp; ".join(f'<span class="swatch {kind}"></span>{esc(words)}' for kind, (_, words) in BOARD_KINDS.items() if kind in kinds)
    return (f'<div class="board">{"".join(sides)}<p class="soft">{key}{". " if key else ""}Speed in tokens per second; memory is not drawn here. '
            f'<a href="#changed">All changes and the rule</a>.</p></div>')


def board_kind(c):
    return "open" if c["verdict"] not in CALLED else "called" if c["beside"] or c["same"] else "between"


def board_numbers(items):
    """One change a number, the surest and against the latest older version, and in the order the board draws them: what
    counts and was seen side by side, what counts from another day, what waits; in each the largest first."""
    best = {}
    for c in items:
        rank = (c["verdict"] in CALLED, bool(c["beside"] or c["same"]), c["prev"]["captured"], version_key(c["prev_engine"]) or ())
        key = (id(c["line"]), c["metric"])
        if key not in best or rank > best[key][0]:
            best[key] = rank, c
    order = {"called": 0, "between": 1, "open": 2}
    return sorted((c for _, c in best.values()), key=lambda c: (order[board_kind(c)], bool(c.get("before")), -abs(c["pct"])))


def board_row(data, c):
    row, metric, kind, own = c["row"], c["metric"], board_kind(c), c["line"]["own"]
    old, new = c["prev_value"], c["value"]
    by = f"{new / old:.1f}×" if new >= 2 * old else f"{abs(new / old - 1) * 100:.0f}\u00a0%"
    where = f"{digest.device(data, row['device'])}, {row['processor']}, {task_name(row['task']) or '1,024 tokens'}"
    was, now = version_name(c["prev_engine"]), "the own build" if own else version_name(c["point"]["engine"])
    where += f", {ANSWERS[c['answer']]}" if c["answer"] else ""
    versions = f"{was}, same version" if c["same"] and not own else f"{was} → {now}"
    versions += ", another library on the CPU" if digest.library_changed(c) else ""
    bars = "".join(f'<span class="d">{esc(day(point["captured"], short=True))}</span>'
                   f'<span class="track"><span class="bar {when}" style="width:{100 * value / max(old, new):.1f}%"></span></span>'
                   f'<span class="n">{number(metric, value)}</span>'
                   for point, value, when in ((c["prev"], old, "then"), (c["point"], new, "now")))
    said = ("confirmed" if c.get("tell") else "said before") if c.get("before") else ""     # as the text says it
    state = ", ".join(filter(None, (said, BOARD_KINDS[kind][0])))
    return (f'<li class="{kind}"><a href="#{row["id"]}">'
            f'<span class="by">{by}{f"<span class=state>{state}</span>" if state else ""}</span>'
            f'<span class="what"><b>{esc(row_label(row))}</b> {esc(METRIC[metric][0].lower())}<small>{esc(where)}</small>'
            f'<small>{esc(c["runtime"])} {esc(versions)}</small></span>'
            f'<span class="bars">{bars}</span></a></li>')


def empty_reason(data):
    folder = data["folder"]
    if folder.broken or folder.unusable:
        return digest.empty_reason(data) + " They are listed below with the reason."
    return digest.empty_reason(data) + (" The reasons are below." if not folder.other_tasks and (folder.skipped or folder.failed or data["missing"]) else "")


# ---------------------------------------------------------------- where the runtimes stand

def stand(data):
    """The first table of every device and processor: every runtime's own number in the version that stands there (standings.mark_standing),
    one line per model."""
    parts, subject, shown, without = [], data["subject"], [], []
    for platform, device in devices_of(data):
        for processor in sorted({key[2] for key in data["tables"] if key[:2] == (platform, device)}, key=processor_order):
            task = S.head_task(data["tables"], platform, device, processor)
            rows = data["tables"].get((platform, device, processor, task), [])
            both, found = S.side_by_side(rows), S.pairs(rows)
            if both:
                shown += both
                before = [r for r in found if r["id"] not in {b["id"] for b in both}]
                alone = [r for r in map(S.now, rows) if r and S.shows(r) and r["id"] not in {b["id"] for b in found}]
                parts.append(f"<h3>{esc(device_words(data, device))}, {esc(processor)}</h3>"
                             + stand_tables(data, task, both, alone, before, data["tables"].get((platform, device, processor, S.HEAD_TASK), [])))
            else:
                without.append(f'<a href="#{slug(device)}">{esc(device_words(data, device))}</a>, {esc(processor)}')
    if not parts:
        return ""
    if without:
        parts.append(f"<p>Not in this list, because no model there has a number of {f'{esc(subject)} and of another runtime' if subject else 'two runtimes'} "
                     f"from the last {S.STALE_WEEKS} weeks: {'; '.join(without)}. What was measured there stands in the sections below.</p>")
    return "\n".join(["<section>", f"<h2>{f'Where {esc(subject)} stands' if subject else 'Which runtime is the fastest'}</h2>",
                      stand_legend(shown) + cap_legend(shown), ordered_elsewhere(data), *parts, "</section>"])


def task_anchor(device, processor, task):
    return slug(device, processor, task)


def ordered_elsewhere(data):
    """Links to the tests below in which a speed has an order, and so a colour; the first tables show one test each. "" without one."""
    links = []
    for platform, device in devices_of(data):
        for processor in sorted({key[2] for key in data["tables"] if key[:2] == (platform, device)}, key=processor_order):
            first = S.head_task(data["tables"], platform, device, processor)
            for task in sorted(k[3] for k in data["tables"] if k[:3] == (platform, device, processor) and k[3] != first):
                rows = [r for r in data["tables"][(platform, device, processor, task)] if not stale(r, data)]
                if any(S.ranking(r, m) for r in rows for m in S.SPEEDS):
                    links.append(f'<a href="#{task_anchor(device, processor, task)}">{esc(device_words(data, device))}, {esc(processor)}, '
                                 f'{esc(task_name(task) or lower(task_words(task)[0]))}</a>')
    return f"<p>Numbers can be ranked, and are coloured, in these tests further down: {'; '.join(links)}.</p>" if links else ""


def stand_legend(rows):
    """How to read the first tables: the colours only where one occurs."""
    out = "<p>Every number is the measured speed. "
    if any(S.ranking(r, m) for r in rows for m in S.SPEEDS):
        out += ('<span class="best">&nbsp;Green&nbsp;</span> is the fastest and <span class="worst">&nbsp;red&nbsp;</span> the slowest of the numbers '
                "that can be ranked in a line. The runs do not overlap and the middle values must clear the gap for that test. "
                "The tables below give the gaps for a single session. Other conditions can require a larger lead. ")
    return out + ("Two numbers are ranked only when they were measured in the same way and with files of the same bits. Where they are not, "
                  "a note says why.</p>")


def no_head_number(rows, subject):
    """Why a device's first table is of another task (S.head_task): the subject, or without one any runtime, was not measured with
    HEAD_TASK there, or was measured and no run counts."""
    task, of = f"exactly {task_words(S.HEAD_TASK)[0]}", f" of {subject}" if subject else ""
    points = [line["current"] for row in rows for rt, line in row["cells"].items() if not subject or rt in (subject, row["against"])]
    if not points:
        return f"There is no measurement{of if rows else ''} with {task} here yet."
    if any(p["decode_tps"] for p in points):
        return f"With {task}, no model has a number of {f'{subject} and of another runtime' if subject else 'two runtimes'} from the last {S.STALE_WEEKS} weeks here."
    whys = collections.Counter(S.why_empty(p, "decode_tps") for p in points)
    runs = sum(len(p["rows"]) for p in points)
    return (f"With {task}, {plural(runs, 'run')}{of} {'was' if runs == 1 else 'were'} made here, the last on {day(max(p['captured'] for p in points))}. "
            f"None counts: {'; '.join(why for why, _ in whys.most_common())}.")


def stand_tables(data, task, rows, alone, before, head_rows=()):
    """Decode and prompt speed of one task, a table each: first the lines that have an order, then the others. Folded below: the models
    with one runtime's number only, and those with an old number of an older version (standings.mark_newest)."""
    subject, last = data["subject"], data["last"]
    heading, note = task_words(task, rows)
    out = f"<p>{esc(heading)}. {esc(note)}"
    if task != S.HEAD_TASK:
        out += f" {esc(no_head_number(head_rows, subject))}"
    out += "</p>"
    ordered = [r for r in rows if any(S.against_fastest(r, m) for m in S.SPEEDS)]
    if len(ordered) > 1:
        out += f"<p>{esc(count_sentence(ordered, subject))}</p>"
    out += library_line([*rows, *before])
    groups = [("", ordered), ("Not ranked, for the reason in the note" if ordered else "",
                              [r for r in rows if r not in ordered])]
    runtimes, notes = runtimes_of(rows, first_table=True), Notes(data)
    out += '<div class="pair">' + "".join(small_table(groups, runtimes, metric, notes, last) for metric in S.SPEEDS) + "</div>" + notes.html()
    if alone:
        out += (f'<details><summary>{plural(len(alone), "more model")} with a number of {f"{esc(subject)} only" if subject else "one runtime only"} '
                f'in this test</summary><p>{", ".join(f"""<a href="#{r["id"]}">{esc(row_label(r))}</a>""" for r in alone)}</p></details>')
    if before:
        runtimes, notes = runtimes_of(before, first_table=True), Notes(data)
        out += (f'<details><summary>{plural(len(before), "more model")} without two numbers of the last {S.STALE_WEEKS} weeks</summary><p>{OLDER}</p><div class="pair">'
                + "".join(small_table([("", before)], runtimes, metric, notes, last, dated=True) for metric in S.SPEEDS) + "</div>" + notes.html() + "</details>")
    return out


OLDER = "Each number stands with its version and day."
OTHER = ("At least one of these runtimes has a newer version here than in the tables above: a newer release that is measured beside the one in use, or "
         "one that gave no number. Each number stands with its version and day.")


def count_sentence(rows, subject):
    """'LiteRT-LM against the fastest other runtime with a file of the same bits, 3 models: decode faster on 2, slower on 1; ...';
    without a subject 'The fastest runtime among files of the same bits, 3 models: decode LiteRT-LM on 2, llama.cpp on 1; ...'."""
    parts = []
    for metric in S.SPEEDS:
        count = collections.Counter(digest.place(r, metric) for r in rows)
        named = [("ahead", "faster"), ("behind", "slower"), ("level", "level")] if subject else [
            (rt, rt) for rt in sorted(filter(None, count), key=lambda rt: (-count[rt], rt))]
        words = [f"{word} on {count[key]}" for key, word in named if count[key]]
        words += [f"not ranked on {count[None]}"] if count[None] else []
        parts.append(f"{METRIC[metric][0].lower()} {', '.join(words)}")
    return sentence(f"{digest.who_counts(subject)}, {plural(len(rows), 'model')}: {'; '.join(parts)}")


def outside_release(row):
    return any(judge.release_mark(line["current"]["a"]) for line in row["cells"].values())


def colours(row, metric):
    """Keep the colours when the table includes numbers that cannot take a rank."""
    if metric != "mem_peak_mb" and outside_release(row):
        return S.marks(row, metric).marks
    return S.ranking(row, metric, colours=True)


def table_number(point, metric, value):
    return number(metric, value) + (judge.release_mark(point["a"]) if value is not None else "")


def under_table(points):
    return "".join(f'<p class="soft">{esc(note)}</p>' for note in judge.table_notes(p["a"] for p in points))


def shown_points(rows, runtimes, metrics):
    return (line["current"] for row in rows for rt, line in row["cells"].items()
            if rt in runtimes and any(S.regression_value(line["current"], m) for m in metrics))


def small_table(groups, runtimes, metric, notes, last, dated=False):
    """dated: every number with its version and day, because the columns hold several."""
    rows = [row for _, found in groups for row in found]
    versions = {} if dated else newest_versions(rows, runtimes)
    head = "".join(f'<th scope="col"{marked(rt)}>{name_html(rt)}{f"<small>{esc(version_name(versions[rt]))}</small>" if versions.get(rt) else ""}</th>' for rt in runtimes)
    body = ""
    for text, found in groups:
        if text and found:
            body += f'<tr class="group"><th colspan="{len(runtimes) + 1}">{esc(text)}</th></tr>'
        for row in found:
            ranks = colours(row, metric)
            cells = "".join(small_cell(row, rt, metric, versions, ranks, notes, last) for rt in runtimes)
            body += f'<tr><th scope="row">{row_name(row)}</th>{cells}</tr>'
    name, unit, _ = METRIC[metric]
    return (f'<div class="card scroll"><table class="small"><caption><b>{esc(name)}</b>, {esc(unit)}{bandwidth_head(metric, body)}</caption>'
            f'<thead><tr><th scope="col">Model</th>{head}</tr></thead><tbody>{body}</tbody></table>' + under_table(shown_points(rows, runtimes, [metric])) + '</div>')


def runs_apart(point, metric):
    """'runs 0.4 to 0.9' where the counted runs of one speed lie two fold apart or more, as on a phone that stalled; else ""."""
    values = [run[metric] for run in point["runs"] if run.get(metric)]
    if len(values) < 2 or max(values) < 2 * min(values):
        return ""
    return f"runs {number(metric, min(values))} to {number(metric, max(values))}"


def low_words(point):
    """What is known to hold a number down (render_leaderboard.known_low), without the link; "" = nothing."""
    return re.sub(r" \(\S+#\d+\)$", "", judge.known_low(point["platform"], point["arm"], point["a"]))


def small_cell(row, rt, metric, versions, ranks, notes, last):
    line = row["cells"].get(rt)
    value = line and S.regression_value(line["current"], metric)
    if not value:
        why = sentence(S.why_empty(line["current"], metric)) if line else why_missing(notes.data, row, rt)
        return f'<td class="soft">—{notes.mark(why)}</td>'
    point = line["current"]
    when = [version_name(point["engine"])] if point["engine"] != versions.get(rt) else []
    several = len({x["current"]["captured"] for x in row["cells"].values()}) > 1
    when += [day(point["captured"], short=True)] if several or not versions or point["sitting"] not in last else []
    small = [", ".join(when), runs_apart(point, metric), low_words(point), *own_bits(row, line), library(line)] \
        + (S.number_notes(point) if metric == "decode_tps" else [judge.file_words(point["rows"])])
    small += [load_note(point)] if metric in S.SPEEDS else []
    out = (f'<td class="{ranks[rt]}">' if rt in ranks else "<td>") + table_number(point, metric, value) + notes.no_order(row, rt, metric) + notes.faster_form(point, metric) + notes.memory_apart(point, metric) \
        + cap_mark(point) + rank_word(row, rt, metric, ranks) + "".join(f"<small>{esc(t)}</small>" for t in small if t)
    if metric == "decode_tps":
        share = share_of_bandwidth(point, notes)
        out += f"<small>{share}</small>" if share else ""
    return out + "</td>"


def own_bits(row, line):
    """The bits of one file, where the files of a row do not agree."""
    texts = {x["current"]["bits"]["text"] for x in row["cells"].values()}
    return [line["current"]["bits"]["text"]] if len(texts) > 1 else []


def library(line):
    """The library behind a number of LiteRT-LM on the CPU, where the name of its column does not say it already."""
    said = cpu_library.words(line["current"]["cpu_library"])
    return "" if said in line["variant"].split(", ") else f"library {said}" if said == cpu_library.UNKNOWN else said


def library_line(rows):
    """What the words of `library` mean, once above the tables that have them."""
    return (f'<p class="soft">Below each number of LiteRT-LM: {esc(cpu_library.HEAD)}.</p>'
            if any(library(line) for row in rows for line in row["cells"].values()) else "")


def rank_word(row, rt, metric, ranks):
    rank = ranks.get(rt)
    if rank and (outside_release(row) or any(line["current"]["a"].get("sampler") for line in row["cells"].values())) and S.ranking(row, metric).get(rt) != rank:
        return ""
    return f'<span class="sr"> {"fastest" if rank == "best" else "slowest"} of the numbers that can be ranked</span>' if rank else ""


def load_note(point):
    """What stands under a speed that was measured beside other programs."""
    cores = S.load_beside(point)
    return f"beside other programs: {cores:.1f} cores busy" if cores else ""


def cap_mark(point):
    """The mark of runs under a lowered CPU clock, with the largest fall, readable without a pointer."""
    count, drop, _ = point["capped"]
    return f' <span class="cap">◇{"" if drop is None else f" {drop:.0f} %"}</span>' if count else ""


def cap_legend(rows):
    if not any(line["current"]["capped"][0] for row in rows for line in row["cells"].values()):
        return ""
    return ("<p>◇ with a percentage: the phone held its CPU clock below the maximum while this was measured, by up to this much. The runs "
            "count, but the number may be lower than at the full clock.</p>")


# ---------------------------------------------------------------- what changed

AGAINST = ((False, "the version before"), (True, "earlier runs of the same version"))       # (same, what a number could not be compared with)


def changed(data):
    found = data["changes"]
    out = ['<section id="changed">', f"<h2>What changed in the last run, {esc(days(data['first_day'], data['last_day']))}</h2>"]
    if found["versions"]:
        out.append(f"<p>{esc(digest.versions(data, everyone=True))}</p>")
    rules = "".join(f"<li>{esc(text)}</li>" for text in rule_sentences())
    out.append(f"<p>{esc(SHORT_RULE)}</p><details><summary>The exact rule</summary><ul>{rules}</ul></details>")
    told = digest.told(data)
    if sure := digest.confirmed(data):
        out.append(change_block(data, f"Confirmed by a second session: {digest.numbers(sure)}", sure))
    others = []
    if found["files"]:
        others.append(change_block(data, f"The model file is another one than before: {digest.numbers(found['files'])}", found["files"]))
    if found["moved"]:
        others.append(change_block(data, f"Your own build against the one of the run before: {digest.numbers(found['moved'])}", found["moved"]))
    if not found["new"] and not told:
        words, basis = digest.state(data)
        if "else" in words:     # after what it leaves out
            out, others = out + others, []
        out.append(f"<p><b>{esc(sentence(words))}</b> {esc(basis)}</p>")
    for same, against in AGAINST:
        if apart := [c for c in found["unlike"] if c["same"] is same]:
            said = "".join(f"<li>Not comparable {esc(what)}: {esc(why)}. {plural(len(items), 'number')}: "
                           f"{esc(listing(dict.fromkeys(row_label(c['row']) for c in items)))}.</li>" for what, why, items in digest.unlike_groups(data, apart))
            out.append(f"<h3>Not comparable with {against}: {len(apart)}</h3><ul>{said}</ul>")
    if found["ways"]:
        said = "".join(f"<li>{esc(words)} {plural(len(items), 'number')}: {esc(listing(dict.fromkeys(row_label(c['row']) + ', ' + c['runtime'] for c in items)))}.</li>"
                       for words, items in digest.way_groups(data))
        out.append(f"<h3>Measured in a new way, not compared with earlier numbers: {len(found['ways'])}</h3><ul>{said}</ul>")
    if told:
        out.append(change_block(data, f"Not decided yet, a second session is missing: {digest.numbers(told)}", told))
    if found["back"]:
        out.append(change_block(data, f"An earlier run said it, and the last one does not show it any more: {digest.numbers(found['back'])}", found["back"]))
    headings = {(True, True): "Slower, or more memory", (True, False): "Faster, or less memory",
                (False, True): "Lower than on an earlier day, or more memory", (False, False): "Higher than on an earlier day, or less memory"}
    said = False
    for (beside, worse), words in headings.items():
        items = [c for c in found["new"] if (c["beside"], c["pct"] < 0) == (beside, worse) and not c["same"]]
        if items and not beside and not said:
            out.append("<p>The versions below did not run side by side, so the day or the state of the device may be the reason. Only a run with "
                       "both versions side by side confirms it.</p>")
            said = True
        if items:
            out.append(change_block(data, f"{words}: {digest.numbers(items)}", items))
    if same := [c for c in found["new"] if c["same"]]:
        out.append(change_block(data, f"Slower than before with the same version: {len(same)}", same)
                   + "<p>The version and the model file did not change. What is left: the phone, its system, the bench, or a program that was built "
                     "again under the same version.</p>")
    if found["first_only"]:
        out.append(change_block(data, f"Slower in the first answer after the start only: {digest.numbers(found['first_only'])}", found["first_only"])
                   + "<p>The later answers of the same starts are not slower. They are what two versions are compared on, so no version is called slower "
                     "here. The tables show the first answer.</p>")
    out += others
    if other := digest.archives_line(data):
        out.append(f"<p>{esc(other)}</p>")
    if found["gaps"]:
        out.append(f"<h3>{f'Distance to the other runtimes, where it moved' if data['subject'] else 'Another runtime is ahead now'}: "
                   f"{len(found['gaps'])}</h3>{gap_table(data, found['gaps'])}")
    rest = [c for c in found["open"] if not c["tell"]]
    if rest:
        down, up = (digest.numbers([c for c in rest if (c["pct"] < 0) is side]) for side in (True, False))
        out.append(f"<details><summary>Not decided: {digest.numbers(rest)}. More than {SPREAD_FLAG:g} % apart, but the runs do not allow a verdict; "
                   f"{down} for the worse, {up} for the better</summary>" + change_table(data, rest) + "</details>")
    if found["few"]:
        out.append(f"<details><summary>Cannot tell: {digest.numbers(found['few'])}. Too few runs to say that a number changed, or that it did not</summary>"
                   + change_table(data, found["few"]) + "</details>")

    def why_past(c):
        return "" if not c["past"] else "cut" if c["cut"] else "pair" if c["beside"] else "day"
    for why, words in (("", "Still worse, as an earlier run said, with no newer version measured"),
                       ("pair", "Worse when both versions last ran side by side, which this run did not measure"),
                       ("day", "Lower, or more memory, than the version before on an earlier day; a session with both versions decides it"),
                       ("cut", "Worse before the way of measuring changed; numbers of the new way alone cannot answer it")):
        if still := [c for c in found["still"] if not c["tell"] and why_past(c) == why]:
            out.append(f"<details><summary>{words}: {digest.numbers(still)}</summary>{change_table(data, still)}</details>")
    out.append("</section>")
    return "\n".join(out)


def change_block(data, heading, items):
    items = sorted(items, key=lambda c: c["line"]["family"] != data["subject"])   # the subject's own first
    shown, rest = items[:CHANGES_SHOWN], items[CHANGES_SHOWN:]
    out = f"<h3>{esc(heading)}</h3>{change_table(data, shown)}"
    if rest:
        out += f"<details><summary>{plural(len(rest), 'more change')}</summary>{change_table(data, rest)}</details>"
    return out


def arrow(worse):
    return (f'<span class="{"icon-bad" if worse else "icon-good"}" aria-hidden="true">{"▼" if worse else "▲"}</span>'
            f'<span class="sr">{"worse" if worse else "better"}: </span>')


def change_steps(data, c):
    """The next commands for a change for the worse, folded under its line."""
    found = steps.commands(data, c) if c["pct"] < 0 else []
    if not found:
        return ""
    said = "".join(f"<p>{esc(what)}</p><pre>{esc(command)}</pre>" for what, command in found)
    if any("<results>" in command for _, command in found):
        said += f"<p>{esc(steps.FOLDER)}</p>"
    return f'<tr class="steps"><td colspan="3"><details><summary>Look into it: {plural(len(found), "command")} to paste</summary>{said}</details></td></tr>'


def change_table(data, items):
    rows = []
    for c in items:
        row, metric, called = c["row"], c["metric"], c["verdict"] in CALLED
        unit = METRIC[metric][1]
        rows.append(
            f'<tr class="{"bad" if c["pct"] < 0 and called else ""}"><td>{arrow(c["pct"] < 0) if called else ""} <b>{esc(who(c))}</b> '
            f'{esc(change_words(metric, *size_of(c), beside=called and (c["beside"] or c["same"]), few=bool(c.get("need"))))}'
            f'<small>{esc(speed_name(c))}, {esc(how_measured(c))}; {esc(limit_words(data, c))}</small></td>'
            f'<td><a href="#{row["id"]}">{esc(row_label(row))}</a><small>{esc(where_words(data, row))}</small></td>'
            f'<td>{number(metric, c["prev_value"])} → <b>{number(metric, c["value"])}</b> {esc(unit)}'
            f'<small>{esc(version_name(c["prev_engine"]))}, {day(c["prev"]["captured"], short=True)}{esc(few_runs(c["runs"][0]))} → '
            f'{esc(version_name(c["point"]["engine"]))}, {day(c["point"]["captured"], short=True)}{esc(few_runs(c["runs"][1]))}</small>'
            + (f"<small>{esc(sentence(said))}</small>" if (said := digest.library_changed(c)) else "") + "</td></tr>"
            + change_steps(data, c))
    return ('<div class="scroll"><table class="changes"><thead><tr><th>Change</th><th>Model and device</th><th>Before and now</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def limit_words(data, c):
    if "back" in c:
        return digest.was_words(c)
    if c["tell"] and c["verdict"] == "open" and (c["beside"] or c["same"]):      # a later session decides it
        said = digest.not_decided(data, c)
    else:
        said = "; ".join(c["why"]) if c["why"] or c["limit"] is None else f"a change counts from {c['limit']:.0f} %"
    return "; ".join(filter(None, (said, recovered(c))))


def gap_table(data, items):
    rows = []
    for g in items:
        row, metric = g["row"], g["metric"]
        sides = [f"{esc(g['one'])} {number(metric, a[metric])}, {esc(g['other'])} {number(metric, b[metric])}" for a, b in (g["before"], g["now"])]
        rows.append(
            f'<tr><td>{esc(standing_words(g))}<small>{esc(METRIC[metric][0])}, {esc(METRIC[metric][1])}</small></td>'
            f'<td><a href="#{row["id"]}">{esc(row_label(row))}</a><small>{esc(where_words(data, row))}</small></td>'
            f'<td><small>before</small>{sides[0]}</td><td><small>now</small><b>{sides[1]}</b></td></tr>')
    return ('<div class="scroll"><table class="changes"><thead><tr><th>Distance</th><th>Model and device</th><th>Before</th><th>Now</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


# ---------------------------------------------------------------- one device

HELPER = ("The same model twice in one session: alone, and with a small helper model that guesses the next words, which the large one checks. Both runs "
          "take the likeliest word each time, which the other numbers on this page need not do, so these numbers are not ranked with them.")


def device_section(data, platform, device):
    tables = {(processor, task): rows for (p, d, processor, task), rows in data["tables"].items() if (p, d) == (platform, device)}
    pairs = {(processor, task): rows for (p, d, processor, task), rows in data["pairs"].items() if (p, d) == (platform, device)}
    points = [p for rows in (*tables.values(), *pairs.values()) for row in rows for line in row["cells"].values() for p in line["points"]]
    fresh = [p for p in points if p["sitting"] in data["last"]]
    newest = max(points, key=lambda p: p["time"])
    systems = sorted({system_name(platform, o) for p in (fresh or [newest]) for o in p["os"]})
    units = {u for p in fresh for u in p["units"]}
    note = f"Last measured {day(newest['captured'])}" + ("." if fresh else ", not in the last run.")
    if systems:
        note += f" System: {', '.join(systems)}."
    if " (DDP " in device:
        note += (" A phone in a test lab, not the phone of the same name elsewhere on this page"
                 + (f"; the last run used {len(units)} units of it." if len(units) > 1 else "."))
    out = [f'<section id="{slug(device)}">', f"<h2>{esc(device_words(data, device))}</h2>", f'<p class="soft">{esc(note)}</p>']
    for sitting in data["last"]:
        session = data["folder"].sessions.get(sitting, {})
        listed = session.get("list")
        if session.get("device_identifier") != device or not isinstance(listed, dict):
            continue
        for (phone, label), (name, why) in NOT_MEASURED.items():
            if phone == session.get("device_name") and label in (listed.get("later") or []):
                out.append(f'<p>{esc(name)} was not measured this week because {esc(why)}.</p>')
    for processor in sorted({p for p, _ in (*tables, *pairs)}, key=processor_order):
        out.append(f"<h3>{esc(device_name(device, data['folder'].sessions.values())[0])}, {esc(processor)}</h3>")
        wrong = [re.sub("`([^`]*)`", r"<code>\1</code>", esc(line))
                 for at, line in zip(KNOWN_WRONG_AT, KNOWN_WRONG) if at == (device, processor)]
        out += [f'<p class="soft">{esc(KNOWN_WRONG_HEAD)} {line}</p>' for line in wrong]
        tasks = sorted({t for p, t in (*tables, *pairs) if p == processor},
                       key=lambda t: (S.TASK_ORDER.index(t) if t in S.TASK_ORDER else len(S.TASK_ORDER), t))
        for count, task in enumerate(tasks):
            rows, helped = tables.get((processor, task), []), pairs.get((processor, task), [])
            heading, task_note = task_words(task, rows or helped)
            live = [r for r in rows if not stale(r, data)]
            old = [r for r in rows if stale(r, data)]
            content = f'<p class="soft">{esc(task_note)}</p>' if task_note else ""
            content += task_block(data, live) if live else ""
            if old:
                content += (f"<details><summary>{plural(len(old), 'model')} last measured more than {S.STALE_WEEKS} weeks before the last run"
                            f"</summary>{task_block(data, old)}</details>")
            anchor = task_anchor(device, processor, task)
            if helped:
                content += f"<p><b>With and without a helper model.</b> {HELPER}</p>{task_block(data, helped)}"
            if count == 0:
                out.append(f'<h4 id="{anchor}">{esc(heading)}</h4>{content}')
            else:
                out.append(f'<details class="task" id="{anchor}"><summary>{esc(heading)}: {plural(len(rows or helped), "model")}</summary>{content}</details>')
    out.append("</section>")
    return "\n".join(out)


def system_name(platform, version):
    """'Android 16': a record gives the number alone on most systems."""
    version = re.sub(r"^Version ", "", version)
    return f"{SYSTEMS[platform]} {version}" if platform in SYSTEMS and version[:1].isdigit() else version


def stale(row, data):
    newest = max(line["current"]["captured"] for line in row["cells"].values())
    gap = datetime.date.fromisoformat(data["last_day"]) - datetime.date.fromisoformat(newest)
    return gap.days > 7 * S.STALE_WEEKS


def runtimes_of(rows, first_table=False):
    """The columns: the subject first, then the others, the one with the most models first. The first table leaves the
    second settings of the subject out (one engine, set differently); they stand in the device's own tables."""
    subject = MARKED
    count = collections.Counter(rt for row in rows for rt, line in row["cells"].items()
                                if not (first_table and line["family"] == subject and rt not in (subject, row["against"]) and not line["own"]))
    return sorted(count, key=lambda rt: (rt != subject, -count[rt], rt))


def newest_versions(rows, runtimes):
    """The version at the head of a column, "" where its numbers are of more than one: then each cell names its own."""
    out = {}
    for rt in runtimes:
        found = [row["cells"][rt]["current"] for row in rows if rt in row["cells"]]
        found = [p for p in found if p["decode_tps"]] or found
        newest = max(found, key=lambda p: (version_key(p["engine"]) or (), p["time"]))["engine"] if found else ""
        out[rt] = newest if all(same_version(p["engine"], newest) for p in found) else ""
    return out


def task_block(data, rows):
    """The numbers of one task: a table of the versions that stand there, one of newer ones beside them, the charts, then each model's own entry."""
    fresh, before = [r for r in map(S.now, rows) if r], [r for r in rows if any(line["stands"] or line["own"] and not line["newest"] for line in r["cells"].values())]
    out = [number_tables(data, fresh)] if fresh else []
    if before:
        out += [f"<p><b>Other versions.</b> {OTHER}</p>", number_tables(data, before, dated=True)]
    drawn = [c for c in (chart(row, data["last"]) for row in rows) if c]
    if drawn:
        shown = dict.fromkeys(rt for row in rows for rt in chart_pair(row, data["last"]))
        keys = " &nbsp; ".join(f'<span class="key {colour(rt)}"></span>{esc(rt)}' for rt in shown)
        first = esc(data["subject"]) if data["subject"] else "the runtime with the highest decode number"
        said = [f"Each chart shows {first} and, of the other runtimes in the last run, the one measured on the most days: "
                "decode, tokens per second, by date. A version is written at the large dot where it starts."]
        said += [words for mark, words in (('class="value end', "A number stands at the newest point of its line, with its day when that was not the last run."),
                                           ('class="break', "A line stops where the numbers before and after cannot be compared: another model file, test text or way of running."),
                                           ('class="fell', "\u25bc: lower than the version before."))
                 if any(mark in c for c in drawn)]
        out.append(f'<p class="soft">{keys}. {" ".join(said)}</p>')
        out.append(f'<div class="charts">{"".join(drawn)}</div>')
    if len(drawn) < len(rows):
        out.append(f'<p class="soft">{plural(len(rows) - len(drawn), "model")} without a chart: not measured a second time yet.</p>')
    out += [run_details(data, row) for row in rows]
    return "\n".join(out)


def number_tables(data, rows, dated=False):
    """The same numbers as one wide table and, for a narrow screen, as a card a model. dated: with the version and day of each."""
    runtimes = runtimes_of(rows)
    notes, out = Notes(data), []
    lead = [rt for rt in runtimes if rt == data["subject"]]
    others = [rt for rt in runtimes if rt != data["subject"]]
    size = RIVALS_PER_TABLE + (not lead)
    groups = [lead + others[i:i + size] for i in range(0, len(others), size)] or [lead]
    if said := library_line(rows):
        out.append(said)
    for group in groups:
        # with three runtimes and more the four measures are wider than the page: speeds in one table, the others below it
        split = (S.METRICS[:2], S.METRICS[2:]) if len(group) > 2 else (S.METRICS,)
        out += [f'<div class="wide-only">{wide_table(data, rows, group, notes, dated, metrics, not count)}</div>'
                for count, metrics in enumerate(split)]
    cards = "".join(narrow_card(data, row, runtimes, notes, dated) for row in rows)
    head = f'<p class="soft">{esc(METRIC["decode_tps"][0])}. {esc(BANDWIDTH_HEAD)}</p>' if A_SHARE in cards else ""
    out.append(f'<div class="narrow">{head}{cards}</div>')
    out.append(legend(data, rows, notes))
    return "\n".join(out)


# On a Mac and an iPhone the program's number has what the GPU holds, or has it not, by where the runtime keeps the weights
APPLE_GPU = {"MLX": "included", "llama.cpp": "not included", "LiteRT-LM": "not included"}


def gpu_words(row, line):
    """What the GPU held for the program, under the program's own memory: a number of its own, or in words why there is none."""
    if held := line["current"]["gpu_mem"]:
        return f"GPU {number('mem_peak_mb', held[0])}"
    apple = next((words for name, words in APPLE_GPU.items() if line["family"].startswith(name)), None)
    return f"GPU {apple if apple and row['platform'] in ('mac', 'ios') else 'not measured'}"


def memory_words(rows):
    """Under a table: why its memory has no colour and, on a GPU, how the two numbers of a cell belong together."""
    platform, processor = rows[0]["platform"], rows[0]["processor"]
    text = "Memory has no colour: the programs do not all count the model file in the same way"
    if processor != "GPU":
        return text + (f", and what the {processor} holds is left out here." if platform == "android" and processor != "CPU" else ".")
    lines = [line for row in rows for line in row["cells"].values()]
    if platform in ("mac", "ios"):
        for words, one, more in (("included", "keeps the weights in memory of its own, so what the GPU holds is in its number",
                                  "keep the weights in memory of their own, so what the GPU holds is in their numbers"),
                                 ("not included", "gives the GPU the weights in a mapped file, so the weights are not in its number",
                                  "give the GPU the weights in a mapped file, so the weights are not in their numbers")):
            names = list(dict.fromkeys(line["family"] for line in lines if gpu_words(rows[0], line) == f"GPU {words}"))
            text += f". {listing(names)} {more if len(names) > 1 else one}" if names else ""
        return text + "."
    held = [line["current"]["gpu_mem"] for line in lines if line["current"]["gpu_mem"]]
    if not held:
        return text + ". What the GPU held was not measured" + (
            "; how much of it is already in the program's number depends on the phone." if platform == "android" else ".")
    text += ". GPU: the most memory the GPU held for the program. The two numbers are never added: "
    if any(inside is None for _, inside in held):
        return text + "how much of what the GPU held is already in the program's number is not known."
    inside = sorted(round(100 * share) for _, share in held)
    share = "nothing" if not inside[-1] else f"{inside[0]} %" if inside[0] == inside[-1] else f"{inside[0]} to {inside[-1]} %"
    return text + (f"for most of the run {share} of what the GPU held was already in the program's number." if inside[-1] else
                   "they are not read at the same moment. Nothing of what the GPU held is in the program's number.")


def cell(data, row, rt, metric, versions, notes, ranks):
    """-> (css class, inner HTML) of one number."""
    line = row["cells"].get(rt)
    if line is None:
        return "soft", f"—{notes.mark(why_missing(data, row, rt))}"
    point = line["current"]
    value = S.regression_value(point, metric)
    old = point["sitting"] not in data["last"]
    classes = ["old"] if old else []
    gpu = f'<small class="gpu">{esc(gpu_words(row, line))}</small>' if metric == "mem_peak_mb" and row["processor"] == "GPU" else ""
    if value is None:
        why = point["not_again"] if point["decode_tps"] is None else ""       # nothing of the row is shown: the reason alone
        return " ".join(classes + ["soft"]), "—" + notes.mark(sentence(why or S.why_empty(point, metric))) + gpu
    inner = (f'<a href="#{row["id"]}">{table_number(point, metric, value)}</a>' + (notes.no_order(row, rt, metric) if metric in S.SPEEDS else "") + notes.faster_form(point, metric) + notes.memory_apart(point, metric)
             + rank_word(row, rt, metric, ranks))
    classes += [ranks[rt]] if rt in ranks else []
    small = [step_words(step) for step in (*line["steps"].get(metric, []), line["files"].get(metric), line["again"].get(metric)) if step and step["verdict"] in CALLED]
    if metric in S.SPEEDS and (apart := runs_apart(point, metric)):
        small.append(esc(apart))
    if metric in judge.SPEEDS and low_words(point):
        small.append(esc(low_words(point)))
    if metric in judge.SPEEDS and metric != "decode_tps":       # there reply_note has these words
        small += filter(None, [esc(judge.file_words(point["rows"]))])
    if metric == "decode_tps":
        if point["engine"] != versions.get(rt):
            small.append(esc(version_name(point["engine"])))
        if old or not versions:
            small.append(esc(day(point["captured"], short=True)))
        if cap_mark(point):
            small.append(cap_mark(point).strip())
        small += filter(None, [esc(load_note(point))])
        small += filter(None, map(esc, S.number_notes(point)))
        small += [esc(text) for text in (*own_bits(row, line), library(line)) if text]
        small += filter(None, [share_of_bandwidth(point, notes)])
    return " ".join(classes), inner + gpu + "".join(f"<small>{s}</small>" for s in small)


def step_words(step):
    """'▼ 25 % vs v1.4.0' for a version measured side by side, '▼ 12 % vs 1 Oct' for one of another day; '30 Dec: 25 % slower than v1.4.0'
    where the number beside it is newer than the last run that had both."""
    if step["past"]:
        words = change_words(step["metric"], *size_of(step), beside=step["beside"])
        return esc(f"{day(step['point']['captured'], short=True)}: {words} {'as' if words.endswith(('as fast', 'as high')) else 'than'} {version_name(step['prev_engine']) if not step['same'] else 'on ' + day(step['prev']['captured'], short=True)}"
                   f"{', ' + ANSWERS[step['answer']] if step['answer'] else ''}")
    than = f"vs {version_name(step['prev_engine']) if step['beside'] else day(step['prev']['captured'], short=True)}"
    return (arrow(step["verdict"] == "slower") + " "
            + esc(f"{change_words(step['metric'], *size_of(step), short=True)} {than}{', same version' if step['same'] else ''}"
                  f"{', ' + ANSWERS[step['answer']] if step['answer'] else ''}"))


def why_missing(data, row, rt):
    for m in data["missing"]:
        if (m["device"], m["processor"], m["model"], m["task"], m["runtime"]) != (row["device"], row["processor"], row["model"], row["task"], rt):
            continue
        if row["label"] and m["label"] and row["label"].split(",")[0] != m["label"]:
            continue
        return f"{rt}: {'not measured in the last run, ' if m['cut'] else ''}{m['why'].removeprefix('left out: ')}."
    # With no surviving list, an earlier failure and an unplanned row can look the same.
    if all(line["current"]["sitting"] in data["folder"].planned for line in row["cells"].values()):
        return f"{rt}: not in the list."
    return f"No run of {rt} with this model and task could be used."


def wide_table(data, rows, runtimes, notes, dated=False, metrics=S.METRICS, first_of_group=True):
    versions = {} if dated else newest_versions(rows, runtimes)
    head = "" if dated or not first_of_group else f'<p class="soft">{esc("; ".join(f"{rt} {version_name(versions[rt])}" if versions[rt] else f"{rt}: the version stands beside each number" for rt in runtimes))}.</p>'
    second = "".join(f'<th scope="col"{marked(rt, "first" if i == 0 else "")}>{name_html(rt)}</th>' for _ in metrics for i, rt in enumerate(runtimes))
    body = []
    for row in rows:
        ranks = {m: colours(row, m) for m in S.METRICS}
        cells = []
        for metric in metrics:
            for i, rt in enumerate(runtimes):
                classes, inner = cell(data, row, rt, metric, versions, notes, ranks[metric])
                classes = " ".join(c for c in ("first" if i == 0 else "", classes) if c)
                cells.append(f'<td class="{classes}">{inner}</td>' if classes else f"<td>{inner}</td>")
        body.append(f'<tr><th scope="row">{row_name(row)}</th>{"".join(cells)}</tr>')
    under = "".join(body)
    first = "".join(f'<th colspan="{len(runtimes)}" class="first left">{column(m)}<small>{esc(METRIC[m][1])}</small>{bandwidth_head(m, under)}</th>' for m in metrics)
    return (f'{head}<div class="scroll"><table class="wide"><thead><tr><th rowspan="2">Model</th>{first}</tr><tr>{second}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>' + under_table(shown_points(rows, runtimes, metrics)) + '</div>')


def row_name(row):
    """The model and, when all files agree, their bits; files that differ say so in their own cells."""
    texts = {line["current"]["bits"]["text"] for line in row["cells"].values()}
    return f'<a href="#{row["id"]}">{esc(row_label(row))}</a>' + (f"<small>{esc(texts.pop())}</small>" if len(texts) == 1 else "")


def narrow_card(data, row, runtimes, notes, dated=False):
    here = [rt for rt in runtimes if rt in row["cells"]]
    versions, ranks = newest_versions([row], here), {m: colours(row, m) for m in S.METRICS}
    lines = []
    for rt in here:
        cells = []
        for metric in S.METRICS:
            classes, inner = cell(data, row, rt, metric, versions, notes, ranks[metric])
            cells.append(f'<td class="{classes}">{inner}</td>' if classes else f"<td>{inner}</td>")
        when = f"{version_name(versions[rt])}{', ' + day(row['cells'][rt]['current']['captured'], short=True) if dated and row['cells'][rt]['current']['sitting'] in data['last'] else ''}"
        lines.append(f'<tr><th scope="row"{marked(rt)}>{name_html(rt)}<small>{esc(when)}</small></th>{"".join(cells)}</tr>')
    head = "".join(f"<th>{column(m)}<small>{esc(METRIC[m][2])}</small></th>" for m in S.METRICS)
    return (f'<div class="card"><h4>{row_name(row)}</h4><table><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(lines)}</tbody></table>' + under_table(shown_points([row], here, S.METRICS)) + '</div>')


def legend(data, rows, notes):
    """What the marks under a table mean, only the ones that occur."""
    text = []
    points = [line["current"] for row in rows for line in row["cells"].values()]
    steps = [step for row in rows for line in row["cells"].values() for found in line["steps"].values() for step in found if step["verdict"] in CALLED]
    steps += [step for row in rows for line in row["cells"].values() for step in (*line["again"].values(), *line["files"].values()) if step and step["verdict"] in CALLED]
    if any(S.ranking(row, m) for row in rows for m in S.METRICS):
        text.append('<span class="best">&nbsp;Green&nbsp;</span> the fastest, <span class="worst">&nbsp;red&nbsp;</span> the slowest of the numbers of a line '
                    "that can be ranked. A number with a note is not one of them.")
    row = rows[0]
    widths = [judge.widths.width(row["platform"], row["processor"], m, row["task"], row["device"]) for m in judge.widths.NUMBER]
    reply, prompt, first = (f"{w:g} %" for w in widths)
    text.append(f"In one session the medians must differ by more than {reply} for replies, {prompt} for prompts and {first} for the first token."
                if judge.widths.task_kind(row["task"]) != judge.widths.CHAT else
                f"In one session the medians must differ by more than {reply} for replies and {first} for the first token. Short prompts have no order.")
    past, steps = ([step for step in steps if step["past"] is side] for side in (True, False))
    if past:
        text.append("A day and an older version under a number: " + "; ".join(words for kind, words in (
            (True, "both ran side by side on that day, and this number is newer"),
            (False, "it was lower or higher on that day than the older version on another, and this number is newer")) if any(step["beside"] is kind for step in past)) + ".")
    if steps:
        how = [words for words, kind in (("vs a version, or a model file: the older one was measured side by side", (True, False)),
                                         ("vs a day: the older version ran on that day, so the day may be the reason", (False, False)),
                                         ("same version: its own number of that day", (False, True)))
               if any((step["beside"], step["same"]) == kind for step in steps)]
        text.append(f'<span class="icon-bad">▼</span> worse, <span class="icon-good">▲</span> better, by this much. {sentence("; ".join(how))}')
    if any(p["sitting"] not in data["last"] for p in points):
        text.append("Grey with a date: not measured in the last run; the number is from that day.")
    if any(p["capped"][0] for p in points):
        text.append("◇: the phone held its CPU clock below the maximum during the runs, by up to this much. The runs count.")
    text.append(memory_words(rows))
    return f'<p class="soft">{" ".join(text)}</p>' + notes.html()


# ---------------------------------------------------------------- the chart of one row

W, H = 340, 168
LEFT, RIGHT, TOP, BOTTOM = 34, 44, 22, 22
GAP = 13   # two points of one line stand at least this far apart, also on one day


def chart_pair(row, last=()):
    """The runtimes a chart shows: the subject (without one the highest in decode) and, of the other families, the one of the
    last run with the most days of its own; among equals the faster."""
    numbers = sorted(((line["current"]["decode_tps"], rt) for rt, line in row["cells"].items() if line["current"]["decode_tps"]), reverse=True)
    first = row["subject"] if row["subject"] in row["cells"] else numbers[0][1] if numbers else None
    others = [rt for _, rt in numbers if first and row["cells"][rt]["family"] != row["cells"][first]["family"]]

    def history(rt):
        line = row["cells"][rt]
        return line["current"]["sitting"] in last, sum(1 for point in line["points"] if point["decode_tps"])

    return [first, *sorted(others, key=history, reverse=True)[:1]] if first else []


class Room:
    """What is drawn in a chart already, so that no two texts and no text and dot lie on each other."""

    def __init__(self):
        self.taken = []

    def take(self, left, top, right, bottom):
        self.taken.append((left, top, right, bottom))

    def text(self, places, words, css, wide=6.7, anyway=False):
        """The first of `places` (x, y of the baseline, anchor) where `words` lie free and inside the chart, as SVG; ""
        when there is none, or with anyway the first place."""
        width = wide * len(words)
        for x, y, anchor in places:
            left = x - {"start": 0, "middle": width / 2, "end": width}[anchor]
            box = (left, y - 9, left + width, y + 2)
            if box[0] >= 1 and box[2] <= W - 1 and box[1] >= 0 and box[3] <= H and all(
                    box[2] + 3 <= t[0] or box[0] >= t[2] + 3 or box[3] <= t[1] or box[1] >= t[3] for t in self.taken):
                break
        else:
            if not anyway:
                return ""
            x, y, anchor = places[0]
            left = x - {"start": 0, "middle": width / 2, "end": width}[anchor]
            box = (left, y - 9, left + width, y + 2)
        self.take(*box)
        return f'<text class="{css}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">{esc(words)}</text>'


def chart(row, last=()):
    pair = chart_pair(row, last)
    series = [(rt, row["cells"][rt], colour(rt)) for rt in pair]
    series = [(rt, line, css, [p for p in line["points"] if p["decode_tps"]]) for rt, line, css in series]
    series = [x for x in series if x[3]]
    if not any(len(x[3]) > 1 for x in series):
        return ""
    dates = [ordinal(p["captured"]) for _, _, _, points in series for p in points]
    end = max(dates)
    start = min(min(dates), end - 7)
    highest = nice(max(p["decode_tps"] for _, _, _, points in series for p in points) * 1.12)

    def places(points):
        xs = apart([LEFT + (ordinal(p["captured"]) - start) / (end - start) * (W - LEFT - RIGHT) for p in points])
        return [((round(x, 1), round(TOP + (1 - p["decode_tps"] / highest) * (H - TOP - BOTTOM), 1)), p) for x, p in zip(xs, points)]

    out, room = [], Room()
    for part in (0, 0.5, 1):
        y = round(TOP + (1 - part) * (H - TOP - BOTTOM), 1)
        label = axis_number(highest * part)
        out.append(f'<line x1="{LEFT}" x2="{W - RIGHT}" y1="{y}" y2="{y}" stroke="var(--{"axis" if part == 0 else "grid"})"/>'
                   f'<text x="{LEFT - 6}" y="{y + 4}" text-anchor="end">{label}</text>')
        room.take(0, y - 6, LEFT - 4, y + 6)
    out += [f'<text x="{x}" y="{H - 5}" text-anchor="{anchor}">{esc(label)}</text>' for x, anchor, label in date_labels(start, end)]
    room.take(0, H - BOTTOM + 4, W, H)
    hover, ends, versions = [], [], []
    for count, (rt, line, css, points) in enumerate(series):
        spots = places(points)
        # the first line lies under the others, wider and with larger dots: where two run together, both are still seen
        width, size = (4, 5) if count == 0 else (2, 3.2)
        out += [f'<path d="{path}" fill="none" stroke="var(--{css})" stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"/>'
                for path in segments(spots)]
        if any(breaks(a, b) for a, b in zip(points, points[1:])):
            out.append('<g class="break"></g>')
        dots, labels = markers(spots, css, size, count == 0, room)
        out += dots
        versions += [(x, y, text, count == 0) for x, y, text in labels]
        hover += [[x, y, f"{day(p['captured'])}", f"{rt} {version_name(p['engine'])}", f"{number('decode_tps', p['decode_tps'])} tokens per second",
                   *mark_lines(p)] for (x, y), p in spots]
        ends.append((spots[-1], css, count == 0))
    # the numbers first, since every line must have its own; the version names take what room is left, the newest first
    for ((x, y), point), css, first in ends:
        words = number("decode_tps", point["decode_tps"])
        if point["sitting"] not in last:
            words += f", {day(point['captured'], short=True)}"
        up = -1 if first else 1
        out.append(room.text([(x + 8, y + 4, "start"), (x + 8, y + 4 + 11 * up, "start"), (x, y - 9, "end"), (x, y + 17, "end"),
                              (x + 8, y + 4 - 11 * up, "start"), (x, y - 21, "end"), (x, y + 29, "end"), (x - 8, y + 4, "end")],
                             words, f"value end {css}", wide=6.8, anyway=True))
    for x, y, text, first in sorted(versions, key=lambda v: -v[0]):
        middle = min(max(x, LEFT + 3 * len(text)), W - 3.2 * len(text) - 1)
        above, below = (middle, y - 9, "middle"), (middle, y + 17, "middle")
        out.append(room.text([above, below] if first else [below, above], text, "version"))
    hover.sort(key=lambda h: (h[0], h[1]))
    names = " and ".join(rt for rt, *_ in series)
    return (f'<figure class="chart"><figcaption><b>{esc(row_label(row))}</b> <span class="soft">{esc(names)}</span></figcaption>'
            f'<svg viewBox="0 0 {W} {H}" role="img" tabindex="0" aria-label="{esc(row_label(row))}: decode of {esc(names)} by date. The numbers are in the table below." '
            f"data-points='{esc(json.dumps(hover, ensure_ascii=False, separators=(',', ':')))}'>{''.join(out)}"
            '<circle class="ring" r="8" fill="none" stroke="var(--ink)" stroke-width="1.5" visibility="hidden"/></svg></figure>')


def apart(xs):
    """The places of one line's points, moved so that two of them are GAP apart where there is room."""
    gap = min(GAP, (W - LEFT - RIGHT) / max(len(xs) - 1, 1))
    for i in range(1, len(xs)):
        xs[i] = max(xs[i], xs[i - 1] + gap)
    over = W - RIGHT
    for i in range(len(xs) - 1, -1, -1):
        xs[i] = min(xs[i], over)
        over = xs[i] - gap
    return xs


def ordinal(date):
    return datetime.date.fromisoformat(date).toordinal()


def nice(value):
    """The end of an axis: 1, 1.5, 2, 3, 4, 5, 6 or 8 times a power of ten."""
    power = 10 ** (len(str(int(max(value, 1)))) - 1)
    return next(step * power for step in (1, 1.5, 2, 3, 4, 5, 6, 8, 10) if step * power >= value)


def axis_number(value):
    return f"{value:,.0f}" if value == int(value) else f"{value:.1f}"


def date_labels(start, end):
    a, b = datetime.date.fromordinal(start), datetime.date.fromordinal(end)
    out = [(LEFT, "start", f"{a.day} {a:%b}"), (W - RIGHT, "end", f"{b.day} {b:%b}")]
    if a.year != b.year:
        out = [(x, anchor, f"{label} {d.year}") for (x, anchor, label), d in zip(out, (a, b))]
    return out


def breaks(before, p):
    """Whether a number may not be compared with the one before it (measured in another way, same_way; other model file)."""
    mark = p["mark"].get("decode_tps") or {}
    return bool(mark.get("way_changed") or mark.get("harness_changed")
                or (p["sha256"] and before["sha256"] and p["sha256"] != before["sha256"]))


def segments(spots):
    """The line of a series, cut where breaks() says."""
    paths, current, before = [], [], None
    for (x, y), p in spots:
        if before is not None and breaks(before, p) and current:
            paths.append(current)
            current = []
        current.append(f"{x} {y}")
        before = p
    paths.append(current)
    return ["M" + "L".join(path) for path in paths if len(path) > 1]


def markers(spots, css, size, above, room):
    """A dot per version, small dots for its repeats, a red triangle where the number got worse -> (SVG, the version names to
    place: (x, y, text) of the point each version starts at)."""
    out, dense, before = [], len(spots) > 26, None
    labels = []
    for (x, y), p in spots:
        new = before is None or p["engine"] != before
        last = p is spots[-1][1]
        if new or last or not dense:
            r = size if new or last else size * 0.6
            out.append(f'<circle cx="{x}" cy="{y}" r="{r:g}" fill="var(--{css})" stroke="var(--card)" stroke-width="{2 if new or last else 1}"/>')
            room.take(x - r, y - r, x + r, y + r)
        if new:
            labels.append((x, y, version_name(p["engine"])))
        if (p["mark"].get("decode_tps") or {}).get("verdict") == "slower":
            up = -14 if above else 14
            out.append(f'<path class="fell" d="M{x - 5} {y + up - 4}h10l-5 8z" fill="var(--bad)" stroke="var(--card)" stroke-width="1"/>')
            room.take(x - 5, y + up - 4, x + 5, y + up + 4)
        before = p["engine"]
    return out, labels


def mark_lines(p):
    """What stands beside an earlier number, in the chart and in the table: what changed, and what the replies say of it."""
    mark = p["mark"].get("decode_tps") or {}
    way = [same_way.sentence(p["captured"], mark["way_changed"])] if mark.get("way_changed") and mark.get("prev_value") is None else []
    return way + change_lines(mark, p["captured"]) + list(filter(None, [p["reply_note"], p["cache_words"], p["a"].get("sampler")]))


def change_lines(mark, captured=None):
    if mark.get("verdict") in CALLED:
        words = change_words("decode_tps", *size_of(mark), beside=bool(mark.get("beside")))
        return [f"{words} {'as' if re.search(r'as (fast|high)$', words) else 'than'} {version_name(mark['prev_engine'])}"
                + (f" ({ANSWERS[mark['answer']]})" if mark.get("answer") else "")]
    words, days = unconfirmed(mark.get("nights")), " and ".join(dict.fromkeys(filter(None, (mark.get("prev_captured"), captured))))
    if mark.get("note") and abs(mark["pct"]) > SPREAD_FLAG:
        said = same_way.listed([same_way.said_of(mark["note"])])
        return [f"{words[0].upper()}{words[1:]} ({days}). {said}" if mark["note"]["kind"].startswith("programs") else said]
    if mark.get("engine_changed") is False and mark.get("build_changed"):
        return ["the same version, built anew"]
    if mark.get("verdict") == "open" and mark.get("spread") is not None and not mark.get("confirmed"):
        return [f"{words[0].upper()}{words[1:]} ({days})."]
    return []


# ---------------------------------------------------------------- how each number was made

def linked(said):
    """A reason as it stands on the page: what it says of another build links to the runs."""
    return esc(said).replace(BUILD_WORDS, f'<a href="{BUILD_PAGE}">{BUILD_WORDS}</a>')


def reasons_block(row):
    """Every reason why two numbers of this row have no order, for each speed once."""
    out = []
    for rt in S.named(row)[1:]:
        whys = {}
        for metric in S.SPEEDS:
            why = why_no_order(S.no_order(row, rt, metric), row["against"], rt)
            if why:
                whys.setdefault(why, []).append(METRIC[metric][0].lower())
        said = "; for ".join(f"{listing(metrics)}: {why}" for why, metrics in whys.items())
        if said:
            out.append(f"<p>{esc(row['against'])} and {esc(rt)} are not ranked for {linked(said)}.</p>")
    return "".join(out)


def run_details(data, row):
    parts = [reasons_block(row)]
    parts += [run_block(data, rt, line) for rt, line in sorted(row["cells"].items(), key=lambda kv: (kv[0] != data["subject"], kv[0]))]
    parts += [run_block(data, line["runtime"], line, older=True) for line in row["older"]]
    return (f'<details class="runs" id="{row["id"]}"><summary>{esc(row_label(row))}: commands, runs and earlier numbers</summary>'
            + "".join(parts) + "</details>")


def run_block(data, rt, line, older=False):
    p = line["current"]
    out = [f"<h4>{esc(rt)} {esc(version_name(p['engine']))}{' (another model file)' if older else ''}</h4>"]
    facts = [f"File: <code>{esc(p['file'] or p['model_id'])}</code> from <code>{esc(line['repo'])}</code>, {esc(p['bits']['text'])}.",
             esc(f"Measured {day(p['captured'])}, {plural(len(p['runs']), 'run')} counted of {len(p['rows'])}.")]
    if build_words(p["arm"]):
        facts.append(esc(f"{build_words(p['arm'])}."))
    if p["build"] and p["build"] != p["engine"]:
        facts.append(f"Program: build <code>{esc(p['build'])}</code>.")
    if p["cpu_library"]:
        facts.append(esc(f"The library that does the arithmetic on the CPU: {cpu_library.words(p['cpu_library'])}."))
    for text in dict.fromkeys(r.get("bench_pass") for r in p["rows"]):
        if text:
            of_it = [r.get("_means", ()) for r in p["rows"] if r.get("bench_pass") == text]
            facts.append(esc(pass_words(text, [speed for speed in ("prefill", "decode") if all(speed in means for means in of_it)])))
    if S.cap_text(p):
        facts.append(esc(S.cap_text(p)))
    if cores := S.load_beside(p):
        facts.append(f"Other programs kept up to {cores:.1f} processor cores busy beside these runs.")
    facts += map(esc, S.start_texts(p))
    if p["status"] != "measured":
        facts.append(esc(sentence("no number: " + S.why_empty(p, "decode_tps"))))
    out.append(f"<p>{' '.join(facts)}</p>")
    out.append(command_block(data, p))
    out.append(profile_block(data, p))
    out.append(runs_table(p))
    if len(line["points"]) > 1:
        out.append(history_table(line))
    return "".join(out)


def command_block(data, p):
    """The command of the last run as its record holds it, and the line of the list that made it. A command for the whole list only
    where it runs as it stands: the list lies in this checkout, and the device is one that can hang on the reader's computer."""
    commands = [r["_command"] for r in p["rows"] if r["_command"]]
    listed = [c for c in data["folder"].commands.get(p["sitting"], []) if c["arm"] == p["arm"] and c["model_id"] == p["model_id"]
              and c["task"] == p["task"] and records.matches_sampler(c, p) and os.path.basename(c["opts"].get("file", p["file"])) == os.path.basename(p["file"])]
    listed.sort(key=lambda c: c["opts"].get("context-tokens") != p["rows"][-1]["context_tokens"])
    out = ""
    if commands:
        out += f"<p>The command, as the device ran it:</p><pre>{esc(commands[-1])}</pre>"
    if listed:
        file, option = listed[0]["file"], {"ios": "iphone", "mac": "mac", "android": "android"}.get(p["platform"])
        out += f"<p>The line of the list <code>{esc(file)}</code>:</p><pre>{esc(listed[0]['line'])}</pre>"
        if option and " (DDP " not in p["device"] and os.path.isfile(os.path.join(records.ROOT, file)):
            out += f"<p>To run the whole list again:</p><pre>./bench matrix {esc(file)} --platform {option}</pre>"
        elif p["sitting"] in data["folder"].copied:
            out += f"<p>The whole list lies beside the records: <code>raw/{esc(p['sitting'])}/list.cells</code>.</p>"
    return out or "<p>The records of this run do not hold the command.</p>"


def profile_block(data, p):
    """The finished command that shows where the time of this very run went; nothing for a row that ./bench profile cannot run."""
    command = profile_next.command_of(p["rows"][-1], shared=True)
    if not command:
        return ""
    lab, name = re.search(r" \(DDP ([^)]+)\)$", p["device"]), device_name(p["device"], data["folder"].sessions.values())[0]
    where = f"on a {name} connected by USB" if p["platform"] == "android" else "on this kind of computer"
    paid = f" With <code>--ddp {esc(lab[1])}</code> behind it, on the same phone of the device lab, in your own Cloud project; that is billed." if lab else ""
    return f"<p>Where the time goes, {esc(where)}:{paid}</p><pre>{esc(command)}</pre>"


def runs_table(p):
    if not p["runs"]:
        files = "".join(f"<li><code>{esc(r['_record'])}</code></li>" for r in p["rows"])
        return f"<p>Records:</p><ul>{files}</ul>"
    first = f' title="{esc(sentence(S.why_empty(p, "ttft_ms")))}"' if p["ttft_ms"] is None else ""
    rows = []
    for i, run in enumerate(p["runs"], 1):
        cells = "".join(f"<td{first if m == 'ttft_ms' else ''}>{table_number(p, m, run[m])}</td>" for m in S.METRICS) + gpu_cell(p["gpu_mem"], run["gpu"] and run["gpu"][1])
        note = f'<small>{esc(run["sampler"])}</small>' if run.get("sampler") else ""
        rows.append(f'<tr><td>{i}</td>{cells}<td class="left"><code>{esc(os.path.basename(run["record"]))}</code>{note}</td></tr>')
    folder = os.path.dirname(p["runs"][0]["record"])
    head = "".join(f"<th>{esc(METRIC[m][0])}</th>" for m in S.METRICS) + ("<th>GPU memory</th>" if p["gpu_mem"] else "")
    return (f'<div class="scroll"><table class="log"><thead><tr><th>Run</th>{head}<th class="left">Record in <code>{esc(folder)}</code></th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>' + under_table([p]) + '</div>')


def gpu_cell(shown, value):
    """The GPU's memory in a table of runs or of days, where the table has a column for it."""
    return "" if not shown else "<td>not measured</td>" if value is None else f"<td>{number('mem_peak_mb', value)}</td>"


def history_table(line):
    rows, gpu = [], any(p["gpu_mem"] for p in line["points"])
    for p in reversed(line["points"]):
        cells = "".join(f"<td>{table_number(p, m, S.regression_value(p, m))}</td>" for m in S.METRICS) + gpu_cell(gpu, p["gpu_mem"] and p["gpu_mem"][0])
        note = "; ".join(mark_lines(p) if p["status"] == "measured" else ["no number: " + S.why_empty(p, "decode_tps")])
        rows.append(f'<tr><td class="left">{esc(day(p["captured"], short=True))}</td><td class="left">{esc(version_name(p["engine"]))}'
                    + (f'<small>{esc(cpu_library.words(p["cpu_library"]))}</small>' if p["cpu_library"] else "") + f'</td>{cells}'
                    f'<td class="left"><code>{esc(p["sitting"])}</code>{f"<small>{esc(note)}</small>" if note else ""}</td></tr>')
    head = "".join(f"<th>{esc(METRIC[m][0])}</th>" for m in S.METRICS) + ("<th>GPU memory</th>" if gpu else "")
    return ('<p>All measurements of this file:</p><div class="scroll"><table class="log"><thead><tr><th class="left">Date</th><th class="left">Version</th>'
            f'{head}<th class="left">Folder in <code>raw</code></th></tr></thead><tbody>{"".join(rows)}</tbody></table>' + under_table(line["points"]) + '</div>')


# ---------------------------------------------------------------- what has no number, and the foot

def not_measured(data):
    nothing = f"<p>{esc(digest.absent_line(data))}</p>" if data["absent"] else ""
    if not data["missing"]:
        return f'<section id="not-measured"><h2>No number in the last run</h2>{nothing}</section>' if nothing else ""
    if words := digest.missing_words(data, data["missing"], details=False):
        nothing += f"<p>{esc(words)}</p>"
    cut = collections.defaultdict(list)     # one line for each thing that the limit left out on a device, not one for each of its rows
    for m in data["missing"]:
        if m["cut"]:
            cut[m["device"], cut_name(m), m["why"]].append(m)
    own = ", with each runtime's own file"
    rows = "".join(f'<tr><td>{esc((shown_model(of[0]["model"]) + " " + ("" if of[0]["second"] else of[0]["label"])).strip())}<small>{esc(device_words(data, device))}{own if of[0]["second"] else ""}</small></td>'
                   f'<td>{esc(listing(dict.fromkeys(map(with_version, of))))}<small>{plural(len(of), "row")}</small></td>'
                   f'<td>Not measured in the last run: {esc(why.removeprefix("left out: "))}.</td></tr>' for (device, _, why), of in cut.items())
    return f'<section id="not-measured"><h2>No number in the last run</h2>{nothing}{_rows(data, "Why", [(m, m["why"]) for m in data["missing"] if not m["cut"]], rows)}</section>'


def failed_runs(data):
    """The versions of which some runs ended with an error: their numbers stand in the tables and are those of the other runs."""
    found = [(m, digest.failed_words(m)) for m in data["failed_runs"]]
    return (f'<section id="failed-runs"><h2>Runs that ended with an error in the last run</h2><p>The numbers of these rows are those of the other '
            f'runs.</p>{_rows(data, "Runs with an error", found)}</section>') if found else ""


def _rows(data, head, found, first=""):
    rows = first + "".join(f'<tr><td>{esc((shown_model(m["model"]) + " " + m.get("label", "")).strip())}<small>{esc(device_words(data, m["device"]))}, {esc(processor_of(m))}</small></td>'
                   f'<td>{esc(with_version(m))}<small>{esc(lower(task_words(m["task"])[0]))}</small></td><td>{esc(sentence(words))}</td></tr>'
                   for m, words in found)
    return (f'<div class="scroll"><table class="changes"><thead><tr><th>Model and device</th>'
            f'<th>Runtime and task</th><th>{head}</th></tr></thead><tbody>{rows}</tbody></table></div>')


def first_runs(rows):
    """Which runs are left out as the first after an install: those with that mark, and whose they are. A first run without it counts."""
    whose = sorted({f"{runtime_of(r['platform'], r['runtime'])[0]} on {SYSTEMS.get(r['platform'], r['platform'].capitalize())}" for r in rows if r["first_ever"] == "True"})
    return (f" Left out are the runs that the records mark as the first after an install ({listing(whose)}): the program writes its cache "
            "in them.") if whose else ""


def foot(data):
    folder = data["folder"]
    out = ["<footer>"]
    failed = {n: why for n, why in folder.rejected.items() if n not in folder.withdrawn}
    for left, words in ((failed, "left out: the check before it failed"), (folder.withdrawn, "withdrawn after it was published")):
        if left:
            out.append(f"<details><summary>{plural(len(left), 'session')} {words}</summary><ul>"
                       + "".join(f"<li><code>{esc(n)}</code>: {esc(why)}</li>" for n, why in sorted(left.items())) + "</ul></details>")
    for files, what in ((folder.unusable, "without a usable number"), (folder.broken, "not readable")):
        if files:
            out.append(f"<details><summary>{plural(len(files), 'record file')} left out: {what}</summary><ul>"
                       + "".join(f"<li><code>{esc(n)}</code>: {esc(why)}</li>" for n, why in files) + "</ul></details>")
    if folder.other_tasks:
        out.append(f"<p class=\"soft\">{plural(sum(folder.other_tasks.values()), 'run')} of other tasks in this folder "
                   f"are not shown: {esc(', '.join(sorted(folder.other_tasks)))}.</p>")
    if data["lines"]:
        first = min(p["captured"] for line in data["lines"] for p in line["points"])
        out.append(f"<p>{plural(len(folder.rows), 'run')} since {esc(day(first))}. Each number is the middle value of the runs of one day."
                   f"{esc(first_runs(folder.rows))}</p>")
    out.append("<p>Is your file missing? <code>./bench track ORG/REPOSITORY --dry-run</code> says whether the weekly lists have it, and if not, why.</p>")
    out.append(f'<p>Made with <a href="{REPOSITORY}">edge-llm-bench</a>, <code>./bench page</code>, '
               f'{esc(day(datetime.date.today().isoformat()))}. <a href="{WORDS_PAGE}">What the numbers mean</a>.</p></footer>')
    return "\n".join(out)

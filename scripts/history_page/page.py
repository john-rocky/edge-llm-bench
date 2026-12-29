"""The page: one self-contained HTML file, readable without JavaScript, on a phone and in dark mode.

standings.py and news.py say what is true; this file only says it in HTML. Every text on the page is written here or in
words.py. Without a subject (--subject) it takes no side: no runtime is marked, and none is the one the others are
compared with.
"""
import collections
import datetime
import html
import itertools
import json
import os
import re

import asked
import cpu_library
import digest
import fastest_forms
import first_screen
import measured_files
import records
import right_answers
import profile_next
from record_conditions import prompt_words
import render_leaderboard as judge
import drafters
from bench_common import (of_sessions_that_count, TEXT_KINDS, drafter_of, engine_of, plain_arm, KNOWN_WRONG, KNOWN_WRONG_AT, KNOWN_WRONG_HEAD, build_words, bandwidth_ceiling, share_of_rows, bandwidth_utilization,
                          fmt_bw, logical_model)
import standings as S
import steps
from names import COLOURS, OTHER_COLOUR, device_name, runtime_of, same_version, shown_model, version_key, version_name
from cloud_week.settings import NOT_MEASURED
from news import CALLED, FIRST_ANSWERS
import same_way
from regression_rule import SPREAD_FLAG, unconfirmed
from row_colours import COLOUR_NOTES, GREEN_LEGEND
from words import (ANSWERS, METRIC, SHORT_RULE, change_words, day, days, few_runs, how_measured, listing, lower, not_decided_yet, number, recovered,
                   pass_words, plural, processor_of, rule_sentences, sentence, size_of, speed_name, standing_words, task_name, task_words,
                   why_no_order, with_version, cut_name, who)

HERE = os.path.dirname(os.path.abspath(__file__))
RIVALS_PER_TABLE = 3
CHANGES_SHOWN = 12
BOARD_ROWS = 4    # the numbers a side that the board at the top draws
SYSTEMS = {"android": "Android", "ios": "iOS", "mac": "macOS", "linux": "Linux"}
SHORT_QUESTIONS, MATHS = "Short questions", "School maths"
MARKED = None   # the runtime whose columns and lines stand out (--subject); None = none does
REPOSITORY = "https://github.com/john-rocky/edge-llm-bench"
WIDTHS_PAGE = REPOSITORY + "/blob/main/methodology/widths.tsv"
MEMORY_PAGE = REPOSITORY + "/blob/main/methodology/memory.md#peak-memory"   # what each program's memory number counts
WORDS_PAGE = REPOSITORY + "/blob/main/docs/what-the-numbers-mean.md"
BUILD_WORDS = "android-s26-cpu-llama.cpp"      # the trial named in methodology/fastest-forms.tsv
BUILD_PAGE = REPOSITORY + "/tree/main/results/trials/2026-12-23-llama.cpp-files-s26-cpu"        # the runs behind it
END = None      # what the tables leave to the last section of the page (End)
LISTED = {}     # sitting -> the lines of the lists it ran (records.Folder.commands), for a point's file=


def esc(text):
    """Text as HTML. A number stays on one line with its % sign and with the word run."""
    text = re.sub(r"(?<=\d) (?=%|runs?\b)", "\u00a0", "" if text is None else str(text))
    return html.escape(text, quote=True)


def column(metric):
    """The name over a column of numbers. Memory's says on a page of its own what it counts."""
    name = esc(HEADINGS[metric][0])
    return f'<a href="{MEMORY_PAGE}">{name}</a>' if metric == "mem_peak_mb" else name


def slug(*parts):
    return re.sub(r"[^a-z0-9]+", "-", " ".join(str(p) for p in parts).lower()).strip("-")


def title(data):
    return f"{data['subject']} beside other runtimes: speed on real devices" if data["subject"] else \
        "Language models on real devices: how fast each runtime is"


def render(data, extra=""):
    """The whole document. extra = an HTML fragment for its own section before the foot."""
    global MARKED, LISTED, END
    order = PageOrder(data)
    data = dict(data, order=order, absent=sorted(data["absent"], key=lambda item: order.device(item[0])))
    for group in ("missing", "failed_runs"):
        data[group] = [m for m in data[group] if m["task"] not in TEXT_KINDS]
    MARKED, LISTED, END = data["subject"], data["folder"].commands, End(data)
    for (_, device, processor, task), rows in data["tables"].items():
        for count, row in enumerate(rows, 1):
            row["id"] = slug(device, processor, task, count)   # the anchor of its commands and records
    for (_, device, processor, task), rows in data["pairs"].items():
        for count, row in enumerate(rows, 1):
            row["id"] = slug(device, processor, task, "helper", count)
    for tables in (data["tables"], data["pairs"]):
        for rows in tables.values():
            for row in rows:
                for n, other in enumerate(row.get("fold", ()), 1):
                    other["id"] = slug(row["id"], "file", n)
                for other in row.get("files", ()):
                    other["id"] = row["id"]
    trials = trials_table(data)
    body = [top(data, bool(trials))]

    notes = [data["folder"].sessions.get(key, {}).get("list") for key in data["last"]]
    body += [f'<p>{esc(note)}</p>' for note in sorted({item["omitted"] for item in notes if isinstance(item, dict) and item.get("omitted")})]
    if data["lines"]:
        fall, above = fallen_line(data)
        body += [fall if above else "", stand(data), short_of(data), changed(data, "" if above else fall)]
        body += device_sections(data)
    body.append(helper_availability(data))
    body += [not_measured(data), failed_runs(data)]
    if extra:
        body.append(f"<section>{extra}</section>")
    body += [trials, meaning(data), foot(data)]
    css, js = (open_text(name) for name in ("style.css", "script.js"))
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{esc(title(data))}</title>\n<style>\n{css}</style>\n</head>\n<body>\n<main>\n"
            + "\n".join(part for part in body if part) + f"\n</main>\n<script>\n{js}</script>\n</body>\n</html>\n")


TRIALS = (("tried_release", "release"), ("tried_threads", "threads"), ("tried_flags", "settings"), ("tried_file", "model file"))
TRIAL_LINK = "what was tried for each runtime"


def trial_cell(value):
    """A date belongs to the trial, which need not be the day in the name of its folder."""
    labels = {"open": "being checked", "-": "—", "not tried": "not tried"}
    if value.startswith("open, "):
        return esc(value)
    if value in labels:
        return labels[value]
    date, folder = value.split(" ", 1)
    return f'<a href="{REPOSITORY}/tree/main/{esc(folder)}">{day(date, short=True)}</a>'


def trials_table(data):
    """Match the plain replies to the table once, using the processor of each arm (a GPU table may include an integrated GPU)."""
    used = {}
    macs = {d for p, d, _, _ in data["tables"] if p == "mac"}
    for (platform, device, processor, _), rows in data["tables"].items():
        key = data["order"].key((platform, device, processor))
        shown = device_name(device, data["folder"].named())[0]
        for row in rows + [other for r in rows for other in r.get("fold", ())]:
            row["forms"] = {}
            row["untried"] = set()
            for rt, line in row["cells"].items():
                if not any(S.printed(line["current"], metric)[0] is not None for metric in S.SPEEDS):
                    continue
                place = platform, judge.place(platform, line["arm"]), fastest_forms.engine(line["arm"])
                forms = fastest_forms.lines_at(place)
                if fastest_forms.untried_mac(place, shown, forms):
                    row["untried"].add(rt)
                for form in forms:
                    if form["status"] == "fastest" and fastest_forms.on_device(form, shown):
                        row["forms"][rt] = form
                        # A form shared by several devices stands with the first one that used it.
                        used[form["id"]] = min(key, used.get(form["id"], key))
                        break
    if not used:
        return ""
    labels = ["device or platform", "processor", "runtime", "fastest known form", *(label for _, label in TRIALS)]
    head = "".join(f"<th>{label}</th>" for label in labels)
    body = []
    forms = [form for form in fastest_forms.table() if form["id"] in used]
    for form in sorted(forms, key=lambda f: used[f["id"]]):
        platform = form["platform"]
        # A page with one Mac uses the short platform label, as before.
        specific = form["devices"] and (platform != "mac" or len(macs) > 1)
        where = ", ".join(form["devices"]) if specific else SYSTEMS.get(platform, platform.capitalize())
        name = runtime_of(platform, form["runtime"])[0]
        values = [esc(where), esc(form["processor"]), esc(name), esc(form["name"]), *(trial_cell(form[k]) for k, _ in TRIALS)]
        cells = "".join(f'<td data-label="{label}">{value}</td>' for label, value in zip(labels, values))
        body.append(f'<tr id="tried-{esc(form["id"])}">{cells}</tr>')
    return ('<details id="tried"><summary>What was tried to find each runtime\'s fastest form</summary>'
            '<p>This table shows the fastest public form we know for each runtime on each kind of device and what we tried to find it. '
            'Every speed measured with an older release or a different file, thread count or setting '
            'carries ※ and has a note below the comparison table.</p>'
            f'<table class="trials"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></details>')


def one_side(forms):
    """One line per model, even with several trials or several settings of the same runtime. An open check is undecided."""
    unique = {}
    for rt in sorted(forms):
        unique.setdefault(forms[rt]["id"], (rt, forms[rt]))
    parts = []
    for key, label in TRIALS:
        sides = [(rt, form[key]) for rt, form in unique.values() if form[key] != "-" and not form[key].startswith("open")]
        if {value == "not tried" for _, value in sides} == {True, False}:
            names = ", ".join(f"{rt}: {value if value == 'not tried' else day(value, short=True)}" for rt, value in sides)
            parts.append(f"{label} ({names})")
    return f'<p>Tried for one side only: {esc("; ".join(parts))}</p>' if parts else ""


def open_text(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return fh.read()


def device_words(data, device):
    name, note = device_name(device, data["folder"].named())
    return f"{name} ({note})" if note else name


def ran(data, line):
    """Did the last run measure this line, in its newest version or in an older one?"""
    return any(p["sitting"] in data["last"] for p in line["every"])


class PageOrder:
    """The places that have tables, including devices measured only with a helper model."""

    def __init__(self, data):
        self.rows = first_screen.listed()
        self.fresh = first_screen.last_devices(data)
        self.names = {}
        self.platforms = {row["device"]: row["platform"] for row in self.rows}
        for session in data["folder"].sessions.values():
            if session.get("device_identifier") and records.platform_of(session):
                self.platforms[session["device_identifier"]] = records.platform_of(session)
        self.data = data
        places = dict.fromkeys(k[:3] for k in (*data["tables"], *data["pairs"]))
        self.platforms.update((d, p) for p, d, _ in places)
        self.places = sorted(places, key=self.key)
        self.devices = {}
        for place in self.places:
            self.devices.setdefault(place[:2], self.key(place))
        # Marks are numbered as tables are written. Keep that numbering independent of the reading order.
        self.numbering = sorted(dict.fromkeys(k[:2] for k in places), key=lambda k: (k not in self.fresh, self.names[k[1]]))

    def key(self, place):
        platform, device, processor = place
        if device not in self.names:
            self.names[device] = device_words(self.data, device)
        return first_screen.place_key(platform, device, processor, rows=self.rows, fresh=(platform, device) in self.fresh,
                                      name=self.names[device])

    def device(self, device):
        """A list that names devices alone follows their first tables."""
        pair = self.platforms.get(device, ""), device
        return self.devices[pair] if pair in self.devices else self.key((*pair, ""))

    def row(self, row):
        device = row["device"]
        return self.key((row.get("platform") or self.platforms.get(device, ""), device, row["processor"]))


def model_words(name):
    """A model as its public files write it: Qwen3.5-0.8B, LFM3-1.7B. Gemma 4 E2B stays, and so does a name of another form."""
    name = shown_model(name)
    short = re.sub(r"^(Qwen|LFM|MiniCPM) ?(\d[\d.]*) (?=\d)", r"\1\2-", name)
    return re.sub(r" (?=A\d)", "-", short) if short != name else name


def row_label(row):
    return f"{model_words(row['model'])} {row['label']}".strip()


def where_words(data, row):
    """'Galaxy S26 (SM-S942Q), CPU; 1,024 tokens in, 256 tokens out'."""
    return f"{device_words(data, row['device'])}, {row['processor']}; {lower(task_words(row['task'], [row])[0])}"


def marked(runtime, *classes):
    """The class of a runtime's heading: the one the page was asked to mark (--subject) stands out."""
    classes = [c for c in (*classes, "ours" if MARKED and runtime.startswith(MARKED) else "") if c]
    return f' class="{" ".join(classes)}"' if classes else ""


def band(runtime, version=""):
    """The head of a column: the runtime's name in its band, and small under it the version and which package of the runtime it is."""
    name, _, kind = runtime.partition(" (")
    small = " ".join(filter(None, (kind.rstrip(")"), version)))
    return f'<span class="rt">{esc(name)}</span>' + (f"<small>{esc(small)}</small>" if small else "")


def beside(runtime):
    """The runtime's name beside its numbers on a phone, small under it which package of the runtime it is."""
    name, _, kind = runtime.partition(" (")
    return esc(name) + (f"<small>{esc(kind.rstrip(')'))}</small>" if kind else "")


def name_html(runtime):
    """A runtime's name that breaks between its words only, not at the hyphen of LiteRT-LM; the long name of a package may."""
    return " ".join(f'<span class="nb">{esc(word)}</span>' if len(word) < 14 else esc(word) for word in runtime.split(" "))


def colour(runtime):
    """The class of a runtime's colour: its own, whichever runtime the page is about."""
    return next((css for name, css in COLOURS.items() if runtime.startswith(name)), OTHER_COLOUR)


# The head of the reply speed, where it is shown with its share of the memory's bandwidth.
BANDWIDTH = "How much of the memory's bandwidth a decode speed uses"
BANDWIDTH_HEAD = ("An estimate. Far below 100 %, a speed may still get faster; near 100 %, hardly with the same model file and no helper model.")


def share_of_bandwidth(point, notes):
    """The share a decode speed uses, by the function and the two tables behind the `bw` number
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
        return fmt_bw(used)
    if drafter_of(point["arm"]) in ("on", "adaptive"):
        notes.say("With a helper model one pass over the file gives several tokens, so those speeds say nothing of the bandwidth.")
    elif logical_model(point["model_id"]).endswith("(MoE)"):
        notes.say("A mixture-of-experts model reads only a part of its file for one token, so no share is given for it.")
    elif not bandwidth_ceiling(point["device"])[0]:
        notes.say("The memory bandwidth of some devices here is not known; their speeds stand without a share.")
    else:
        notes.size(which, False)
    return ""


class Notes:
    """The numbered notes under one table. The same text keeps its number; `about` is a heading several notes share. The notes about
    the answers have letters and stand last, so that a number always belongs to a speed."""

    def __init__(self):
        self.found, self.lettered = [], []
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

    def letter(self, text, about="The answers"):
        if (about, text) not in self.lettered:
            self.lettered.append((about, text))
        return f"<sup>{chr(ord('a') + self.lettered.index((about, text)))}</sup>"

    def mark(self, text, about=""):
        if (about, text) not in self.found:
            self.found.append((about, text))
        return f"<sup>{self.found.index((about, text)) + 1}</sup>"

    def html(self):
        groups = {}
        for count, (about, text) in enumerate(self.found, 1):
            groups.setdefault(about, []).append(f"<li><sup>{count}</sup> {esc(text)}</li>")
        for about, text in self.lettered:
            groups.setdefault(about, []).append(f"<li>{self.letter(text, about)} {esc(text)}</li>")
        return "".join(f'<div class="notes">{f"<p>{esc(about)}:</p>" if about else ""}<ul>{"".join(found)}</ul></div>'
                       for about, found in groups.items())


class End:
    """Every long text of the page, for its last section: a heading -> its sentences, each once, in page order. The tables
    themselves use one ※ for all the notes on a number or a row."""

    def __init__(self, data=None):
        self.data = data
        self.texts, self.reasons, self.notes = {}, {}, Notes()
        self.place = ()
        self.colours = {}
        self.shown = set()      # the rows whose speeds stand in a first table

    def marks(self, row, metric, runtimes):
        """A first table and a device table often show the same speeds. Paint those cells once."""
        key = metric, tuple((rt, id(line["current"]), rt in runtimes) for rt, line in row["cells"].items()), row.get("folded", False), id(row.get("other_files"))
        if key not in self.colours:
            self.colours[key] = S.visible_marks(row, metric, runtimes)
        return self.colours[key]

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

    def add(self, heading, text, *, general=False):
        found = self.texts.setdefault(heading, {})
        if text:
            found[text] = () if general else min(self.place, found.get(text, self.place))

    def reason(self, text, where):
        """The whole reason of a mark or of a grey number, with the places it belongs to. The range of an estimate stands under its number in the table of its test."""
        text = re.sub(r" is an estimate, between [\d.,]+ and [\d.,]+ (tok/s|ms)$", " is an estimate, and the range stands under the number in the table of its test", text.rstrip("."))
        places = self.reasons.setdefault(sentence(text.rstrip(".")), {})
        places[where] = min(self.place, places.get(where, self.place))


def pass_notes(row, runtimes, metric):
    """Only the two known states. A start-up run or another engine in a used process is neither."""
    if metric == "mem_peak_mb":
        return {}
    groups = collections.defaultdict(lambda: ([], []))
    for rt in runtimes:
        line = row["cells"].get(rt)
        if not line or not S.printed(line["current"], metric)[0]:
            continue
        first, later = groups[judge.place(row["platform"], line["arm"])]
        state = judge.headline_state(row["platform"], row["task"], line["current"]["a"])
        if state == judge.FIRST_PASS:
            first.append(rt)
        elif state == judge.FULL_PASS:
            later.append(rt)
    notes = {}
    for first, later in groups.values():
        if len(first) <= len(later):
            notes.update(dict.fromkeys(first, "timed in the first pass"))
        else:
            notes.update(dict.fromkeys(later, "timed after a full pass"))
    return notes


OTHER_FORM = "not in its fastest known form"


def form_note(point, form):
    """What the record shows about the release and settings, even when no gain was measured for this speed."""
    record, _ = judge.form_row(point["platform"], point["task"], point["arm"], point["a"])
    version = record["engine_version"] or ""
    # A package can give its release after a colon, as in litertlm-android:0.17.0.
    if ":" in version:
        record = dict(record, engine_version=version.replace(":", " "))
    if fastest_forms.in_form(form, record):
        return ""
    release, _, commit = form["release"].partition("=")
    if version == release or (commit and version.startswith(commit)):
        return OTHER_FORM
    if not judge.by_number(version):
        return ""
    measured = fastest_forms.numbers(record["engine_version"])
    listed = fastest_forms.numbers(release)
    if not measured or not listed or measured > listed:
        return ""
    return OTHER_FORM if measured == listed else f"older version {version_name(point['engine'])}"


class Colours:
    """The colours of one table and the notes under it (standings.marks): green for the fastest numbers, grey for one that
    does not count. A mark ※ stands beside the number, or beside the model's name where it concerns the whole row, and its few words stand
    under the table with the models they belong to."""

    def __init__(self, data, rows, runtimes, metrics, keep_row_marks=False):
        self.place = {row["id"]: f"{device_name(row['device'], data['folder'].named())[0]} {row['processor']}"
                      + (f" ({task})" if (task := task_name(row["task"])) else "") for row in rows}
        paint = END.marks if END and END.data is data else S.visible_marks
        self.of = {(row["id"], m): paint(row, m, runtimes) for row in rows for m in metrics}
        self.ranks = {}
        self.words, self.sentences, self.at_row = {}, {}, {}
        self.library = {}
        self.cpu_versions = {}
        self.sides = {}
        self.falls = {(row["id"], rt): clock_fall(line["current"]) for row in rows for rt, line in row["cells"].items() if rt in runtimes}
        self.clocks = {}
        self.covered = collections.defaultdict(set)
        self.single = len(rows) == 1
        self.passes = {(row["id"], m): pass_notes(row, runtimes, m) for row in rows for m in metrics}
        many = collections.Counter(row["model"] for row in rows)        # two rows of one model: with their bits
        self.name = {row["id"]: model_words(row["model"]) + (f" {row['label'] or bits_of(row, runtimes)}" if many[row["model"]] > 1 else "") for row in rows}
        self.grey, self.written = {}, {}      # (runtime, reason) -> its numbers; runtime -> all its numbers in this table
        places = {judge.place(line["current"]["platform"], line["arm"]) for row in rows for rt, line in row["cells"].items() if rt in runtimes}
        if "integrated GPU" in places and len(places) > 1:
            self.sentences["The integrated GPU's numbers are held only against each other."] = None
        by_reason = {}
        for metric in metrics:
            found = {row["id"]: self.of[row["id"], metric] for row in rows}
            mixed = [name for name in found if self.passes[name, metric]]
            # The pass is a fact of the numbers even if the judge gave more pairs another reason.
            for name in mixed:
                got = found[name]
                if got.note and got.note[0] == "timed in different states":
                    found[name] = got._replace(note=None)
            # Folding one row from a larger table must leave its shared marks beside the model.
            if self.single and not keep_row_marks:
                row = rows[0]
                got = found[row["id"]]
                if got.note or got.wide or got.days:
                    found[row["id"]] = self.single_note(row, metric, runtimes, got)
                    self.of[row["id"], metric] = found[row["id"]]
            said, few = judge.table_note(found, self.covered)
            if len(rows) > 1 and len(mixed) * 2 > len(rows):
                others = [name for name in found if name not in mixed]
                lead = f"Except for {listing(others)}, the" if others else "The"
                said = (said + f" {lead} numbers in this table were timed in different states.").strip()
            for row in sorted(rows, key=lambda row: -len(row["id"])):
                said = said.replace(row["id"], self.name[row["id"]])
            if said:
                for text in re.split(r"(?<=\.) (?=[A-Z])", said):
                    by_reason.setdefault(lower(re.sub(r"^Except for .*?, (?=this holds|the numbers|green numbers)", "", text)), {}).setdefault(text, []).append(METRIC[metric][0])
            for name, words in few.items():
                self.at_row.setdefault(name, {})[words] = None
        for texts in by_reason.values():        # one reason with other exceptions for each speed: each sentence names its speed
            self.sentences.update(dict.fromkeys(texts if len(texts) == 1 else [f"{listing([names[0], *map(lower, names[1:])])}: {lower(text)}" for text, names in texts.items()]))

    @staticmethod
    def single_note(row, metric, runtimes, got):
        """Attach each reason once to its side, or to the compared numbers for a shared reason."""
        notes = {rt: list(words) for rt, words in got.notes.items()}
        if got.wide:
            for rt, colour in got.marks.items():
                if colour == "best":
                    notes.setdefault(rt, []).append(got.wide)
        if got.note:
            _, whole = got.note
            compared = {rt: row["cells"][rt]["current"]["a"] for rt in runtimes if any(rt in pair for pair in got.pairs)}
            sides = set()
            for left, right in itertools.combinations(compared, 2):
                if (left, right) not in got.pairs:
                    continue
                pair = [(row["cells"][rt]["arm"], compared[rt]) for rt in (left, right)]
                for why, a, b in judge.unlike(row["platform"], row["task"], *pair, metric):
                    if whole.startswith(why):
                        sides.update(rt for rt, words in ((left, a), (right, b)) if words)
            # Launch limits on computers are also checked outside unlike().
            if whole.startswith("one side has a single launch"):
                sides = {rt for rt, a in compared.items() if len(a["launches"]) < 2}
            elif limit := re.match(r"one side has fewer than (\d+) (launches|counted passes)", whole):
                for rt, a in compared.items():
                    count = len(a["launches"]) if limit[2] == "launches" else (a["ranges"][metric] or [0, 0, 0])[2]
                    if count < int(limit[1]):
                        sides.add(rt)
            for rt in sides or compared:
                notes.setdefault(rt, []).append(got.note)
        if got.days:
            for rt in S.two_days(row, metric, runtimes) or {rt for one, other, _ in row["apart"] if (one, other) in got.pairs for rt in (one, other)}:
                notes.setdefault(rt, []).append(got.days)
        return got._replace(note=None, wide=None, days=None, notes=notes)

    def cpu_heading(self, rows, runtimes):
        """One library in the heading, or the models of each in one note."""
        for rt in runtimes:
            libraries = collections.defaultdict(list)
            engines = set()
            for row in rows:
                line = row["cells"].get(rt)
                if line and cpu_library.is_asked(line["arm"]) and line["current"]["decode_tps"]:
                    libraries[library_of(line["current"])].append(self.name[row["id"]])
                    engines.add(line["current"]["engine"])
            if not libraries:
                continue
            if len(libraries) == len(engines) == 1 and next(iter(libraries)) in ("XNNPACK", "YNNPACK"):
                self.library[rt] = next(iter(libraries))
                self.cpu_versions[rt] = next(iter(engines))
            else:
                order = ("YNNPACK", "XNNPACK", "both", cpu_library.words(cpu_library.ON), cpu_library.UNKNOWN)
                groups = "; ".join(f"{lib} for {', '.join(libraries[lib])}" for lib in order if lib in libraries)
                name = "LiteRT-LM's default" if rt == "LiteRT-LM" else rt
                self.sentences[f"CPU library of {name}: {groups}."] = None

    def version(self, rt, engine):
        version = version_name(engine) if engine else ""
        if rt not in self.library or rt == f"LiteRT-LM ({self.library[rt]})":
            return version
        if not version:
            return self.library[rt]
        return version + (", default: " if rt == "LiteRT-LM" else ", ") + self.library[rt]

    def row(self, row):
        """The mark beside the model's name, or ""."""
        for (name, _), found in self.of.items():
            for _, whole in filter(None, (found.note, found.wide, found.days, found.files)) if name == row["id"] else ():
                END.reason(whole, f"{row_label(row)}, {self.place[name]}")
        # A speed can have both a reason and a wide range. Another speed's sentence may already cover just one of them.
        seen = set()
        for words in self.at_row.get(row["id"], ()):
            left = [w for w in words.split("; ") if w not in seen and row["id"] not in self.covered[w]]
            if left:
                self.words.setdefault("; ".join(left), {})[row["id"], ""] = None
                seen.update(left)
        return MARK if row["id"] in self.at_row else ""

    def number(self, row, runtime, metric, more=()):
        """-> (css class, mark) of one number. more: [(few words, whole reason)] that the page itself has to say of it."""
        found = self.of.get((row["id"], metric))
        notes = [pair for pair in found.notes.get(runtime, ()) if pair[0] != judge.NO_RELEASE] if found else []
        told = " ".join(itertools.chain(*notes, [found.why.get(runtime, "")] if found else []))
        for few, whole in more:
            if whole not in told and few in told:
                END.reason(whole, f"{runtime}, {row_label(row)}, {self.place[row['id']]}")
        notes += [(few, whole) for few, whole in more if few not in told and whole not in told]
        if metric in S.SPEEDS and runtime in row.get("untried", ()):
            notes.append((fastest_forms.UNTRIED_MAC, fastest_forms.UNTRIED_MAC))
        if metric in S.SPEEDS and row.get("forms"):
            line = row["cells"][runtime]
            form = row["forms"].get(line["runtime"])
            covered = any(few.startswith("older version ") or whole.startswith(("another public form of ", "A faster public form of ", "The faster file is "))
                          for few, whole in notes)
            if form and not covered and (words := form_note(line["current"], form)):
                notes.append((words, words))
        for few, whole in notes:
            if self.single or few in (OTHER_FORM, fastest_forms.UNTRIED_MAC):
                self.sides.setdefault(few, {}).setdefault(row["id"], {})[runtime] = None
            else:
                self.words.setdefault(few, {})[row["id"], ""] = None
            END.reason(whole, f"{runtime}, {row_label(row)}, {self.place[row['id']]}")
        rank = found.marks.get(runtime, "") if found else ""
        self.written.setdefault(runtime, set()).add((row["id"], metric))
        if rank == "grey":
            self.grey.setdefault((runtime, found.why[runtime].rstrip(".")), {})[row["id"], metric] = self.name[row["id"]]
            END.reason(found.why[runtime], f"{runtime}, {row_label(row)}, {self.place[row['id']]}")
        timing = self.passes.get((row["id"], metric), {}).get(runtime)
        if timing:
            self.sides.setdefault(timing, {}).setdefault(row["id"], {})[runtime] = None
        fall = self.falls.get((row["id"], runtime))
        if fall:
            self.clocks.setdefault(row["id"], {})[runtime] = fall
        return rank, MARK if notes or timing or fall else ""

    def rank_word(self, row, rt, metric, rank):
        """For who hears the page: say "among the fastest" where that rank is proven, else say the colour."""
        if rank == "best":
            key = row["id"], metric
            if key not in self.ranks:
                self.ranks[key] = S.ranking(row, metric)
            if self.ranks[key].get(rt) != rank:
                return '<span class="sr"> green</span>'
        return f'<span class="sr"> {RANK_WORDS[rank]}</span>' if rank else ""

    def answer(self, row, runtime):
        """The mark at a count of right answers with replies that were cut, or from another program or version than the one that was timed."""
        one = asked.count(row["cells"][runtime])
        where, cut = f"{runtime}, {row_label(row)}, {self.place[row['id']]}", one["cut"]
        if cut:
            self.words.setdefault(f"{cut} of {one['of']} replies cut at the limit", {})[row["id"], f" ({runtime})"] = None
            END.reason(f"{cut} of the {one['of']} replies had not ended within {asked.reply_room(one['record'])}; they count as wrong", where)
        for whole in one["notes"]:
            suffix = f" ({runtime})" if self.single else ""
            self.words.setdefault("right answers counted with " + " ".join(asked.version(one["record"])), {})[row["id"], suffix] = None
            END.reason(f"The 300 questions were {whole}", where)
        return MARK if one["notes"] or cut else ""

    def clock_note(self):
        """One note for all the measurements from the same launches, including their copies on the cards."""
        if not self.single and 2 * len(self.clocks) > len(self.name):
            others = [name for key, name in self.name.items() if key not in self.clocks]
            lead = f"Except for {listing(others)}, every" if others else "Every"
            return f"{lead} row has a number measured while the phone lowered its CPU clock limit by more than {judge.CPU_CAP_MAX_DROP_PCT:g} %."
        places = [f"{name} ({', '.join(f'{rt} {fall}' for rt, fall in self.clocks[key].items())})" for key, name in self.name.items() if key in self.clocks]
        return "※ the phone lowered its CPU clock limit during the runs: " + ", ".join(places)

    def html(self):
        """The notes under the table, after all its numbers were written."""
        def marked_note(few, rows):
            if S.GREEN_NOTE.search(few):
                return f'※ <span class="green-note">{esc(few)}</span> <small>{esc(rows)}</small>'
            return f"※ {esc(few)}: {esc(rows)}"

        lines = [esc(said) for said in self.sentences]
        if self.clocks:
            lines.append(esc(self.clock_note()))
        for few, places in self.words.items():
            places = [(name, more) for name, more in places if more or name not in self.covered[few]]
            if not places:
                continue
            every = len(self.name) > 1 and {name for name, more in places if not more} == set(self.name)
            together = {}       # a model once, with all its runtimes in one pair of brackets
            for name, more in places:
                together.setdefault(name, []).append(more[2:-1])
            said = ", ".join(self.name[name] + (f" ({', '.join(group)})" if all(group) else "") for name, group in together.items())
            lines.append(marked_note(few, "every row" if every else said))
        for few, rows in self.sides.items():
            if few == OTHER_FORM and not self.single and 2 * len(rows) > len(self.name):
                others = [name for key, name in self.name.items() if key not in rows]
                lead = f"In every row except {listing(others)}" if others else "In every row"
                runtimes = {rt for group in rows.values() for rt in group}
                who = next(iter(runtimes)) if len(runtimes) == 1 else "at least one runtime"
                lines.append(esc(f"{lead}, {who} is {few}."))
                continue
            named = (f"{self.name[name]} ({', '.join(group)})" for name, group in rows.items())
            lines.append(marked_note(few, ", ".join(named)))
        for (runtime, why), numbers in self.grey.items():       # a whole column: its runtime alone, not every model
            who = "" if set(numbers) == self.written[runtime] else f", {', '.join(dict.fromkeys(numbers.values()))}"
            lines.append(f"Grey, {esc(why)}: {esc(runtime + who)}")
        return under_table(lines)


OPEN_NOTES = 3      # so many notes stand open under a table; a longer list is folded, so that the next table is in sight


def under_table(lines):
    notes = f'<ul class="under">{"".join(f"<li>{line}</li>" for line in lines)}</ul>' if lines else ""
    return notes if len(lines) <= OPEN_NOTES else f'<details class="marks"><summary>What the marks say: {len(lines)} notes</summary>{notes}</details>'


def measurement_notes(points):
    return under_table([esc(text) for text in judge.table_notes(p["a"] for p in points)])


def own_clock(points):
    """The tables of single runs and of all measurements print the prompt speed that the engine reported."""
    metric = "prefill_tps"
    apart = any(p.get(metric) and number(metric, S.printed(p, metric)[0]) != number(metric, p[metric]) for p in points)
    return "<p>The prompt speeds here are the engine's own. The tables above count up to the first output token.</p>" if apart else ""


def shown_notes(rows, runtimes, metrics):
    """Only the numbers in this part of a split table or in this model's card need a note."""
    def shown(point):
        return ("mem_peak_mb" in metrics and point["gpu_mem"]) or any(
            m in S.METRICS and S.regression_value(point, m) is not None for m in metrics)
    return measurement_notes(line["current"] for row in rows for rt, line in row["cells"].items()
                             if rt in runtimes and shown(line["current"]))


MARK = '<span class="note">※</span>'


# ---------------------------------------------------------------- the top

def answers_entries(data):
    """The words of the numbers of right answers, for what this page has of them."""
    if not asked.stored():
        return [("Right answers", f"left out here, because this copy of the bench does not have the stored checks of what each file answers ({asked.STORED[0]}).")]
    out = []
    if any(asked.counts(row["cells"]) for rows in data["tables"].values() for row in rows):
        out.append(("Right answers", "how many of the first 300 problems of GSM8K, a public set of school maths, a file solved; the same questions for each runtime, "
                    "asked once on a computer, also where the speed is a phone's; which one stands with the files below."))
    out.append(("Four short questions", "each file that was checked was also asked four questions with one right answer each, such as the capital of France, once on a "
                "computer. They show whether a file answers at all, not which one answers better, so the tables leave them out."))
    return out


def answer_numbers(row, runtimes):
    """{runtime: '138 of 300'} for the files with a count."""
    return {rt: f"{one['right']} of {one['of']}" for rt, one in asked.counts({rt: row["cells"][rt] for rt in runtimes if rt in row["cells"]}).items()}


def why_no_answers(line):
    """The note of a runtime that ran and has no number under the right answers."""
    return ("Right answers: a file with this name was asked the 300 questions, but " + (
                "its content (sha256) is not the one recorded for this row." if asked.contents_of(line) else "the record of this number does not say which content (sha256) it ran.")
            if asked.counted_by_name(line) else "Right answers: this file was not asked the 300 questions.")


def wrong_answers(data):
    """The files that got one of the four short questions wrong, each with the question and what it said."""
    out = {}
    for rows in data["tables"].values():
        for row in S.all_files(rows):
            for rt, line in row["cells"].items():
                record = asked.of(line)["record"]
                if record and (missed := asked.wrong(record)):
                    out.setdefault(record["path"], f"{rt}, {row_label(row)}: " + " ".join(
                        f"to “{question}” it said {f'“{answer}”' if answer else 'nothing'}." for question, answer in missed))
    return list(out.values())


def gap_words(one, two, first, second, p, words, n=None):
    if n is not None:
        if p >= asked.RARE:
            words = asked.no_difference(first, second, n)
        return (f"{one} and {two}, of {n:,} questions: {words}. {plural(first, 'question')} only {one} had right, "
                f"{second} only {two} (exact McNemar test, p = {p:.2g}).")
    return (f"{one} and {two}: {words}. {plural(first, 'question')} only {one} had right, {second} only {two}; if both were equally good, chance alone would "
            f"split them this unevenly {'fewer than 1 time' if p < 0.01 else 'about ' + plural(round(p * 100), 'time')} in 100 (exact McNemar test, p = {p:.2g}).")


def pair_room(one, two, counts):
    """The sentence behind the words about two counts whose files had different room for a reply, else ""."""
    records = [counts[rt]["record"] for rt in (one, two)]
    words = asked.room_words(*records, (one, two), asked.comparison_count(*(r["right"] for r in records)))
    return f" {sentence(words)}" if words else ""


def counted_files(data):
    """For the last section: which files the counts of 300 are of, and whether their distance is more than chance; one sentence group a model."""
    out = {}
    for rows in data["tables"].values():
        for row in rows:
            counts = asked.counts(row["cells"])
            each = by_record(counts)
            if not each:
                continue
            files = "; ".join(f"{listing(names)} {counts[names[0]]['right']} with {counts[names[0]]['record']['ref']} on {counts[names[0]]['record']['machine']} ({counts[names[0]]['record']['backend'].upper()})" for names in each)
            cut = ", ".join(f"{listing(names)} {counts[names[0]]['cut']}" for names in each)
            right = {rt: one["record"]["right"] for rt, one in counts.items()}
            extended = any(asked.is_full(one["record"]) for one in counts.values())
            sure = " ".join(gap_words(one, two, *found, asked.comparison_count(right[one], right[two]) if extended else None) + pair_room(one, two, counts)
                            for one, two, found in gaps(counts))
            out.setdefault(tuple(sorted(counts[names[0]]["record"]["path"] for names in each)),
                           f"{row_label(row)}: {files}. {sure} Replies that had not ended: {cut}.")
    return list(out.values())


def top(data, trials=False):
    """The title and one short line. Everything else that is not a number stands in the last section."""
    out = [f"<h1>{esc(title(data))}</h1>"]
    key = f' {esc(GREEN_LEGEND)} See the <a href="{WIDTHS_PAGE}">table of widths</a>.'
    if not data["lines"]:
        return "\n".join(out + [f"<p>{esc(empty_reason(data))}{key}</p>", less_words(data)])
    if trials:
        key += f' See <a href="#tried">{TRIAL_LINK}</a>.'
    out[0] = f'<div class="title">{out[0]}<p>Tokens per second, higher is faster.{key}</p></div>'
    if not digest.cases(data):      # no first table, or only one of an earlier run
        out.append(f"<p>{esc(digest.headline(data))}</p>")
    for items, words in ((digest.down_again(data), "slower again, after the newer version alone had read the old speed"),
                         (data["changes"]["alone"], "back at the old speed, measured without the older version")):
        if count := digest.numbers(items):
            out.append(f'<p><a href="#changed">{plural(count, "number")} {"is" if count == 1 else "are"} {words}</a>.</p>')
    return "\n".join(filter(None, out))


def fallen_line(data):
    """The line about a fall and whether it goes above the first table. Only a certain fall of the subject's
    newest version in the last run goes there. Otherwise the line stays with the changes."""
    subject, found = data["subject"], data["changes"]
    def with_others(items, said):       # a number has several comparisons: with older versions and with its own earlier runs
        numbers = {(id(c["line"]), c["metric"]) for c in said}
        return [c for c in items if (id(c["line"]), c["metric"]) in numbers]

    ours = [c for c in (*found["new"], *with_others(found["still"], digest.confirmed(data)), *with_others(found["open"], digest.told(data)))
            if c["pct"] < 0 and c["metric"] != "mem_peak_mb" and (not subject or c["line"]["family"] == subject)]
    certain = [c for c in ours if c["verdict"] in CALLED]
    latest = []
    if subject and certain:
        points = (p for line in data["lines"] if line["family"] == subject for p in line["every"] if p["sitting"] in data["last"])
        newest = max(points, key=lambda p: (version_key(p["engine"]) or (), judge.by_number(p["engine"]), p["time"]))
        latest = [c for c in certain if same_version(c["line"]["current"]["engine"], newest["engine"])]
    best = {}      # a number has one comparison here: beside an older version, if there is one, before its own earlier run
    for c in latest or certain or ours:
        rank, key = (not c["same"], bool(c["beside"]), c["prev"]["captured"], version_key(c["prev_engine"]) or ()), (id(c["line"]), c["metric"])
        if key not in best or rank > best[key][0]:
            best[key] = rank, c
    drawn = [c for _, c in best.values()]
    if not drawn:
        return "", False
    c = max(drawn, key=lambda c: abs(c["pct"]))
    row, times = c["row"], c["value"] / c["prev_value"]
    before = f"on {day(c['prev']['captured'], short=True)}, with the same version" if c["same"] else f"with {version_name(c['prev_engine'])}"
    how = f"{times:.2f} times {'the speed' if c['metric'] in S.SPEEDS else 'the waiting time'} {before}"
    apart = "" if c["beside"] or c["same"] or not certain else ", measured on different days"
    head = f"{plural(len(drawn), 'number')} {'got slower' if certain else 'may have got slower; a second session decides'}"
    more = f' <a href="#changed">All of them</a>.' if len(drawn) > 1 else ""
    return (f'<p class="fell"><b>{esc(head)}</b>{", the largest fall" if len(drawn) > 1 else ""}: '
            f'<a href="#{row["id"]}">{esc(who(c))}, {esc(row_label(row))}, {esc(digest.device(data, row["device"]))} {esc(row["processor"])}, {esc(lower(speed_name(c)))}</a>, '
            f'{esc(how)}{apart}.{more}</p>'), bool(latest)


def less_words(data):
    less = "".join(f"<li>{esc(words)}</li>" for words in data["less"])
    return f'<div class="notes"><p>The last run measured less than was asked:</p><ul>{less}</ul></div>' if less else ""


def short_of(data):
    """Below the first tables: what the last run left out."""
    out = ["<p>" + re.sub("`([^`]*)`", r"<code>\1</code>", esc(data["folder"].note)) + "</p>" if data["folder"].note else "", less_words(data)]
    missing = sorted(data["missing"], key=lambda m: data["order"].device(m["device"]))
    if cut := digest.cut_line(dict(data, missing=missing)):
        out.append(f'<p>{esc(cut)} <a href="#not-measured">Details</a>.</p>')
    return "\n".join(filter(None, out))


def by_hand_words(data):
    """Where a number of an older release can stand in front (render_leaderboard.leading): on the machines of this page without rounds."""
    rows = [(key[1], row) for key, found in data["tables"].items() for row in found]
    names = [device_words(data, device) for device in dict.fromkeys(device for device, _ in rows)
             if not S.judge.measured_regularly(device) and not any(row.get("week") for other, row in rows if other == device)]
    return f" Not measured regularly here: {listing(names)}. A faster number of an older release can stay in front there, with ※." if names else ""


def word_entries(data):
    return (("Decode", "how fast the answer is written, in tokens per second. A token is about three quarters of a word. Higher is better."),
            ("Prompt speed", "how fast the question is read, in tokens per second. Higher is better."),
            ("First token", "the time from the question to the first piece of the answer, in milliseconds. Lower is better."),
            ("Memory", "the most the program used in a run, in MB. Lower is better. What is counted differs, so do not compare "
                       "two programs by it. Mac and iPhone: what the system charges to the program while it answers, without the "
                       "weights it reads straight from a file (a few programs on a Mac, ExecuTorch among them: what they "
                       "held in RAM, loading included). Android and Windows: what it held in RAM, loading included; on Android "
                       "part of the GPU's memory is missing. What a GPU held is a second number, never added to the first."),
            ("Bits", "how finely the model file stores each weight. Fewer bits: a smaller file, usually faster, less exact. Each model's entry names the file and its bits for each runtime. "
                     "Open Other files below a table to see the other sizes."
                     + (" On a Mac with a weekly comparison of its own the front row shows the file that the newest week ran, until another one is 5 % shorter and its answers have passed."
                        if any(row.get("week") for rows in data["tables"].values() for row in rows) else "") + by_hand_words(data)),
            *answers_entries(data))


def measured_line(data):
    names = [f'<a href="#{slug(device)}">{esc(device_words(data, device))}</a>' for _, device in data["order"].devices
             if any(line["device"] == device and ran(data, line) for line in data["lines"])]
    return f'<p>Last measured: <b>{esc(days(data["first_day"], data["last_day"]))}</b>{f", on {listing(names)}" if names else ""}.</p>'


def programs_line(data):
    # a trial of a setting is a run of its program, not a program
    names = sorted({line["program"] if line["setting"] else line["runtime"] for line in data["lines"]}, key=lambda rt: (rt != S.PIVOT, rt.lower()))
    one = len(names) == 1
    return f"<p>{esc(listing(names))} {'is a program that runs' if one else 'are programs that run'} a language model on the device itself.</p>"


def asked_with(data):
    """Which answers were asked with another program or version than the one that was timed, and which files nobody asked."""
    found, unasked, order = {}, {}, {}
    for rows in data["tables"].values():
        for row in rows:
            where = device_name(row["device"], data["folder"].named())[0]
            key = data["order"].row(row)
            order[where] = min(key, order.get(where, key))
            for rt, line in row["cells"].items():
                said = [one for one in (asked.of(line), asked.count(line)) if one]
                for note in {note for one in said for note in one["notes"] if note.startswith(("asked with", "another version of this file"))}:
                    found.setdefault((rt, where, note), {})[row_label(row)] = None
                if asked.of(line)["right"] == "not checked" and not asked.count(line):
                    unasked.setdefault((rt, where), {})[row_label(row)] = None

    def by_device(item):
        key, _ = item
        return order[key[1]], key

    return ([f"{rt} on {where}, {listing(list(models))}: {note}." for (rt, where, note), models in sorted(found.items(), key=by_device)]
            + [f"{rt} on {where}, {listing(list(models))}: not asked yet." for (rt, where), models in sorted(unasked.items(), key=by_device)])


def meaning(data):
    """The last section: what the words, the colours and the marks mean, and every reason."""
    if not data["lines"]:
        return ""
    out = ['<section id="meaning">', "<h2>About these tables</h2>", measured_line(data), programs_line(data), stand_legend()]
    if END.reasons:
        out.append("<h3>※ and grey: the whole reasons</h3>" + (f"<p>A place without a test in brackets is the test of the first tables: {esc(task_words(S.HEAD_TASK)[0])}.</p>"
                                                                if any(where.endswith(")") for places in END.reasons.values() for where in places) else "") + "<ul>" + "".join(
            f"<li>{linked(text)} <small>{esc('; '.join(sorted(places, key=places.get)))}</small></li>" for text, places in END.reasons.items()) + "</ul>")
    out.append('<dl class="words">' + "".join(f'<div id="word-{slug(a)}"><dt>{esc(a)}:</dt> <dd>{esc(b)}</dd></div>' for a, b in word_entries(data)) + "</dl>")
    if files := counted_files(data):
        extended = any(asked.is_full(one["record"]) for group in asked.counted().values() for one in group)
        heading = "The school maths questions" if extended else "The 300 questions"
        rule = ("Each pair is tested once. The test uses all 1,319 questions when both files have that count, and the first 300 otherwise."
                if extended else f"One rule for every pair: under {asked.RARE * 100:.0f} times in 100 it is “{asked.GAP_WORDS[0]}”, else “{asked.GAP_WORDS[1]}”.")
        out.append(f"<h3>{heading}: whose files, and how sure a distance is</h3><ul>" + "".join(f"<li>{esc(text)}</li>" for text in files) + "</ul>"
                   "<p>These counts compare these files, not the runtimes with every file. The answer is the number directly behind the last "
                   "“####”, or the result of a calculation there. Without one it is the number in the last \\boxed{}, and without that the last "
                   "number of the reply. A reply that had not ended by itself within the room its file has, at most 2,048 tokens, counts as wrong. The same file asked "
                   "twice can differ by a few questions. The number read from each reply is stored with the count. "
                   f"{rule}</p>")
    few = sorted(digest.cases(data), key=data["order"].row)
    for text in [digest.case_words(data, row) + "." for row in few] if 1 < len(few) <= digest.FEW else [digest.headline(data)] if few else []:
        END.add("Who is ahead, in words, where the rule allows a verdict", esc(text))
    for text in wrong_answers(data) if asked.stored() else []:
        END.add("Files that got one of the four short questions wrong", esc(text))
    for text in asked_with(data) if asked.stored() else []:
        END.add("The questions: files that were asked with another program or version, or not at all", esc(text))
    if line := END.notes.share_line():
        END.add(BANDWIDTH, esc(line))
    notes = END.notes.html()
    if notes:
        out.append("<h3>The numbered marks</h3>" + notes)
    for heading, texts in END.texts.items():
        out.append(f"<h3>{esc(heading)}</h3><ul>" + "".join(f"<li>{text}</li>" for text in sorted(texts, key=texts.get)) + "</ul>")
    return "\n".join(filter(None, out + ["</section>"]))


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
    said = ("confirmed" if c.get("tell") else "slower again" if c.get("down") else "said before") if c.get("before") else ""     # as the text says it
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
    """The first table of every device and processor: every runtime's own number in its newest version, one line per model."""
    parts, subject, without = {}, data["subject"], {}
    order = data["order"]
    for platform, device in order.numbering:
        for processor in sorted({key[2] for key in data["tables"] if key[:2] == (platform, device)}, key=first_screen.processor_order):
            place = platform, device, processor
            END.place = order.key(place)
            task = S.head_task(data["tables"], platform, device, processor)
            rows = data["tables"].get((platform, device, processor, task), [])
            both, pairs = S.side_by_side(rows), S.pairs(rows)
            name = device_name(device, data["folder"].named())[0]
            if both:
                rest = [r for r in rows if r["id"] not in {b["id"] for b in both}]
                before = [r for r in pairs if r["id"] in {b["id"] for b in rest}]
                alone = [r for r in map(S.now, rest) if r and S.shows(r) and not S.rivals(r)]
                heading, note = task_words(task, both)
                END.add("The tests", f"<b>{esc(heading)}.</b> {esc(note)}")
                if task != S.HEAD_TASK:
                    END.add("The tests", f"{esc(device_words(data, device))}, {esc(processor)}: "
                            + esc(no_head_number(data["tables"].get((platform, device, processor, S.HEAD_TASK), []), subject)))
                parts[place] = stand_tables(data, both, alone, before, (f"{name} · {processor}", lower(heading)))
            else:
                without[place] = f'<a href="#{slug(device)}">{esc(device_words(data, device))}</a>, {esc(processor)}'
    END.place = ()
    parts = [parts[p] for p in order.places if p in parts]
    without = [without[p] for p in order.places if p in without]
    if without and parts:
        END.add("The tests", f"Not in the first tables, because no model there has a number of {f'{esc(subject)} and of another runtime' if subject else 'two runtimes'} "
                f"from the last {S.STALE_WEEKS} weeks: {'; '.join(without)}. What was measured there stands in the sections of the devices.")
    return "\n".join(["<section>", *parts, "</section>"]) if parts else ""


def task_anchor(device, processor, task):
    return slug(device, processor, task)


def stand_legend():
    """How to read the colours and the mark at the end of the page."""
    said = f"<p>{esc(COLOUR_NOTES)}</p>"
    said += ("<p>The numbers of one row come from one set of runs, measured in turns, where one has them all. Where none has, it is the newest set with LiteRT-LM and the fastest other "
             "runtime by reply speed, for this page asks where LiteRT-LM stands against it. A set with these two also goes before "
             "an older one with every runtime where other programs ran beside that one and no record says so of the newer one. "
             "A row with numbers of two days says so.</p>")
    said += ("<p>To call one runtime faster, the runs must not overlap and the medians must clear the gap for that test. "
             f"First-token times must also differ by more than {judge.FIRST_TOKEN_APART:g} ms. Other conditions can require a larger lead.</p>")
    return said + ("<p>A prompt speed counts up to the first output token, for every runtime alike. What changed between two versions is read from each "
                   "engine's own clock, which may stop one step earlier.</p>")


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


def gpu_tables(rows):
    """Split only the displayed rows. Keep their links to the original records and their file's answer counts."""
    if not any(judge.place(row["platform"], line["arm"]) == "integrated GPU" for row in rows for line in row["cells"].values()):
        return rows, []
    separate, built_in = [], []
    for row in rows:
        other, own = {}, {}
        for rt, line in row["cells"].items():
            if judge.place(row["platform"], line["arm"]) == "integrated GPU":
                own[rt.replace(" (integrated GPU)", "")] = line
            else:
                other[rt] = line
        if other:
            separate.append(dict(row, cells=other))
        if own:
            counts = {rt.replace(" (integrated GPU)", ""): value for rt, value in answer_numbers(row, row["cells"]).items()
                      if rt not in other}
            built_in.append(dict(row, processor="built-in GPU", cells=own, counts=counts))
    return separate, built_in


def stand_tables(data, rows, alone, before, name):
    """The speeds of one task and the right answers in one table, using the version of each row. Folded below: the models with one runtime's
    number only, and those with a number of another version."""
    subject = data["subject"]
    END.shown |= {row["id"] for row in rows}
    separate, built_in = gpu_tables(rows)
    out = first_table(data, separate, name) if separate else ""
    if built_in:
        title = name[0].removesuffix(" · GPU") + " · built-in GPU"
        both = [r for r in built_in if len({line["family"] for line in r["cells"].values() if line["current"]["decode_tps"]}) > 1]
        single = [r for r in built_in if r not in both]
        if both:
            out += first_table(data, both, (title, name[1]))
        if single:
            out += (f'<details><summary>{esc(title)}: {plural(len(single), "model")} with a number of one runtime only</summary>'
                    f'{first_table(data, single, (title, name[1]))}</details>')
    if alone:
        out += (f'<details><summary>{plural(len(alone), "more model")} with a number of {f"{esc(subject)} only" if subject else "one runtime only"}'
                f'</summary><p>{", ".join(f"""<a href="#{r["id"]}">{esc(row_label(r))}</a>""" for r in alone)}</p></details>')
    if before:
        out += f'<details><summary>{plural(len(before), "more model")} without two numbers of the last {S.STALE_WEEKS} weeks</summary>{first_table(data, before, name, dated=True)}</details>'
    return out + other_files(data, rows + before, name)


def other_files(data, rows, name=None):
    """One fold per table. Links in the fold go to the model entry in the device section."""
    others = [other for row in rows for other in row.get("fold", ())]
    current, tried = [r for r in map(S.now, others) if r], [trial_line(row, trial) for row in rows for trial in row.get("trials", ())]
    trials = f'<p>Trials of a setting. They are in no order and have no colour.</p><ul>{"".join(tried)}</ul>' if tried else ""
    if not current:
        return f"<details><summary>Trials of a setting ({len(tried)})</summary>{trials}</details>" if tried else ""
    if name:
        content = first_table(data, current, name)
    else:
        content = number_tables(data, current)
        before = [r for r in others if any(line["stands"] or line["own"] and not line["newest"] for line in r["cells"].values())]
        if before:
            content += '<h4 class="more-versions">Other versions</h4>' + number_tables(data, before, dated=True)
        charts = "".join(chart(row, data["last"]) for row in others)
        if charts:
            content += f'<div class="charts">{charts}</div>'
    also = f", trials of a setting ({len(tried)})" if tried else ""
    return f'<details><summary>Other files of these models ({plural(len(current), "row")}){also}</summary>{content}{trials}</details>'


def trial_line(row, trial):
    """A trial of a setting in plain words, with both speeds, the time of the whole task and its day, and whether it took less time than the same program."""
    line = trial["line"]
    point = line["current"]
    speeds = [f"{METRIC[m][0].lower()} {number(m, point[m])} {METRIC[m][2]}" for m in reversed(S.SPEEDS) if point[m]]
    said = [f"{line['program']} {version_name(point['engine'])} with {line['setting']}", *(speeds or ["no number"]),
            *([f"the whole task {trial['seconds']:.2f} s"] if trial["seconds"] else []), day(point["captured"])]
    out = f'<li><a href="#{row["id"]}">{esc(model_words(row["model"]))}</a> <small>{esc(point["bits"]["text"])}, {esc(S.file_title(line))}</small>: {esc(", ".join(said))}.'
    if (trial["shorter"] or 0) >= S.TRIAL_SHORTER:
        threads = trial["than"]["a"]["cpu_threads"]
        present = plural(int(threads[0]), "thread") if len(threads) == 1 and threads[0].isdigit() else "its present setting"
        out += f" {100 * trial['shorter']:.0f} % shorter than the same program with {present}{'; not measured with the package' * trial['no_package']}."
    return out + "</li>"


OF_WHICH = "of 300 school maths questions"
HEADINGS = {**METRIC, "answers": ("Right answers", OF_WHICH, "of 300")}
MOST_COLUMNS = 12      # of numbers beside each other on a laptop


def clock_fall(point):
    """The largest fall from a launch's own starting limit, among the records behind this number."""
    counted = set(point["a"]["records"])
    drops = []
    for run in point["rows"]:
        if (run.get("source") or "", run.get("source_record") or "") not in counted:
            continue
        if point["a"].get("cache_launches"):
            run = dict(run, first_ever="")
        if judge._ceiling_fell([run], include_cpu_capped=True):
            drop = judge.fnum(run.get("cpu_cap_drop_pct"))
            if drop is None:
                return "by an unrecorded amount"
            drops.append(drop - (judge.fnum(run.get("cpu_cap_start_drop_pct")) or 0))
    return f"by up to {max(drops):.0f} %" if drops else ""


def default_library(row):
    """The recorded library of the plain CPU column. A mixture or an unrecorded run cannot establish a single default."""
    line = row["cells"].get("LiteRT-LM")
    if not line or line["arm"] != "litert-lm-cpu" or not line["current"]["decode_tps"]:
        return ""
    return library_of(line["current"])


def library_of(point):
    """of_rows can discard an unknown alongside a recorded library. A heading must cover every run."""
    if any(r.get("cpu_library") in ("", None, cpu_library.UNKNOWN) for r in point["rows"]):
        return cpu_library.UNKNOWN
    kinds = {v.partition(" ")[0] for v in point["cpu_library"].split(" / ")}
    if kinds == {cpu_library.XNNPACK}:
        return "XNNPACK"
    if kinds == {cpu_library.YNNPACK}:
        return "YNNPACK"
    if kinds == {cpu_library.ON}:
        return cpu_library.words(cpu_library.ON)
    if cpu_library.BOTH in kinds or kinds == {cpu_library.XNNPACK, cpu_library.YNNPACK}:
        return "both"
    return cpu_library.UNKNOWN


def without_repeat(row, runtimes):
    """Leave out the column that forces the default CPU library. With another model file it is no repeat."""
    library = default_library(row)
    forced = f"LiteRT-LM ({library})"
    cells = row["cells"]
    if library not in ("XNNPACK", "YNNPACK") or forced not in runtimes or forced not in cells:
        return row
    if not cells[forced]["current"]["decode_tps"]:
        return row
    if len({judge.file_of(cells[rt]["current"]["a"]) for rt in ("LiteRT-LM", forced)}) > 1:
        return row
    return without_column(row, forced)


def without_column(row, column):
    """Keep the original row for the folded comparison. Repaint the remaining numbers together."""
    return dict(row, cells={rt: line for rt, line in row["cells"].items() if rt != column},
                hidden=row.get("hidden", set()) | {column})


def displayed(rows, runtimes):
    """Leave a build without a release number where the runtime has no numbered alternative in the row."""
    builds = set()
    for rt in runtimes:
        engines = [line["current"]["engine"] for row in rows if (line := row["cells"].get(rt)) and line["current"]["decode_tps"]]
        if engines and not any(map(judge.by_number, engines)):
            builds.add(rt)
    shown = []
    for row in rows:
        row = without_repeat(row, runtimes)
        releases = {line["family"] for rt, line in row["cells"].items() if rt in runtimes
                    and line["current"]["decode_tps"] and judge.by_number(line["current"]["engine"])}
        for rt in runtimes:
            line = row["cells"].get(rt)
            if rt in builds and line and line["family"] in releases and line["current"]["decode_tps"]:
                row = without_column(row, rt)
        shown.append(row)
    hidden = {rt for row in shown for rt in row.get("hidden", ())}
    return shown, [rt for rt in runtimes if rt not in hidden or any(rt in r["cells"] and r["cells"][rt]["current"]["decode_tps"] for r in shown)]


def answer_line(row, rt, colours, counts):
    """The count and its own mark, or why there is none, under the reply speed only."""
    if said := asked.not_asked(row["model"]):
        return f'<small title="{esc(said["says"])}">{esc(said["why"])}</small>' if S.printed(row["cells"][rt]["current"], "decode_tps")[0] else ""
    if count := counts.get(rt):
        count = count.replace(" of ", "/")
        return f'<small class="right">{esc(count)} right{colours.answer(row, rt)}</small>'
    return ""


def not_asked_words(row):
    """Below the card of a model that is not asked for right answers: why, and who says so. "" for every other model."""
    said = asked.not_asked(row["model"])
    return f'<p class="notes">Right answers: {esc(said["why"])}. {esc(said["says"])}</p>' if said else ""


def missing_counts(rows, runtimes, answers):
    """Each displayed reply speed counts once. Empty cells and models that are not asked do not count."""
    shown = [rt in answers[row["id"]] for row in rows if not asked.not_asked(row["model"]) for rt in runtimes
             if rt in row["cells"] and S.printed(row["cells"][rt]["current"], "decode_tps")[0]]
    if not shown:
        return ""
    n = shown.count(False)
    return f'<p class="notes">Right answers: {OF_WHICH}, under the reply speed. {n} of {len(shown)} {"has" if n == 1 else "have"} no count yet.</p>'


FEW_RIGHT = "Few right answers for {}: these counts say little about how good a file is."


def too_few_right(row):
    """Do the MLX files that this row's files are held against have fewer than a fifth of their questions right? Where none of them was counted: does no
    counted file of the model reach a fifth?"""
    points = [line["current"]["a"] for line in row["cells"].values()]
    found = [count["right"] for a in points if (count := judge.mlx_count(judge.mlx_file(a, judge.size_class(a))))]
    if not found:
        found = asked.rights(row["model"])
    return bool(found) and all(map(right_answers.few, found))


def few_right_words(rows, answers):
    """The sentence below a table for its models of that kind, below the card of one model without the name; "" without one."""
    names = dict.fromkeys(model_words(row["model"]) for row in rows if answers.get(row["id"]) and too_few_right(row))
    return f'<p class="notes">{FEW_RIGHT.format(esc(" and ".join(names)) if len(rows) > 1 else "this model")}</p>' if names else ""


def first_table(data, rows, name, dated=False):
    """One table for a laptop, the runtimes at the head of each group of columns, and for a phone's width the same numbers with the
    runtime's name beside them. dated: every number with its version and day, because the columns hold several."""
    runtimes = runtimes_of(rows, first_table=True)
    if dated:
        rows = [dict(row, other_files=None) for row in rows]
    else:
        rows, runtimes = displayed(rows, runtimes)
    versions = {} if dated else newest_versions(rows, runtimes)
    answers = {row["id"]: row["counts"] if "counts" in row else answer_numbers(row, runtimes) for row in rows}
    groups = [*S.SPEEDS, *(["answers"] if any(answers.values()) else [])]
    size = max(1, MOST_COLUMNS // len(runtimes))
    title = {**{m: METRIC[m][:2] for m in S.SPEEDS}, "answers": ("Right answers", OF_WHICH)}
    colours = Colours(data, rows, runtimes, S.SPEEDS)
    if not dated:
        colours.cpu_heading(rows, runtimes)

    def groups_of(row):
        return groups if answers[row["id"]] else S.SPEEDS

    def number_cell(row, rt, group, css="", wide=False):
        counts = answers[row["id"]]
        if group == "answers":
            classes, inner = "", esc(counts[rt]) + colours.answer(row, rt) if rt in counts else ""
        else:
            classes, inner = small_cell(row, rt, group, versions, colours, dated)
            if wide and group == "decode_tps" and classes != "soft":
                inner += answer_line(row, rt, colours, counts)
        classes = " ".join(filter(None, (css, classes)))
        return f'<td class="{classes}">{inner}</td>' if classes else f"<td>{inner}</td>"

    def runtime_head(rt, css=""):
        return f'<th scope="col"{marked(rt, css)}>{band(rt, "" if dated else colours.version(rt, versions[rt]))}</th>'

    wide = ""
    for at in range(0, len(S.SPEEDS), size):
        some = S.SPEEDS[at:at + size]
        over = "".join(f'<th colspan="{len(runtimes)}" class="metric">{esc(title[g][0])} <small>{esc(title[g][1])}</small></th>' for g in some)
        names = "".join(runtime_head(rt, "first" if not i else "") for _ in some for i, rt in enumerate(runtimes))
        body = "".join(f'<tr><th scope="row">{row_name(row, runtimes, colours.row(row))}</th>'
                       + "".join(number_cell(row, rt, g, "first" if not i else "", wide=True) for g in some for i, rt in enumerate(runtimes)) + "</tr>" for row in rows)
        wide += (f'<table class="lead"><thead><tr><th rowspan="2" class="device">{esc(name[0])}<small>{esc(name[1])}</small></th>{over}</tr>'
                 f'<tr>{names}</tr></thead><tbody>{body}</tbody></table>' + shown_notes(rows, runtimes, some))
        if "decode_tps" in some:
            wide += missing_counts(rows, runtimes, answers) + few_right_words(rows, answers)
    over = {g: f"<th>{esc({'prompt_tps': 'prompt'}.get(g, lower(title[g][0]).split(' speed')[0]))}</th>" for g in groups}
    cards = "".join(f'<div class="one"><h4>{row_name(row, [rt for rt in runtimes if rt in row["cells"]], colours.row(row))}</h4>'
                    f'<table class="by-model"><thead><tr><th></th>{"".join(over[g] for g in groups_of(row))}</tr></thead><tbody>'
                    + "".join(f'<tr><th scope="row"{marked(rt)}>{beside(rt)}</th>{"".join(number_cell(row, rt, g) for g in groups_of(row))}</tr>'
                              for rt in runtimes if rt in row["cells"]) + "</tbody></table>" + few_right_words([row], answers) + not_asked_words(row) + shown_notes([row], runtimes, S.SPEEDS) + "</div>" for row in rows)
    which = "" if dated else f'<p class="soft versions">{esc(", ".join(f"{rt} {colours.version(rt, versions[rt])}" for rt in runtimes))}</p>'
    under = name[1] + (f". Right answers: {OF_WHICH}" if "answers" in groups else "")
    return (f'<div class="wide-only">{wide}</div>'
            f'<div class="narrow"><h3 class="device">{esc(name[0])}<small>{esc(under)}</small></h3>{cards}{which}</div>{colours.html()}')


OTHER = ("At least one of these runtimes has a newer version here than in the tables above: a newer release that is measured beside the one in use, or "
         "one that gave no number. Each number stands with its version and day.")


def spread(point, metric):
    """Ranges of displayed speeds, using the width for this device and task."""
    return judge.runs_apart(point["platform"], point["arm"], point["a"], metric) if metric in judge.SPEEDS else ()


def range_words(metric, ends):
    return f"runs {number(metric, ends[0])} to {number(metric, ends[1])}"


def runs_apart(point, metric):
    """Keep a twofold difference beside every copy of the number."""
    ends = spread(point, metric)
    return range_words(metric, ends) if ends and ends[1] >= 2 * ends[0] else ""


def low_words(point):
    """What is known to hold a number down (render_leaderboard.known_low), without the link; "" = nothing."""
    return re.sub(r" \(\S+#\d+\)$", "", judge.known_low(point["platform"], point["arm"], point["a"]))


def older_value(line, metric):
    """Fill a missing measure for display only. The row and the points that decide its order stay as they are."""
    if not line or line.get("own") or not line["current"]["decode_tps"]:
        return ""
    current = S.order_of(line, line["current"]["engine"])
    have = [p for p in line["points"] if S.order_of(line, p["engine"]) < current and p["decode_tps"] and S.printed(p, metric)[0]]
    if not have:
        return ""
    version = max(S.order_of(line, p["engine"]) for p in have)
    point = S.behind([p for p in have if S.order_of(line, p["engine"]) == version])
    return speed(point, metric, *S.printed(point, metric)) + version_day(point)


def version_day(point, named=True):
    """The version and the day of a number, or the day alone where the head of its column names the version (named)."""
    return f"<small>{esc(version_name(point['engine'])) + ', ' if named else ''}{esc(day(point['captured'], short=True))}</small>"


def small_cell(row, rt, metric, versions, colours, dated):
    """-> (css class, inner HTML) of a speed in a first table: the number and its marks. The range of an estimate stands in the row's own table (cell).
    dated: with its version and day, because the column holds several."""
    line = row["cells"].get(rt)
    value, _ = S.printed(line["current"], metric) if line else (None, None)
    if not value:
        why = sentence(S.why_empty(line["current"], metric)) if line else why_missing(END.data, row, rt)
        return "soft", (older_value(line, metric) or "—") + END.notes.mark(why)
    point = line["current"]
    rank, mark = colours.number(row, rt, metric, own_notes(point, metric, "" if dated else versions[rt]))
    when = version_day(point, dated or point["engine"] != versions[rt]) if dated or not versions[rt] or S.older(line) else ""
    bound = one_end(metric) if point.get("a", {}).get("average_step", {}).get(metric) else ""
    return rank, table_number(point, metric, value) + bound + mark + colours.rank_word(row, rt, metric, rank) + when


def table_number(point, metric, value):
    return judge.marked_value(point["a"], value, number(metric, value))


def one_end(metric):
    """What stands behind a number of which only the sure end is known."""
    return " or more" if metric == "ttft_ms" else " or less"


def speed(point, metric, value, span, *, compact=False):
    """A number as it is printed: large the one that is coloured, and small beside an estimate the range it lies in; an end that nobody knows is None.
    Where both ends print alike there is no range to show. The helper table uses a short clock note."""
    if bound := point.get("a", {}).get("average_step", {}).get(metric):       # nobody timed the first step, and an average one is no measured time: the sure end alone
        return table_number(point, metric, bound) + one_end(metric) + (f" ({judge.HELPER_UNTIMED})" if compact else "")
    large = table_number(point, metric, value)
    if compact:
        return large + (" (estimate)" if span else judge.helper_clock_note(point["a"]))
    if not span:
        return large
    low, high = (end and number(metric, end) for end in span)
    ends = "" if low == high else f", {low} to {high}" if low and high else f", at most {high}" if high else f", {low} or more"
    return large + f"<small>estimate{ends}</small>"


def own_notes(point, metric, newest):
    """[(few words, whole reason)] of what a number has to say of itself and standings.marks may not know. newest: the version at the head of its column."""
    out = [(f"older version {version_name(point['engine'])}",) * 2] if newest and point["engine"] != newest else []
    if metric not in S.SPEEDS and metric != "ttft_ms":
        return out
    if metric != "decode_tps" and (why := point["a"].get("other_file")) and point["a"].get("replaced"):
        out.append((judge.note_words(why), why))
    if said := runs_apart(point, metric):
        out.append(("its runs lie far apart", f"The runs of this number lie far apart: {said}"))
    if cores := S.load_beside(point):
        out.append((judge.note_words("other programs ran beside"), f"Other programs kept up to {cores:.1f} processor cores busy beside this number"))
    form = S.faster_form(point)
    if form and metric in form.gains:
        name = form.line["name"]
        where = END.file_row(point, metric, name) if form.line["proof"] == fastest_forms.MAKERS else ""
        why = f"The faster file is {name}. {where}" if where else fastest_forms.sentence(form, judge.runtime_name(point["arm"]))
        out.append((judge.note_words(why), why))
    said = [low_words(point), *(S.number_notes(point) if metric == "decode_tps" else [])]
    return out + [(judge.note_words(words), words) for words in said if words]


def bits_words(row):
    """'LiteRT-LM's file: 5.2 bits on average; llama.cpp's: 4.6 bits on average.' where the files of a row differ, else ""."""
    texts = {rt: line["current"]["bits"]["text"] for rt, line in row["cells"].items()}
    return "" if len(set(texts.values())) < 2 else "Bits of the model files: " + "; ".join(f"{rt} {texts[rt]}" for rt in S.named(row) if rt in texts) + "."


def by_record(counts):
    """[[the runtimes of one count]]: one file, asked once, can stand under two names."""
    found = {}
    for rt, one in counts.items():
        found.setdefault(one["record"]["path"], []).append(rt)
    return list(found.values())


def gaps(counts):
    """[(runtime, runtime, asked.gap of their counts)] of every pair of counts."""
    records = {rt: one["record"] for rt, one in counts.items()}
    return [(one, two, asked.gap(records[one]["right"], records[two]["right"]))
            for [one, *_], [two, *_] in itertools.combinations(by_record(counts), 2)
            if asked.comparable(records[one], records[two])]


RANK_WORDS = {"best": "among the fastest", "grey": "does not count"}


# ---------------------------------------------------------------- what changed

AGAINST = ((False, "the version before"), (True, "earlier runs of the same version"))

def exact_rule():
    rules = "".join(f"<li>{esc(text)}</li>" for text in rule_sentences())
    return f"{esc(SHORT_RULE)} <details><summary>The exact rule</summary><ul>{rules}</ul></details>"


def changed(data, fall):
    """The section of the changes; where there is none, a sentence at the end of the page."""
    found = data["changes"]
    if not any(found[kind] for kind in ("new", "open", "still", "back", "unlike", "ways", "files", "moved", "first_only", "gaps", "few")) and not digest.archives_line(data):
        words, basis = digest.state(data)
        if found["versions"]:
            END.add("Against older versions", esc(digest.versions(data, everyone=True)))
        END.add("Against older versions", esc(f"{sentence(words)} {basis}".strip()))
        END.add("Against older versions", exact_rule())
        return ""
    out = ['<section id="changed">', "<h2>Against older versions</h2>", *filter(None, [fall]), board(data)]
    heading = "Against older versions"
    if found["versions"]:
        END.add(heading, esc(digest.versions(data, everyone=True)))
    END.add(heading, exact_rule())
    told = digest.told(data)
    if sure := digest.confirmed(data):
        out.append(change_block(data, f"Confirmed by a second session: {digest.numbers(sure)}", sure))
    if again := digest.down_again(data):
        out.append(change_block(data, f"Slower again, after the newer version alone had read the old speed: {digest.numbers(again)}", again))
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
    if told:
        out.append(change_block(data, f"Not decided yet, a second session is missing: {digest.numbers(told)}", told))
    if found["back"]:
        out.append(change_block(data, f"An earlier run said it, and the last one does not show it any more: {digest.numbers(found['back'])}", found["back"]))
    if found["alone"]:
        out.append(change_block(data, f"Back at the old speed, measured without the older version: {digest.numbers(found['alone'])}", found["alone"])
                   + "<p>Only a session with both versions says whether the new one is as fast as the old one again.</p>")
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
    rest = digest.others([c for c in found["open"] if not c["tell"]], [*found["alone"], *again])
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
        if still := [c for c in digest.others(found["still"], [*found["alone"], *again]) if not c["tell"] and why_past(c) == why]:
            out.append(f"<details><summary>{words}: {digest.numbers(still)}</summary>{change_table(data, still)}</details>")
    out += not_compared(data)
    out.append("</section>")
    return "\n".join(out)


KINDS = (measured_files.OTHER_FILE, measured_files.UNKNOWN_FILE, "measured in a new way")


def kind_of(why):
    """The reason of a comparison that is not made, without what is its own in each case: 'the model file is another one', whatever differs."""
    if kind := next((kind for kind in KINDS if why.startswith(kind)), ""):
        return kind
    if why.startswith("it is not on record"):
        return "it is not on record how one of the two ran"
    if "CPU clock" in why:
        return "the phone's CPU ran at another clock"
    return "the replies of the two are not alike" if why.startswith("with ") else why


def not_compared(data):
    """Group the reasons after the changes, keeping each comparison in the details."""
    found, reasons, details = data["changes"], collections.defaultdict(list), []
    for same, against in AGAINST:
        if apart := [c for c in found["unlike"] if c["same"] is same]:
            groups = digest.unlike_groups(data, apart)
            for what, why, items in groups:
                reasons[against, kind_of(why)] += items
            said = "".join(f"<li>Not comparable {esc(what)}: {esc(why)}. {plural(len(items), 'number')}: "
                           f"{esc(listing(dict.fromkeys(row_label(c['row']) for c in items)))}.</li>" for what, why, items in groups)
            details.append(f"<h3>Not comparable with {against}: {len(apart)}</h3><ul>{said}</ul>")
    if found["ways"]:
        reasons[dict(AGAINST)[True], "measured in a new way"] += found["ways"]
        said = "".join(f"<li>{esc(words)} {plural(len(items), 'number')}: {esc(listing(dict.fromkeys(row_label(c['row']) + ', ' + c['runtime'] for c in items)))}.</li>"
                       for words, items in digest.way_groups(data))
        details.append(f"<h3>Measured in a new way, not compared with earlier numbers: {len(found['ways'])}</h3><ul>{said}</ul>")
    if not reasons:
        return []
    count = collections.Counter()
    for (against, _), items in reasons.items():
        count[against] += len(items)
    line = ", ".join(f"{plural(n, 'number')} with {against}" for against, n in sorted(count.items(), key=lambda one: one[0] != AGAINST[0][1]))
    rows = "".join(
        f"<tr><td><b>{len(items)}</b></td><td>{esc(against)}</td><td>{esc(why)}</td>"
        f"<td>{esc(', '.join(f'{rt} {n}' for rt, n in collections.Counter(c['runtime'] for c in items).most_common()))}</td></tr>"
        for (against, why), items in sorted(reasons.items(), key=lambda one: (one[0][0] != AGAINST[0][1], -len(one[1]), one[0])))
    return [f'<h3>Not comparable: {esc(line)}</h3><div class="scroll"><table class="changes"><thead><tr><th>Numbers</th>'
            f'<th>Not comparable with</th><th>Why</th><th>Runtime</th></tr></thead><tbody>{rows}</tbody></table></div>',
            '<details><summary>Each of them, and what differs</summary>', *details, '</details>']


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
            f'<td>{table_number(c["prev"], metric, c["prev_value"])} → <b>{table_number(c["point"], metric, c["value"])}</b> {esc(unit)}'
            f'<small>{esc(version_name(c["prev_engine"]))}, {day(c["prev"]["captured"], short=True)}{esc(few_runs(c["runs"][0]))} → '
            f'{esc(version_name(c["point"]["engine"]))}, {day(c["point"]["captured"], short=True)}{esc(few_runs(c["runs"][1]))}</small>'
            + (f"<small>{esc(sentence(said))}</small>" if (said := digest.library_changed(c)) else "") + "</td></tr>"
            + change_steps(data, c))
    return ('<div class="scroll"><table class="changes"><thead><tr><th>Change</th><th>Model and device</th><th>Before and now</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>' + measurement_notes(p for c in items for p in (c["prev"], c["point"])) + '</div>')


def limit_words(data, c):
    if "since" in c:
        return digest.alone_words(c)
    if "back" in c:
        return digest.was_words(c)
    if c["tell"] and c["verdict"] == "open" and (c["beside"] or c["same"]):      # a later session decides it
        said = digest.not_decided(data, c)
    else:
        said = "; ".join(c["why"]) if c["why"] or c["limit"] is None else f"a change counts from {c['limit']:.0f} %"
    return "; ".join(filter(None, (said, recovered(c), digest.file_words(c))))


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
            f'<tbody>{"".join(rows)}</tbody></table>' + measurement_notes(p for g in items for p in (*g["before"], *g["now"])) + '</div>')


# ---------------------------------------------------------------- one device

HELPER = judge.HELPER


def device_sections(data):
    """A device may have places in both groups. Give its first section the device link and its introductory notes."""
    order = data["order"]
    sections = {key: device_tables(data, *key) for key in order.numbering}
    END.place = ()
    out, seen = [], set()
    for key, places in itertools.groupby(order.places, key=lambda p: p[:2]):
        heading, intro, tables = sections[key]
        anchor = slug(key[1]) if key not in seen else slug(key[1], "more")
        out.append(f'<section id="{anchor}">{heading}')
        if key not in seen:
            out.extend(intro)
            seen.add(key)
        out.extend(tables[processor] for _, _, processor in places)
        out.append("</section>")
    return out


def device_tables(data, platform, device):
    tables = {(processor, task): rows for (p, d, processor, task), rows in data["tables"].items() if (p, d) == (platform, device)}
    pairs = {(processor, task): rows for (p, d, processor, task), rows in data["pairs"].items() if (p, d) == (platform, device)}
    points = [p for rows in (*tables.values(), *pairs.values()) for row in S.all_files(rows) for line in row["cells"].values() for p in line["points"]]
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
    order = data["order"]
    END.place = order.devices[platform, device]
    END.add("The devices", f"<b>{esc(device_words(data, device))}.</b> {esc(note)}")
    short = device_name(device, data["folder"].named())[0]
    intro, blocks = [], {}
    heading_html = f"<h2>{esc(short)}: {'first token and memory' if {task for _, task in (*tables, *pairs)} == {S.HEAD_TASK} else 'every test'}</h2>"
    for sitting in data["last"]:
        session = data["folder"].sessions.get(sitting, {})
        listed = session.get("list")
        if session.get("device_identifier") != device or not isinstance(listed, dict):
            continue
        for (phone, label), (name, why) in NOT_MEASURED.items():
            if phone == session.get("device_name") and label in (listed.get("later") or []):
                intro.append(f'<p>{esc(name)} was not measured this week because {esc(why)}.</p>')
    for processor in sorted({p for p, _ in (*tables, *pairs)}, key=first_screen.processor_order):
        END.place = order.key((platform, device, processor))
        out = []
        wrong = [re.sub("`([^`]*)`", r"<code>\1</code>", esc(line))
                 for at, line in zip(KNOWN_WRONG_AT, KNOWN_WRONG) if at == (device, processor)]
        for line in wrong:
            END.add("The devices", f"{esc(device_words(data, device))}, {esc(processor)}: {esc(KNOWN_WRONG_HEAD)} {line}")
        tasks = sorted({t for p, t in (*tables, *pairs) if p == processor},
                       key=lambda t: (S.TASK_ORDER.index(t) if t in S.TASK_ORDER else len(S.TASK_ORDER), t))
        for count, task in enumerate(tasks):
            rows, helped = tables.get((processor, task), []), pairs.get((processor, task), [])
            heading, task_note = task_words(task, rows or helped)
            live = [r for r in rows if not stale(r, data)]
            old = [r for r in rows if stale(r, data)]
            END.add("The tests", f"<b>{esc(heading)}.</b> {esc(task_note)}" if task_note else "")
            content = task_block(data, live, unfolded=count == 0) if live else ""
            if old:
                content += (f"<details><summary>{plural(len(old), 'model')} last measured more than {S.STALE_WEEKS} weeks before the last run"
                            f"</summary>{task_block(data, old)}</details>")
            anchor = task_anchor(device, processor, task)
            if helped:
                block = drafter_table(data, helped)
                content += f"<p><b>With and without a helper model.</b> {HELPER}</p>{block}"
            if count == 0:
                # On wide screens the main table repeats this heading. A helper table alone needs it in sight.
                style = '' if helped and not live else ' class="t"'
                out.append(f'<h3{style} id="{anchor}">{esc(short)}, {esc(processor)} <small>{esc(lower(heading))}</small></h3>{content}')
            else:
                out.append(f'<details class="task" id="{anchor}"><summary>{esc(short)}, {esc(processor)}: {esc(lower(heading))} ({plural(len(rows or helped), "model")})</summary>{content}</details>')
        blocks[processor] = "\n".join(out)
    return heading_html, intro, blocks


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
                                if not (first_table and (line["own"] or line["family"] == subject and rt not in (subject, row["against"]))))
    return sorted(count, key=lambda rt: (rt != subject, -count[rt], rt))


def newest_versions(rows, runtimes):
    """Name a version at the head only when all the numbers in that column share it."""
    out = {}
    for rt in runtimes:
        found = [row["cells"][rt]["current"] for row in rows if rt in row["cells"]]
        found = [p for p in found if p["decode_tps"]] or found
        newest = max(found, key=lambda p: (version_key(p["engine"]) or (), p["time"]))["engine"] if found else ""
        out[rt] = newest if all(same_version(p["engine"], newest) for p in found) else ""
    return out


def drafter_table(data, rows):
    """One device and question, named by device_tables."""
    left = {"program": ' class="left"'}
    heads = "".join(f"<th{left.get(word, '')}>{esc(word)}</th>" for word in judge.HELPER_COLUMNS
                    if word not in ("device", "question", "file (+ helper)"))
    out = [f'<div class="scroll"><table><thead><tr>{heads}</tr></thead><tbody>']
    notes = Notes()

    def reply(point, value):
        if value is not None:
            word = number("decode_tps", value)
            return word, word
        why = S.why_empty(point, "decode_tps") if point else "no matching run beside it"
        return "—" + notes.mark(sentence(why)), f"— ({why})"

    def measure(point, metric):
        return speed(point, metric, *S.printed(point, metric), compact=metric == "ttft_ms") if point else "—"

    details, programs, models, mac_server = [], set(), set(), False
    for row in rows:
        cells = collections.defaultdict(dict)
        selected = {}
        # A fixed release can have just one half. Look for pairs before choosing a release.
        helpers = [line for line in (*row["cells"].values(), *row["older"]) if drafter_of(line["arm"])]
        current = S.now(row)
        plain = [line for line in current["cells"].values() if not drafter_of(line["arm"])] if current else []
        for line in (*helpers, *plain):
            half = drafter_of(line["arm"])
            for point in line["every"] if half else [line["current"]]:
                key = plain_arm(line["arm"]), point["model_id"], point["file"], half is None
                points = cells[key].setdefault(half, {})
                points[judge.drafter_key(point["rows"][0]) if half else None] = dict(point, line=line)
        for (arm, model, file, plain), halves in sorted(cells.items()):
            mid = drafters.tracked_id(model, file, row["model"])
            models.add((row["task"], mid))
            if arm == "llama.cpp" and not plain and row["platform"] == "mac":
                mac_server = True
            for mode, off, on in judge.drafter_pairs(halves):
                if on:
                    programs.add(engine_of(arm))
                for point in (off, on):
                    if point:
                        selected[id(point)] = dict(point["line"], current=point, stands=None)
                speeds = tuple(S.printed(point, "decode_tps")[0] if point else None for point in (off, on))
                first_tokens = [measure(point, "ttft_ms") for point in (off, on)]
                peaks = [measure(point, "mem_peak_mb") for point in (off, on)]
                helper, numbers, date = judge.drafter_numbers(off and off["a"], on and on["a"], speeds, first_tokens, peaks, on and on["rows"])
                without, before = reply(off, speeds[0])
                if plain:
                    after = drafters.helper_word(mid, engine_of(arm))
                    with_speed = esc(after)
                else:
                    with_speed, after = reply(on, speeds[1])
                if words := judge.helper_mode(arm, mode):
                    with_speed += f" <small>{words}</small>"
                    after += f" ({words})"
                artifact = judge.drafter_artifact(model, file, helper)
                program = judge.MLX_VLM_NAME if arm == "mlx-vlm" else arm
                if "helper_rows" in data:
                    data["helper_rows"][row["task"]].append((row["model"], program, before, after, *numbers))
                out.append(f'<tr><th class="nb"><a href="#{row["id"]}">{esc(row_label(row))}</a></th>'
                           f'<td class="left">{esc(program)}<small>{esc(artifact)}</small></td><td>{without}</td><td>{with_speed}</td>'
                           + "".join(f"<td>{esc(word)}</td>" for word in numbers) + f'<td class="nb">{esc(date)}</td></tr>')
        if selected:
            details.append(run_fold(row, [run_block(data, line["runtime"], line) for line in selected.values()]))
    left_out = "".join(f"<li>{esc(line)}</li>" for line in judge.helper_left_out())
    return ("".join(out) + "</tbody></table></div>" + notes.html() + "".join(f"<p>{esc(note)}</p>" for note in judge.helper_notes(programs, mac_server, models))
            + f"<details><summary>{judge.HELPER_LEFT_OUT}</summary><ul>{left_out}</ul></details>"
            + "".join(details))


def helper_availability(data):
    """Which models have a helper model, for a page with at least one pair."""
    if not any(data["pairs"].values()):
        return ""
    models = drafters.availability_rows(
        (row["model"], point["model_id"], point["file"])
        for (platform, _, _, _), rows in data["tables"].items() if platform == "mac"
        for row in S.all_files(rows) for line in row["cells"].values() for point in (line["current"],))
    if not models:
        return ""
    heads = "".join(f'<th scope="col">{esc(name)}</th>' for name in judge.HELPER_AVAILABILITY_COLUMNS)
    rows = "".join(f'<tr><th scope="row">{esc(model)}</th>' + "".join(f"<td>{esc(word)}</td>" for word in words) + "</tr>"
                   for model, *words in models)
    return (f"<details><summary>{judge.HELPER_AVAILABILITY}</summary><div class=\"scroll\"><table>"
            f"<thead><tr>{heads}</tr></thead><tbody>{rows}</tbody></table></div></details>")


def task_block(data, rows, unfolded=False):
    """The numbers of one task: a table of the versions in use, one of the others, the charts, then each model's own entry."""
    fresh, before = [r for r in map(S.now, rows) if r], [r for r in rows if any(line["stands"] or line["own"] and not line["newest"] for line in r["cells"].values())]
    out = [number_tables(data, fresh, unfolded=unfolded)] if fresh else []
    if before:
        END.add("The tests", OTHER)
        out += ['<h4 class="more-versions">Other versions</h4>', number_tables(data, before, dated=True, unfolded=unfolded)]
    out.append(other_files(data, rows))
    drawn = [c for c in (chart(row, data["last"]) for row in rows) if c]
    if drawn:
        shown = dict.fromkeys(rt for row in rows for rt in chart_pair(row, data["last"]))
        keys = " &nbsp; ".join(f'<span class="key {colour(rt)}"></span>{esc(rt)}' for rt in shown)
        first = esc(data["subject"]) if data["subject"] else "the runtime with the highest decode number among those with two days that can be compared"
        said = [f"Each chart shows {first} and one other runtime: one with two days that can be compared before one with a single day, "
                "then one of the last run, then the one with the most measurements. The numbers are "
                "decode, tokens per second, by date. A version is written at the large dot where it starts."]
        said += [words for mark, words in (('class="value end', "A number stands at the newest point of its line, with its day when that was not the last run."),
                                           ('class="break', "A line stops where the numbers before and after cannot be compared: another model file, test text or way of running."),
                                           ('class="fell', "\u25bc: lower than the version before."))
                 if any(mark in c for c in drawn)]
        END.add("The charts", " ".join(said))
        out.append(f'<p class="soft">Decode, tokens per second, by date: {keys}</p>')
        out.append(f'<div class="charts">{"".join(drawn)}</div>')
    if len(drawn) < len(rows):
        END.add("The charts", "A model without a chart has fewer than two comparable days of reply speeds.")
    out += [run_details(data, row) for row in rows]
    return "\n".join(out)


def new_metrics(rows):
    """What a device's table has to show: not again the two speeds when all of them stand in a first table and none has a word on a change under it."""
    def said(line):
        return any(line[kind].get(metric) for kind in ("steps", "files", "again") for metric in S.SPEEDS)
    twice = all(row["id"] in END.shown and row["task"] == rows[0]["task"] for row in rows) and not any(said(line) for row in rows for line in row["cells"].values())
    return S.METRICS[2:] if twice else S.METRICS


def number_tables(data, rows, dated=False, unfolded=False, all_forms=False):
    """The same numbers as one wide table and, for a narrow screen, as a card a model. dated: with the version and day of each."""
    if unfolded:
        separate, built_in = gpu_tables(rows)
        if built_in:
            return "".join(number_tables(data, group, dated) for group in (separate, built_in) if group)
    if dated or all_forms:
        rows = [dict(row, other_files=None) for row in rows]
    runtimes = runtimes_of(rows)
    notes, out, folded = END.notes, [], []
    metrics = S.METRICS if dated or all_forms else new_metrics(rows)
    if unfolded and not dated:
        original = rows
        rows, runtimes = displayed(rows, runtimes)
        for full, short in zip(original, rows):
            # A build of one's own belongs only in the run log and the report of changes.
            public = {rt: line for rt, line in full["cells"].items() if not line["own"]}
            if public.keys() & short.get("hidden", set()):
                folded.append(dict(full, cells=public))
    colours = Colours(data, rows, runtimes, metrics, keep_row_marks=all_forms)
    if unfolded or all_forms:
        colours.cpu_heading(rows, runtimes)
    lead = [rt for rt in runtimes if rt == data["subject"]]
    others = [rt for rt in runtimes if rt != data["subject"]]
    size = RIVALS_PER_TABLE + (not lead)
    groups = [lead + others[i:i + size] for i in range(0, len(others), size)] or [lead]
    if any(line["current"]["cpu_library"] for row in rows for line in row["cells"].values()):
        END.add("The library on the CPU", f"Each entry names {esc(cpu_library.HEAD)}.")
    for group in groups:
        # with three runtimes and more the four measures are wider than the page: speeds in one table, the others below it
        split = (metrics[:2], metrics[2:]) if len(group) > 2 and len(metrics) > 2 else (metrics,)
        out += [f'<div class="wide-only">{wide_table(data, rows, group, notes, colours, dated, some)}</div>' for some in split]
    if rows[0]["processor"] == "built-in GPU":
        device = device_name(rows[0]["device"], data["folder"].named())[0]
        out.append(f'<h3 class="device narrow">{esc(device)} · built-in GPU</h3>')
    cards = "".join(narrow_card(data, row, runtimes, notes, colours, dated, metrics) for row in rows)
    for row in rows:
        shares = [f"{rt} {share}" for rt, line in row["cells"].items() if S.regression_value(line["current"], "decode_tps")
                  and (share := share_of_bandwidth(line["current"], notes))]
        if shares:
            END.add(BANDWIDTH, esc(BANDWIDTH_HEAD), general=True)
            END.add(BANDWIDTH, f"<b>{esc(row_label(row))}</b>, {esc(device_name(row['device'], data['folder'].named())[0])}, {esc(row['processor'])}, "
                               f"{esc(lower(task_words(row['task'], rows)[0]))}: {esc(listing(shares))}.")
    out.append(f'<div class="narrow">{cards}</div>{colours.html()}')
    if folded:
        out.append('<details class="other-forms"><summary>Compare the builds and CPU libraries</summary>'
                   + number_tables(data, folded, all_forms=True) + '</details>')
    legend(data, rows)
    return "\n".join(out)


# On a Mac and an iPhone the program's number has what the GPU holds, or has it not, by where the runtime keeps the weights
APPLE_GPU = {"MLX": "included", judge.MLX_VLM_NAME: "included", "llama.cpp": "not included", "LiteRT-LM": "not included"}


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
    if processor not in ("GPU", "built-in GPU"):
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


def cell(data, row, rt, metric, versions, notes, colours):
    """-> (css class, inner HTML) of one number."""
    line = row["cells"].get(rt)
    if metric == "answers":
        count = answer_numbers(row, row["cells"]).get(rt)
        return "", esc(count) + colours.answer(row, rt) if count else ""
    if line is None:
        return "soft", f"—{notes.mark(why_missing(data, row, rt))}"
    if line.get("unavailable"):
        return "soft", "—" + notes.mark(line["current"]["unavailable"])
    point = line["current"]
    value, span = S.printed(point, metric)
    old = point["sitting"] not in data["last"]
    gpu = ""
    if metric == "mem_peak_mb" and row["processor"] in ("GPU", "built-in GPU"):
        mark = judge.release_mark(point["a"]) if point["gpu_mem"] else ""
        gpu = f'<small class="gpu">{esc(gpu_words(row, line))}{mark}</small>'
    if value is None:
        why = point["not_again"] if point["decode_tps"] is None else ""       # nothing of the row is shown: the reason alone
        note = notes.mark(sentence(why or S.why_empty(point, metric)))
        if previous := older_value(line, metric):
            return "soft", previous + note
        return "soft", "—" + note + gpu
    rank, mark = colours.number(row, rt, metric, own_notes(point, metric, versions.get(rt)))
    large, _, range_words = speed(point, metric, value, span).partition("<small>")
    inner = f'<a href="#{row["id"]}">{large}</a>' + mark + colours.rank_word(row, rt, metric, rank) + (f"<small>{range_words}" if range_words else "")
    small = [step_words(step) for step in (*line["steps"].get(metric, []), line["files"].get(metric), line["again"].get(metric)) if step and step["verdict"] in CALLED]
    if S.older(line):
        small.append(esc(f"{version_name(point['engine'])}, {day(point['captured'], short=True)}"))
    elif metric == "decode_tps":
        if old or not versions.get(rt):
            small.append(esc(", ".join([version_name(point["engine"])] * (not versions.get(rt)) + [day(point["captured"], short=True)])))
    if metric == "decode_tps" and drafter_of(point["arm"]) in ("on", "adaptive") and (helper := judge.drafter_names(judge.drafter_reports(point["a"]))):
        small.append(esc(helper))
    return rank, inner + gpu + "".join(f"<small>{s}</small>" for s in small)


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
                  f"{', ' + ANSWERS[step['answer']] if step['answer'] else ''}")
            + (f', <span title="{esc(step["other_file"])}">another model file</span>' if step["other_file"] else ""))


def why_missing(data, row, rt):
    if rt in row.get("hidden", ()):
        return f"{rt}: this form was measured. See the comparison of builds and CPU libraries for this model."
    for m in data["missing"]:
        if (m["device"], m["processor"], m["model"], m["task"], m["runtime"]) != (row["device"], row["processor"], row["model"], row["task"], rt):
            continue
        if row["label"] and m["label"] and row["label"].split(",")[0] != m["label"]:
            continue
        return f"{rt}: {'not measured in the last run, ' if m['cut'] else ''}{m['why'].removeprefix('left out: ')}."
    if older := row.get("before", {}).get(rt):
        point = older["current"]
        return f"{rt}: only another version was measured with this model ({version_name(point['engine'])}, {day(point['captured'], short=True)}); it stands under Other versions."
    table = data["tables"].get((row["platform"], row["device"], row["processor"], row["task"]), ())
    if any(other["model"] == row["model"] and rt in other["cells"] for other in table):
        return f"{rt}: it ran another file of this model, which has a row of its own."
    # With no surviving list, an earlier failure and an unplanned row can look the same.
    if row["cells"] and all(line["current"]["sitting"] in data["folder"].planned for line in row["cells"].values()):
        return f"{rt}: not in the list."
    if data.get("gaps"):
        said = data["gaps"].place(row["device"], row["processor"], row["model"], row["task"], rt,
                                  [(line["current"]["model_id"], line["current"]["file"]) for line in row["cells"].values()])
        if said:
            return f"{rt}: {said}".rstrip(".") + "."
    return f"No run of {rt} with this model and task could be used."


def wide_table(data, rows, runtimes, notes, colours, dated=False, metrics=S.METRICS):
    versions = {} if dated else newest_versions(rows, runtimes)
    answers = {row["id"]: answer_numbers(row, row["cells"]) for row in rows} if "decode_tps" in metrics else {}
    headings = colours.cpu_versions if dated else versions
    second = "".join(f'<th scope="col"{marked(rt, "first" if i == 0 else "")}>{band(rt, colours.version(rt, headings[rt]) if rt in headings else "")}</th>'
                     for _ in metrics for i, rt in enumerate(runtimes))
    body = []
    for row in rows:
        cells = []
        for metric in metrics:
            for i, rt in enumerate(runtimes):
                classes, inner = cell(data, row, rt, metric, versions, notes, colours)
                if metric == "decode_tps" and classes != "soft":
                    inner += answer_line(row, rt, colours, answers[row["id"]])
                classes = " ".join(c for c in ("first" if i == 0 else "", classes) if c)
                cells.append(f'<td class="{classes}">{inner}</td>' if classes else f"<td>{inner}</td>")
        body.append(f'<tr><th scope="row">{row_name(row, runtimes, colours.row(row))}</th>{"".join(cells)}</tr>')
    first = "".join(f'<th colspan="{len(runtimes)}" class="metric">{column(m)} <small>{esc(HEADINGS[m][1])}</small></th>' for m in metrics)
    name = f"{device_name(rows[0]['device'], data['folder'].named())[0]} · {rows[0]['processor']}"
    return (f'<div><table class="lead wide"><thead><tr><th rowspan="2" class="device">{esc(name)}'
            f'<small>{esc(lower(task_words(rows[0]["task"], rows)[0]))}</small></th>{first}</tr><tr>{second}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>'
            + (missing_counts(rows, runtimes, answers) + few_right_words(rows, answers) if answers else "") + shown_notes(rows, runtimes, metrics) + '</div>')


def figure(point):
    """The bits of a model file as one figure: the width of its body, or the average where the body has several; the entry names every part."""
    if known := judge._bits(point["a"]) if "a" in point else None:
        body = known["groups"]["body"]
        return str(body["width"]) if str(body["width"]).isdigit() else f"{body['bpw']:.1f}"
    said, size = re.match(r"(?:about )?\d+(?:\.\d+)?(?=[ -]bit)", point["bits"]["text"]), point["bits"].get("class")
    return said[0] if said else str(size) if isinstance(size, int) else "?"


def bits_of(row, runtimes):
    """The bits of a row's files in few words: '4-bit', or one figure for each of these runtimes where the files differ, a dash where one has no number."""
    if not any(rt in row["cells"] for rt in runtimes):      # one part of a table that is too wide, and all its numbers in another
        runtimes = list(row["cells"])
    each = [figure(row["cells"][rt]["current"]) if rt in row["cells"] else "—" for rt in runtimes]
    sizes = list(dict.fromkeys(size for size in each if size != "—"))
    low = len(sizes) == 1 and "." in sizes[0] and float(sizes[0]) < 3.5     # a body mostly in 2 bits: "4-bit" only sorts it
    if len(sizes) > 1 or low:
        # standings._split puts a file name or its context after the bit class.
        _, comma, detail = row["label"].partition(", ")
        return f"{' / '.join(sizes if low else each)} bits{comma}{detail}"
    return row["label"] or ("bits not known" if sizes == ["?"] else f"{sizes[0]}-bit")


def row_name(row, runtimes, star=""):
    """The model, the marks of its row and small its bits: where the files differ, one figure for each of these runtimes, the columns or
    lines beside the name, in their order; a dash where a runtime has no number."""
    bits = bits_of(row, runtimes) if row.get("folded") else ""
    if bits:
        files = [S.file_title(row["cells"][rt]) for rt in runtimes if rt in row["cells"]]
        bits += "".join(f", {name}" for name in dict.fromkeys(files) if name not in bits)
    return f'<a href="#{row["id"]}">{esc(model_words(row["model"]))}</a>{star}' + (f"<small>{esc(bits)}</small>" if bits else "")


def narrow_card(data, row, runtimes, notes, colours, dated=False, metrics=S.METRICS):
    here = [rt for rt in runtimes if rt in row["cells"]]
    versions = newest_versions([row], here)
    answers = {row["id"]: answer_numbers(row, here)} if "decode_tps" in metrics else {}
    if any(answers.values()):
        metrics = (*metrics, "answers")
    lines = []
    for rt in here:
        cells = []
        for metric in metrics:
            classes, inner = cell(data, row, rt, metric, versions, notes, colours)
            cells.append(f'<td class="{classes}">{inner}</td>' if classes else f"<td>{inner}</td>")
        when = f"{colours.version(rt, versions[rt])}{', ' + day(row['cells'][rt]['current']['captured'], short=True) if dated and row['cells'][rt]['current']['sitting'] in data['last'] else ''}"
        lines.append(f'<tr><th scope="row"{marked(rt)}>{name_html(rt)}<small>{esc(when)}</small></th>{"".join(cells)}</tr>')
    head = "".join(f"<th>{column(m)}<small>{esc(HEADINGS[m][2])}</small></th>" for m in metrics)
    return (f'<div class="card"><h4>{row_name(row, here, colours.row(row))}</h4><table><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(lines)}</tbody></table>' + few_right_words([row], answers) + (not_asked_words(row) if "decode_tps" in metrics else "") + shown_notes([row], here, metrics) + '</div>')


def legend(data, rows):
    """What the marks of a table mean, only the ones that occur, for the last section."""
    text = []
    points = [line["current"] for row in rows for line in row["cells"].values()]
    steps = [step for row in rows for line in row["cells"].values() for found in line["steps"].values() for step in found if step["verdict"] in CALLED]
    steps += [step for row in rows for line in row["cells"].values() for step in (*line["again"].values(), *line["files"].values()) if step and step["verdict"] in CALLED]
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
        text.append("A date: not measured in the last run; the number is from that day.")
    text += [esc(said) for said in [one_clock_words(rows)] if said]
    for words in text:
        END.add("Small text under a number", words)
    row = rows[0]
    processor = "integrated GPU" if row["processor"] == "built-in GPU" else row["processor"]
    reply, prompt, first = (f"{judge.widths.width(row['platform'], processor, metric, row['task'], row['device']):g} %"
                            for metric in judge.widths.NUMBER)
    chat = judge.widths.task_kind(row["task"]) == judge.widths.CHAT
    gap = (f"more than {reply} for replies and {first} for the first token. Short prompts have no order." if chat else
           f"more than {reply} for replies, {prompt} for prompts and {first} for the first token.")
    device = device_name(row["device"], data["folder"].named())[0]
    END.add("Comparing runtimes in one session", f"<b>{esc(device)}, {esc(row['processor'])}, {'short chat' if chat else 'text'}.</b> "
            f"In one session the medians must differ by {gap}")
    system = SYSTEMS.get(rows[0]["platform"], rows[0]["platform"])
    END.add("Memory", f"<b>{esc(system)}, {esc(rows[0]['processor'])}.</b> {esc(memory_words(rows))}")


def one_clock_words(rows):
    """Where the prompt speeds of a table end, if the first text was timed the same way for all of its runtimes or for some; else "". An estimate has a
    note of its own."""
    ends = {}
    for rt, a in ((rt, line["current"]["a"]) for row in rows for rt, line in row["cells"].items()):
        if a["prefill"] and a.get("first_step") in (judge.prompt_clock.ONE_CLOCK, "", None):
            ends.setdefault(rt, set()).add(a.get("first_step") == judge.prompt_clock.ONE_CLOCK)
    timed, own = [sorted(rt for rt, found in ends.items() if found == {side}) for side in (True, False)]
    if not timed or len(timed) + len(own) < len(ends):      # one runtime with both kinds: no sentence about the table is right
        return ""
    said = f"Prompt speed: up to the first text, timed the same way for {listing(timed) if own else 'every runtime'}"
    return f"{said}; for {listing(own)} up to the first token, by its own clock." if own else f"{said}."


# ---------------------------------------------------------------- the chart of one row

W, H = 340, 168
LEFT, RIGHT, TOP, BOTTOM = 34, 44, 22, 22
GAP = 13   # two points of one line stand at least this far apart, also on one day


def chart_pair(row, last=()):
    """The runtimes a chart shows: the subject (without one the highest in decode) and, of the other families, the one of the
    last run with the most days of its own; among equals the faster. A line that joins two days comes before one that does not."""
    numbers = sorted(((joined(line["points"]) > 1, line["current"]["decode_tps"], rt) for rt, line in row["cells"].items() if line["current"]["decode_tps"]), reverse=True)
    first = row["subject"] if row["subject"] in row["cells"] else numbers[0][2] if numbers else None
    others = [rt for *_, rt in numbers if first and row["cells"][rt]["family"] != row["cells"][first]["family"]]

    def history(rt):
        line = row["cells"][rt]
        return joined(line["points"]) > 1, line["current"]["sitting"] in last, sum(1 for point in line["points"] if point["decode_tps"])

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
    if not any(joined(x[3]) > 1 for x in series):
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
    return bool(mark.get("way_changed") or mark.get("harness_changed") or not measured_files.compared(before, p)[0])


def joined(points):
    """The most distinct days one line can join without a cut (breaks)."""
    most, here, before = 0, 0, None
    for p in points:
        if p["decode_tps"]:
            here = 1 if before is None or breaks(before, p) else here + (p["captured"][:10] != before["captured"][:10])
            most, before = max(most, here), p
    return most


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
    """A dot per version, small dots for its repeats, a grey triangle where the number got worse -> (SVG, the version names to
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


def form_sides(row, rt, metric, reason):
    """The judge names both MLX packages 'MLX'. When they meet, use the measured gain to identify the package."""
    candidates = []
    for side in (row["against"], rt):
        if side not in row.get("forms", {}):
            continue
        name = judge.runtime_name(row["cells"][side]["arm"])
        if reason.startswith((f"another public form of {name} ", f"a newer public version of {name} ", f"a faster public form of {name} ",
                              f"{name} may run faster here")):
            candidates.append(side)
    if len(candidates) < 2:
        return candidates
    found = []
    for side in candidates:
        point = row["cells"][side]["current"]
        form = judge.form_answer(row["platform"], row["task"], (point["arm"], point["a"]), metric)
        if form.used and judge._form_size(form) in reason:
            found.append(side)
    return found


def reasons_block(row):
    """Every reason why two numbers of this row have no order, for each speed once, and the orders that need words beside them (S.order_with_words)."""
    out = []
    for rt in S.named(row)[1:]:
        whys, targets, orders = {}, {}, {}
        for metric in S.SPEEDS:
            if found := S.order_with_words(row, rt, metric):
                orders.setdefault(found, []).append(METRIC[metric][0].lower())
                continue
            reasons = S.no_order(row, rt, metric)
            why = why_no_order(reasons, row["against"], rt)
            for reason, _, _ in reasons:
                for side in form_sides(row, rt, metric, reason):
                    targets[row["forms"][side]["id"]] = side
            if why:
                whys.setdefault(why, []).append(METRIC[metric][0].lower())
        for (ahead, behind, own, words), metrics in orders.items():
            out.append(f"<p>{esc(ahead)} is ahead of {esc(behind)} in {listing(metrics)}{', ' * bool(own)}{own}: {linked(words)}.</p>")
        said = "; for ".join(f"{listing(metrics)}: {why}" for why, metrics in whys.items())
        if said:
            links = "".join(f' <a href="#tried-{esc(key)}" title="{esc(side)}">{TRIAL_LINK}</a>'
                            + (f" ({esc(side)})." if len(targets) > 1 else ".") for key, side in targets.items())
            out.append(f"<p>{esc(row['against'])} and {esc(rt)} have no certain order for {linked(said)}.{links}</p>")
    return "".join(out) + one_side(row.get("forms", {}))


def left_block(row):
    """The numbers of the same file and version that do not stand in the row, and what kept their set of runs out (render_leaderboard.one_set)."""
    shown, out = {rt: line.get("stands") or line for rt, line in row["cells"].items()}, []
    for rt, line in sorted(shown.items()):
        if not line.get("left"):
            continue
        now, left = line["current"], line["left"]
        beside = S.ran_beside(shown, line)
        source = f"the set of runs that has {esc(listing(beside))} too" if beside else "a set of runs with no other runtime of this row"
        speeds = [f"{METRIC[m][0].lower()} {number(m, value)} {METRIC[m][2]}" for m in (*reversed(S.SPEEDS), "ttft_ms") if (value := S.printed(left, m)[0])]
        far = [METRIC[m][0].lower() for m in S.far_metrics(line)]
        out.append(f"<p>{esc(rt)}: the numbers of this row are of {day(now['captured'])}, from {source}. The set of {day(left['captured'])} "
                   f"(<code>{esc(left['sitting'])}</code>) gave {esc(', '.join(speeds))}. The row does not take its numbers from there: {esc(line['why_left'])}."
                   + (f" That is too far from the {esc(listing(far))} of this row for a verdict to rest on one set. The files need another run in turns." if far else "") + "</p>")
    return "".join(out)


def run_details(data, row):
    parts = []
    contexts = {line["context"] for one in (row, *row.get("fold", ())) for line in one["cells"].values()}
    for rt, line in sorted(row["cells"].items()):
        if rt in row.get("eligible", ()):
            point = (line["stands"] or line)["current"]
            name = S.file_title(line)
            context = (", a cache that grows with the text" if judge.cache_grows(line["arm"]) else
                       f", context of {int(line['context']):,} tokens" if line["context"] else ", context not recorded")
            parts.append(f'<p>Front file for {esc(rt)} is <code>{esc(name)}</code> ({esc(point["bits"]["text"])}){context if len(contexts) > 1 else ""}.</p>')
        for other, _, _, why in row.get("waiting", {}).get(rt, ()):
            parts.append(f'<p>A faster file ({esc(S.file_title(other))}) waits. It {"" if why.startswith(S.judge.RAN) else "is "}{esc(why)}.</p>')
    parts.append(left_block(row))
    parts.append(reasons_block(row))
    for other in row.get("fold", ()):
        parts.append(f'<div id="{other["id"]}">{esc(row_label(other))}{left_block(other)}{reasons_block(other)}</div>')
    parts += [run_block(data, rt, line) for rt, line in sorted(row["cells"].items(), key=lambda kv: (kv[0] != data["subject"], kv[0])) if not line.get("unavailable")]
    parts += [run_block(data, line["runtime"], line, " (another model file)") for line in row["older"]]
    parts += [run_block(data, trial["line"]["runtime"], trial["line"], " (a trial of a setting)") for trial in row.get("trials", ())]
    return run_fold(row, parts)


def run_fold(row, parts):
    return (f'<details class="runs" id="{row["id"]}"><summary>{esc(row_label(row))}: commands, runs and earlier numbers</summary>'
            + "".join(parts) + "</details>")


def run_block(data, rt, line, what=""):
    p = line["current"]
    out = [f"<h4>{esc(rt)} {esc(version_name(p['engine']))}{what}</h4>"]
    facts = [f"File: <code>{esc(p['file'] or p['model_id'])}</code> from <code>{esc(line['repo'])}</code>, {esc(p['bits']['text'])}.",
             esc(f"Measured {day(p['captured'])}, {plural(len(p['runs']), 'run')} counted of {len(p['rows'])}.")]
    if prompt := prompt_words(p["rows"][0]):
        facts.append(esc(f"The program read {prompt}."))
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
    far = [f"{METRIC[m][0].lower()}, {range_words(m, ends)}" for m in judge.SPEEDS
           if (ends := spread(p, m)) and ends[1] < 2 * ends[0]]
    if far:
        facts.append(esc("Runs that lie far apart include " + listing(far) + "."))
    if S.cap_text(p):
        facts.append(esc(S.cap_text(p)))
    if cores := S.load_beside(p):
        facts.append(f"Other programs kept up to {cores:.1f} processor cores busy beside these runs.")
    facts += map(esc, S.start_texts(p))
    if p["status"] != "measured":
        facts.append(esc(sentence("no number: " + S.why_empty(p, "decode_tps"))))
    facts.append(asked_facts(line))
    out.append(f"<p>{' '.join(facts)}</p>")
    out.append(command_block(data, p))
    out.append(profile_block(data, p))
    out.append(runs_table(p))
    if len(line["points"]) > 1:
        out.append(history_table(line))
    return "".join(out)


def asked_facts(line):
    """The stored answers behind the line under the model's name: when, on and with what they were asked, what was wrong, the record."""
    out, one = [], asked.count(line)
    if said := asked.not_asked(line["model"]):
        out.append(esc(f"{MATHS}: {said['why']}. {said['says']} ({said['page'].split('://')[-1]}, read on {day(said['read_on'])})."))
    if one:
        record = one["record"]
        prefix = record["questions"]["words"]
        total = ""
        if asked.is_full(record):
            prefix = "the first 300 questions of the GSM8K test set"
            total = f"{record['right'].count('1'):,} right on {record['questions']['words']}. "
        out.append(esc(f"{MATHS}: {one['right']} of {one['of']} right, {prefix}. {total}{asked_when(record)} {record['how']} "
                       + (f"Replies that had not ended within {record['room']}: {record['cut']}. " if record.get("room") else
                          f"Cut at the limit of {record['token_limit']:,} tokens: {record['cut']}. ") + " ".join(map(sentence, one["notes"])))
                   + f" Record: <code>{esc(record['path'])}</code>.")
    if asked.stored():
        said = asked.of(line)
        record, words = said["record"], [f"{SHORT_QUESTIONS}: {said['right']}."]
        if record:
            words.append(asked_when(record))
            words += [f"To “{question}” it said {f'“{answer}”' if answer else 'nothing'}." for question, answer in asked.wrong(record)]
        words += [sentence(text) for text in (*said["notes"], said["other"]) if text]
        out.append(esc(" ".join(words)) + (f" Record: <code>{esc(record['path'])}</code>." if record else ""))
    return " ".join(out)


def asked_when(record):
    return f"Asked on {' and '.join(map(day, sorted(record.get('days') or [record['date']])))} on {record['on']}, {record['backend'].upper()}, with {' '.join(asked.version(record))}{', ' + record['room'] if record.get('room') else ''}."


def command_block(data, p):
    """The command of the last run as its record holds it, and the line of the list that made it. A command for the whole list only
    where it runs as it stands: the list lies in this checkout, and the device is one that can hang on the reader's computer."""
    commands = [r["_command"] for r in p["rows"] if r["_command"]]
    listed, out = records.lines_behind(data["folder"], p), ""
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
    lab, name = re.search(r" \(DDP ([^)]+)\)$", p["device"]), device_name(p["device"], data["folder"].named())[0]
    where = f"on a {name} connected by USB" if p["platform"] == "android" else "on this kind of computer"
    paid = f" With <code>--ddp {esc(lab[1])}</code> behind it, on the same phone of the device lab, in your own Cloud project; that is billed." if lab else ""
    return f"<p>Where the time goes, {esc(where)}:{paid}</p><pre>{esc(command)}</pre>"


def log_value(point, metric, value):
    if value is None:
        why = S.why_empty(point, metric) if point[metric] is None else "this run did not report this number"
        return f'<td title="{esc(sentence(why))}">—</td>'
    return f"<td>{table_number(point, metric, value)}</td>"


def runs_table(p):
    if not p["runs"]:
        files = "".join(f"<li><code>{esc(r['_record'])}</code></li>" for r in p["rows"])
        return f"<p>Records:</p><ul>{files}</ul>"
    rows = []
    folder = os.path.commonpath([os.path.dirname(run["record"]) for run in p["runs"]])
    for i, run in enumerate(p["runs"], 1):
        cells = "".join(log_value(p, m, run[m]) for m in S.METRICS) + gpu_cell(p, p["gpu_mem"], run["gpu"] and run["gpu"][1])
        note = f'<small>{esc(run["sampler"])}</small>' if run.get("sampler") else ""
        rows.append(f'<tr><td>{i}</td>{cells}<td class="left"><code>{esc(os.path.relpath(run["record"], folder or "."))}</code>{note}</td></tr>')
    head = "".join(f"<th>{esc(METRIC[m][0])}</th>" for m in S.METRICS) + ("<th>GPU memory</th>" if p["gpu_mem"] else "")
    return (f'<div class="scroll"><table class="log"><thead><tr><th>Run</th>{head}<th class="left">Record in <code>{esc(folder)}</code></th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>' + measurement_notes([p]) + '</div>' + own_clock([p]))


def gpu_cell(point, shown, value):
    """The GPU's memory in a table of runs or of days, where the table has a column for it."""
    return "" if not shown else "<td>not measured</td>" if value is None else log_value(point, "mem_peak_mb", value)


def history_table(line):
    rows, gpu = [], any(p["gpu_mem"] for p in line["points"])
    for p in reversed(line["points"]):
        cells = "".join(log_value(p, m, S.regression_value(p, m)) for m in S.METRICS) + gpu_cell(p, gpu, p["gpu_mem"] and p["gpu_mem"][0])
        note = "; ".join(mark_lines(p) if p["status"] == "measured" else ["no number: " + S.why_empty(p, "decode_tps")])
        rows.append(f'<tr><td class="left">{esc(day(p["captured"], short=True))}</td><td class="left">{esc(version_name(p["engine"]))}'
                    + (f'<small>{esc(cpu_library.words(p["cpu_library"]))}</small>' if p["cpu_library"] else "") + f'</td>{cells}'
                    f'<td class="left"><code>{esc(p["sitting"])}</code>{f"<small>{esc(note)}</small>" if note else ""}</td></tr>')
    head = "".join(f"<th>{esc(METRIC[m][0])}</th>" for m in S.METRICS) + ("<th>GPU memory</th>" if gpu else "")
    return ('<p>All measurements of this file:</p><div class="scroll"><table class="log"><thead><tr><th class="left">Date</th><th class="left">Version</th>'
            f'{head}<th class="left">Folder in <code>raw</code></th></tr></thead><tbody>{"".join(rows)}</tbody></table>' + measurement_notes(p for p in line["points"] if p["status"] == "measured") + '</div>'
            + own_clock(p for p in line["points"] if p["status"] == "measured"))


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
    # Group the rows before sorting so the runtime names in a shared note keep their order.
    rows = [(min(of, key=data["order"].row), f'<tr><td>{esc((model_words(of[0]["model"]) + " " + ("" if of[0]["second"] else of[0]["label"])).strip())}<small>{esc(device_words(data, device))}{own if of[0]["second"] else ""}</small></td>'
                   f'<td>{esc(listing(dict.fromkeys(map(with_version, of))))}<small>{plural(len(of), "row")}</small></td>'
                   f'<td>Not measured in the last run: {esc(why.removeprefix("left out: "))}.</td></tr>') for (device, _, why), of in cut.items()]
    return f'<section id="not-measured"><h2>No number in the last run</h2>{nothing}{_rows(data, "Why", [(m, m["why"]) for m in data["missing"] if not m["cut"]], rows)}</section>'


def failed_runs(data):
    """The versions of which some runs ended with an error: their numbers stand in the tables and are those of the other runs."""
    found = [(m, digest.failed_words(m)) for m in data["failed_runs"]]
    return (f'<section id="failed-runs"><h2>Runs that ended with an error in the last run</h2><p>The numbers of these rows are those of the other '
            f'runs.</p>{_rows(data, "Runs with an error", found)}</section>') if found else ""


def _rows(data, head, found, first=()):
    entries = [(m, f'<tr><td>{esc((model_words(m["model"]) + " " + m.get("label", "")).strip())}<small>{esc(device_words(data, m["device"]))}, {esc(processor_of(m))}</small></td>'
                   f'<td>{esc(with_version(m))}<small>{esc(lower(task_words(m["task"])[0]))}</small></td><td>{esc(sentence(words))}</td></tr>') for m, words in found]
    rows = "".join(html for _, html in sorted([*first, *entries], key=lambda item: data["order"].row(item[0])))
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
        counted = of_sessions_that_count(folder.rows)
        out.append(f"<p>{plural(len(counted), 'run')} since {esc(day(first))}. Each number is the middle value of the runs of one day."
                   f"{esc(first_runs(counted))}</p>")
    out.append("<p>Is your file missing? <code>./bench track ORG/REPOSITORY --dry-run</code> says whether the weekly lists have it, and if not, why.</p>")
    out.append(f'<p>Made with <a href="{REPOSITORY}">edge-llm-bench</a>, <code>./bench page</code>, '
               f'{esc(day(datetime.date.today().isoformat()))}. <a href="{WORDS_PAGE}">What the numbers mean</a>.</p></footer>')
    return "\n".join(out)

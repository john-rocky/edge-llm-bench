#!/usr/bin/env python3
"""gap_fill — the cells of the results page that hold no number yet, run in what a phone's week leaves of its nights.

  python3 scripts/gap_fill.py plan      [--device KEY] [--no-phone]   per phone: tonight's cells with their minutes,
                                                                      each later night, the day the last cell closes
  python3 scripts/gap_fill.py cells     [--device KEY] [--no-phone]   one tab-separated line per open cell: its class
  python3 scripts/gap_fill.py plan --tsv FILE                         the same nights for the page: one line a cell
  python3 scripts/gap_fill.py nights --no-phone --json FILE           the jobs of the coming seven nights, for the page
  python3 scripts/gap_fill.py proposals                               the exclusions the records call for, as a diff

It changes nothing. The runs are made by a phone's own firing (scripts/dashboard_job.py own_firing -> firing() here) and
their model files are sent by its evening step (evening_turns -> evening()); docs/dashboard-recurring-job-v1.md §21.

An open cell is one of a phone that the page shows no number for (cells.json of the page this machine builds, page_path; on a
machine that builds none there are no gap runs). A row of a list the device runs once a month
(scripts/long_inputs.py) is none. Each is one of six:

  weekly   a row of one of the phone's weekly lists: it comes with that list's run
  gap      a row of no weekly list, the page gives no other reason for the empty cell, and nothing is missing: a gap run
  needs    something has to come first: a file, a side build, the check of a stored reply; `why` names it
  left out the row is excluded on this phone alone (exclude-on=), or its model file is larger than the limit this bench sets
           for the phone (too_large): never run here, shown with what it would cost
  no test  the harness has no fixed-length test for the runtime or the model: a test to write, no limit of the runtime
  cannot   it does not run: an exclusion, another reason of the page (other_reason), a phone no night measures, a record that
           says so, or two failed nights

An exclusion that says how many tokens a model file holds is checked against the file on this computer (file_tokens): a file
of the same name may have been replaced by a longer one, and `proposals` then takes the exclusion out. No excluded row runs
before its exclusion is out of the list.

A row is one of the files that define the page's cells, word for word. The page also shows 1,024 / 256 cells that no file
has a row for: such a row is the cell's 1K text row with the task changed and nothing else (derive), when there is one
such row and scripts/validate_cells.py takes the result; otherwise the cell is named and nothing is guessed.
ops/dashboard-v1/gap-first.tsv names the cells that go before the shortest, one reason a line. It is an order and nothing
more: a cell that would not run without it does not run with it.

The unit is a job: the open cells of one model at one bit width on one phone, and with them the rows of the phone's weekly
lists each is compared with (Book.partners), launch by launch in turn. It runs whole or not at all. The files TASK_LISTS
stand in for a weekly list of the 1,024 / 256 task where the week runs none with the cell.

A gap run is one sitting (its own anchor phase, campaign suffix "gap") over a generated list, logs/dashboard-job/
gap-<date>-<phone>.cells: the set's session anchor row, then rows of matrices/ word for word, the jobs with the shortest
cell first, as many as end before the phone is given back. Two kinds of row get a sitting of their own (KINDS): a 2K text
row, which the runner takes in rounds only, and a long-input row on the Snapdragon side build, whose launches start only
while the battery is cool enough to stay under its stop. The week comes first: no gap run starts while a weekly run or a
pending retake could still start tonight, none of its files takes the place of one the week still needs, and it is stopped
when the phone is due back. What it needs of time, room, model files and side builds is asked of the job's own functions,
on the generated list.

A cell that failed on one night runs with no other open cell on the next (its failure would hold back their records); after the
second night it is not tried again and `proposals` names the row with the reason its record gives. What failed is read
from the records (results/raw), not from a list of its own: a folder that is gone counts no more.

The hold list ("gap_hold" in ops/local-paths.json; tab-separated set, kind, reason, who, date) keeps cells out: `set` is a
cell's name as `cells` prints it, or its first words ("pixel11pro onnxruntime-genai-cpu"); gap-first.tsv names cells the
same way. With the key there and the list unreadable nothing runs. ops/dashboard-v1/gap-tasks.tsv keeps the runs to some
tasks and says from which night.
"""
import argparse
import collections
import contextlib
import datetime
import difflib
import fcntl
import functools
import glob
import json
import os
import re
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import adb_throttle  # noqa: E402
import hold_eta  # noqa: E402
import regression_watch  # noqa: E402
import switches  # noqa: E402
import validate_cells  # noqa: E402
from render_dashboard import exclusion, load_cells  # noqa: E402
from render_leaderboard import place  # noqa: E402

WEEKLY, GAP, NEEDS, LEFT, NO_TEST, CANNOT = "weekly", "gap", "needs", "left out", "no test", "cannot"
MONTHLY = "monthly"             # no empty cell: its number comes with a list of its own once a month (read_monthly)
WORDS = {NEEDS: "needs something first", LEFT: "excluded on this phone alone",
         NO_TEST: "no test here", CANNOT: "cannot run"}
ANEW = "the page says why it is empty in words that scripts/gap_fill.py does not know (NO_RUN_YET, SAID_NO_RUN_YET, SAID_NO_GAP_RUN)"
OPEN = "not measured"           # the page's status of a cell with no record and no exclusion
CAPPED = "cpu-capped"           # ... and of one whose runs all fell past the CPU clock line
LONG_INPUT_TOKENS = 1024        # an Android CPU run with a fixed input of this many tokens counts at any clock fall
# the page's words for a cell that is empty because no run of it came yet: its status, and the sentence a page may give beside it
# (empty_reason). Every other word there is a reason against a run (it does not fit, there is no file, it is left out on purpose).
NO_RUN_YET = re.compile(
    r"not measured|excluded:The bench has a (?:forced-prefill entry|fixed-length test) for this runtime on this device; (?:its weekly "
    r"measurements do not run this model file(?: on this workload)? yet|no weekly measurement runs this model file on this workload"
    r"|this entry has no number from it)\.")
SAID_NO_RUN_YET = re.compile(
    r"|The test exists for this model file; no weekly list has it yet\.|No run is on record; the reason is not known yet\."
    r"|In this device's weekly list; (?:no number on this page yet|that list has no number of it yet)\."
    r"|Its next run is planned for the night of [^.;]+\.")
# The page also names the kind of each empty cell (empty_kind). These two say that it waits for a run. Of such a cell its sentence is
# either one of the above, or one of these, after which no gap run is made, or worded anew: then a person is called (worded_anew),
# because no gap run would ever take the cell and nothing else would say so.
WAITS_FOR_A_RUN = ("no-date", "scheduled")
SAID_NO_GAP_RUN = re.compile(
    r"Run only by hand, because it heats the phone; no result yet\.|It ran on [A-Z][a-z]+ \d{1,2}, but that result is not on this page\.")
FAILED_NIGHTS = 2               # a cell that failed on this many nights is not tried again
TRIES_A_WEEK = 2                # gap runs of a cell that left no number, whatever ended them, before it waits for the next week
SITTINGS_A_NIGHT = 4            # the gap sittings one firing makes at most
LENGTH_RE = re.compile(r"^bundle-kv-(\d+)-entries")     # an exclusion that says how many tokens a file holds
HOLD_COLUMNS = ["set", "kind", "reason", "who", "date"]
FIRST_FILE = os.path.join("ops", "dashboard-v1", "gap-first.tsv")
FIRST_COLUMNS = ["cell", "reason"]
TASKS_FILE = os.path.join("ops", "dashboard-v1", "gap-tasks.tsv")
PAGE_READS = "dashboard"     # the page reads the runs whose folder has this in its name, and no other
TASKS_COLUMNS = ["task", "from", "reason"]
TEXT_TASK, PROTOCOL_TASK = "long-context-1024-gen256", "native-benchmark-1024x256"     # derive: from, to
TASK_LISTS = "dashboard-native-v1-android*.cells"      # of matrices/: the 1,024 / 256 rows as the phones measure them (listed_rows)
# the rows a gap sitting takes apart from the others, by kind: the runner's environment for them. 2K text: the runner
# wants its rounds named (android/bench/run_campaign.py). Hot: one launch of a long input on the Snapdragon side build
# raised the Galaxy S26's battery by up to 4.1 C (1K text) and 6.4 C (1,024 / 256), docs/dashboard-cells-v1.md; the runner
# starts a launch only while the battery has that room under the stop
BATTERY_STOP_C, HOT_ARMS, HOT_WAIT_S = 38.0, ("llama.cpp-npu", "llama.cpp-gpu"), 600
KINDS = {"": {}, "2k": {"ROUNDS": "3"},
         "hot-text": {"BENCH_BATTERY_STOP_C": str(BATTERY_STOP_C), "BENCH_BATTERY_RISE_C": "4.1"},
         "hot-protocol": {"BENCH_BATTERY_STOP_C": str(BATTERY_STOP_C), "BENCH_BATTERY_RISE_C": "6.4"}}
LIST_RE = re.compile(r"^gap-(\d{4}-\d\d-\d\d)-(.+?)(?:\.(\d+))?\.cells$")
CAMPAIGN_RE = re.compile(r"^(\d{4}-\d\d-\d\d)-dashboard-v1-(.+)-gap(\d*)-(?:android|ios)$")


class Off(Exception):
    """This machine names no page: there are no gap runs."""


class NoPage(Off):
    """The page this machine names is not there or cannot be read: nothing to do, and the night's ledger line says so."""


class TooLong(BaseException):
    """A step took longer than its time. No Exception, so that no broad `except` on the way keeps it."""


class Broken(Exception):
    """An input cannot be read: nothing runs."""


# `said`: the page's sentence on why it is empty, `kind`: its word for that; "" where the page has none
Cell = collections.namedtuple("Cell", "index key platform arm model_id task ctx file model status said kind", defaults=("", ""))
Row = collections.namedtuple("Row", "list line text cells")     # a row of matrices/: where, as written, as load_cells reads it


def name_of(cell):
    """A cell as the hold list and the plan name it."""
    return " ".join((cell.key, cell.arm, cell.model_id, cell.task, cell.file or "-", cell.ctx or "-"))


def cell_id(cell):
    """What a row of matrices/ is matched by (cell_key)."""
    return cell.platform, cell.arm, cell.model_id, cell.task, cell.ctx, cell.file


class Class:
    """An open cell's class: `word` (one of the six), `why`, its `row` (Row, None: none), the nights it failed
    ({date: reason}), and for a run the seconds its launches take and where that number is from."""

    def __init__(self, cell, word, why, row=None, failed=None, evidence=""):
        self.cell, self.word, self.why, self.row, self.failed = cell, word, why, row, failed or {}
        self.evidence, self.seconds, self.basis, self.night = evidence, None, "", None
        self.beside = []        # the rows a gap run of it measures in turn with it (Book.partners)
        self.stale = None       # what an exclusion that its model file contradicts would say now ("": nothing, it goes)
        self.tried = False      # a gap run of it left no number (Judged.tried)
        self.rank = len(FIRST_ORDER)    # its place in gap-first.tsv, after all of them when it has none
        self.first_day = datetime.date.min      # no gap run of it before that night (gap-tasks.tsv, Judged.pause)

    @property
    def kind(self):
        """Which sitting takes it (KINDS)."""
        if self.cell.task.startswith("long-context-2048-"):
            return "2k"
        if self.cell.arm in HOT_ARMS and long_input(self.cell.task):
            return "hot-text" if self.cell.task.startswith("long-context-") else "hot-protocol"
        return ""

    @property
    def order(self):
        return bool(self.failed) or self.tried, self.rank, self.seconds or 0.0, name_of(self.cell)     # one without a number does not come first again


# the cells of gap-first.tsv, in its order: [(name, reason)]; read by Book
FIRST_ORDER = []


# ---------------------------------------------------------------- what is there

def page_file(name):
    """A cells file's file= as the page names it: a path on the measuring machine is cut to its last part."""
    return os.path.basename(name) if name.startswith(("~/", "/")) else name


def cell_key(c):
    """What makes a row of matrices/ (load_cells) the page's cell."""
    return c["platform"], c["arm"], c["model_id"], c["task"], c["context_tokens"], page_file(c["opts"].get("file", ""))


def long_input(task):
    """Whether a task's fixed input is a long one (methodology/fairness-rules.md, cpu-cap-rule)."""
    m = re.match(r"(?:long-context|native-benchmark)-(\d+)(?:x|-|$)", task)
    return bool(m) and int(m[1]) >= LONG_INPUT_TOKENS


def is_open(c):
    """Whether a cell of the page is this tool's: one of a phone (the Mac's sets are not) that shows
    no number."""
    return c["platform"] in ("android", "ios") and c["status"] != "measured"


def other_reason(cell):
    """Why an open cell of the page is empty, in the page's words, where that is more than "no run of it came yet"; else ""."""
    if NO_RUN_YET.fullmatch(cell.status) and SAID_NO_RUN_YET.fullmatch(cell.said):
        return ""
    return cell.said or cell.status.removeprefix("excluded:")


def worded_anew(cell):
    """Whether the page counts an open cell among those that wait for a run, in words that are not known here."""
    return cell.kind in WAITS_FOR_A_RUN and bool(other_reason(cell)) and not SAID_NO_GAP_RUN.fullmatch(cell.said)


def page_path(dj):
    """The page's cells.json on this machine: "page_cells" of ops/local-paths.json, else, where the switches name the page's
    folder (page_repo, scripts/switches.py), the clone in which the page's own job keeps the newest page ("page_clone",
    scripts/page_job.py; a folder: page_text), and before that job made one the file in the page's folder that the post builds.
    Off without any, and when page_cells says "off": nothing of this file then does anything."""
    path = os.path.expanduser(os.environ.get("BENCH_PAGE_CELLS", "")) or dj.local_path("page_cells")
    if path == "off":
        raise Off("switched off (\"page_cells\" in ops/local-paths.json)")
    if not path and "BENCH_PAGE_CELLS" not in os.environ:
        try:
            repo = switches.read(dj.SWITCH).values["page_repo"]
        except ValueError as e:
            raise Off(f"the switches cannot be read: {e}") from None
        clone = dj.local_path("page_clone") if repo else ""
        path = clone if clone and os.path.isdir(clone) else os.path.join(os.path.expanduser(repo), "dist", "cells.json") if repo else ""
    if not path:
        raise Off("this machine names no page (\"page_repo\" of the post's switches or \"page_cells\" in ops/local-paths.json)")
    return path


PAGE_REF = "refs/remotes/origin/main"       # the page as it is published, in a clone of its repository (page_job.PAGE_REF)


def page_text(path):
    """(the page's cells.json as text, the day it was written) at page_path: a file, or a clone of the page's repository. Of a
    clone the published page is read, whatever its working tree holds; nothing is fetched. OSError when it cannot be read."""
    if not os.path.isdir(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read(), datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()
    said = []
    for ask in (("show", f"{PAGE_REF}:dist/cells.json"), ("log", "-1", "--format=%cs", PAGE_REF, "--", "dist/cells.json")):
        try:
            p = subprocess.run(["git", "-C", path, *ask], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=60)
        except subprocess.SubprocessError as e:
            raise OSError(f"git in {path}: {type(e).__name__}") from None
        if p.returncode:
            raise OSError(f"git in {path}: {' '.join(p.stderr.split())[:200]}")
        said.append(p.stdout)
    return said[0], said[1].strip()


def page_day(dj):
    """The page's date for a ledger line, "page of 2026-12-24: " ("" with no page to read): the cells of an old page are taken like a
    new one's, so the line has to show how old it is. Its own "data_as_of", else the day it was written."""
    try:
        text, written = page_text(page_path(dj))
        return f"page of {dj.one_line(str(json.loads(text)['meta'].get('data_as_of') or written), 20)}: "
    except (Off, OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def read_page(dj, schedule):
    """([Cell], the names of the files that define the page's cells in its order, {phone: [every arm of its cells]},
    {(arm, model id, file): (the page's model name, the weights' bits)})."""
    path = page_path(dj)
    keys = {(dj.PLATFORM_TOKEN[d["platform"]], d["identifier"]): k for k, d in schedule["devices"].items()
            if d["platform"] in ("android", "iphone")}
    try:
        page = json.loads(page_text(path)[0])
        cells = [Cell(i, keys.get((c["platform"], c["device"]), c["device"]), c["platform"], c["arm"], c["model_id"], c["task"],
                      str(c["context_tokens"] or ""), c["artifact_file"] or "", c["model"], c["status"], c.get("empty_reason") or "",
                      c.get("empty_kind") or "")
                 for i, c in enumerate(page["cells"]) if is_open(c)]
        arms, models = collections.defaultdict(set), {}
        for c in sorted(page["cells"], key=lambda c: bool(c.get("quant"))):     # one with its precision has the last word
            models[c["arm"], c["model_id"], c["artifact_file"] or ""] = c["model"], bits_of(c.get("quant") or c["artifact_file"] or "")
        for c in page["cells"]:
            arms[keys.get((c["platform"], c["device"]), c["device"])].add(c["arm"])
        return cells, list(page["meta"]["cells_files"]), {k: sorted(v) for k, v in arms.items()}, models
    except FileNotFoundError:
        raise NoPage(f"no page is there ({path})") from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise NoPage(f"the page's cells cannot be read ({type(e).__name__}: {e})") from None


def bits_of(said):
    """The weights' bits a precision (or a file's name) names first: 4, 8, 16, or 0. A file of several widths goes by the
    first one named ("mixed int4 + int8"), Gemma's trained one (wNa8o8: int2, int4 and int8) by its int4."""
    m = re.search(r"(wna8o8|8da4w)|(?:(?<![a-z])(?:int|bf|fp|f|q|wi)|dynamic_wi)(4|8|16)(?!\d)", said.lower())
    return 0 if not m else 4 if m[1] else int(m[2])


def read_bits(root):
    """{"<repository>/<file>": 4, 8 or 16}: what the weights of a model's body are, read from the file itself
    (models/file-bits.json, by its bits per weight; a file halfway between two widths is left to its name); {} without that
    register."""
    try:
        with open(os.path.join(root, "models", "file-bits.json"), encoding="utf-8") as fh:
            return {v["read_from"]: n for v in json.load(fh).values() if v.get("read_from") and (v.get("groups") or {}).get("body")
                    for n in (4, 8, 16) if abs(n - v["groups"]["body"]["bpw"]) <= 1.5}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def plain(name):
    """A model's name without what a repository or a runtime adds: "unsloth/Qwen3-1.7B-GGUF" and "Qwen 3 1.7B" are one."""
    name = re.sub(r"^(qwen|google)_", "", name.split("/")[-1].lower())
    return re.sub(r"[^a-z0-9.]", "", re.split(r"-(?:gguf|litert|onnx|et\d|it\b)", name)[0])


def read_holds(dj):
    """[(set, reason, date)] of the hold list; [] when this machine names none."""
    path = os.path.expanduser(os.environ.get("BENCH_GAP_HOLD", "")) or dj.local_path("gap_hold")
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [ln.rstrip("\n").split("\t") for ln in fh if ln.strip() and not ln.startswith("#")]
    except OSError as e:
        raise Broken(f"the hold list cannot be read ({type(e).__name__})") from None
    if not rows or rows[0] != HOLD_COLUMNS or any(len(r) != len(HOLD_COLUMNS) for r in rows):
        raise Broken(f"the hold list has not the columns {', '.join(HOLD_COLUMNS)} in every line")
    return [(r[0], r[2], r[4]) for r in rows[1:]]


def named(cell, lines):
    """The first of `lines` (their first field a cell's name or its first words) that names the cell, or None."""
    words = name_of(cell).split()
    return next((h for h in lines if h[0].split() == words[:len(h[0].split())]), None)


def read_first(root):
    """[(name, reason)] of gap-first.tsv; [] without the file."""
    try:
        with open(os.path.join(root, FIRST_FILE), encoding="utf-8") as fh:
            rows = [tuple(ln.rstrip("\n").split("\t")) for ln in fh if ln.strip() and not ln.startswith("#")]
    except FileNotFoundError:
        return []
    if not rows or list(rows[0]) != FIRST_COLUMNS or any(len(r) != 2 or not r[0] or not r[1] for r in rows):
        raise Broken(f"{FIRST_FILE} has not the columns {', '.join(FIRST_COLUMNS)} in every line")
    return rows[1:]


def read_tasks(root):
    """{task: (its first night, why the other tasks wait)} of ops/dashboard-v1/gap-tasks.tsv: the only tasks a gap run
    measures while the file names any; {}: all of them, on every night. "-" as the first night: every night."""
    path = os.path.join(root, TASKS_FILE)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        lines = [ln.rstrip("\n").split("\t") for ln in fh if ln.strip() and not ln.startswith("#")]
    if not lines or lines[0] != TASKS_COLUMNS or any(len(x) != 3 or not all(x) for x in lines):
        raise Broken(f"{TASKS_FILE}: the columns are {', '.join(TASKS_COLUMNS)}, tab-separated")
    try:
        return {task: (datetime.date.min if day == "-" else datetime.date.fromisoformat(day), why) for task, day, why in lines[1:]}
    except ValueError as e:
        raise Broken(f"{TASKS_FILE}: a first night is written 2026-12-28, or - for every night ({e})") from None


def read_monthly(dj, key, dev, known, now):
    """{cell_id: (its list, whether that is still owed this month)}: the rows of the lists a device runs once a month
    ("monthly" in schedule.json, scripts/long_inputs.py). They are that script's alone: no gap run takes one, and none is
    counted as an empty cell. {} on a device that has none."""
    lists = [e["cells"] for e in dev.get("monthly") or []]
    if not lists:
        return {}
    import long_inputs
    owed = {e["cells"] for e in long_inputs.due(dj, key, dev, dj.week_start(now), known["rows"], known["admitted"],
                                                known["skip"], known["session_cells"])}
    return {k: (f, f in owed) for f in reversed(lists) for k in rows_of(f)}


def without(text, *options):
    """A row without these options."""
    return " ".join(w for w in text.split() if w.split("=", 1)[0] not in options)


@functools.lru_cache(None)
def protocol_rows():
    """{cell id and file: the row} of every 1,024 / 256 row of matrices/: the page does not name every file that has one, and
    derive needs their form."""
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        with open(path, encoding="utf-8") as fh:
            if PROTOCOL_TASK in fh.read():
                name = os.path.relpath(path, ROOT)
                out.update({(*k, name): r for k, r in rows_of(name).items() if k[3] == PROTOCOL_TASK})
    return out


def derive(cell, texts):
    """(the row of a 1,024 / 256 cell that no file has one for, "") or (None, why there is none): the one 1K text row of the
    same arm, model and file with its task changed, every option as written, and the regime= that the runtime's other rows of
    the task have. The rows of matrices/ that exist for both tasks on ONNX Runtime and ExecuTorch differ in nothing else
    (the selftest holds them to it)."""
    if cell.task != PROTOCOL_TASK:
        return None, "no file that defines the page's cells and no weekly list has a row for it"
    found = [r for k, r in texts.items() if (k[0], k[1], k[2], k[3], k[5]) == (
        cell.platform, cell.arm, cell.model_id, TEXT_TASK, cell.file)]
    if len(found) != 1:
        return None, f"no row can be written: {len(found) or 'no'} 1K text rows of this model file"
    src = found[0]
    # the task's own form on this runtime: the rows that measure after a warm-up iteration say so
    form = {r.cells["opts"].get("regime") for k, r in texts.items()
            if (k[0], k[3]) == (cell.platform, PROTOCOL_TASK) and r.cells["runtime"] == src.cells["runtime"]}
    if len(form) > 1:
        return None, "no row can be written: this runtime's rows of the task are of more than one regime"
    words = src.text.split()
    words[3] = PROTOCOL_TASK
    words[5:5] = [f"regime={r}" for r in form if r]
    text = " ".join(words)
    if exclusion(src.cells, {cell.key}):
        return Row(src.list, src.line, text, dict(src.cells, task=PROTOCOL_TASK)), ""
    with tempfile.NamedTemporaryFile("w", suffix=".cells", encoding="utf-8") as fh:
        fh.write(text + "\n")
        fh.flush()
        errors, _ = validate_cells.validate_file(fh.name)[:2]
        if errors:
            return None, "no row can be written: " + "; ".join(e.split(": ", 1)[-1] for e in errors)
        row = next(iter(load_cells(fh.name)))
    return Row(src.list, src.line, text, row), ""


def file_tokens(path):
    """How many tokens a .litertlm file says it holds: max_num_tokens (field 5) of its LlmMetadata section, None where the
    file does not say. The file starts with LITERTLM; the flatbuffer that lists its sections (type, begin, end) is at byte 32."""
    def table(b, at):
        vt = at - struct.unpack_from("<i", b, at)[0]
        size = struct.unpack_from("<H", b, vt)[0]

        def field(i, fmt="<I"):
            off = struct.unpack_from("<H", b, vt + 4 + 2 * i)[0] if 4 + 2 * i < size else 0
            if not off:
                return 0
            v = struct.unpack_from(fmt, b, at + off)[0]
            return at + off + v if fmt == "<I" else v
        return field

    def varint(b, at):
        v = shift = 0
        while True:
            v, shift, at = v | (b[at] & 127) << shift, shift + 7, at + 1
            if not b[at - 1] & 128:
                return v, at
    try:
        with open(path, "rb") as fh:
            head = fh.read(1 << 16)
            if head[:8] != b"LITERTLM":
                return None
            sections = table(head, table(head, 32 + struct.unpack_from("<I", head, 32)[0])(1))(0)
            for i in range(struct.unpack_from("<I", head, sections)[0]):
                at = sections + 4 + 4 * i
                section = table(head, at + struct.unpack_from("<I", head, at)[0])
                if section(3, "<B") != 5:       # LlmMetadataProto
                    continue
                fh.seek(section(1, "<Q"))
                meta, at = fh.read(min(section(2, "<Q") - section(1, "<Q"), 1 << 24)), 0
                while at < len(meta):
                    tag, at = varint(meta, at)
                    if tag & 7 == 0:
                        v, at = varint(meta, at)
                        if tag >> 3 == 5:
                            return v
                    elif tag & 7 == 2:
                        n, at = varint(meta, at)
                        at += n
                    else:
                        at += {1: 8, 5: 4}[tag & 7]
    except (OSError, IndexError, KeyError, struct.error):
        return None
    return None


def files_missing(dj, path, dev):
    """The model files of a cells file that this computer has no copy of: the one place this tool asks for that."""
    return dj.host_lacks(path, dev)[0]


def rows_of(path):
    """{cell key: Row} of a cells file, its first row of each cell."""
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    out = {}
    for c in load_cells(os.path.join(ROOT, path)):
        if not c.get("base_arm"):       # a beside= row measures another release than the page's cell
            out.setdefault(cell_key(c), Row(path, c["line"], lines[c["line"] - 1].split("#", 1)[0].strip(), c))
    return out


def weekly_lists(dev):
    """The device's weekly cells files, in the week's order."""
    entries = [*(dev.get("parts") or []), *(dev.get("split") or []), *(dev.get("extra_cells") or [])]
    return [f for e in entries for f in (e.get("rungs") or [e["cells"]])]


def task_lists():
    """The files TASK_LISTS that are there, whether a week runs them or not."""
    return sorted(os.path.relpath(f, ROOT) for f in glob.glob(os.path.join(ROOT, "matrices", TASK_LISTS)))


def is_list(path):
    """Whether a cells file is a generated gap list."""
    return bool(path) and bool(LIST_RE.match(os.path.basename(path)))


def is_campaign(name):
    """Is this campaign (results/raw/<name>) a gap run's?"""
    return bool(CAMPAIGN_RE.match(os.path.basename(name)))


def list_path(dj, key, date, n):
    """The n-th gap list of a phone on a day, as the job names a file of its log folder."""
    path = os.path.join(dj.LOG_DIR, f"gap-{date}-{key}{'' if n == 1 else f'.{n}'}.cells")
    rel = os.path.relpath(path, dj.ROOT)
    return path if rel.startswith("..") else rel


def leftovers(dj, key, dev):
    """The lists of the phone's gap runs so far: copies they brought that no run left of the week needs are among the first
    to go when the evening needs room (dashboard_job.evening_spare). [] when that cannot be told."""
    try:
        lists = [os.path.join(dj.LOG_DIR, n) for n in os.listdir(dj.LOG_DIR) if (m := LIST_RE.match(n)) and m[2] == key]
        dj.models_of(lists, dev)
        return lists
    except (OSError, ValueError, KeyError) as e:
        dj.log(f"gap: what earlier gap runs left on the phone cannot be told: {type(e).__name__}: {e}")
        return []


def gap_tag(n):
    """The campaign suffix of the n-th gap sitting of a night."""
    return "gap" if n == 1 else f"gap{n}"


def list_text(dj, schedule, dev, rows):
    """A gap list: the set's session anchor row, then the rows word for word."""
    body = [ln for ln in dj.rerun_rows_text(schedule, dev, rows).splitlines() if not ln.startswith("#")]
    head = ["# generated by scripts/gap_fill.py: cells of the page without a number, in the free time of a night "
            "(docs/dashboard-recurring-job-v1.md section 21); not a committed matrix",
            f"# the session anchor row of {schedule['cells']}, then rows of matrices/ word for word, the shortest first"]
    return "\n".join(head + body) + "\n"


def write_list(dj, schedule, dev, path, rows):
    """A gap list (list_text) at `path`, whole or not at all -> `path`."""
    full, text = os.path.join(dj.ROOT, path), list_text(dj, schedule, dev, rows)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(f"{full}.{os.getpid()}.tmp", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(f"{full}.{os.getpid()}.tmp", full)
    return path


def new_list(dj, schedule, dev, key, date, rows, taken=lambda n: False):
    """A gap list of a phone and a day under its first free number (list_path; `taken(n)`: a number that is not free though no
    list has it) -> (its path, the number). A list with other rows is never written over: the evening sent files by it, the
    night may run fewer of them, and only a list says later that a copy came for a gap run and may go when the week needs the
    room (leftovers)."""
    n = 1
    while True:
        path = list_path(dj, key, date, n)
        if taken(n):
            n += 1
            continue
        try:
            with open(os.path.join(dj.ROOT, path), encoding="utf-8") as fh:
                if fh.read() == list_text(dj, schedule, dev, rows):
                    return path, n
        except FileNotFoundError:
            return write_list(dj, schedule, dev, path, rows), n
        n += 1


# ---------------------------------------------------------------- what the records say

def note_lines(folder, name):
    out = []
    for path in (os.path.join(folder, name), os.path.join(folder, "app-path-android", name)):
        with contextlib.suppress(OSError):
            with open(path, encoding="utf-8", errors="replace") as fh:
                out += [ln.strip() for ln in fh if ln.strip()]
    return out


def names_cell(line, cell, arms=()):
    """Whether a line of a runner's note names the cell. The runners name it by its arm, or by the bare runtime: that is
    the cell's when the line says its backend, or when the runtime has no other arm on the phone's page (`arms`: all of
    them). A line that says its file or context has to say the cell's."""
    m = re.search(rf"(\S+) {re.escape(cell.model_id)} {re.escape(cell.task)}(?=\s|$)", line)
    if not m or not (cell.arm == m[1] or cell.arm.startswith(m[1] + "-")):
        return False
    rest = line[m.end():]
    backend = re.search(r"\bbackend=(\S+)", rest)
    file, ctx = re.search(r"\bfile=(\S+)", rest), re.search(r"\b(?:context-tokens|ctx)=(\d+)", rest)
    if cell.arm != m[1] and not (cell.arm == f"{m[1]}-{backend[1]}" if backend else
                                 [a for a in arms if a == m[1] or a.startswith(m[1] + "-")] == [cell.arm]):
        return False
    return not (file and page_file(file[1]) != cell.file) and not (ctx and cell.ctx and ctx[1] != cell.ctx)


# refused, waits: {cell: (words, campaign)}; failed: {cell: {night: (words, campaign)}}; pause: {cell: the first day it may run again};
# tried: {cell} of the gap runs that left no number
Judged = collections.namedtuple("Judged", "refused waits failed pause tried")


def judge(raw, log_dir, devices, cells, records, arms):
    """What the sittings on record say of the open cells -> Judged. `records`: {(campaign, arm, model id, task)}; `arms`:
    {phone: the arms of its cells on the page, sorted}.
    refused: a sitting ran the cell and its FLAGGED.txt keeps the output out as no measurement, with no record left;
    waits: a gap run has a record of it that the page does not show yet;
    failed: the nights it left no record, by a runner's FAILURES.txt or as a row of a gap run;
    pause: after TRIES_A_WEEK gap runs of one week without a record, a phone that was taken away among them, the next Monday; after a
    night it left no record in, the next night: a later firing of the same night does not take it again."""
    refused, waits, failed, tries = {}, {}, collections.defaultdict(dict), collections.Counter()
    by_key = collections.defaultdict(list)
    for c in cells:
        by_key[c.key].append(c)
    keys = {d.get("identifier"): k for k, d in devices.items()}
    for name in sorted(os.listdir(raw) if os.path.isdir(raw) else []):
        folder, camp = os.path.join(raw, name), f"results/raw/{name}"
        gap = CAMPAIGN_RE.match(name)
        if "dashboard" not in name or "-anchor-" in name:
            continue
        session = {}
        with contextlib.suppress(OSError, ValueError):
            with open(os.path.join(folder, "SESSION.json"), encoding="utf-8") as fh:
                session = json.load(fh)
        key = session.get("device_key") or keys.get(session.get("device_identifier")) or (gap[2] if gap else None)
        if key not in by_key:
            continue
        rows = gap_rows(log_dir, gap, session) if gap else set()
        for c in by_key[key] if rows else ():
            if (c.arm, c.model_id, c.task, c.file) in rows and (camp, c.arm, c.model_id, c.task) not in records:
                day = datetime.date.fromisoformat(gap[1])
                tries[c, day - datetime.timedelta(days=day.weekday())] += 1
        if session.get("verdict") == "LOST":    # the phone was taken away: not the cells' doing
            continue
        flagged, fails = note_lines(folder, "FLAGGED.txt"), note_lines(folder, "FAILURES.txt")
        for c in by_key[key]:
            if (camp, c.arm, c.model_id, c.task) in records:
                if (c.arm, c.model_id, c.task, c.file) in rows:
                    review = os.path.exists(os.path.join(folder, "REVIEW.md"))
                    waits[c] = ("measured by a gap run, not on the page yet: "
                                + ("its REVIEW.md is open" if review else "the post step commits it"), camp)
                continue
            said = [ln for ln in flagged if names_cell(ln, c, arms.get(key, ()))]
            if said:
                refused[c] = (said[-1], camp)
                continue
            said = [ln for name in ("GATE_DEFERRED.txt", "SKIPPED.txt") for ln in note_lines(folder, name)
                    if names_cell(ln, c, arms.get(key, ()))] + [ln for ln in fails if names_cell(ln, c, arms.get(key, ()))]
            if (c.arm, c.model_id, c.task, c.file) in rows:
                failed[c][name[:10]] = (said[-1] if said else
                                        f"no record; the sitting ended {session.get('verdict') or 'without a word'}"
                                        + (f" ({session['reason']})" if session.get("reason") else ""), camp)
            elif any(ln in fails for ln in said):
                failed[c][name[:10]] = (said[-1], camp)
    pause = {}
    for (c, monday), n in tries.items():
        if n >= TRIES_A_WEEK:
            pause[c] = max(pause.get(c, datetime.date.min), monday + datetime.timedelta(days=7))
    for c, nights in failed.items():
        pause[c] = max(pause.get(c, datetime.date.min), datetime.date.fromisoformat(max(nights)) + datetime.timedelta(days=1))
    return Judged(refused, waits, dict(failed), pause, {c for c, _ in tries})


def gap_rows(log_dir, gap, session):
    """{(arm, model id, task, file)} a gap run was to measure: its SESSION.json's rows, or for a run that was cut off
    before one was written, those of its list."""
    lines = (session.get("gap") or {}).get("rows")
    if lines is None:
        path = os.path.join(log_dir, f"gap-{gap[1]}-{gap[2]}{'.' + gap[3] if gap[3] else ''}.cells")
        lines = [ln for ln in note_lines(os.path.dirname(path), os.path.basename(path)) if not ln.startswith("#")]
    if not lines:
        return set()
    with tempfile.NamedTemporaryFile("w", suffix=".cells", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
        fh.flush()
        return {(c["arm"], c["model_id"], c["task"], page_file(c["opts"].get("file", "")))
                for c in load_cells(fh.name) if not c["anchor"]}


# ---------------------------------------------------------------- how long a row takes

class Lengths:
    """The seconds of a row's launches from the job's own logs (hold_eta.history). `measured`: this phone's log has the
    launch. An estimate otherwise: the other phone whose log has it, times what this phone took against that one over the
    launches both have (the median); with none, this phone's longest launch of the task."""

    def __init__(self, log_dir, phones):
        self.history = {k: hold_eta.history(log_dir, k) for k in phones}
        self.of = {k: {label: statistics.median(v[:hold_eta.HISTORY_KEEP]) for label, v in h["launches"].items() if v}
                   for k, h in self.history.items()}

    def launch(self, key, c):
        """(seconds of one launch, where the number is from)."""
        label = f"{hold_eta.launch_row('android', c['runtime'], c['model_id'], c['task'], c['opts']).label}|1"
        mine = self.of.get(key, {})
        if label in mine:
            return mine[label], "log"
        best = None
        for other, theirs in self.of.items():
            shared = [mine[x] / theirs[x] for x in mine if theirs.get(x)]
            if other != key and label in theirs:
                ratio = statistics.median(shared) if len(shared) >= 3 else 1.0
                best = max(best or (0.0, ""), (theirs[label] * ratio, f"estimate: {other}'s log x {ratio:.2f}"))
        if best:
            return best
        task = [s for x, s in mine.items() if x.endswith("|1") and " beside=" not in x
                and x[:-2].partition(" file=")[0].endswith(" " + c["task"])] or list(mine.values())
        return (max(task), "estimate: this phone's longest launch of the task") if task else (
            float(hold_eta.DEFAULT_LAUNCH_S), "estimate: no length on record")

    def row(self, key, c):
        """(seconds of all its launches, basis, {label: seconds} the job lacks)."""
        one, basis = self.launch(key, c)
        label = f"{hold_eta.launch_row('android', c['runtime'], c['model_id'], c['task'], c['opts']).label}|1"
        return one * int(c["opts"].get("runs", "3")), basis, {} if basis == "log" else {label: one}


# ---------------------------------------------------------------- the classes

class Book:
    """Everything one look needs: the page, the holds, the records, the lengths. `phone`: whether the phones are read."""

    def __init__(self, dj, schedule, data=None, phone=True, only=None, free=None):
        self.took = {}      # {(phone, a weekly run's list): run_seconds}
        self.space = {}     # {(phone, a weekly run's list): what list_space says}
        self.free = dict(free or {})    # {phone: free GB} where the caller says it (the plan's --free)
        self.dj, self.schedule, self.phone, self.data = dj, schedule, phone, data or dj.ROOT
        self.devices = schedule["devices"]
        cells, self.files, self.arms, self.models = read_page(dj, schedule)
        self.cells = [c for c in cells if only is None or c.key == only]
        self.holds = read_holds(dj)
        FIRST_ORDER[:] = read_first(dj.ROOT)
        self.tasks = read_tasks(dj.ROOT)
        with self.reading():
            self.known = dict(rows=dj.load_rows(os.path.join(self.data, "results", "summary", "device-runs.csv")),
                              admitted=dj.load_admission(), skip=regression_watch.retake_sitting_dirs(self.data),
                              session_cells=dj.load_session_cells(), session_gate=dj.load_session_gate())
        idents = {self.devices[k]["identifier"]: k for k in {c.key for c in self.cells} if k in self.devices}
        mine = [r for r in self.known["rows"] if r["device"] in idents]
        # what the phones' records name: a file by its name there, a model in a folder by its id and the folder's last part
        self.ran = {k for r in mine if r.get("model_file") for k in (
            (idents[r["device"]], r["model_file"]), (idents[r["device"]], r["model_id"], r["model_file"]))}
        self.measured = {}      # (phone, arm, model id, task): the newest campaign that the page reads with a run that kept its text
        for r in sorted(mine, key=lambda r: r.get("timestamp") or ""):
            if r.get("runtime") and PAGE_READS in os.path.basename(r["campaign"]) and not (r.get("text_check") or "").startswith("FAIL"):
                self.measured[idents[r["device"]], r["runtime"], r["model_id"], r["task"]] = r["campaign"]
        self.quants = {(r["runtime"], r["model_id"], r["model_file"]): r["quantization"] for r in self.known["rows"]
                       if r.get("quantization") and r.get("model_file")}
        self.bits_read = read_bits(ROOT)
        self.names, self.jobs = {}, {}      # {plain name: the page's}, {(arm, model id, file): job_of}
        for model, _ in self.models.values():
            self.names.setdefault(plain(model), model)
        self.judged = judge(os.path.join(self.data, "results", "raw"), dj.LOG_DIR, self.devices, self.cells,
                            {(r["campaign"], r["runtime"], r["model_id"], r["task"]) for r in mine if r.get("runtime")},
                            self.arms)
        self.lengths = Lengths(dj.LOG_DIR, [k for k, d in self.devices.items() if d["platform"] == "android"])
        self.tmp = tempfile.TemporaryDirectory(prefix="gap-fill-")
        self.trials, self.defined, self.weekly, self.listed = 0, None, {}, {}
        self.monthly = {k: read_monthly(dj, k, d, self.known, datetime.datetime.now().astimezone())
                        for k, d in self.devices.items() if any(c.key == k for c in self.cells)}

    @contextlib.contextmanager
    def reading(self):
        """The job's loaders on another checkout's records (--data)."""
        import render_dashboard
        saved = self.dj.ROOT, render_dashboard.ROOT
        if self.data != self.dj.ROOT:
            self.dj.ROOT = render_dashboard.ROOT = self.data
        try:
            yield
        finally:
            self.dj.ROOT, render_dashboard.ROOT = saved

    def definition(self, cell):
        """The row of the files that define the page's cells: the first, in the page's order."""
        if self.defined is None:
            self.defined = {}
            for name in self.files:
                if os.path.exists(os.path.join(ROOT, "matrices", name)):
                    for k, row in rows_of(f"matrices/{name}").items():
                        self.defined.setdefault(k, row)
        return self.defined.get(cell_id(cell))

    def listed_rows(self, dev):
        """{cell key: Row} of TASK_LISTS for the cells no weekly list of the phone names, on the arms its page has: the row such
        a cell is measured with, and the rows its number is compared with (not every one of these files is in a phone's week). The
        files that define the page's cells have older forms of them (LiteRT-LM cold, no Q4_0 file)."""
        key = self.dj.device_key_of(dev)
        if key not in self.listed:
            week = {k for f in weekly_lists(dev) if os.path.exists(os.path.join(ROOT, f)) for k in rows_of(f)}
            out = self.listed[key] = {}
            for path in task_lists():
                for k, r in rows_of(path).items():
                    if k not in week and k[1] in self.arms.get(key, ()) and not r.cells["anchor"]:
                        out.setdefault(k, r)
        return self.listed[key]

    def classes(self):
        """[Class] of every open cell, in the page's order."""
        week = {k: [(f, rows_of(f)) for f in weekly_lists(d) if os.path.exists(os.path.join(ROOT, f))]
                for k, d in self.devices.items() if any(c.key == k for c in self.cells)}
        return [self.classify(c, week.get(c.key, [])) for c in self.cells]

    def classify(self, cell, week):
        dev, failed = self.devices.get(cell.key), self.judged.failed.get(cell, {})
        nights = {d: w for d, (w, _) in failed.items()}
        first = named(cell, FIRST_ORDER)

        def say(word, why, row=None, evidence=""):
            out = Class(cell, word, why, row, nights, evidence)
            out.rank, out.tried = FIRST_ORDER.index(first) if first else len(FIRST_ORDER), cell in self.judged.tried
            return out
        if dev is None:
            return say(NEEDS, "not a phone of ops/dashboard-v1/schedule.json: no gap run is made for it")
        if dev.get("auto") is False:
            return say(CANNOT, "no night measures this phone (auto: false in ops/dashboard-v1/schedule.json: by hand only)")
        if cell in self.judged.refused:
            why, camp = self.judged.refused[cell]
            return say(CANNOT, f"it ran and its output is no measurement: {why}", self.definition(cell), camp)
        capped = cell.status.split(":")[0] == CAPPED
        if capped and cell.platform == "android" and long_input(cell.task):
            return say(NEEDS, "comes back with the counting fix: its runs are on record and a long input counts at any "
                       "clock fall; the next page built with that rule shows it, no run is made for it", self.definition(cell))
        listed = [(f, rows[cell_id(cell)]) for f, rows in week if cell_id(cell) in rows]
        if cell_id(cell) in self.monthly.get(cell.key, {}) and not listed:
            path, owed = self.monthly[cell.key][cell_id(cell)]
            row = rows_of(path)[cell_id(cell)]
            out = exclusion(row.cells, {cell.key})
            return say(CANNOT, f"excluded in {path}: {out}", row) if out else say(
                MONTHLY, f"{path}, once a month: " + ("still owed this month" if owed else "measured this month"), row)
        row, made = listed[0][1] if listed else self.listed_rows(dev).get(cell_id(cell)) or self.definition(cell), ""
        if row is None:
            row, why = derive(cell, {**protocol_rows(), **self.defined})
            if row is None:
                return say(NO_TEST if why.startswith("no row can be written: ") and " 1K text rows" not in why else
                           CANNOT if cell.status.startswith("excluded:") else NEEDS, why)
            made = f"no list has a row for it: written from {row.list}:{row.line}"
            ran = self.measured.get((cell.key, cell.arm, cell.model_id, cell.task))
            if ran and cell not in self.judged.waits and not exclusion(row.cells, {cell.key}):
                return say(NEEDS, "the page: a run of it is on record, and the page shows no number of it; no run is made for it", row, ran)
            listed = [(f, r) for f, rows in week for k, r in rows.items() if without(r.text, "runs", "exclude-on") == without(
                row.text, "runs", "exclude-on")]
            if listed:
                row, made = listed[0][1], ""
        out = exclusion(row.cells, {cell.key})
        if out:
            runs = row._replace(text=without(row.text, "exclude", "exclude-on"), cells=dict(row.cells, exclude="", exclude_on={}))
            if (row.cells.get("exclude_on") or {}).get(cell.key):
                left = say(LEFT, f"excluded on this phone in {row.list}: {out}", runs)
                left.seconds, left.basis, _ = self.lengths.row(cell.key, runs.cells)
                return left
            holds = self.holds_tokens(cell, dev, runs, out)
            cannot = say(CANNOT, f"excluded in {row.list}: {out}" + (f"; {holds[1]}" if holds else ""), row)
            cannot.stale = holds and ("" if holds[0] else slug(holds[1]))
            return cannot
        if len(failed) >= FAILED_NIGHTS:
            night = max(failed)
            return say(CANNOT, f"failed on {len(failed)} nights ({', '.join(sorted(failed))}), not tried again: "
                       f"{failed[night][0]}", row, failed[night][1])
        hold = named(cell, self.holds)
        if hold:
            return say(NEEDS, f"held since {hold[2]}: {hold[1]}", row)
        if listed:
            return say(WEEKLY, f"comes with {listed[0][0]}", row)
        if cell in self.judged.waits:
            why, camp = self.judged.waits[cell]
            return say(NEEDS, f"{why}; the page shows it when it reads records for a cell no list has" if made else why, row, camp)
        if capped:
            return say(NEEDS, "every run fell past the CPU clock line, and no weekly list has it", row)
        if cell.platform != "android":
            return say(NEEDS, "a run by hand: gap runs are made on the Android phones only", row)
        if worded_anew(cell):
            return say(NEEDS, f"{ANEW}: {other_reason(cell)!r} (status {cell.status!r})", row)
        if other_reason(cell):
            return say(CANNOT, f"the page has another reason for it: {other_reason(cell)}", row)
        if self.tasks and cell.task not in self.tasks:
            return say(NEEDS, f"another day: gap runs measure {', '.join(self.tasks)} only ({TASKS_FILE}): "
                       + "; ".join(dict.fromkeys(why for _, why in self.tasks.values())), row)
        builds = self.week_builds(cell.key, dev, cell.arm)
        have = row.cells["opts"].get("engine-build", "")
        if builds and have not in builds:
            # the arm is one runtime at one release: its numbers come from the build the week runs, and the post holds others
            if len(builds) > 1:
                return say(NEEDS, f"one build for the arm: the weekly lists run {', '.join(b or 'pinned' for b in builds)}, the row "
                           f"of {row.list}:{row.line} runs {have or 'the pinned one'}", row)
            words = without(row.text, "engine-build").split()
            at = next((i + 1 for i, w in enumerate(words) if w.startswith("backend=")), 4)
            text = " ".join(words[:at] + ([f"engine-build={builds[0]}"] if builds[0] else []) + words[at:])
            opts = {k: v for k, v in dict(row.cells["opts"], **{"engine-build": builds[0]}).items() if v}
            row = row._replace(text=text, cells=dict(row.cells, opts=opts))
            made = (made or f"no weekly list has it; the row of {row.list}:{row.line}") + (
                f", on the build the week runs ({builds[0] or 'the pinned one'})")
        large = self.too_large(cell.key, dev, row.text)
        why = large or self.missing(cell, dev, row)
        out = say(LEFT if large else NEEDS if why else GAP, why or made or f"no weekly list has it; the row of {row.list}:{row.line}", row)
        out.first_day = max(self.tasks[cell.task][0] if self.tasks else out.first_day, self.judged.pause.get(cell, out.first_day))
        out.beside = self.partners(cell, dev, row) if out.word == GAP else []
        out.seconds, out.basis, _ = self.lengths.row(cell.key, row.cells)
        if out.kind.startswith("hot"):
            out.seconds += HOT_WAIT_S * int(row.cells["opts"].get("runs", "3"))
            out.basis += f", {HOT_WAIT_S // 60} min a launch for the battery to cool"
        return out

    def job_of(self, c):
        """(model, bits) of a row (load_cells): the job it belongs to, one model at one bit width with all its runtimes. The
        bits are the file's own where they were read (read_bits), else what the page, a record or the file's name says."""
        file = page_file(c["opts"].get("file", ""))
        if (c["arm"], c["model_id"], file) not in self.jobs:
            model, bits = self.models.get((c["arm"], c["model_id"], file)) or ("", 0)
            # a repository of several models' files names the model in the file's folder
            names = [n for n in (model, c["model_id"], file.split("/")[0]) if plain(n) in self.names]
            on_record = [q for (_, m, f), q in self.quants.items() if m == c["model_id"] and (f == file or f.endswith("_" + file))]
            self.jobs[c["arm"], c["model_id"], file] = (
                self.names[plain(names[0])] if names else model or c["model_id"].split("/")[-1],
                self.bits_read.get(f"{c['model_id']}/{file}") or bits or bits_of(on_record[-1] if on_record else "")
                or bits_of(f"{c['opts'].get('quant', '')} {file}"))
        return self.jobs[c["arm"], c["model_id"], file]

    def partners(self, cell, dev, row):
        """[Row] the numbers this one is compared with: the rows of the phone's weekly lists (and listed_rows) with the same
        model, bits, task and place, less those whose file is not here. Two numbers can be put in order only when one sitting
        took both, launch by launch in turn, and nothing was measured in turn with a cell that has no number: all of them run
        beside it."""
        out, job = {}, self.job_of(row.cells)
        for rows in [rows_of(f) for f in weekly_lists(dev) if os.path.exists(os.path.join(ROOT, f))] + [self.listed_rows(dev)]:
            for k, r in rows.items():
                if (k != cell_id(cell) and k[3] == cell.task and place(k[0], k[1]) == place(cell.platform, cell.arm) and not r.cells["anchor"]
                        and self.job_of(r.cells) == job and not exclusion(r.cells, {cell.key})
                        and not self.too_large(cell.key, dev, r.text)
                        and not files_missing(self.dj, self.trial(dev, [r.text]), dev)):
                    out.setdefault(k, r)
        return list(out.values())

    def rows(self, items):
        """[Row] of a gap run: its cells job by job, each job with its partners, no row twice."""
        jobs = {}
        for c in items:
            jobs.setdefault(self.job_of(c.row.cells), []).append(c)
        mine = {c.row.text for c in items}
        out = {}
        for cells in jobs.values():
            for r in [c.row for c in cells] + [r for c in cells for r in c.beside if r.text not in mine]:
                out.setdefault(r.text, r)
        return list(out.values())

    def holds_tokens(self, cell, dev, row, reason):
        """(does the file on this computer hold what the row asks for, in words) where an exclusion's reason is a shorter
        file, None where it is another reason, the file is not here or it holds no more than the reason says."""
        said = LENGTH_RE.match(reason)
        if not said:
            return None
        held = [file_tokens(c.local) for c in self.dj.part_copies(self.trial(dev, [row.text]), dev)
                if c.local and c.path.endswith(".litertlm")]
        if len(held) != 1 or not held[0] or held[0] <= int(said[1]):
            return None
        asked = max(int(row.cells["context_tokens"] or 0), sum(int(n) for n in re.findall(r"\d+", cell.task)))
        return asked <= held[0], (f"the file here holds {held[0]} tokens" if asked <= held[0] else
                                  f"the file here holds {held[0]} tokens and the row asks for {asked}")

    def too_large(self, key, dev, text):
        """Why a row's model file is too large for the phone, or "": what the runner asks before it starts a row
        (android/bench/run_cell.py over_limit), asked here of every row of a gap run, whatever ran on the phone before, so that
        no night is planned for it. A phone without a limit gets no gap run."""
        limits = validate_cells.phone_limits()
        if key not in limits:
            return validate_cells.over_limit("", 0, key, limits)
        return next(filter(None, (self.dj.phone_runner().over_limit(c["model_id"], c["runtime"], c["opts"].get("file"), c["opts"].get("revision"),
                                                                    key, c["opts"].get("backend"), repo, night=True)
                                  for c, repo in self.dj.part_rows(self.trial(dev, [text]), dev) if not c["anchor"])), "")

    def missing(self, cell, dev, row):
        """What a gap run of a row lacks, in words, or ""."""
        dj, path = self.dj, self.trial(dev, [row.text])
        lost = files_missing(dj, path, dev)
        if lost:
            return ("a model file on this computer, nothing is downloaded at night: "
                    f"{', '.join(lost)} (by hand: scripts/prefetch_models.py {row.list})")
        # the files no record of this phone names: the largest has to be under the phone's size line
        named_so = (cell.key, cell.model_id, os.path.basename(row.cells["opts"].get("file", "")))   # a model in a folder
        new = [c for c in dj.part_copies(path, dev) if c.local and named_so not in self.ran
               and (cell.key, os.path.basename(c.path)) not in self.ran]
        if new:
            line, big = self.size_line(cell.key), max((os.path.getsize(c.local), os.path.basename(c.path)) for c in new)
            if line is None or big[0] > line:
                return (f"{big[1]} is {big[0] / 1e9:.2f} GB, no record of this phone names it, and "
                        + ("this machine has no size line for the phone (\"phone_size_line\" in ops/local-paths.json)"
                           if line is None else f"the largest file that ran on this phone is {line / 1e9:.2f} GB"))
        if self.phone and dj.android_state(dev.get("serial")) == "device":
            tools = {t: why for t, why in (dj.android_side_builds_missing(dev["serial"], [path], dev=dev).get(path) or {}).items()
                     if why or not os.path.isdir(dj.phone_runner().side_build(t).local)}    # one that is here is sent
            if tools:
                return f"a side build on the phone: {dj.builds_words(tools)} (by hand: android/README.md, 'Side builds')"
        return ""

    def week_builds(self, key, dev, arm):
        """The LiteRT-LM builds (engine-build=, "" the pinned one) the phone's weekly lists run on an arm, by every row of them: a row
        that an exclusion keeps from this phone names none, and hides no other row of its cell."""
        return sorted({c["opts"].get("engine-build", "") for f in weekly_lists(dev) if os.path.exists(os.path.join(ROOT, f))
                       for c in load_cells(os.path.join(ROOT, f)) if c["arm"] == arm and c["runtime"] == "litert-lm"
                       and not (c.get("base_arm") or c["exclude"] or key in c["exclude_on"])})

    @staticmethod
    def size_line(key):
        import compare
        try:
            return compare.size_line(key)
        except ValueError:
            return None

    def trial(self, dev, rows):
        """A list of these rows in a folder of this look: what the job's functions are asked about."""
        self.trials += 1
        path = os.path.join(self.tmp.name, f"trial-{self.trials}.cells")
        return write_list(self.dj, self.schedule, dev, path, rows)


# ---------------------------------------------------------------- a night

def in_turns(rows):
    """Whether a list has two engines for one task at one place of compute: it compares them, launch by launch in turn."""
    engines = collections.defaultdict(set)
    for r in rows:
        engines[r.cells["task"], place(r.cells["platform"], r.cells["arm"])].add(r.cells["runtime"])
    return any(len(e) > 1 for e in engines.values())


def gap_args(args, path, items, book, key, suffix="gap"):
    """The arguments of a gap sitting: a run of one cells file, as a retake is one. A list that compares two engines runs no row
    again after its last round (GATE_RETRY, android/bench/run_campaign.py): the block re-run of one engine alone, minutes later
    on a warm phone, would end the turns."""
    known = {}
    for r in book.rows(items):
        known.update(book.lengths.row(key, r.cells)[2])
    return argparse.Namespace(**dict(
        vars(args), cells=path, suffix=suffix, part=None, part_entry=None, week_left=None, rerun_files={}, skip_tonight=set(),
        profile=False, one_part=True, retake=None, comparison=None,
        gap={"cells": [name_of(c.cell) for c in items], "rows": [c.row.text for c in items], "launches": known,
             "env": {**KINDS[items[0].kind], **({"GATE_RETRY": "0"} if in_turns(book.rows(items)) else {})}}))


def longer_rests(dj, path):
    """The seconds a sitting's launches rest beyond what their own rows ask for: before each the runner takes the longer rest of
    the row and the one that ran before it (run_campaign.rest_before), and no log of another list has them in this order."""
    dj.phone_runner()       # its folder is on the path from then on
    import run_campaign
    anchors, payload, _ = run_campaign.parse_cells(path)
    before, more = run_campaign.own_rest(anchors[-1]) if anchors else 0, 0
    for _, _, _, c in run_campaign.payload_schedule(payload):
        more += run_campaign.rest_before(c, before)[0] - run_campaign.own_rest(c)
        before = run_campaign.own_rest(c)
    return more


def list_seconds(book, key, dev, args, items):
    """(the seconds a gap sitting of these cells takes as the job counts them, its trial list)."""
    path = book.trial(dev, [r.text for r in book.rows(items)])
    gargs = gap_args(args, path, items, book, key)
    gargs.gap["history"] = book.lengths.history.get(key)
    s = book.dj.planned_sitting(book.schedule, key, dev, gargs, {}, send=False)
    wait = sum(HOT_WAIT_S * int(c.row.cells["opts"].get("runs", "3")) for c in items if c.kind.startswith("hot"))
    rests = 0 if "ROUNDS" in KINDS[items[0].kind] else longer_rests(book.dj, path)
    return sum(book.dj.first_need(s, path)) + hold_eta.GATE_RESERVE_S + wait + rests, path


def sittings(book, key, dev, args, cells, left, fits):
    """([[Class]] one list a gap sitting, {cell: why not tonight}): the jobs (Book.job_of: the open cells of one model at one
    bit width, measured together or not at all) in the order of their first cell (gap-first.tsv, then the shortest; one that
    was tried and left no number after all others),
    as many as end in `left` seconds and as `fits(lists, n)` has no word against (every sitting's trial list, the n-th the
    changed one); one sitting a kind (KINDS), and one for each cell that failed once. A job that does not fit leaves its
    time to the next one."""
    out, lists, used, words, jobs = {}, {}, {}, {}, {}
    for c in sorted(cells, key=lambda c: c.order):
        slot = (c.kind, name_of(c.cell) if c.failed else "")
        jobs.setdefault((slot, book.job_of(c.row.cells)), []).append(c)
    for (slot, _), job in jobs.items():
        if slot not in out and len(out) >= SITTINGS_A_NIGHT:
            words.update(dict.fromkeys([c.cell for c in job], "a later night"))
            continue
        items = out.get(slot, []) + job
        need, path = list_seconds(book, key, dev, args, items)
        trial = dict(lists, **{"\0".join(slot): path})
        why = ("no time left tonight" if need + sum(v for k, v in used.items() if k != slot) > left
               else fits(list(trial.values()), list(trial).index("\0".join(slot)), items))
        if why:
            words.update(dict.fromkeys([c.cell for c in job], why))
            continue
        out[slot], lists, used[slot] = items, trial, need
    return list(out.values()), words


def week_look(book, key, dev, args, at, known, skip=()):
    """(the job's arguments for what the week `at` (naive local) falls in still lacks, its runs), or (None, []) when the
    week is done: as the job itself asks (dashboard_job.night_plan)."""
    dj, schedule, when = book.dj, book.schedule, at.astimezone()
    sessions = dj.device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]
    if dj.week_state(schedule, dev, sessions, known["session_cells"], dj.week_start(when), known["session_gate"])[0]:
        return None, []
    largs = argparse.Namespace(**dict(vars(args), cells=None, part=None, one_part=True, gap=None, skip_tonight=set(skip)))
    largs.part_entry = dj.sitting_part(schedule, key, dev, largs, now=when, **known)[0]
    largs.week_left = dj.sitting_left(schedule, key, dev, largs, now=when, **known)
    largs.rerun_files = dj.week_reruns(schedule, key, dev, largs.week_left, at.date().isoformat())
    info = {"window_halves": True} if dev.get("split") else {}
    return largs, dj.payload_plan(schedule, dev, largs, info)


def run_seconds(book, key, dev, largs, parts, need="first_need"):
    """[(the anchor phase's seconds, the run's)] of weekly runs. They do not change while one plan is made. `need`: "pinned_need" for them
    without the lines of a newer release, as the evening step reckons a night (dashboard_job.night_runs)."""
    if any((key, p.cells, need) not in book.took for p in parts):
        info = {"window_halves": True} if dev.get("split") else {}
        s = book.dj.planned_sitting(book.schedule, key, dev, largs, info, send=False)
        book.took.update({(key, p.cells, need): getattr(book.dj, need)(s, p.cells) for p in parts})
    return [book.took[key, p.cells, need] for p in parts]


def one_after_another(book, needs):
    """The seconds of weekly runs made in one night: under one anchor phase, unless the schedule gives the phone back after
    every run (own_firing_part_yield) or another job waits for it, which is not known before."""
    if not needs:
        return 0.0
    each = book.schedule.get("own_firing_part_yield", "waiting") == "always"
    return sum(part for _, part in needs) + sum(anchor for anchor, _ in (needs if each else needs[:1]))


def retakes_left(book, key, dev, args):
    """(the arguments of a sitting of the phone's pending retakes, its list), or (None, "") with none pending."""
    dj = book.dj
    try:
        entries = regression_watch.pending_retakes(dj.LOG_DIR, key, write=False, root=dj.ROOT)
        if not entries:
            return None, ""
        text, _ = regression_watch.retake_cells_text(dj.ROOT, book.schedule["anchors"], dj.PLATFORM_TOKEN[dev["platform"]],
                                                     entries)
    except (regression_watch.Config, OSError, ValueError, KeyError) as e:
        raise Broken(f"the pending retakes cannot be read ({type(e).__name__}: {e})") from None
    path = os.path.join(book.tmp.name, "retakes.cells")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return argparse.Namespace(**dict(vars(args), cells=path, part=None, part_entry=None, week_left=None, rerun_files={},
                                     skip_tonight=set(), profile=False, gap=None)), path


def week_waits(book, key, dev, args, now, deadline, skip):
    """The retake or weekly run that could still start tonight and end before the phone goes back, in words, or "": the
    answer of the job itself (line_room), so a gap run is never in its way. `skip`: the runs this firing made or gave up,
    when no later firing of the night tries them again."""
    dj = book.dj
    rargs, _ = retakes_left(book, key, dev, args)
    largs, _ = week_look(book, key, dev, args, now, book.known, skip)
    for what, a in (("a pending retake", rargs), ("of the week", largs)):
        if a is None:
            continue
        try:
            until, _, _, tag = dj.line_room(book.schedule, key, dev, a, deadline, now)
        except dj.NoSend:
            continue
        if tag is not None and until > now:
            return f"{what if a is rargs else f'{tag} {what}'} can still start until {until:%H:%M}"
    return ""


def spoken_for(book, key, dev, largs, runs, ready, phone=None, shelf=None):
    """{entry of models/: (the weekly run that brings it, GB)}: what this week's runs that are not `ready` tonight still
    bring (`runs`: in the week's order), and the room the runs before that one leave for copies sent early (too_early). A
    copy sent early, for a gap run, takes the room those runs count on (the S26 lost two runs of a simulated week to 2 GB);
    one with room beside them all lies there a few nights early and costs nothing.
    A run that never fits on the phone (no_room) holds nothing back. `phone`: PhoneNow, what is there now; for a night to
    come `shelf` says what will be there (Shelf)."""
    dj, tight = book.dj, no_room(book, key, dev)
    runs = [p for p in runs if p.cells not in tight]
    floor, needed = dj.free_floor_gb(dev) or 0.0, models_on(dj, dev, book.schedule["anchors"]).union(
        *(models_on(dj, dev, p.cells) for p in runs))
    # copies of the week's files that no run left needs go when one needs the room (dashboard_job.evening_spare)
    if shelf is not None:
        there = shelf.there & needed
        left = None if shelf.room is None else shelf.room + floor - shelf.used(there)
    else:
        there, idle = set(), dj.models_of(weekly_lists(dev), dev) - needed
        left = None if phone.free is None else phone.free + sum(gb for n, gb in phone.sizes.items() if dj.of_models(n, idle))
    ready, out = {p.cells for p in ready}, {}
    for p in runs:
        if p.cells not in ready:
            for name in models_on(dj, dev, p.cells) - models_on(dj, dev, book.schedule["anchors"]):
                out.setdefault(name, (p.tag, 0.0 if left is None else left - floor))
        if left is not None:
            left -= dj.part_takes(book.schedule, dev, p, phone)[1] if shelf is None else shelf.used(
                shelf.models(p.cells) - there)
            there |= shelf.models(p.cells) if shelf is not None else set()
    return out


def models_on(dj, dev, cells):
    """The entries of models/ the rows of a list have on this phone (dashboard_job.android_models_of also names those of
    the rows excluded on it)."""
    return {c.prefix for c in dj.part_copies(cells, dev)}


def too_early(held, brings):
    """The words for gap runs whose files `brings` ({entry of models/: GB}, not on the phone yet) take room a run of the
    week counts on, "" when they do not. `held`: spoken_for."""
    early = {m: gb for m, gb in brings.items() if m in held}
    late = [held[m][0] for m in sorted(early) if sum(early.values()) > held[m][1]]
    return f"its files come with {late[0]} of the week" if late else ""


def copy_gb(copy):
    """The GB a model copy takes on the phone at most: a LiteRT-LM file may get a weight cache of its size beside it."""
    return (os.path.getsize(copy.local) / 1e9 if copy.local else 0.0) * (2 if copy.path.endswith(".litertlm") else 1)


def next_step(key, command="plan"):
    """The command to type after a stop, as the end of a ledger line: `plan` shows the same fault with its words."""
    return f"; next: python3 scripts/gap_fill.py {command} --device {key}"


def stays_behind(dj):
    """Why no gap run is made from this checkout, or "": it stayed behind origin/main (dashboard_job.begin_on_main), where the
    week may have a list this one does not know. That list's night is not taken for an open cell."""
    return f"the checkout stayed behind origin/main, where the week may have more lists: {dj.behind()}" if dj.behind() else ""


def open_runs(book, night):
    """The cells a gap run may take in the night of that day."""
    return [c for c in book.classes() if c.word == GAP and c.first_day <= night]


EVENING_LIMIT_S = 300       # the evening step has the phone's lock while it asks for the gap runs, and the night begins after it


@contextlib.contextmanager
def at_most(seconds):
    """TooLong in the main thread once the body has taken `seconds`, and again every 5 s: a first one raised where nothing can
    be raised (a finalizer) is lost."""
    def ring(*_):
        raise TooLong(f"longer than {seconds:g} s")
    before = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, seconds, 5)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before or signal.SIG_DFL)


def evening(dj, schedule, key, dev, args, start, plan, ask, log):
    """evening_runs in at most EVENING_LIMIT_S -> [Part]. Over it the evening is as it was without gap runs, and one ledger line."""
    began = time.strftime("%F %T")
    try:
        with at_most(EVENING_LIMIT_S):
            return evening_runs(dj, schedule, key, dev, args, start, plan, ask, log)
    except (Exception, TooLong) as e:  # noqa: BLE001 — a gap run never costs the week its evening
        no_evening(dj, key, began, e, log)
    return []


def no_evening(dj, key, began, e, log):
    """The log line and the ledger line of an evening whose gap runs could not be chosen."""
    log(f"gap: none tonight: {type(e).__name__}: {e}")
    dj.ledger({"started": began, "ended": time.strftime("%F %T"), "device": key, "campaign": "",
               "verdict": dj.VERDICT_NAME.get(dj.EXIT_CONFIG, str(dj.EXIT_CONFIG)), "exit": dj.EXIT_CONFIG, "minutes": 0.0,
               "reason": f"gap: no file sent this evening: {type(e).__name__}: {dj.one_line(str(e))}{next_step(key)}",
               "attempt": 1})


def evening_runs(dj, schedule, key, dev, args, start, plan, ask, log):
    """The gap sittings expected in the night that begins at `start`, as runs of the job (Part) whose files the evening
    step sends after the week's -> [Part]. `plan`: the runs expected in it, [(Part, seconds)] (dashboard_job.night_runs);
    the hours of a run of the week that cannot start then (its files not there, no room) are free, a pending retake's and
    the repeat's (scripts/repeat_moved.py) are not. `ask(parts)`: evening_next with these runs after the others -> (Send, words).
    Any fault here leaves the evening as it was without gap runs, and one ledger line."""
    began = time.strftime("%F %T")
    try:
        if stays_behind(dj):
            log(f"gap: none tonight: {stays_behind(dj)}")
            return []
        book = Book(dj, schedule, only=key)
        cells, deadline = open_runs(book, start.date()), dj.release_deadline(dev, start)
        if not cells or deadline is None:
            return []
        left = (deadline - start).total_seconds() - sum(seconds for p, seconds, *_ in plan if p.kind in (dj.RETAKE, dj.REPEAT, dj.FIRST))
        largs, runs = week_look(book, key, dev, args, start, book.known)
        ready, held, phone = [], {}, dj.PhoneNow(dev)
        if phone.free is not None:
            week_room(book, key, dev, phone)
        if largs is not None:
            info = {"window_halves": True, "side_build_missing": dj.android_side_builds_missing(
                dev["serial"], [p.cells for p in runs], dev=dev)}
            tonight = {p.cells for p, *_ in plan}
            ready = [p for p in runs if p.cells in tonight and dj.part_state(
                schedule, key, dev, largs, info, p, phone=phone, now=start).word == dj.RUNS]
            left -= one_after_another(book, run_seconds(book, key, dev, largs, ready))
            held = spoken_for(book, key, dev, largs, runs, ready, phone)
        date, parts = start.date().isoformat(), []

        def fits(lists, n, items):
            lacks = phone.lacks(lists[n])
            if lacks is None:
                return "the phone's model files could not be read"
            brings = {c.path: (c.prefix, copy_gb(c)) for f in lists for c, _ in phone.lacks(f) or ()}
            sums = collections.Counter()
            for name, gb in brings.values():
                sums[name] += gb
            early = too_early(held, sums)
            if early:
                return early
            made = [dj.Part(path, 0.0, gap_tag(i + 1), dj.GAP) for i, path in enumerate(lists)]
            send, words = ask(made)
            if send is not None and send.part.cells == lists[n]:
                return ""
            said = words.get(made[n].tag, "")
            return "" if said.startswith("every copy on the phone") and "too little room" not in said else (
                said or "its files wait for another run's")
        chosen, words = sittings(book, key, dev, args, cells, left, fits)
        for items in chosen:
            path, n = new_list(dj, schedule, dev, key, date, [r.text for r in book.rows(items)])
            parts.append(dj.Part(path, 0.0, gap_tag(n), dj.GAP))
            log(f"{parts[-1].tag}: expected after the week's {len(ready)} run{'s' if len(ready) != 1 else ''}: "
                + "; ".join(f"{name_of(c.cell)} (~{hold_eta.fmt_span(c.seconds)})" for c in items))
        for cell, why in words.items():
            log(f"gap: {name_of(cell)}: not tonight: {why}")
        return parts
    except Off as e:
        log(f"gap: none: {e}")
    except Exception as e:  # noqa: BLE001 — a gap run never costs the week its evening
        no_evening(dj, key, began, e, log)
    return []


def tell_anew(book, key, started):
    """One ledger line when the page words the reason of open cells anew: no gap run takes them, and the morning check calls a person."""
    anew = [c for c in book.classes() if c.why.startswith(ANEW)]
    if anew:
        words = f"gap: {len(anew)} open cell{'s' if len(anew) > 1 else ''} not run: {anew[0].why}{next_step(key, 'cells')}"
        book.dj.log(words)
        book.dj.ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": "", "attempt": 1, "minutes": 0.0,
                        "verdict": book.dj.VERDICT_NAME.get(book.dj.EXIT_CONFIG, str(book.dj.EXIT_CONFIG)), "exit": book.dj.EXIT_CONFIG,
                        "reason": book.dj.one_line(words)})


def firing(dj, schedule, largs):
    """The gap sittings of a phone's own firing, after its week (dashboard_job.own_firing). One ledger line a sitting, or
    one that says why there was none. No fault here reaches the firing."""
    key, t0, started = largs.only, time.time(), time.strftime("%F %T")
    code, words, made = dj.EXIT_OK, "", 0
    try:
        page_path(dj)
        code, words, made = fill(dj, schedule, key, schedule["devices"][key], largs)
    except NoPage as e:
        words = f"nothing run: {e}"
    except Off as e:
        dj.log(f"gap: none: {e}")
        return
    except Exception as e:  # noqa: BLE001 — see above
        code, words = dj.EXIT_CONFIG, (f"nothing run: {e}" if isinstance(e, Broken) else
                                       f"stopped: {type(e).__name__}: {e}") + next_step(key)
    dj.log(f"gap: {words}")
    if not made:
        dj.ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": "",
                   "verdict": dj.VERDICT_NAME.get(code, str(code)), "reason": f"gap: {page_day(dj)}{dj.one_line(words)}", "exit": code,
                   "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})


def day_room(book, key, dev, args, now, phone):
    """(the tags of the week's lists expected in the phone's hours by day today, the GB they still write there). A gap run of
    the night before leaves that room free: no evening step comes in between, and by day nothing on the phone is deleted. A
    list whose files are not there cannot run by day, when nothing is sent, and holds no room."""
    dj = book.dj
    try:
        windows = dj.day_windows(book.schedule, key, now)
    except ValueError:      # no list runs by day then; the evening step has said so
        windows = []
    largs, runs = week_look(book, key, dev, args, now, book.known) if windows else (None, [])
    if largs is None:
        return [], 0.0
    runs = [p for p in runs if not any(c.local for c, _ in phone.lacks(p.cells) or ())]
    lists = dj.day_plan([(p, sum(need) + dj.hold_eta.GATE_RESERVE_S) for p, need in zip(
        runs, run_seconds(book, key, dev, largs, runs))], [], windows, later=dj.later_rooms(book.schedule, key, dev, now) if windows else ())
    return [p.tag for p in lists], sum(dj.part_takes(book.schedule, dev, p, phone)[1] for p in lists)


def fill(dj, schedule, key, dev, args):
    """(exit code, words, the sittings made)."""
    now = dj.datetime.datetime.now()
    if dev.get("platform") != "android":
        return dj.EXIT_OK, "nothing run: gap runs are made on the Android phones only", 0
    if stays_behind(dj):
        return dj.EXIT_OK, f"nothing run: {stays_behind(dj)}; the next firing asks again", 0
    late = dj.late_firing(schedule, key, dev, now.astimezone(), key) if getattr(args, "release_by", None) is None else ""
    deadline = dj.release_deadline(dev, getattr(args, "started_at", None) or now, getattr(args, "release_by", None))
    if late or deadline is None:
        return dj.EXIT_OK, f"nothing run: {late or 'the phone has no release_by, so no time is free'}", 0
    if dj.android_state(dev.get("serial")) != "device":
        return dj.EXIT_DEVICE, "nothing run: the phone is not ready; the next firing asks again", 0
    dj.use_adb_server(dev["serial"], key)
    made, tried, words, code = 0, set(), {}, dj.EXIT_OK
    while made < SITTINGS_A_NIGHT:
        book = Book(dj, schedule, only=key)
        if not tried:
            tell_anew(book, key, time.strftime("%F %T"))
        now = dj.datetime.datetime.now()
        nxt = dj.next_firing(dj.slot_times(schedule, key), now.astimezone())
        again = nxt is not None and nxt.replace(tzinfo=None) < deadline
        cells = [c for c in open_runs(book, now.date()) if c.cell not in tried]
        if not cells:
            left = collections.Counter(f"{c.word} from {c.first_day}" if c.word == GAP and c.first_day > now.date() else c.word
                                       for c in book.classes() if c.word != MONTHLY)
            return code, (f"{made} sitting{'s' if made != 1 else ''} made; " if made else "nothing run: ") + (
                "no cell left for a gap run" + (f" (open: {', '.join(f'{n} {w}' for w, n in left.items())})" if left
                                                else "; every cell of the phone has a number or a reason")), made
        waits = week_waits(book, key, dev, args, now, deadline, () if again else getattr(args, "skip_tonight", None) or ())
        if waits:
            return code, f"{made} made; the week first: {waits}", made
        phone = dj.PhoneNow(dev)
        by_day, day_gb = day_room(book, key, dev, args, now, phone)

        def fits(lists, n, items):
            path = lists[n]
            part, info = dj.Part(path, 0.0, "gap", dj.GAP), {"side_build_missing": dj.android_side_builds_missing(
                dev["serial"], [path], dev=dev)}
            st = dj.part_state(schedule, key, dev, gap_args(args, path, items, book, key), info, part, phone=phone,
                               now=now)
            if st.word != dj.RUNS or not by_day or phone.free is None:
                return "" if st.word == dj.RUNS else st.why
            short = dj.part_takes(schedule, dev, part, phone)[1] + day_gb + (dj.free_floor_gb(dev) or 0.0) - phone.free
            return f"{short:.1f} GB too little beside what {', '.join(by_day)} of the week takes by day" if short > 0 else ""
        chosen, words = sittings(book, key, dev, args, cells, (deadline - now).total_seconds(), fits)
        if not chosen:
            return code, (f"{made} made; " if made else "nothing run: ") + "; ".join(
                f"{name_of(c)}: {w}" for c, w in words.items()), made
        tried |= {c.cell for c in chosen[0]}
        code, ran = sit(book, key, dev, args, chosen[0], now)
        made += 1
        if code != dj.EXIT_OK or not ran:
            return code, f"{made} made, the last ended {dj.VERDICT_NAME.get(code, code)}", made
    return code, f"{made} made, as many as one firing makes", made


def sit(book, key, dev, args, items, now):
    """One gap sitting: attempt() of the job on a new list, its ledger line and the post -> (exit code, whether its run was
    made)."""
    dj, schedule, date = book.dj, book.schedule, now.date().isoformat()

    def taken(n):       # a second gap sitting of the day has its own campaign: its anchor runs are not the first one's
        return any(os.path.isdir(os.path.join(dj.ROOT, dj.campaign_rel(
            f"{date}-dashboard-v1-{key}-{gap_tag(n)}{tail}", dev["platform"]))) for tail in ("", "-anchor"))
    # the campaign has the number of its list: by it a run that was cut off is judged by its own rows (gap_rows)
    path, n = new_list(dj, schedule, dev, key, date, [r.text for r in book.rows(items)], taken)
    gargs = gap_args(args, path, items, book, key, suffix=gap_tag(n))
    gargs.campaign_day = date
    t0, started, camp, sitting = time.time(), time.strftime("%F %T"), "", []
    other = dj.device_lock(key)
    if other:
        code, reason = dj.EXIT_BUSY, f"a sitting is running on it (pid {other})"
    else:
        dj.open_log(key)
        dj.log(f"=== gap run: {len(items)} open cell{'s' if len(items) != 1 else ''} of the page over {path}: "
               + "; ".join(name_of(c.cell) for c in items))
        try:
            code, reason, camp, sitting = dj.attempt(schedule, key, dev, 1, gargs)
        except (dj.NoRoom, dj.TooLate) as e:
            code, reason = dj.EXIT_BUSY, str(e)
        except (dj.FloorShort, dj.NotReady) as e:
            code, reason = dj.EXIT_DEVICE, str(e)
        except dj.Busy as e:
            code, reason = dj.EXIT_BUSY, str(e)
        except dj.ConfigError as e:
            code, reason = dj.EXIT_CONFIG, str(e)
    dj.ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": camp or "",
               "verdict": dj.VERDICT_NAME.get(code, str(code)), "exit": code, "attempt": 1,
               "reason": f"gap: {page_day(dj)}{len(items)} cell{'s' if len(items) != 1 else ''} ({'; '.join(name_of(c.cell) for c in items)}"
                         f"): {reason}" + (f"; its last try, without a number it is given up{next_step(key, 'proposals')}"
                                           if any(c.failed for c in items) else ""),
               "minutes": round((time.time() - t0) / 60, 1)})
    dj.log(f"=== gap run done: {dj.VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
    ran = bool(dj.payload_dirs(sitting))
    dj.leave_post(key, dev, gargs, code, sitting)
    dj.after_phone(more=True)       # the last of it after the firing (dashboard_job.own_firing)
    if not other:
        dj._unlock(f".job.lock.{key}")
        dj.open_log("auto")
    return code, ran


# ---------------------------------------------------------------- the plan

# week: [(tag, cells, begin, end)]; gaps: [([Class], begin, end)]; closes: {cells file: [Class] its run closes}
Night = collections.namedtuple("Night", "start deadline week gaps closes")


class Shelf:
    """What of the week's model files a phone holds in the nights to come, for the plan: {entry of models/: GB with its
    caches}. A run brings its files; they stay until the room is needed, then go in the order the evening step takes them
    (dashboard_job.evening_spare). `room`: the GB above the phone's floor with none of them there, None when not known."""

    def __init__(self, book, key, dev, phone, more=()):
        """`more`: cells files that are the week's for some of these nights only."""
        self.book, self.key, self.dj, self.dev, self.sizes, self.of = book, key, book.dj, dev, {}, {}
        self.anchors = book.schedule["anchors"]
        rc = self.dj.phone_runner()
        for f in dict.fromkeys([book.schedule["anchors"], *weekly_lists(dev), *more]):
            files, cached = {}, set()
            for c, repo in self.dj.part_rows(f, dev):
                for copy in rc.cell_copies(c["model_id"], c["runtime"], c["opts"].get("file"), c["opts"].get("revision"), repo):
                    files[copy.path] = copy.prefix, os.path.getsize(copy.local) / 1e9 if copy.local else 0.0
                    if c["runtime"] == "litert-lm" and c["opts"].get("backend") == "cpu":
                        cached.add(copy.path)       # its run writes a weight cache beside the file, at most as big
            foot = list_gb(self.dj, dev, f)
            beside = sum(files[path][1] for path in cached)
            share = min(max(foot - sum(gb for _, gb in files.values()), 0.0) / beside, 1.0) if beside else 0.0
            sums = collections.Counter()
            for path, (m, gb) in files.items():
                sums[m] += gb * (1 + share) if path in cached else gb
            for m, gb in sums.items():
                self.sizes[m] = max(self.sizes.get(m, 0.0), gb)
        self.there = {m for m in self.sizes if phone is not None and any(self.dj.of_models(n, {m}) for n in phone.sizes)}
        self.there |= self.models(book.schedule["anchors"])
        self.room = book.free[key] - (self.dj.free_floor_gb(dev) or 0.0) if key in book.free else None

    def models(self, cells):
        if cells not in self.of:
            self.of[cells] = models_on(self.dj, self.dev, cells)
        return self.of[cells]

    def used(self, names=None):
        return sum(self.sizes.get(m, 0.0) for m in (self.there if names is None else names))

    def short(self, expected, lean=None):
        """The first of the runs `expected` tonight whose files do not fit beside those before it with every other copy gone,
        None when all of them do. One that fits without a newer release's lines goes without them, as the evening step has it
        (dashboard_job.evening_next): `lean`, the cells files of such runs, gets it."""
        lean = set() if lean is None else lean
        for n, p in enumerate(expected if self.room is not None else (), 1):
            tonight, out, more = [q.cells for q in expected[:n]], set(lean), [p.cells]
            while need_gb(self.book, self.key, self.dev, tonight, out) > self.room:
                if not more:
                    return p
                out.add(more.pop(0))
            lean.update(out)
        return None

    def bring(self, expected, left, spare=True):
        """The evening's sends for the runs `expected` tonight, `left`: every run the week still lacks, in its order.
        `spare`: copies of other runs may go for them."""
        keep = self.models_of([p.cells for p in expected]) | self.models(self.anchors)
        self.there |= keep
        order = [self.there - self.models_of([p.cells for p in left])] + [
            self.models(left[i].cells) - self.models_of([p.cells for p in left[:i]]) for i in range(len(left) - 1, -1, -1)]
        for names in order if spare else ():
            for m in sorted(names - keep):
                if self.room is None or self.used() <= self.room:
                    return
                self.there.discard(m)

    def sends(self, cells, left, now):
        """Whether the night itself sends a run its files when it comes to it at `now`: past the no-send window, where they have
        room beside the anchors' and what the runs `left` of the week need of the copies there (dashboard_job.part_state)."""
        if self.dj.no_send_until(now) is not None:
            return False
        keep = self.there & (self.models_of(left) | self.models(self.anchors))
        return self.room is None or self.used(keep | self.models(cells)) <= self.room

    def send_seconds(self, cells):
        """How long the sends of what a run lacks take on a phone with a send limit; 0 on another one, as the job counts it
        (dashboard_job.send_seconds)."""
        rate = self.dj.send_rate(self.key)
        return sum(os.path.getsize(c.local) for c in self.dj.part_copies(cells, self.dev)
                   if c.local and c.prefix not in self.there) / rate if rate else 0.0

    def idle(self, left, lists):
        """The copies there that no run left of the week, no anchor and none of these lists needs: they go for a gap run."""
        return self.there - self.models_of(left) - self.models_of(lists) - self.models(self.anchors)

    def models_of(self, lists):
        return set().union(*(self.models(f) for f in lists)) if lists else set()


ROOM_FILE = "gap-room.json"     # in the job's logs: {phone: [GB free with none of the week's files there, when]}
ROOM_DAYS = 8                   # as long as such a figure counts where the phone is not read


def week_room(book, key, dev, phone):
    """The phone's free GB with every copy of the week's files gone, kept for the plans that read no phone."""
    dj = book.dj
    gb = phone.free + sum(size for n, size in phone.sizes.items() if dj.of_models(n, dj.models_of(weekly_lists(dev), dev)))
    path = os.path.join(dj.LOG_DIR, ROOM_FILE)
    with contextlib.suppress(OSError):
        kept = room_on_record(dj)
        kept[key] = [round(gb, 1), f"{datetime.datetime.now():%F %H:%M}"]
        with open(f"{path}.{os.getpid()}.tmp", "w", encoding="utf-8") as fh:
            json.dump(kept, fh)
        os.replace(f"{path}.{os.getpid()}.tmp", path)
    return gb


def room_on_record(dj):
    """{phone: [GB, when]} of week_room, the ones of the last days."""
    try:
        with open(os.path.join(dj.LOG_DIR, ROOM_FILE), encoding="utf-8") as fh:
            old = datetime.datetime.now() - datetime.timedelta(days=ROOM_DAYS)
            return {k: v for k, v in json.load(fh).items() if datetime.datetime.strptime(v[1], "%Y-%m-%d %H:%M") >= old}
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        return {}


def forecast(book, key, dev, args, classes, now, nights=28, least=0):
    """The coming nights, each with the week as it is then (dashboard_job.schedule_at): forecast_nights. What the records say of the
    engines' caches on the phone (dashboard_job.forms_there reads the whole summary) is read once for all of them. A machine of its
    own measures on its slots' weekdays: it has no nights."""
    if dev["platform"] in book.dj.HOST_RUNNERS:
        return [], []
    standing, forms_there, forms = book.schedule, book.dj.forms_there, {}

    def once(k, d):
        if k not in forms:
            forms[k] = forms_there(k, d)
        return forms[k]
    book.dj.forms_there = once
    try:
        return forecast_nights(book, key, args, classes, now, nights, least)
    finally:
        book.schedule, book.dj.forms_there = standing, forms_there


def forecast_nights(book, key, args, classes, now, nights, least):
    """([Night], [the weekly runs that have no room on the phone]): the coming nights, until no open cell waits for one, at
    least `least`.
    Each is counted as the job makes it: in the evening the runs that fit one after another (night_plan) get their files
    (Shelf), in the night the first run of the week whose files are there and that ends in time starts, then the next; past the
    no-send window one whose files the night has to send does too;
    what is left is the gap runs'. Every run is taken to go well and to take as long as it did before."""
    dj, known = book.dj, dict(book.known, rows=list(book.known["rows"]), session_cells=dict(book.known["session_cells"]),
                              session_gate=dict(book.known["session_gate"]), admitted=dict(book.known.get("admitted") or {}))
    first = dj.next_firing(dj.slot_times(book.schedule, key) or dj.slot_times(book.schedule), now.astimezone())
    standing, weeks = book.schedule, {}     # the week changes at one moment at most: {its cells files: the schedule}
    for n in range(nights):
        then = dj.schedule_at(standing, first.replace(tzinfo=None) + datetime.timedelta(days=n))
        weeks.setdefault(tuple(weekly_lists(then["devices"][key])), then)
    own = set(weekly_lists(standing["devices"][key]))
    book.schedule = next(iter(weeks.values()))
    dev = book.schedule["devices"][key]
    todo, waiting = [c for c in classes if c.word == GAP], [c for c in classes if c.word == WEEKLY]
    phone = None
    if book.phone and dev["platform"] == "android" and dj.android_state(dev.get("serial")) == "device":
        phone = dj.PhoneNow(dev)
        if phone.free is None:
            phone = None
        elif key not in book.free:
            book.free[key] = week_room(book, key, dev, phone)
    if phone is None and key not in book.free and key in (kept := room_on_record(dj)):
        book.free[key] = kept[key][0]
    out, tight = [], set().union(*(no_room(book, key, w["devices"][key]) for w in weeks.values()))
    shelf = Shelf(book, key, dev, phone, [f for lists in weeks for f in lists]) if dev["platform"] == "android" else None
    for n in range(nights):
        if not todo and not waiting and n >= least:
            break
        start = first.replace(tzinfo=None) + datetime.timedelta(days=n)
        book.schedule = weeks[tuple(weekly_lists(dj.schedule_at(standing, start)["devices"][key]))]
        dev = book.schedule["devices"][key]
        deadline, t, week = dj.release_deadline(dev, start), start, []
        rargs, retakes = retakes_left(book, key, dev, args) if n == 0 else (None, "")
        if rargs is not None:
            s = dj.planned_sitting(book.schedule, key, dev, rargs, {}, send=False)
            end = t + datetime.timedelta(seconds=sum(dj.first_need(s, retakes)))
            if end <= deadline:
                week.append(("retakes", "", t, end))
                t = end
        held = {}
        # cells that lists of these days have and no standing list: the week's while they run
        theirs = {k: f for f in weekly_lists(dev) if f not in own for k in rows_of(f)}

        def gap_night(begin, evening):
            """[[Class]] the gap sittings that fit between `begin` and the end of the night; their files are sent in the
            `evening` before, not in the night."""
            def fits(lists, n_, items):
                new = shelf.models_of(lists) - shelf.there
                if new and not evening:
                    return "its files are not on the phone"
                for f in lists:
                    for c in dj.part_copies(f, dev):
                        shelf.sizes.setdefault(c.prefix, copy_gb(c))
                early = too_early(held, {m: shelf.sizes[m] for m in new})
                if early:
                    return early
                held_back = shelf.there - shelf.idle([p.cells for p in left], lists)
                return "no room" if shelf.room is not None and new and shelf.used(held_back | new) > shelf.room else ""
            tonight = [c for c in todo if c.first_day <= start.date() and cell_key(c.row.cells) not in theirs]
            return sittings(book, key, dev, args, tonight, (deadline - begin).total_seconds(), fits)[0] if tonight else []
        # the week's runs left, with their seconds: a device in parts is asked part by part, the others give all at once
        runs, needs, bare = [], {}, {}      # bare: without the lines of a newer release
        while True:
            largs, more = week_look(book, key, dev, args, start, known, needs)
            more = [p for p in more if p.cells not in needs]
            needs.update(zip([p.cells for p in more], run_seconds(book, key, dev, largs, more) if more else ()))
            bare.update(zip([p.cells for p in more], run_seconds(book, key, dev, largs, more, "pinned_need") if more else ()))
            runs += more
            if not more or not dj.device_parts(dev) or dev.get("auto_idle_hours"):
                break
        left, lean = [p for p in runs if p.cells not in tight], set()   # lean: the runs without a newer release's lines tonight
        # Settle the order before the evening chooses which files to send (dashboard_job.night_runs).
        rotating = shelf and any(needs[p.cells] != bare[p.cells] for p in left)
        if rotating:
            roomy = shelf.room is None or shelf.used(shelf.models_of(weekly_lists(dev))) <= shelf.room
            info = {"window_halves": True, "beside_space": (roomy, {}, tight), "beside_here": set(needs)}
            largs.beside_turns = dj.beside_turns_had(book.schedule, key, dev, known)
            s = dj.planned_sitting(book.schedule, key, dev, largs, info, deadline, send=False, start=t)
            order = [st.cells for st in s.stages]
            runs.sort(key=lambda p: order.index(p.cells))
            left.sort(key=lambda p: order.index(p.cells))
        if shelf:
            without, p = set(tight), True
            while p is not None:        # a run without room gives its hours to the next one (dashboard_job.evening_next)
                expected = dj.night_plan([(p, sum(bare[p.cells]) + hold_eta.GATE_RESERVE_S, bare[p.cells][1] + hold_eta.CAP_WAIT_S
                                           + hold_eta.GATE_RESERVE_S)
                                          for p in runs], dev, t, without)      # as the evening step reckons it
                p = shelf.short(expected, lean)
                without |= {p.cells} if p is not None else set()
            end = t + datetime.timedelta(seconds=one_after_another(book, [needs[p.cells] for p in expected]))
            shelf.bring(expected, left)
            # the gap runs' files go the same evening: a run of the week that needs one starts tonight too
            held = {} if not left else spoken_for(book, key, dev, args, left, (), shelf=shelf)
            lists = [list_seconds(book, key, dev, args, items)[1] for items in gap_night(end, True)]
            idle = shelf.idle([p.cells for p in left], lists)
            shelf.there |= shelf.models_of(lists)
            for m in sorted(idle, key=lambda m: -shelf.sizes.get(m, 0.0)):
                if lists and shelf.room is not None and shelf.used() > shelf.room:
                    shelf.there.discard(m)
        releases = {p.cells: set() if p.cells in lean else hold_eta.releases_beside(os.path.join(dj.ROOT, p.cells), key) for p in left}
        if rotating:
            # At night the files actually there decide which lines still have a turn.
            here = {p.cells for p in left if dj.no_send_until(t) is None or shelf.models(p.cells) <= shelf.there}
            info.update(beside_space=(roomy, dict.fromkeys(lean, 0), tight), beside_here=here)
            seconds = (deadline - t).total_seconds() - s.start_length(s.stages[0])
            # Missing files count against later nights in the rotation. The run itself adds its sends below.
            s.send = {st.key: shelf.send_seconds(st.cells) for st in s.stages[1:]}
            dj.rotation_of(book.schedule, key, dev, largs, info, [s], seconds, seconds, deadline, gone=needs.keys() - here)
            order = [st.cells for st in s.stages]
            left.sort(key=lambda p: order.index(p.cells))
        late = set()
        while True:
            p = next((p for p in left if p.cells not in late and (
                not shelf or shelf.models(p.cells) <= shelf.there or shelf.sends(p.cells, [q.cells for q in left], t))), None)
            if p is None:
                break
            if rotating:
                # Like the firing, ask again before each run with the time actually left.
                ran = {f for _, f, _, _ in week if f}
                remains = (deadline - t).total_seconds() if ran else seconds
                dj.rotation_of(book.schedule, key, dev, largs, info, [s], seconds, remains, deadline, ran=ran, gone=needs.keys() - here)
                sends, s.send = s.send, {}
                needs[p.cells] = dj.first_need(s, p.cells)
                s.send = sends
                dropped = info.get("beside_rest", {}).get(p.cells, {})
                releases[p.cells] = {c["opts"]["beside"] for c, _ in dj.part_rows(p.cells, dev)
                                     if c["opts"].get("beside") and dj.beside_guard.build_of(c) not in dropped}
            anchor, need = needs[p.cells]
            follows = any(f for _, f, _, _ in week) and one_after_another(book, [(1.0, 0.0)] * 2) == 1.0
            end = t + datetime.timedelta(seconds=need + (0.0 if follows else anchor) + (shelf.send_seconds(p.cells) if shelf else 0.0))
            # the job counts CAP_WAIT_S more for an Android run that follows another one (hold_eta.py start_length)
            spare = hold_eta.GATE_RESERVE_S if not follows else hold_eta.CAP_WAIT_S if dev["platform"] == "android" else 0
            if end + datetime.timedelta(seconds=spare) > deadline:
                late.add(p.cells)       # the firing goes on to the next one that ends in time
                continue
            week.append((p.tag, p.cells, t, end))
            t = end
            left.remove(p)
            if shelf:
                shelf.there |= shelf.models(p.cells)
        for tag, cells, _, end in week:
            if cells:
                camp = f"results/raw/{start.date()}-forecast-dashboard-v1-{key}-{tag}"
                known["rows"].append({"campaign": camp, "platform": dj.CSV_PLATFORM[dj.PLATFORM_TOKEN[dev["platform"]]],
                                      "device": dev["identifier"], "timestamp": end.astimezone(datetime.timezone.utc)
                                      .strftime("%Y-%m-%dT%H:%M:%SZ")})
                known["session_cells"][camp], known["admitted"][camp] = cells, True
                # the newer releases whose lines it ran have their numbers then: the list goes first for them no more
                known["session_gate"][camp] = {"deferred": [], "carries": [], "missing": [],
                                               "releases": [] if dj.one_version(cells) else sorted(releases[cells])}
        gaps = []
        if shelf:
            held = {} if not left else spoken_for(book, key, dev, args, left, (), shelf=shelf)
            for items in gap_night(t, False):
                need, path = list_seconds(book, key, dev, args, items)
                end = t + datetime.timedelta(seconds=need - hold_eta.GATE_RESERVE_S)
                texts = {r.text for r in book.rows(items)}      # a cell of the week that is measured in turn with one has its number
                also = [c for c in waiting if c.night is None and c.row.text in texts]
                for c in also:
                    c.seconds, c.basis, _ = book.lengths.row(key, c.row.cells)
                gaps.append((items + also, t, end))
                shelf.there |= shelf.models(path)
                t = end
        done = {f for _, f, _, _ in week}
        closes = collections.defaultdict(list)
        for c in waiting + todo:
            f = c.row.list if c.row.list in done else theirs.get(cell_key(c.row.cells))
            if f in done and (c.word == WEEKLY or f not in own):
                closes[f].append(c)
        for c in [c for v in closes.values() for c in v] + [c for items, _, _ in gaps for c in items]:
            c.night = start
        waiting = [c for c in waiting if c.night is None]
        todo = [c for c in todo if c.night is None]
        out.append(Night(start, deadline, week, gaps, closes))
    return out, tight


def no_room(book, key, dev):
    """The cells files of the weekly runs that do not fit on the phone with every other weekly file gone and without a newer
    release's lines (nothing the evening step can do makes them run); set() when the phone is not read."""
    dj = book.dj
    floor, out, lists = dj.free_floor_gb(dev) or 0.0, set(), weekly_lists(dev)
    if dev["platform"] != "android":
        return out
    if key in book.free:
        room = book.free[key]
    elif not book.phone or dj.android_state(dev.get("serial")) != "device":
        return out
    else:
        phone = dj.PhoneNow(dev)
        if phone.free is None:
            return out
        all_of = dj.models_of(lists, dev)
        room = phone.free + sum(gb for n, gb in phone.sizes.items() if dj.of_models(n, all_of))
    return {f for f in lists if room - need_gb(book, key, dev, [f], {f}) < floor}


def need_gb(book, key, dev, lists, lean=()):
    """The free GB above its floor a phone without any of the week's files needs for these weekly runs in one night: their
    files and the anchors', each once, and for each run its caches, or the free space a push needs where that is more; of the
    runs before the last one less what goes when they end, a newer release's (dashboard_job.part_takes, evening_next). `lean`: the
    runs that go without a newer release's lines."""
    files, rest = dict(list_space(book, key, dev, book.schedule["anchors"])[0]), 0.0
    for n, f in enumerate(lists, 1):
        own, foot, goes, beside = list_space(book, key, dev, f)
        if f in lean:
            foot, goes = foot - beside, 0.0
        files.update(own)
        rest += max(foot - sum(own.values()) - (goes if n < len(lists) else 0.0), book.dj.PUSH_HEADROOM_GB)
    return sum(files.values()) + rest


def list_space(book, key, dev, path):
    """({path on the phone: GB} of a list's files, list_gb, the GB of it that leave the phone when its run ends, those that a
    newer release's lines take)."""
    if (key, path) not in book.space:
        dj, gb = book.dj, list_gb(book.dj, dev, path)
        beside, stay = (dj.beside_caches_gb(path, dev, w) if gb else 0.0 for w in ((), dj.builds_that_go(book.schedule, dev, path)))
        files = {c.path: os.path.getsize(c.local) / 1e9 for c in dj.part_copies(path, dev) if c.local}
        book.space[key, path] = files, gb, beside - stay, beside
    return book.space[key, path]


def list_gb(dj, dev, path):
    """The GB the files of a weekly list take on the phone with their caches, as the job holds it against the space
    (dashboard_job.part_takes): the figure of its entry or the size of its files, whichever is smaller."""
    entries = {e["cells"]: e for e in [*(dev.get("split") or []), *(dev.get("extra_cells") or [])]}
    said, files = float((entries.get(path) or {}).get("min_free_gb") or 0), dj.files_footprint(path, dev)
    gb = min(said, files) if said and files and not dj.host_lacks(path, dev)[0] else said or files
    return gb + (dj.beside_caches_gb(path, dev) if gb else 0.0)


def minutes(seconds):
    return f"{seconds / 60:.0f} min"


def print_plan(book, args, now, say=print, least=0):
    """The plan anyone can read; -> {key: [Night]}, at least `least` nights of a phone that has open cells to come."""
    classes, last, out, gap = book.classes(), {}, {}, collections.Counter()
    monthly, classes = [c for c in classes if c.word == MONTHLY], [c for c in classes if c.word != MONTHLY]
    count = collections.Counter(c.word for c in classes)
    say(f"open cells of the page: {len(classes)} ({', '.join(f'{count[w]} {w}' for w in (WEEKLY, GAP, *WORDS))}); "
        + (f"{len(monthly)} more have a list of their own once a month ({sum('owed' in c.why for c in monthly)} still owed this "
           "month, scripts/long_inputs.py); " if monthly else "")
        + f"read {now:%F %H:%M}" + ("" if book.phone else "; the phones are not read: a side build that is missing is not in "
                                    "this plan" + "".join(f"; {k} counted with {gb:g} GB free with none of its weekly files there"
                                                          for k, gb in book.free.items())))
    for key, dev in book.devices.items():
        mine = [c for c in classes if c.cell.key == key]
        if not mine:
            continue
        say(f"\n{dev['display']} ({key}): {len(mine)} open")
        if any(c.word in (WEEKLY, GAP) for c in mine):
            nights, tight = forecast(book, key, dev, args, mine, now, least=least)
            out[key] = nights
            ends = [c.night for c in mine if c.night is not None]
            for i, night in enumerate(nights):
                if not ends or night.start > max(ends):
                    break       # later nights close nothing more
                say(f"  {'tonight, ' if i == 0 else ''}{night.start:%a %F} from {night.start:%H:%M}, back by "
                    f"{night.deadline:%H:%M}" + ("" if night.week or night.gaps else ": nothing"))
                for tag, cells, begin, end in night.week:
                    closes = len(night.closes.get(cells, []))
                    say(f"    {begin:%H:%M}-{end:%H:%M}  week {tag}, {minutes((end - begin).total_seconds())}"
                        + (f": closes {closes} open cell{'s' if closes != 1 else ''}" if closes else ""))
                for items, begin, end in night.gaps:
                    say(f"    {begin:%H:%M}-{end:%H:%M}  gap run, {minutes((end - begin).total_seconds())} with its anchor "
                        f"runs: {len(items)} open cell{'s' if len(items) != 1 else ''}")
                    for c in items:
                        say(f"        {minutes(c.seconds):>7}  {' '.join(name_of(c.cell).split()[1:])}  ({c.basis})"
                            + ("" if c.why.startswith("no weekly list") else f"  [{c.why}]"))
                    beside = book.rows(items)[:]
                    jobs, beside = {book.job_of(r.cells) for r in beside}, [r for r in beside if r.text not in {
                        c.row.text for c in items}]
                    cost = sum(book.lengths.row(key, r.cells)[0] for r in beside)
                    gap["cells"] += len(items)
                    gap["jobs"] += len(jobs)
                    gap["rows"] += len(beside)
                    gap["seconds"] += cost
                    if beside:
                        say(f"        {minutes(cost):>7}  {len(beside)} rows they are compared with, launch by launch in turn: "
                            + "; ".join(" ".join(r.text.split()[1:3]) for r in beside))
            for f in sorted(tight):
                say(f"  no room on the phone for {f}, whatever else goes: not counted in any night")
            never = [c for c in mine if c.word in (WEEKLY, GAP) and c.night is None]
            if never:
                say(f"  in none of the next {len(nights)} nights: " + "; ".join(name_of(c.cell) for c in never))
            if ends:
                last[key] = max(ends)
                say(f"  the last of the {len(ends)} that can run closes on {max(ends):%a %F}")
        for word, head in WORDS.items():
            groups = collections.defaultdict(list)
            for c in mine:
                if c.word == word:
                    groups[c.why, c.evidence].append(c)
            for (why, evidence), items in groups.items():
                cost = sum(c.seconds or 0 for c in items)
                say(f"  {head}, {len(items)}: {why}" + (f" [{evidence}]" if evidence else "")
                    + (f"; {minutes(cost)} a week if it came back" if word == LEFT else ""))
                if len(items) <= 12:
                    for c in items:
                        say(f"        {' '.join(name_of(c.cell).split()[1:])}")
    if gap:
        say(f"\ngap runs: {gap['cells']} cells in {gap['jobs']} jobs (one model at one bit width on one phone in one night); the "
            f"{gap['rows']} rows measured in turn with them add {minutes(gap['seconds'])}")
    if last:
        say(f"\nthe last cell closes on {max(last.values()):%a %F}, if every run goes well; "
            f"{count[NEEDS]} more wait for something first")
    return out


def jobs_of(book, key, dev, rows, **about):
    """The rows of one sitting as jobs: [{"device", "model", "bits", "rows", "minutes", "gb"}], one a model and bit width.
    `minutes`: the rows' own launches and waits, without the sitting's anchor runs; `gb`: the model files."""
    jobs = {}
    for r in rows:
        jobs.setdefault(book.job_of(r.cells), []).append(r)
    return [dict(device=key, **about, model=model, bits=bits, rows=[r.text for r in mine],
                 minutes=round(sum(book.lengths.row(key, r.cells)[0] for r in mine) / 60),
                 gb=round(sum(os.path.getsize(c.local) for r in [book.trial(dev, [r.text for r in mine])]
                              for c in book.dj.part_copies(r, dev) if c.local) / 1e9, 1))
            for (model, bits), mine in jobs.items()]


PLAN_DAYS = 7


def night_plan(book, args, now, days=PLAN_DAYS, nights=None):
    """The jobs of the coming nights as the page reads them, in the form of PLAN_FORM: {"jobs": [jobs_of with "date": the night's
    day, "reason": "weekly", "gap" or "retake", and for a weekly run "list": its cells file]}. The devices with nights of their
    own only: one without a release_by has no nights to plan. `nights`: print_plan's, made with at least as many days."""
    dj, classes, out, nights = book.dj, book.classes(), [], nights or {}
    for key, dev in book.devices.items():
        if not dev.get("release_by") or not dev.get("auto", True):
            continue
        coming = nights.get(key) or forecast(book, key, dev, args, [c for c in classes if c.cell.key == key], now, nights=days, least=days)[0]
        for night in coming[:days]:
            date = night.start.date().isoformat()
            for _, cells, _, _ in night.week:
                if not cells or cells.startswith("matrices/"):
                    path = cells or os.path.join(book.tmp.name, "retakes.cells")
                    rows = [r for r in rows_of(path).values() if not r.cells["anchor"] and not exclusion(r.cells, {key})]
                    out += jobs_of(book, key, dev, rows, date=date, reason="weekly" if cells else "retake",
                                   **({"list": cells} if cells else {}))
            for items, _, _ in night.gaps:
                out += jobs_of(book, key, dev, book.rows(items), date=date, reason="gap")
    return {"jobs": out}


PLAN_FORM = os.path.join(ROOT, "schema", "night-plan.v1.json")
TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float)}


def off_form(value, form, where="the plan"):
    """[what is not as `form` says], by the words of JSON Schema that PLAN_FORM uses; any other word in it is a KeyError."""
    checks = {"type": lambda v, t: isinstance(v, TYPES[t]) and not isinstance(v, bool), "enum": lambda v, some: v in some,
              "pattern": lambda v, p: bool(re.search(p, v)), "minItems": lambda v, n: len(v) >= n,
              "minimum": lambda v, n: v >= n, "required": lambda v, names: set(names) <= set(v),
              "additionalProperties": lambda v, _: set(v) <= set(form["properties"])}
    for word, want in form.items():
        if word not in ("$schema", "$id", "title", "description", "examples", "properties", "items") and not checks[word](value, want):
            return [f"{where}: {word} {want}: {str(value)[:120]}"]
    inner = ([(value[k], f, f"{where}, {k}") for k, f in form.get("properties", {}).items() if k in value]
             + [(v, form["items"], f"{where}, {n}") for n, v in enumerate(value if "items" in form else ())])
    return [said for v, f, w in inner for said in off_form(v, f, w)]


# cell_index: the cell's place in the cells.json that was read, counted from 0; another build of the page may count otherwise,
# `cell` is its name in every build
PLAN_TSV = ["cell_index", "device", "night", "minutes", "row", "run", "minutes_from", "cell"]


def plan_lines(book, nights):
    """The page's plan: a line for each open cell that has a night, in the order they are run, then without a night the
    cells excluded on their phone alone (the minutes: what each would cost a week) and the ones no test here measures. `nights`:
    print_plan's. The minutes are the row's own launches and waits, without the sitting's anchor runs."""
    out = ["\t".join(PLAN_TSV)]
    for key, dev in book.devices.items():
        for night in nights.get(key, []):
            for tag, cells, _, _ in night.week:
                for c in night.closes.get(cells, []):
                    seconds, basis, _ = book.lengths.row(key, c.row.cells)
                    out.append((c, f"week {tag}", seconds, basis))
            for n, (items, _, _) in enumerate(night.gaps, 1):
                out += [(c, gap_tag(n), c.seconds, c.basis) for c in items]
            out = [ln if isinstance(ln, str) else "\t".join((
                str(ln[0].cell.index), dev["display"], night.start.date().isoformat(), f"{ln[2] / 60:.0f}",
                ln[0].row.text, ln[1], ln[3], name_of(ln[0].cell))) for ln in out]
    for word in (LEFT, NO_TEST):
        out += ["\t".join((str(c.cell.index), book.devices[c.cell.key]["display"], "",
                           f"{c.seconds / 60:.0f}" if c.seconds else "", c.row.text if c.row else "", WORDS[word].split(",")[0],
                           c.basis or c.why, name_of(c.cell))) for c in book.classes() if c.word == word]
    return out


def write_whole(path, text):
    """The file as a whole or not at all: whoever reads it never finds half of it."""
    with open(f"{path}.{os.getpid()}.tmp", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(f"{path}.{os.getpid()}.tmp", path)


def jobs_text(jobs):
    """night_plan's jobs as the page reads them; Broken when they are not of PLAN_FORM."""
    with open(PLAN_FORM, encoding="utf-8") as fh:
        wrong = off_form(jobs, json.load(fh))
    if wrong:
        raise Broken(f"not the form of {os.path.relpath(PLAN_FORM, ROOT)}, which the page reads: {wrong[0]}")
    return json.dumps(jobs, indent=1) + "\n"


DAILY_FILES = "night-plan.json", "open-cells.tsv", "night-plan.txt"     # in the job's logs: night_plan, plan_lines, print_plan
DAILY_LOCK = ".night-plan.lock"
DAILY_WORK_S, DAILY_WAIT_S = 1800, 36000            # what the plan may take of a processor's time; how long it waits for its turn


def own_group():
    """In a new process: a process group of its own, and SIGHUP as it is by default; a start with nohup leaves it ignored."""
    os.setpgrp()
    signal.signal(signal.SIGHUP, signal.SIG_DFL)


def daily(dj, command=()):
    """DAILY_FILES made new, once a day after the morning check (scripts/night_report_guard.py) -> (exit code, words; "" where this
    machine makes no gap runs). The plan takes minutes of one processor, so it is a process of its own that begins when no timing
    run uses this computer and stands still while one does. A plan that failed or took too long leaves the files of the day before.
    One at a time: a morning check that somebody starts by hand comes here too."""
    try:
        page_path(dj)
    except Off:
        return 0, ""
    files = [os.path.join(dj.LOG_DIR, n) for n in DAILY_FILES]
    text = files[2] + ".new"      # one name: what a killed one left goes with the next
    timing, p, still, worked, end = adb_throttle.TimingRun(dj.timing_run_file()), None, False, 0.0, time.monotonic() + DAILY_WAIT_S
    with open(os.path.join(dj.LOG_DIR, DAILY_LOCK), "a") as turn, tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as said:
        try:
            fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0, "not made: another start is making it"
        try:
            while timing.on() and time.monotonic() < end:
                time.sleep(timing.POLL_S)
            if timing.on():
                return 1, f"not made: a timing run used this computer for {DAILY_WAIT_S / 3600:g} hours"
            # in a process group of its own the system ends it, by SIGHUP, when this process is killed while the plan stands still
            with open(text, "w", encoding="utf-8") as out:
                p = subprocess.Popen([*(command or (sys.executable, os.path.abspath(__file__), "plan", "--no-phone")),
                                      "--json", files[0], "--tsv", files[1]], stdin=subprocess.DEVNULL, stdout=out, stderr=said,
                                     preexec_fn=own_group, pass_fds=(turn.fileno(),))      # the turn lasts as long as the plan, also without us
            while p.poll() is None:
                if timing.on() != still:
                    still = not still
                    p.send_signal(signal.SIGSTOP if still else signal.SIGCONT)
                if worked >= DAILY_WORK_S or time.monotonic() >= end:
                    return 1, f"not made: not over after {worked:.0f} s of work" + (", and a timing run uses this computer" if still else "")
                time.sleep(timing.POLL_S)
                worked += 0 if still else timing.POLL_S
        finally:
            if p is not None and p.poll() is None:
                p.kill()        # also one that stands still
                p.wait()
            if p is not None and p.returncode == 0:
                os.replace(text, files[2])
            elif os.path.exists(text):
                os.remove(text)
        if p.returncode:
            said.seek(0)
            return 1, f"not made: exit {p.returncode}: {dj.one_line((said.read().strip() or 'it said nothing').splitlines()[-1], 300)}"
    return 0, f"made in {worked:.0f} s"


TSV = ["cell_index", "name", "class", "list", "line", "minutes", "basis", "failed_nights", "why", "evidence", "row"]


def print_cells(book, say=print):
    say("\t".join(TSV))
    for c in book.classes():
        say("\t".join(str(x).replace("\t", " ") for x in (
            c.cell.index, name_of(c.cell), c.word, c.row.list if c.row else "", c.row.line if c.row else "",
            f"{c.seconds / 60:.0f}" if c.seconds else "", c.basis, ",".join(sorted(c.failed)), c.why, c.evidence,
            c.row.text if c.row else "")))


def slug(text):
    """A reason as an exclude= value: one token."""
    return "-".join(re.findall(r"[a-z0-9.]+", text.lower()))[:90].strip("-.")


def proposals(book):
    """([(Class, reason)] of the exclusions the records call for, the diff). A cell is proposed when its records say it does not run
    and no exclusion says so yet, and when an exclusion says less than its model file holds (the reason then is "": it goes,
    or what the file says now); every file of matrices/ the page or the phone's week reads that has the very same row gets
    the same change (the lists are held to each other row for row)."""
    found = [(c, slug(c.why.split(": ", 1)[1]) if c.stale is None else c.stale) for c in book.classes()
             if c.stale is not None or c.word == CANNOT and c.evidence and c.row is not None]
    change = collections.defaultdict(dict)
    for c, reason in found:
        key, android = c.cell.key, c.cell.platform == "android"
        files = [f"matrices/{f}" for f in book.files] + weekly_lists(book.devices[key]) + (task_lists() if android else [])
        for f in dict.fromkeys(files):
            if not os.path.exists(os.path.join(ROOT, f)):
                continue
            row = rows_of(f).get(cell_id(c.cell))
            if row is None or bool(exclusion(row.cells, {key})) != (c.stale is not None):
                continue
            if c.stale is not None:
                change[f][row.line] = [f"={reason}"]    # in place of the exclusion there
                continue
            # an Android row serves several phones: the exclusion names the one that failed
            change[f].setdefault(row.line, []).append(f"{key}:{reason}" if android else reason)
    out = []
    for f, lines in sorted(change.items()):
        with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
            old = fh.read().splitlines(keepends=True)
        new = list(old)
        for n, values in lines.items():
            row, sep, note = new[n - 1].rstrip("\n").partition("#")
            if values[0].startswith("="):
                new[n - 1] = re.sub(r"\s+exclude=\S+", f" exclude{values[0]}" if values[0] != "=" else "", new[n - 1])
                continue
            opt = "exclude-on=" if ":" in values[0] else "exclude="
            if opt in row:
                continue    # another phone is out for its own reason: the two are not joined here
            new[n - 1] = f"{row.rstrip()} {opt}{values[0]}" + (f"  {sep}{note}" if sep else "") + "\n"
        out += difflib.unified_diff(old, new, f"a/{f}", f"b/{f}")
    return found, "".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("plan", "cells", "nights", "proposals", "daily"),
                    help="daily: the plan into this machine's logs, as the morning check starts it once a day")
    ap.add_argument("--device", metavar="KEY", help="one phone of schedule.json")
    ap.add_argument("--tsv", metavar="FILE", help="plan: write the page's plan there too (one line a cell with a night)")
    ap.add_argument("--json", metavar="FILE", help="nights: write them there (default: print them); plan: write the coming "
                                                    "nights there too, as nights does")
    ap.add_argument("--no-phone", action="store_true", help="read no phone: a side build is taken to be there, the room is "
                                                            "the last the job read (or --free)")
    ap.add_argument("--free", metavar="KEY=GB", action="append", default=[],
                    help="with --no-phone: a phone's free space, with the week's own model files not counted as there")
    ap.add_argument("--data", metavar="CHECKOUT", help="read the records and the job's logs of this checkout (default: this "
                                                       "one); the lists and the schedule stay this one's")
    args = ap.parse_args(argv)
    import dashboard_job as dj
    import device_ids
    if args.what == "daily":
        os.nice(19)
        code, words = daily(dj)
        if words:
            print(f"{time.strftime('%F %T')} the plan of the coming nights: {words}", flush=True)
        return code
    with open(dj.SCHEDULE, encoding="utf-8") as fh:
        schedule = json.load(fh)
    device_ids.merge(schedule["devices"])
    dj.register_devices(schedule)
    if args.device and args.device not in schedule["devices"]:
        ap.error(f"--device {args.device}: no device key of the schedule")
    dj.SEND_LIMIT, dj.NO_SEND = dj.check_send_limit(schedule.get("pc_send_limit")), dj.check_no_send(schedule["no_send_window"])
    if args.data:
        data = os.path.abspath(os.path.expanduser(args.data))
        dj.LOG_DIR, dj.LOCAL_PATHS = os.path.join(data, "logs", "dashboard-job"), os.path.join(data, "ops", "local-paths.json")
    else:
        data = dj.ROOT
    try:
        free = {k: float(gb) for k, _, gb in (x.partition("=") for x in args.free)}
        book = Book(dj, schedule, data=data, phone=not args.no_phone, only=args.device, free=free)
        if args.what == "cells":
            print_cells(book)
        elif args.what == "proposals":
            found, diff = proposals(book)
            for c, reason in found:
                print(f"# {name_of(c.cell)}: {reason} [{c.evidence}]")
            print(diff, end="")
        elif args.what == "nights":
            text = jobs_text(night_plan(book, argparse.Namespace(only=None, release_by=None), datetime.datetime.now()))
            if args.json:
                write_whole(args.json, text)
            else:
                print(text, end="")
        else:
            how = argparse.Namespace(only=None, release_by=None), datetime.datetime.now()
            nights = print_plan(book, *how, least=PLAN_DAYS if args.json else 0)
            tsv = "\n".join(plan_lines(book, nights)) + "\n" if args.tsv else ""
            if args.json:       # both or none
                write_whole(args.json, jobs_text(night_plan(book, *how, nights=nights)))
            if tsv:
                write_whole(args.tsv, tsv)
    except (Off, Broken) as e:
        print(f"gap_fill: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

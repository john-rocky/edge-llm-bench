#!/usr/bin/env python3
"""night_report — every morning: did the night do its work, and does a person have to act?

  python3 scripts/night_report.py                 # the report of now, its file, and a call-out when a person is needed
  python3 scripts/night_report.py --print-only    # the same report; nothing is written, nobody is called
  python3 scripts/night_report.py --if-missed     # nothing when the last whole report is younger than 26 h, else the report

It knows what should have happened (ops/dashboard-v1/schedule.json: slots, own firings, weekday slots; launchd: is each
agent loaded) and looks at what did (logs/dashboard-job: ledger.tsv, <date>-auto.log, the devices' own logs,
autopilot-ledger.tsv; results/raw/*/SESSION.json; git). One verdict per device:

  done       every run of the week has an admitted session
  to come    the runs left fit into the nights left; each with the night it is expected
  behind     they do not, because nights were lost: the runs that will be missing, and what took the nights
  stopped    it does not go on by itself: the exact step for a person

How a night that failed is told from one that is still to come: the rest of the week is run forward with the job's own
planning (night_runs: the same order, lengths and release_by), once from what is done now and once from
Monday 00:00 with nothing done. What the second run leaves out never had room in the week: that is the plan's shortage,
said once as such ("plan"), no failure. What only the first run leaves out was lost by a night, and that is seen on the
first morning on which the week can no longer be made whole. A lost night the week still has room for stands in the
report and calls nobody.

A person is called (the command of key "morning_call" in ops/local-paths.json gets the text on its standard input; no
key: it is printed) only for a finding that does not heal by itself. The same finding is called once; again when what it
says changes, or after QUIET_DAYS. It leaves by itself when its cause is gone. "morning_logs" there names other programs
whose lines stand in the sheet and whose silence is a finding (other_programs). The whole report of every day is
logs/dashboard-job/morning/<date>.md.

The check reads only. It takes no hold and no lock, starts nothing on a phone that somebody holds, gives every probe PROBE_S
(adb ADB_S), all of them LOOK_S and itself BUDGET_S; what did not answer is one line of the sheet. Its own failure: exit 1, a line in morning/FAILED and no
new morning/last.json, which `--if-missed` (the shared firing's last step) reads, and a person is called about it the same
morning, once.

--at "YYYY-MM-DD HH:MM" with --probes FILE runs it as of another time (a rehearsal): FILE is a JSON object with what
only the live machine can say, see Probes.
"""
import argparse
import builtins
import collections
import csv
import datetime
import functools
import glob
import hashlib
import importlib
import io
import itertools
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import beside_guard  # noqa: E402
import dashboard_job as job  # noqa: E402
import dashboard_post  # noqa: E402
import hold_eta  # noqa: E402
from render_dashboard import withdrawn_words  # noqa: E402
from bench_common import left_out_here  # noqa: E402


BROKEN = {}


def optional(name):
    """A module of this folder that a checkout may not have yet, or None. One that is there and does not load stands in BROKEN."""
    try:
        return importlib.import_module(name)
    except Exception as e:      # noqa: BLE001 - whatever is wrong in it, the night is still told
        if getattr(e, "name", None) != name:
            BROKEN[name] = f"{type(e).__name__}: {job.one_line(e, 200)}"
        return None


gap_fill, held_rows, release_road, switches, plist_maker, check_fastest_forms = (
    optional(n) for n in ("gap_fill", "held_rows", "release_road", "switches", "dashboard_plists", "check_fastest_forms"))
release_watch, check_again = optional("release_watch"), optional("check_again")
changed, count_moves = optional("changed"), optional("count_moves")

MORNING = os.path.join(job.LOG_DIR, "morning")
UNREAD = {}         # what the check wanted to read and could not, and why: {file, or the name of the source: words}. One finding each
RECORDS = "results/summary/device-runs.csv"
PUSHES = "repos/{owner}/{repo}/actions/workflows/data-pipeline.yml/runs?branch=main&event=push&per_page=100"
UNREAD_MOST = 5     # more than that, and the last finding names all the rest


def lenient(path, mode="r", *rest, **more):
    """open(), and in a text one byte that belongs to no letter is one odd sign: it does not take the whole sheet with it."""
    return io.open(path, mode, *rest, **(more if "b" in mode else {"errors": "replace", **more}))


for _m in list(sys.modules.values()):       # every reader of this process, also those of the job's own modules
    if os.path.dirname(os.path.abspath(getattr(_m, "__file__", None) or os.sep)) == os.path.join(ROOT, "scripts"):
        _m.open = lenient


def unread(path, why):
    """Notes a file that is there and says nothing. What stands in MORNING is this check's own, and it writes that anew."""
    if not path.startswith(MORNING + os.sep):
        UNREAD.setdefault(os.path.relpath(path, ROOT) if path.startswith(ROOT + os.sep) else path, why)


def read_json(path, default):
    """What the file holds, or `default` when it is not there, cannot be read or holds something else than `default` is (None: anything goes)."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        value = json.loads(text)
    except (FileNotFoundError, NotADirectoryError):
        return default
    except OSError as e:
        unread(path, e.strerror or str(e))
        return default
    except ValueError as e:
        unread(path, job.one_line(e, 160) if text.strip() else "it is empty")
        return default
    if default is None or isinstance(value, type(default)):
        return value
    unread(path, f"it holds {json.dumps(value)[:20]}, not {'a list' if isinstance(default, list) else 'an object {…}'}")
    return default


def read_lines(path):
    try:
        return job.read_lines(path)
    except OSError as e:
        unread(path, e.strerror or str(e))
        return []


def each(name, f, *args, other=None):
    """f(*args), or `other` when it breaks: one source, or one entry a person typed, that cannot be read costs its own lines, not the sheet."""
    try:
        return f(*args)
    except Overrun:
        raise
    except Exception as e:      # noqa: BLE001 - whatever is wrong with it, the night is still told
        UNREAD.setdefault(name, f"no {e} in it" if isinstance(e, KeyError) else f"{type(e).__name__}: {job.one_line(e, 200)}")
        return other


def local_keys():
    """Lets the job read this computer's keys, or, while ops/local-paths.json cannot be read or is gone, the copy the last whole report kept of it:
    the way a person is called stands in that file, and so do the phones and timers that are off on purpose."""
    kept, job.LOCAL_PATHS = os.path.join(MORNING, "local-paths.json"), os.path.join(ROOT, "ops", "local-paths.json")
    keys, old = read_json(job.LOCAL_PATHS, {}), read_json(kept, {})
    if not old or keys and (isinstance(keys.get("morning_call"), str) or not old.get("morning_call")):
        return
    UNREAD.setdefault("ops/local-paths.json", "it is gone" if not os.path.exists(job.LOCAL_PATHS) else "it holds no key" if not keys else
                      'it lost "morning_call", the way a person is called ("morning_call": "" when that is meant)')
    job.LOCAL_PATHS = kept


POST_LEDGER = os.path.join(job.LOG_DIR, "autopilot-ledger.tsv")
PIN_FILES = ("environment.lock.json", "ops/beside-pins.json", "android/engine-pins.json")
RELEASES = ("google-ai-edge/LiteRT-LM", "ml-explore/mlx-swift", "ml-explore/mlx-swift-lm", "pytorch/executorch")
DAILY = {"llama.cpp": "ggml-org/llama.cpp"}      # builds every day beside its named releases: how old our pin is counts, not each release
PIN_OLD_DAYS, APART_DAYS, WORD_DAYS, HAND_DAYS = 21, 7, 3, 10      # a pin of DAILY; one engine at two versions; a word given and no pin that names it; a release taken up and no request
HELD, CROWDED, NO_FIRING = "held by other work", "no turn, the firing before was still at work", "no firing"
NO_LINE = "the firing ended without a line"
SHORT = "the night ended before all that was planned"
# a phone's own firing asks once more after its last run, and ends with this line: no time before the phone is given back, or no run that can start
CLOSES = re.compile(r"(retake: )?(line: no room left|no part left to run now)\b")
TOO_LATE = "no run left fits before the phone is given back"
NOT_SENT = "not sent out"
NEVER_BEGAN = "busy: another post holds"     # the note of a post (scripts/dashboard_post.py) that waited for the lock in vain: it read and committed nothing
SIGNED_OUT = re.compile(r"gh auth login|HTTP 401|Bad credentials")
STANDING_DAYS = 3       # so many mornings after its first one a finding that a person was called for counts as taken up by nobody
MAIL_ONCE = ("release", "request")
WATCH_RUNS = "repos/{owner}/{repo}/actions/workflows/still-measuring.yml/runs?per_page=100"     # gh puts in the repository of this checkout
STANDS = ("iphone-app", "date", "hand", "held", "newer", "pin", "plan", "word", *MAIL_ONCE)
PUSH_CHECK = "the pre-push check stops it: "
NO_START = "job does not start with it"      # its words, and its post's, for a checkout on a commit it refuses
MARKED = re.compile(r"marked, not held: ([^;]*)")     # a post's words for what the session check says of a sitting it does not hold for it
# what went wrong with a count of right answers, in the words of scripts/linux_week.py: a person should look at it
UNCOUNTED = re.compile(r"-answers (failed\b|\w+ without a manifest)|\S failed \(\w+\)|could not (read|stop) \S+-answers\b| stayed on the host \(|"
                       r"could not (start the count|bring home the counts|send the files for counting|remove the old count folders)\b")
DIED = re.compile(r"\((exit|signal) -?\d+\): ([^;]*)")      # the line `./bench` writes for a job that ended without one of its own
STAYED = "stayed behind origin/main"      # the job's words when it could not begin on the newest commit
SWITCH_CMD = """test -e {path} || echo '{{"push_bench": true, "push_page": true, "publish": true}}' > {path}"""
HISTORY = hold_eta.history
# what a person reads first: nothing leaves this computer; the next night is lost too; what was measured waits; the rest
URGENT = (("switch",), ("self", "input", "drops", "agent", "firing", "start", "crash", "phone", "nothing", "sign", "person", "config", "hold", "space", "evening", "checkout", "room", "build", "part"),
          ("unposted",))
AGAIN = "its last lines name the place; the next firing starts by itself, and breaks again as long as the cause is there"
QUIET_DAYS = 7          # the same finding is called again after this long
CALL_AGAIN = {"release": 14, "pin": 14, "plan": 28, "date": 365, "nofile": 365}      # days, by the word before the first ":" of the id: a fact that stands and gets no worse
CLOUD = "com.edge-llm-bench.cloud-week"     # the launchd agent of `./bench cloud-week --install-schedule`
RUNS_FROM = ("scripts", "matrices", "ops")       # what a firing reads of its checkout: the job, the lists, the schedule
# keys of ops/local-paths.json whose absence switches something off, and what: the job says none of it
KEYS = {"morning_call": "a call reaches nobody", "mac_timing_lock": "nothing waits for a timing run on this computer",
        "coreai_bundles": "the rows with a Core AI bundle stay out"}
CLOUD_SILENT_H = 3      # a run on rented phones says something at every job
CLOUD_END = "cloud-week: "      # its last line begins with this, whatever happened
CLOUD_LOOK = "No answer from this look"      # so begins the line of a text for the setting tell when a first look at a release was paid for nothing
CLOUD_GOOD = re.compile(r"(run \w+ (is|goes on|was cut off|stopped)|run \w+:|another start|nothing (due|to do|runs))")
week_news = optional("week_news")     # the same week as its bucket has it
beside_job = optional("standing")      # the programs beside the job, and what ends on a day
LOSS_STEPS = (1, 2, 4, 6)      # a phone's lost runs of a week are told at the first, and again when they have grown to these
RETURN_DAYS = 2         # a finding that was gone for less than this and comes back unchanged is the same one
SAME_CAUSE = 3          # the first try and its two retries: after that a person looks (the job retries by itself until then)
LATE_START_MIN = 10     # a firing that starts later than this after its time was late
LOOKBACK_DAYS = 14      # how old a session that never reached main may be and still be named
POST_WAIT_H = 1.5       # a sitting's post is over by then,
POST_LONGEST_H = 6      # and while the firing that measured it still lives (posts wait for each other), by then
UNREAD_DAYS = 2         # origin/main, or the releases, could not be read this many days before and since: a person
LENT_DAYS = 14          # a phone that stands in phones_lent for longer is named in the sheet: a forgotten entry keeps it silent
PUSH_OFF_H = 6          # what a push that is switched off on purpose may hold back before a person is called
PAGE_LAG_H = 24         # the page may be this much older than the newest weekly records on main
PAGE_JOB_H = 4          # the page's own job runs every ten minutes: silent or stuck for longer is a person's
PAGE_OFF_DAYS = 3       # and switched off for so many days it was forgotten
PAGE_JOB = "com.edge-llm-bench.page-job"     # its launchd agent
HOLD_PAST_H = 2         # the job's own hold this long after the device's release_by
RELEASE_H = 24          # a new release is somebody's by then
MAC_FREE_GB = 10.0      # one night's records, the post's two trees and one page build
DIRECTION_DAYS = 30     # changed.leans reads 14 nights of them
MISSED_H = 26           # --if-missed: a report younger than this was not missed
PROBE_S = 8             # a question to the machine, at most
ADB_S = 5               # one to an adb server or a phone
LOOK_S = 50             # all of them together: the rest of BUDGET_S is for the sheet and the call
BUDGET_S = 300          # over it there is no sheet, so it is far above what one takes; night_report_guard.LIMIT_S is longer
SLOW_S = 60             # a sheet that takes longer says so, and where it was then
# words of a device's own log that say more than the ledger's reason: (pattern, words, the step). The job's note about a
# full container quotes the first one in every iPhone sitting, so a quoted one does not count
SIGNS = (
    (re.compile(r"(?<!')No space left on device"), "no space left on the device",
     "free space on it: delete model copies no weekly list names"),
    (re.compile(r"device unauthorized|Developer Mode is not enabled|not paired"),
     "the phone does not trust this computer", "unlock the phone and accept this computer"),
    (re.compile(r"phone is locked"), "the phone is locked", "unlock it, and Auto-Lock: Never in its display settings; until then every night is lost"),
    (re.compile(r"is not installed on the phone"), "the bench's app is not on the phone", "install it again; until then every night is lost"),
)
# the job's words for a phone it did not find
AWAY = re.compile(r"not visible to adb|adb state|not available to devicectl|lockState query failed")
# why a part broke off: (what stands in the job's log of its time or in its own runs' logs, how often at least, the words)
WENT, FULL, COMPUTER_FULL, WARM = ("the phone went away", "no space left on the phone", "no space left on this computer",
                                   "the phone held its clock down (too warm) and the job waited for it")
BROKE = ((re.compile(r"(?:adb|error): (?:error: )?device (?:'[^']*' not found|offline)|(?:adb|error): no devices|device lost mid-session"), 1, WENT),
         (re.compile(r"\[Errno 28\]"), 1, COMPUTER_FULL), (re.compile(r"(?<!')No space left on device"), 1, FULL),
         (re.compile(r"cpu cap gate: .*waiting"), 20, WARM))
NO_NET = re.compile(r"could not resolve host|network is unreachable|no route to host|(?:failed|couldn't) to? ?connect|(?:connection|operation) (?:timed out|refused|reset)", re.I)
WAITED = re.compile(r"\bwaited [^;]*\bbehind \S|has the phone")       # what the job's line for a phone says that others had all night
# what became of a newer release measured beside the pinned one, in the reason of a sitting (scripts/beside_guard.py)
ROW_NAMED = re.compile(r"(?:(?<=\s)|^)([\w.-]+) ([\w.-]+(?:/[\w.-]+)+)(?=[\s:,;)]|$)")       # "<engine> <model>" in a finding of the session check
NO_MODEL = re.compile(r"^(?:results|logs|ops|scripts|android|ios|matrices|ddp|app-path[\w-]*)/|\.(?:json|csv|tsv|txt|log|cells|md)$")
BY_ENGINE = {"failures", "text-fail", "flagged"}        # rules under which two engines have nothing in common
NEWER = re.compile(r"(?:^|; )beside (\S+): (\d+) of (\d+) lines, ([^;]*)")
NEWER_OFF = re.compile(r", left out (?:from now on|since (\d{4}-\d\d-\d\d))")
NEWER_TRIES = 3         # so many nights of the last seven it broke off, and the job has not taken it off for good: a person
NEWER_TIME = re.compile(r"the (\d+) minutes a night has for newer releases were used up(?: \((\d+) by this one\))?")
NOT_BUILT = re.compile(r"rows left out tonight, the others run \((.*)\): side build not on the phone and not to be had here: (.*)")
LATER = re.compile(r"(?:release_by \d\d:\d\d: not started, left for a later firing this week|one part per sitting): ([\w., -]+)")
STAMP = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$")
CHOICE = re.compile(r"^auto(?: --only (\S+))? @ \d{4}-\d\d-\d\d \d\d:\d\d \(week of")
STATE_LINE = re.compile(r"^  (\S+)\s+(done|by-hand|ddp|candidate|busy|not-ready|waiting|queue)\s+(?:\[[^\]]*\] )?(.*)$")
# what a sitting passed over though it ended ok (the job's words), and on how many nights of a week that needs a person
PASSED = ((re.compile(r"skipped, too little free space on the phone \(needs a human look\): ([^;]+)"), "too little free space on the phone", 1),
          (re.compile(r"skipped tonight, the free space during the part would fall below the phone's floor \([^)]*\): ([^;]+)"),
           "the phone would go below its free-space floor", 2),
          (re.compile(r"not started, model copies not on the phone in the no-send window: ([^;]+)"), "its model copies are not on the phone", 2))
OWN_SITTING = re.compile(r"a (dashboard )?sitting (is running|started) on it \(pid")      # the job's words for a phone another firing of it has
SKIPPED = re.compile(r"skipped, side build not on the phone: ([^;]+)")
LATER_TRY = re.compile(r"\b(?:the download broke off|the Hub does not answer|it changed on the Hub meanwhile)\b")      # prefetch_models: a later try can settle it
NOT_HERE = re.compile(r"left out, model file not here: ([^;]+)")       # dashboard_job.no_file_words
# the rows of a run that ended ok without them, because the tool they start is not on the phone (dashboard_job.ROWS_LEFT_OUT); nights
# until that needs a person: the evening step sends what this Mac has
ROWS_LEFT_OUT = re.compile(re.escape(job.ROWS_LEFT_OUT) + r": ((?:\S+ \([^()]*\)(?:, )?)+)")
ROWS_NIGHTS = 2
# the same for the LiteRT-LM or llama.cpp of the phone's own folder: which build, and the lists (none named: no list could start)
OWN_BUILD = re.compile(r"the phone's own build is not the pinned one \(([^)]*)\)(?:: ([^;]+))?")
OTHER_BUILDS = "the phone's own builds are not the pinned ones"      # the evening step's line when it could not change them
BY_PERSON = re.compile(r"\bby a person: ([^;]+)")
CPU_PART_UNREAD = re.compile(r"no llama\.cpp launch on (.+?) named its CPU part: [^;]+")      # the session check's sentence, in a post's note
NOTHING_TONIGHT = re.compile(re.escape(job.NOTHING_TONIGHT) + r": ([^;]+)")      # the evening step's line: the night after it could measure nothing
RAN = {job.VERDICT_NAME[e] for e in (job.EXIT_OK, job.EXIT_ABORTED, job.EXIT_TIMEOUT)}      # a firing that ended so had begun to measure
NO_ROOM = re.compile(r"(\S+): ([\d.]+) GB free, needs ([\d.]+) GB, evening (\d+)")      # the evening step's line, one part per list
# `step`: the one command to type next, whole, with its folder; or "no command: look at <file>". `then`: what follows on it.
# `names`: the runs it is about, where other ones at the same number are news
# causes: what it comes from, where the records name it ("s26: prefill-drop"): the same cause is one call, whatever it hit since
# after: what it follows from, [ids of the findings that say it] each: with one of each told, it is no call of its own
Finding = collections.namedtuple("Finding", "id person what step print then names causes after", defaults=("", (), (), ()))
Choice = collections.namedtuple("Choice", "at only states chosen own", defaults=((),))      # own: the phones launchd held a firing of their own for
ARGS = argparse.Namespace(cells=None, part=None, release_by=None, profile=False, no_retake=True)


NO_COMMAND = "no command: look at "
A_COMMAND = re.compile(r"(cd|python3|bash|sh|\./bench|git|launchctl|adb|xcrun|cp|rm|ps|df|tail|cat|less) \S")
ANYWHERE = re.compile(r"(cd|launchctl|adb|xcrun|ps|df|git -C) |(bash|sh|python3|cp|rm) [~/]")      # its paths are whole already


def here(command, top=None):
    """A command of a checkout as it is typed anywhere: with the folder it belongs to."""
    return command if ANYWHERE.match(command) else f"cd {shlex.quote(top or ROOT)} && {command}"


def look(path, top=None):
    """What stands in the command's place when a part names none, so that the gap is seen."""
    return NO_COMMAND + os.path.join(top or ROOT, os.path.expanduser(path))


def lab_case(key, tried):
    """The open case of a lab unit whose billed sitting was not admitted (`tried`: ddp_tried), None without one. A sitting that
    a person withdrew is none: it was looked at."""
    if not tried or tried[1] == job.WITHDRAWN:
        return None
    return Finding(f"ddp:{key}", True, f"{key}: {tried[0]} ran in the lab and was not admitted ({tried[1]}); the job starts no other "
                   "until a person has looked", look(f"results/raw/{tried[0]}/SESSION.json"), tried[0],
                   f"to measure it again: {here(f'./bench dashboard-job {key}')}")


def typed(words, where, top=None):
    """(the command, what follows) of the step another part names: "<command>", "<command>   or   <command>", or plain
    words, which are no command: then the file `where` to look at, and the words."""
    first, _, other = str(words or "").partition("   or   ")
    if A_COMMAND.match(first):
        return here(first, top), f"or {here(other, top)}" if other else ""
    return look(where, top), str(words or "")


class Overrun(Exception):
    """BUDGET_S is over."""


def place(frame):
    """Where the check is: its own functions on the way to `frame`, the outermost first."""
    names = []
    while frame:
        if frame.f_code.co_filename == place.__code__.co_filename and frame.f_code.co_name.isidentifier():
            names.append(frame.f_code.co_name)
        frame = frame.f_back
    return " > ".join(dict.fromkeys(n for n in reversed(names) if n != "main")) or "its start"


def naive(t):
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


def when(text):
    try:
        return datetime.datetime.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def day(t):
    return f"{t:%a %m-%d}"


# ---------------------------------------------------------------- what only the live machine can say

def record_messages(pages):
    """Match records_fit's completion notice to the warnings GitHub actually kept."""
    warnings, notices, count = [], [], 0
    for page in pages:
        for note in page:
            if note.get("title") != "Records and lists":
                continue
            text = note["message"]
            if note["annotation_level"] == "notice":
                notices.append(text)
            else:
                repeat = re.fullmatch(r"([1-9]\d*) × (.+)", text)
                if note["annotation_level"] != "warning" or not repeat:
                    raise ValueError("unreadable records warning")
                warnings.append(text)
                count += int(repeat[1])
    done = len(notices) == 1 and re.fullmatch(r"(\d+) findings, (\d+) more on the run page", notices[0])
    if not done:
        raise ValueError("no single completion notice for records and lists")
    total, left = map(int, done.groups())
    if (total != count + left or len(warnings) != len(set(warnings))
            or len(warnings) > 9 or left and len(warnings) != 9):
        raise ValueError("the records count disagrees with the warnings")
    return [notices[0] if left else f"{total} findings", *warnings]


class Probes:
    """launchd, git, the phones, the holds, the disk and upstream's releases. Each answer is None when it could not be
    read. `given` (--probes FILE) answers in their place: {"launchd": {label: bool}, "phones": {key: {"state": word,
    "free_gb": number}}, "on_main": {campaign dir name: epoch or true}, "page_at": epoch, "main_at": epoch,
    "mac_free_gb": number, "releases": {repo: {"tag": .., "at": epoch}}, "running": [device keys], "pins": text,
    "cloud_bucket": a copy of the cloud week's folder, "watch_runs": workflow runs (omitted when the last W was seen)}."""

    def __init__(self, given=None):
        self.given, self.tree, self.lists, self.spent, self.silent = given, None, {}, 0, []
        self.main_tree = None
        self.came = None        # new_lists
        self.heads, self.schedules = None, {}       # schedule_on
        self.unknown = set()        # the phones that were asked for and got no answer
        self.refused, self.unread, self.signed_out = "", {}, (given or {}).get("signed_out")       # why a command failed; a release that was not read; gh's own words

    def run(self, cmd, cwd=ROOT, limit=None):
        """What the command printed, or None. What gave no answer in its time, or had none left, stands in `silent`."""
        left, t = min(limit or PROBE_S, LOOK_S - self.spent), time.monotonic()
        try:
            if left <= 0:
                raise subprocess.TimeoutExpired(cmd, 0)
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=left, cwd=cwd,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            self.silent.append(job.one_line(" ".join(map(str, cmd)), 80))
            return None
        except (OSError, subprocess.SubprocessError) as e:
            self.refused = f"{cmd[0]}: {type(e).__name__}"
            return None
        finally:
            self.spent += time.monotonic() - t
        self.refused = job.one_line(p.stderr, 160) if p.returncode else ""
        return p.stdout if p.returncode == 0 else None

    def record_findings(self):
        """The newest successful records step, even while other jobs are still running."""
        if self.given is not None:
            return self.given.get("record_findings") or []
        repo = "repos/{owner}/{repo}"
        source = []

        def read(path, pages=False):
            cmd = ["gh", "api", path] + (["--paginate", "--slurp"] if pages else [])
            reply = self.run(cmd)
            if not reply:
                raise ValueError(self.refused or "GitHub gave no answer")
            return json.loads(reply)

        try:
            for number in itertools.count(1):
                runs = read(f"{PUSHES}&page={number}")["workflow_runs"]
                for run in runs:
                    rid = run["id"]
                    pages = read(f"{repo}/actions/runs/{rid}/jobs?filter=all&per_page=100", True)
                    jobs = [j for page in pages for j in page["jobs"]]
                    ids = {j["id"] for j in jobs if type(j.get("id")) is int}
                    if not pages or len(ids) != len(jobs) or any(page["total_count"] != len(jobs) for page in pages):
                        raise ValueError(f"incomplete jobs for run {rid}")
                    for j in sorted(jobs, key=lambda x: x.get("run_attempt", run["run_attempt"]), reverse=True):
                        for step in j.get("steps") or []:
                            if (step["name"] != "Check current records and lists" or step["status"] != "completed"
                                    or step["conclusion"] != "success"):
                                continue
                            attempt = j.get("run_attempt", run["run_attempt"])
                            stamp = step.get("completed_at") or run["created_at"]
                            source = [f"[Run {rid}, attempt {attempt}]({run['html_url']}/attempts/{attempt}) — {stamp}"]
                            return source + record_messages(read(f"{repo}/check-runs/{j['id']}/annotations?per_page=100", True))
                if len(runs) < 100:
                    break
            raise ValueError("no successful records step on main")
        except Exception as error:
            return source + [f"not looked at: {job.one_line(error)}"]

    def loaded(self, label):
        if self.given is not None:
            return (self.given.get("launchd") or {}).get(label)
        return job.launchd_loaded(label)

    def installed(self, label):
        """When the launchd agent was put in place, or None: its file's first time, which a copy over it keeps."""
        if self.given is not None:
            t = (self.given.get("installed") or {}).get(label)
            return datetime.datetime.fromtimestamp(t) if t else None
        try:
            st = os.stat(os.path.expanduser(f"~/Library/LaunchAgents/{label}.plist"))
            return datetime.datetime.fromtimestamp(min(st.st_mtime, getattr(st, "st_birthtime", st.st_mtime)))
        except OSError:
            return None

    def agent(self, label):
        """The launchd agent as its file has it, or None."""
        if self.given is not None:
            return (self.given.get("agents") or {}).get(label)
        try:
            with open(os.path.expanduser(f"~/Library/LaunchAgents/{label}.plist"), "rb") as fh:
                return plistlib.load(fh)
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None

    def running(self, key):
        """Whether a sitting of this checkout has the device now. The lock file's pid is read, the lock never taken."""
        if self.given is not None:
            return key in (self.given.get("running") or [])
        try:
            with open(os.path.join(job.LOG_DIR, f".job.lock.{key}")) as fh:
                pid = fh.read().strip()
        except OSError:
            return False
        return pid.isdigit() and job.pid_alive(pid) and "dashboard_job" in (self.run(["ps", "-o", "command=", "-p", pid]) or "")

    def main_folders(self):
        """The campaign dirs on this checkout's origin/main as last fetched, or None."""
        if self.given is not None:
            return None if self.given.get("on_main") is None else set(self.given["on_main"])
        if self.main_tree is None:
            out = self.run(["git", "ls-tree", "-d", "--name-only", "origin/main", "results/raw/"])
            if out is not None:
                self.main_tree = {os.path.basename(p) for p in out.splitlines()}
        return self.main_tree

    def on_main(self, names):
        """Which of these campaign dirs are on main here or in the other checkout, or None."""
        if self.given is not None:
            folders = self.main_folders()
            return None if folders is None else set(names) & folders
        if self.tree is None:
            folders = self.main_folders()
            self.tree = None if folders is None else set(folders)
            if self.tree is not None and dashboard_post.other.route(ROOT):
                self.tree.update(dashboard_post.other.folders(ROOT, switch_state(ROOT)[0].get("push_bench")))
        return None if self.tree is None else set(names) & self.tree

    def pins(self):
        """The text of the pin files, as they are here and on origin/main (this checkout may stand behind it)."""
        if self.given is not None:
            return self.given.get("pins") or ""
        return "\n".join(self.run(["git", "show", f"origin/main:{p}"]) or "" for p in PIN_FILES)

    def commit_time(self, repo, ref, path):
        out = self.run(["git", "-C", repo, "log", "-1", "--format=%ct", ref, "--", path])
        return int(out) if out and out.strip().isdigit() else None

    def checkout(self):
        """How this checkout stands to main on the server, for RUNS_FROM: {"missing", "own": [[epoch, commit, subject]], oldest first, what
        only main has and what only this checkout has; "moved": when somebody last put it on another commit}, or None. No branch is moved: what is
        new on main is fetched under no name."""
        if self.given is not None:
            return self.given.get("checkout")
        there = (self.run(["git", "ls-remote", "origin", "refs/heads/main"]) or "").split()
        if there and self.run(["git", "cat-file", "-e", there[0]]) is None and self.run(
                ["git", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--refmap=", "origin", "refs/heads/main"]) is None:
            there = []
        main = there[0] if there else "origin/main"       # no answer: as this checkout last fetched it

        def commits(span):
            out = self.run(["git", "log", "--reverse", "--format=%at%x09%h%x09%s" if span.endswith("..HEAD") else "--format=%ct%x09%h%x09%s", span, "--", *RUNS_FROM])
            return None if out is None else [[int(t), h, s] for t, h, s in (ln.split("\t", 2) for ln in out.splitlines())]
        missing, own = commits(f"HEAD..{main}"), commits(f"{main}..HEAD")
        moved = re.search(r"@\{(\d+)\}\t(?:checkout|reset):", self.run(["git", "reflog", "--format=%gd%x09%gs", "--date=unix", "HEAD"]) or "")      # a post moves HEAD too, by a commit
        return None if missing is None or own is None else {"missing": missing, "own": own, "moved": int(moved.group(1)) if moved else None}

    def new_lists(self, since):
        """The files of matrices/ that came into this checkout by a commit since `since` (within the last three weeks)."""
        if self.came is None:       # asked once: every night of two weeks wants it
            self.came = {}
            if self.given is not None:      # names, or {name: when it came}
                got = self.given.get("new_lists") or []
                self.came = {f: when(got[f]) if isinstance(got, dict) else datetime.datetime.max for f in got}
            else:
                at = None
                for ln in (self.run(["git", "log", "--since=21.days", "--diff-filter=A", "--no-renames", "--name-only", "--format=@%ct", "HEAD", "--", "matrices"]) or "").split("\n"):
                    if ln.startswith("@"):
                        at = datetime.datetime.fromtimestamp(int(ln[1:]))
                    elif ln:
                        self.came.setdefault(ln, at)
        return {f for f, at in self.came.items() if at >= since}

    def schedule_on(self, t):
        """The schedule this checkout had at `t`, by its reflog, or None where that does not go back so far or gives no answer. A commit
        is older than the day on which the checkout moves to it."""
        if self.given is not None:      # [[since when, schedule]]
            return next((s for at, s in sorted(self.given.get("schedules") or [], key=lambda x: x[0], reverse=True) if when(at) <= t), None)
        if self.heads is None:
            out = self.run(["git", "reflog", "--format=%H%x09%gd", "--date=unix", "HEAD"]) or ""
            self.heads = [(datetime.datetime.fromtimestamp(int(at)), sha) for sha, at in re.findall(r"(?m)^(\w+)\t.*@\{(\d+)\}$", out)]      # the newest first
        sha = next((sha for at, sha in self.heads if at <= t), None)
        if sha and sha not in self.schedules:
            try:
                self.schedules[sha] = json.loads(self.run(["git", "show", f"{sha}:{os.path.relpath(job.SCHEDULE, job.ROOT)}"]) or "null")
            except ValueError:
                self.schedules[sha] = None
        got = self.schedules.get(sha)
        return got if isinstance(got, dict) and isinstance(got.get("devices"), dict) else None

    def main_at(self):
        if self.given is not None:
            return self.given.get("main_at")
        return self.commit_time(ROOT, "origin/main", "results/raw")

    def page_at(self, repo):
        if self.given is not None:
            return self.given.get("page_at")
        if not repo or not os.path.isdir(repo):
            return None
        return self.commit_time(repo, "origin/main", "dist/cells.csv") or self.commit_time(repo, "HEAD", "dist/cells.csv")

    def page_cells(self, repo):
        """The page's cells.csv as its origin/main has it, else as the folder has it, or None."""
        text = self.run(["git", "-C", repo, "show", "origin/main:dist/cells.csv"]) if self.given is None and repo else None
        if text is None:
            try:
                with open(os.path.join(repo, "dist", "cells.csv"), encoding="utf-8") as fh:
                    text = fh.read()
            except OSError:
                return None
        return text

    def mac_free_gb(self):
        if self.given is not None:
            return self.given.get("mac_free_gb")
        return shutil.disk_usage(ROOT).free / 1e9

    def phone(self, key, dev):
        """{"state": adb's word ("device") or devicectl's, None: not there; "hold": the hold file of whoever
        has it; "free_gb"; "copies_gb": the job's own model copies on it}, or None: the question got no answer, so it is not known. A phone
        somebody holds is only looked for in the host's own list: nothing is started on it."""
        if self.given is not None:
            return (self.given.get("phones") or {}).get(key)
        held = next((h for h in (job.read_hold(p) for p in [dev.get("hold"), *(dev.get("hold_also_check") or [])] if p)
                     if h and job.pid_alive(h.get("pid"))), None)
        out = {"hold": held, "free_gb": None}
        if dev.get("platform") == "iphone":
            n, text = len(self.silent), self.run(["xcrun", "devicectl", "list", "devices"])
            if text is None:        # too slow, no time left for it, or it ended with an error: nothing is known of the phone
                self.silent += ["xcrun devicectl list devices (it ended with an error)"] * (len(self.silent) == n)
                self.unknown.add(key)
                return None
            row = next((ln for ln in text.splitlines() if dev.get("udid") and dev["udid"] in ln), "")
            word = re.search(r"\b(?:unavailable|disconnected)\b", row.partition(dev.get("udid") or "-")[2])       # paired once, not here now
            out["state"] = "device" if row and job.iphone_attached(dev["udid"], row) else word and word.group()
            return out
        for socket in (None, job.PC_ADB_SOCKET):
            env = ["env", f"ADB_SERVER_SOCKET={socket}"] if socket else []
            if socket not in self.lists:
                n = len(self.silent)
                text = self.run([*env, "adb", "devices"], limit=ADB_S)
                self.lists[socket] = None if len(self.silent) > n else text or ""
            text = self.lists[socket] or ""
            state = {ln.split()[0]: ln.split()[1] for ln in text.splitlines()[1:] if len(ln.split()) >= 2}.get(dev.get("serial"))
            if state:
                out["state"] = state
                if state == "device" and not held:
                    df = self.run([*env, "adb", "-s", dev["serial"], "shell",
                                   f"df -k /data | tail -1; du -sk {job.ANDROID_DEV_DIR}/models 2>/dev/null"], limit=ADB_S) or ""
                    df, _, du = df.partition("\n")
                    if len(df.split()) >= 4 and df.split()[3].isdigit():
                        out["free_gb"] = int(df.split()[3]) / 1e6
                        out["copies_gb"] = int(du.split()[0]) / 1e6 if du.split() and du.split()[0].isdigit() else None
                return out
        if None in self.lists.values():     # a server that said nothing may hold it
            self.unknown.add(key)
            return None
        return dict(out, state=None)

    def release(self, repo):
        if self.given is not None:
            r = (self.given.get("releases") or {}).get(repo)
            return (r["tag"], r["at"]) if r else None
        out = self.run(["gh", "api", f"repos/{repo}/releases/latest", "--jq", "[.tag_name, (.published_at | fromdate)] | @tsv"])
        f = (out or "").split()
        if out is None and SIGNED_OUT.search(self.refused):
            self.signed_out = self.refused
        elif out is None and self.refused:
            self.unread[repo] = self.refused
        return (f[0], int(f[1])) if len(f) == 2 and f[1].isdigit() else None

    def watched(self, after, before):
        """Whether the reader started between these times, or None when its list could not be read."""
        if self.given is not None and "watch_runs" not in self.given:
            return True
        try:
            runs = self.given["watch_runs"] if self.given is not None else json.loads(self.run(["gh", "api", WATCH_RUNS]) or "")["workflow_runs"]
            return any(after < datetime.datetime.fromisoformat(r["run_started_at"].replace("Z", "+00:00")) < before
                       for r in runs if r.get("status") not in ("queued", "requested", "waiting", "pending"))
        except (ValueError, LookupError, TypeError, AttributeError):
            return None

    def lock(self):
        """{engine: {platform: (version, the day it was pinned)}} of environment.lock.json, as origin/main has it."""
        try:
            text = self.given.get("lock") if self.given is not None else self.run(["git", "show", "origin/main:environment.lock.json"])
            arms = (json.loads(text) if text else read_json(os.path.join(ROOT, "environment.lock.json"), {})).get("arms") or {}
            arms = arms if isinstance(arms, dict) else {}
        except (AttributeError, ValueError):
            return {}
        out = {}
        for engine, arm in arms.items():
            for where in ("android", "mac", "ios"):
                p = arm.get(where) if isinstance(arm, dict) else None
                if isinstance(p, dict) and p.get("tag") and when(f"{p.get('since')} 00:00:00"):
                    out.setdefault(engine, {})[where] = (str(p["tag"]), when(f"{p['since']} 00:00:00"))
        return out


# ---------------------------------------------------------------- what the logs say

def ledger_rows(since, now, top=None, older_device=None):
    out = []
    for ln in read_lines(os.path.join(top, "logs", "dashboard-job", "ledger.tsv") if top else os.path.join(job.LOG_DIR, "ledger.tsv"))[1:]:
        f = ln.split("\t")
        if len(f) < 9:
            continue
        started = when(f[0])
        if started is None or started > now or (started < since and f[2] != older_device):
            continue
        ended = when(f[1]) or started
        if ended > now:         # as of an earlier time (--at): not written yet
            continue
        out.append(dict(started=started, ended=ended, device=f[2], campaign=f[3], verdict=f[4], words=f[5], exit=f[6]))
    return sorted(out, key=lambda r: r["started"])


def evening_from(schedule):
    """When the phones' evening step starts, or None."""
    at = str((schedule.get("evening_send") or {}).get("from") or "")
    return datetime.time.fromisoformat(at) if re.fullmatch(r"\d\d:\d\d", at) else None


def no_sitting(r):
    """Whether a ledger line is no sitting: a firing's that had nothing to measure, or the evening step's, whatever its verdict."""
    return r["verdict"] in ("EVENING", "NOTHING") or r["words"].startswith(("evening step", "nothing due: this week's list is "))


def of_gap(r):
    """Whether a ledger line is of a gap run (scripts/gap_fill.py): what a firing did with the hours its week left free, or why it
    did nothing. It follows the week's line and says nothing of the week, so the phone's nights are judged without it."""
    return r["words"].startswith("gap: ")


def asked_for(r, seen):
    """Whether a phone's own firing left the line: it asked for the phone, found it taken or gone and chose nothing."""
    return any(c.only == r["device"] and abs(c.at - r["started"]) <= datetime.timedelta(minutes=LATE_START_MIN) for c in seen)


def post_rows(since, now, top=None):
    out = []
    lines = read_lines(os.path.join(top, "logs", "dashboard-job", "autopilot-ledger.tsv") if top else POST_LEDGER)
    head = lines[0].split("\t") if lines else []
    for ln in lines[1:]:
        r = dict(zip(head, ln.split("\t")))
        t = when(r.get("started"))
        if t is not None and since <= t and (when(r.get("ended")) or t) <= now:
            out.append(dict(r, at=t))
    return sorted(out, key=lambda r: r["at"])


def stamped(path, now):
    for ln in read_lines(path):
        m = STAMP.match(ln)
        if m and when(m.group(1)) <= now:
            yield when(m.group(1)), m.group(2)


def choices(since, now):
    """[Choice]: every device choice the firings logged (`auto @ …` in <date>-auto.log), oldest first."""
    out = []
    d = since.date()
    while d <= now.date():
        cur = None
        for t, text in stamped(os.path.join(job.LOG_DIR, f"{d.isoformat()}-auto.log"), now):
            m = CHOICE.match(text)
            if m:
                cur = Choice(t, m.group(1), {}, [], set())
                out.append(cur)
            elif cur is not None and text.startswith("  -> "):
                if not text.startswith("  -> no device"):
                    cur.chosen.append(text[5:].split()[0])
            elif cur is not None and STATE_LINE.match(text):
                k, state, detail = STATE_LINE.match(text).groups()
                cur.states[k] = (state, detail)
                if cur.only is None and " [own firing " in text:
                    cur.own.add(k)
        d += datetime.timedelta(days=1)
    return out


def device_log_end(key, start, until):
    """The last stamped line up to `until` of the device's log of the day `start` belongs to: when a sitting without a
    ledger line was last heard of."""
    last = None
    for t, _ in stamped(os.path.join(job.LOG_DIR, f"{start:%F}-{key}.log"), until):
        last = t
    return last


def queued(key, now, rows):
    """Since when a part of a computer waits in its timing queue, or has begun and left no line yet, or None: the last thing the
    shared firing said of that queue, with no sitting of the computer in the ledger since."""
    said = since = None
    for n in range(7, -1, -1):
        for t, text in stamped(os.path.join(job.LOG_DIR, f"{now - datetime.timedelta(days=n):%F}-auto.log"), now):
            if text.startswith(f"queue: {key}: ") and "would enter" not in text:
                since = t if since is None or "entered the timing queue" in text else since
                said = t, text
    return since if said and said[0].date() >= now.date() - datetime.timedelta(days=1) and re.search(
        r"entered the timing queue|is in the timing queue already", said[1]) and not any(r["device"] == key and r["ended"] > said[0] for r in rows) else None


def too_late(key, chosen_at):
    """What the job said when it chose the device and no run left could end before the phone is given back, or None. That
    leaves no ledger line."""
    for t, text in stamped(os.path.join(job.LOG_DIR, f"{chosen_at:%F}-{key}.log"), chosen_at + datetime.timedelta(minutes=5)):
        if t >= chosen_at - datetime.timedelta(seconds=5) and text.startswith("TOO LATE: "):
            return text[10:]
    return None


def begin(words, n):
    """The first `n` characters of a line: what the job says of a failure begins with what it was (job.one_line keeps the end)."""
    w = " ".join(str(words).split())
    return w if len(w) <= n else w[:n - 1].rstrip(" ,;") + "…"


def cause_of(words):
    """A failure's words without what differs each time (dates, times, pids, sizes, the retakes' names): the same cause
    reads the same."""
    w = re.sub(r"^retake [^:]*: ", "", words or "")
    w = re.split(r"; release_by|; the retry not started|; skipped, (?:side build|the phone's own build)", w)[0]
    w = re.sub(r"\([^)]*\)|\S*/\S+|\d[\d:.,-]*", " ", w)
    return " ".join(w.split())[:80].strip(" :;,-") or "no words"


def logged(row, since, until):
    """The lines of the device's log between two times of the sitting of a ledger row."""
    inside = False
    for ln in read_lines(os.path.join(job.LOG_DIR, f"{row['started']:%F}-{row['device']}.log")):
        m = STAMP.match(ln)
        if m:
            inside = since <= when(m.group(1)) <= until
        if inside:
            yield ln


def signs_in(row):
    """[(words, step)] of SIGNS in the device's log while the sitting of a ledger row ran."""
    out = {}
    for ln in logged(row, row["started"] - datetime.timedelta(minutes=1), row["ended"]):
        for rx, words, step in SIGNS:
            if rx.search(ln):
                out[words] = step
    return list(out.items())


def went_away(row):
    """Whether the phone was lost while the sitting of a ledger row ran: what the job says of its copies then was not read there."""
    return any(BROKE[0][0].search(ln) for ln in logged(row, row["started"], row["ended"]))


# ---------------------------------------------------------------- the night, part by part

def check_of(post, name):
    """PASS, HOLD or FAIL of a campaign dir in its post, or None."""
    m = re.search(rf"(?:^|\s){re.escape(name)}=(PASS|HOLD|FAIL)\b", (post or {}).get("check") or "")
    return m.group(1) if m else None


def rows_of(name, d):
    """(rows with a record, rows of the part). A run that was cut from outside is recorded with none: its files are counted."""
    have, of = d.get("cells_with_records") or 0, d.get("cells_expected") or 0
    if not have:
        have = len({re.sub(r"_\d{4}-\d\d-\d\dT.*", "", os.path.basename(p))
                    for p in glob.glob(os.path.join(ROOT, "results", "raw", name, "app-path-*", "*_run*.json"))})
    return min(have, of), of


def kept_back(name, have, of):
    """([row], how many of the rows with a record that is, None when it cannot be read) of a campaign dir whose post left rows out. A row without any record is
    in that list too, and `have` never counted it."""
    lines = [ln.split(": ")[0] for ln in read_lines(os.path.join(ROOT, "results", "raw", name, "WITHHELD.txt")) if ln.strip() and not ln.startswith("#")]
    if not lines:
        return [], 0
    try:        # counted as the post counts them in its commit's first line
        d, out = held_rows.read_dir(ROOT, name, ()), lambda g: held_rows.group_text(g) in lines
        n = len({c["name"] for c in d.cells if c["have"] and out(c["group"])}) or sum(map(out, d.groups))
    except (AttributeError, ImportError, OSError, ValueError, KeyError, TypeError):
        n = 0
    return lines, n or (0 if have < of else None)


def whole(name, d, post, there):
    """Whether a session measured its part to the end: it is on main, the session check passed it, or, before any check, no row and
    no run of it failed. A row the job left out for a reason on its record (not_run.excused: no model file, the
    phone's battery, a second run put off to a later firing) is no cut."""
    if not d.get("admitted") or d.get("verdict") != "COMPLETED":
        return False
    if name in (there or ()) or check_of(post, name) == "PASS":
        return True
    have, of = rows_of(name, d)
    return have + len(job.not_run.excused(d)) >= of and not d.get("failures") and not d.get("runner_exit")


def sitting_of(rows, d):
    """The ledger row of the sitting a session belongs to, or None."""
    return next((r for r in reversed(rows) if r["device"] == d.get("device_key") and r["started"] <= d["at"]
                 <= r["ended"] + datetime.timedelta(minutes=5)), None)


def why_broke(row, sessions, name, d):
    """(when, words): what cut a part before its last row, from the job's log of its time and from its own runs' logs; the time is
    that of the first run it stands in. (None, None) when neither says it."""
    since = max([s["at"] for s in sessions.values() if s.get("device_key") == d.get("device_key") and row["started"] <= s["at"] < d["at"]],
                default=row["started"] - datetime.timedelta(minutes=1))
    said, at = [], None
    for ln in logged(row, since, d["at"]):
        m = re.search(r"\((\d\d:\d\d):\d\d\)$", ln) or re.match(r"\[\S+ (\d\d:\d\d):", ln)      # a run's heading, or a line of the job
        at = m.group(1) if m else at
        said.append((at, ln))
    said += [(None, str(ln)) for ln in d.get("device_lost") or []]
    for path in sorted(glob.glob(os.path.join(ROOT, "results", "raw", name, "app-path-*", "*.log"))):
        m = re.search(r"_(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)", os.path.basename(path))
        at = m and datetime.datetime.strptime(m.group(1) + "+0000", "%Y-%m-%dT%H-%M-%S%z").astimezone().strftime("%H:%M")
        said += [(at, ln) for ln in read_lines(path)[-40:]]
    for rx, least, words in BROKE:
        hit = [at for at, ln in said if rx.search(ln)]
        if len(hit) >= least:
            return min(filter(None, hit), key=lambda t: (t < f"{row['started']:%H:%M}", t), default=None), words     # past midnight comes later
    return None, None


def cut_words(row, sessions, name, d):
    """Why a part that is not whole ended, with the rows it has -> (words, the cause or None)."""
    have, of = rows_of(name, d)
    at, cause = why_broke(row, sessions, name, d) if row else (None, None)
    if have >= of and d.get("verdict") == "COMPLETED" and not cause:
        return ("the session check holds it" if d.get("admitted") else
                withdrawn_words(d) or f"not admitted: {begin(d.get('reason') or 'no reason given', 100)}") + f"; {have} of {of} rows have a record", None
    why = cause or (f"why is not on record, its log is logs/dashboard-job/{row['started']:%F}-{row['device']}.log" if row else "why is not on record")
    return f"cut{' at ' + at if at else ''}, {why}; {have} of {of} rows have a record", cause


def by_itself(k, plan, asked, files, cause=None):
    """Who takes up runs that the job's own plan of the week still has open."""
    turns = collections.defaultdict(list)
    for f in files:
        turns[plan[k]["expected"].get(f)].append(plan[k]["tags"][f])
    never, p = turns.pop(None, []), asked.get(k) or {}
    first = (", once the phone is back" if cause == WENT and p and p.get("state") != "device" else
             ", once there is room on the phone" if p.get("short") else ", once there is room on this computer" if cause == COMPUTER_FULL else "")
    them, words = "them" if len(files) > 1 else "it", []
    if len(turns) == 1:
        words.append(f"nothing{first}, the firing of {day(next(iter(turns)))} {next(iter(turns)):%H:%M} takes {them} up by itself")
    elif turns:
        words.append(f"nothing{first}, the firings take them up by themselves: " + "; ".join(f"{day(t)} {t:%H:%M} {', '.join(tags)}" for t, tags in sorted(turns.items())))
    lost = [t for t in never if t in {plan[k]["tags"][f] for f in plan[k]["lost"]}]
    if lost:
        words.append(f"no firing of this week has room for {', '.join(lost) if len(files) > 1 else 'it'} any more: a person, in the daytime, `{here(f'./bench dashboard-job {k}')}`")
    if len(never) > len(lost):
        words.append(f"the week's plan has no room for {', '.join(t for t in never if t not in lost) if len(files) > 1 else 'it'}")
    return "; ".join(words)


def parts_of(now, cut, rows, sessions, posts, plan, planned, lost, there, asked, waiting, young):
    """The night part by part -> ([one line a part: kept, or why it stopped, and who does what next], {device: {cells files measured
    to the end}}). What a sitting did not begin stands together in one line. Whether a firing takes a part up again is the job's
    word: its plan of the week has it open or not (Forecast.left)."""
    out, good, named = [], collections.defaultdict(set), collections.defaultdict(set)
    posted, held = {n: p for p in posts for n in (p.get("dirs") or "").split()}, {x["what"]: x for x in waiting}

    def where(k):
        return "in the other repository" if k in dashboard_post.other.keys(ROOT) else "on main"

    def name(k, n, d):       # a run by hand has a campaign name of its own
        return plan[k]["tags"].get(d.get("cells")) or run_tag(n, d)

    def some(k, files):       # the next step names each of them
        return f"{k} {', '.join(plan[k]['tags'][f] for f in files)}" if len(files) <= 6 else f"{k}, {len(files)} other parts"

    def next_of(n):
        """The next step of a session that is not on main."""
        x = held.get(n)
        if x is None:
            return "nothing, its post is at work" if there is not None else "not known, origin/main could not be read"
        return x["next"] if not x["person"] else "a person, " + (f"look at {x['step'][len(NO_COMMAND):].removeprefix('look at ')}"
                                                                 if x["step"].startswith(NO_COMMAND) else f"`{x['step']}`")

    def since(k, f, n, d):
        """The next step of a part that is not whole, that the week does not lack and that nobody holds."""
        if there is None:
            return next_of(n)
        if n in there:
            return "nothing, what it has is " + where(k)
        if not d.get("admitted") or any(m != n and s.get("admitted") and s.get("device_key") == k and s.get("cells") == f and s["at"] > d["at"] for m, s in sessions.items()):
            return "nothing, it was measured since"
        return "nothing yet, its post waits or runs; when none comes, the next sheet names it"
    for r in rows:
        k = r["device"]
        if r["ended"] < cut or k not in plan:
            continue
        mine = sorted(((n, d) for n, d in sessions.items() if d.get("device_key") == k and d.get("phase") == "payload"
                       and r["started"] - datetime.timedelta(minutes=1) <= (when(d.get("started")) or d["at"]) <= r["ended"]), key=lambda x: x[1]["at"])
        cause = None
        for n, d in mine:
            f, (have, of) = d.get("cells"), rows_of(n, d)
            named[k].add(f)
            if whole(n, d, posted.get(n), there):
                good[k].add(f)
                (back, less), out_of_it = kept_back(n, have, of), d.get("not_in_this_commit") or 0       # the post writes that number into SESSION.json
                held_in = min([of - out_of_it] * bool(out_of_it) + ([] if less is None else [have - less]), default=None)
                share = "whole" if not of else f"not all of its {of} rows" if held_in is None else f"{max(held_in, 0)} of {of} rows" if held_in < of else f"all {of} rows"
                out.append(f"{k} {name(k, n, d)}: kept, {share}{', a later firing measures the others again' if have < of else ''}, "
                           + (where(k) if n in (there or ()) else f"not {where(k)} yet; next: {next_of(n)}")
                           + (f"; kept back: {', '.join(back[:3])}{f' and {len(back) - 3} more' if len(back) > 3 else ''}" if back else ""))
                continue
            words, cause = cut_words(r, sessions, n, d)
            out.append(f"{k} {name(k, n, d)}: {words}; next: " + (
                by_itself(k, plan, asked, [f], cause) if f in plan[k]["left"] else next_of(n) if n in held else since(k, f, n, d)))
        for n in sorted(young):       # records and no session: the sitting was cut off
            f = next((f for f, t in plan[k]["tags"].items() if f"-{k}-{t}-" in n), None)
            if f in plan[k]["left"] and f not in named[k] and r["verdict"] != "OK":
                named[k].add(f)
                out.append(f"{k} {plan[k]['tags'][f]}: cut off with its sitting ({r['verdict']}), its records are in results/raw/{n}; next: {by_itself(k, plan, asked, [f])}")
        gone, late, tags = went_away(r), LATER.search(r["words"]), {t: f for f, t in plan[k]["tags"].items()}
        idle = {t: why for t, (why, _) in passed_over(r["words"]).items()}
        idle.update({t.strip(): "the time was over" for t in (late.group(1).split(", ") if late else [])})
        groups = collections.defaultdict(list)
        for t, why in idle.items():
            f = tags.get(t) or next((f for f in plan[k]["tags"] if os.path.basename(f) == t), None)
            if f in plan[k]["left"] and f not in named[k]:
                groups[WENT if gone else f"{why}: {cause}" if cause and why == "the time was over" else why].append(f)
        for why, files in groups.items():
            named[k] |= set(files)
            out.append(f"{some(k, files)}: not begun, {why}; next: {by_itself(k, plan, asked, files, why)}")
    for n, d in sorted(sessions.items(), key=lambda x: x[1]["at"]):       # the computer went down after the list and before the line of its sitting
        k, f = d.get("device_key"), d.get("cells")
        if k in plan and d.get("phase") == "payload" and d["at"] >= cut and n in (there or ()) and f not in named[k] and not sitting_of(rows, d) and whole(n, d, posted.get(n), there):
            good[k].add(f)
            named[k].add(f)
            have, of = rows_of(n, d)
            out.append(f"{k} {name(k, n, d)}: kept, {f'{have} of {of} rows' if of else 'whole'}, {where(k)}; its sitting left no line in the ledger")
    for k, files in planned.items():       # planned, and no sitting says anything of it
        rest = [f for f in files if f in plan[k]["left"] and f not in named[k]]
        if rest:
            why = lost[k][-1][2] if lost[k] and lost[k][-1][0] >= cut else "why is not on record"
            out.append(f"{some(k, rest)}: not made, {why}; next: {by_itself(k, plan, asked, rest, WENT if AWAY.search(why) else None)}")
    return out, good


# ---------------------------------------------------------------- what should have happened

def slot_days(slot):
    """The weekdays (Monday 0) a slot fires on: all of them unless it names some ("weekday": 0-6, a name, or a list)."""
    names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    want = slot.get("weekday", slot.get("weekdays"))
    if want is None:
        return set(range(7))
    want = want if isinstance(want, list) else [want]
    return {w if isinstance(w, int) else names.index(str(w)[:3].lower()) for w in want}


def slot_times(schedule, only, since, until):
    """The times the firing of `only` (None: the shared one) is due in (since, until]."""
    out, d = [], since.date()
    while d <= until.date():
        for s in schedule.get("slots") or []:
            if s.get("only") == only and d.weekday() in slot_days(s):
                t = datetime.datetime.combine(d, datetime.time(int(s["at"][:2]), int(s["at"][3:])))
                if since < t <= until:
                    out.append(t)
        d += datetime.timedelta(days=1)
    return sorted(set(out))


def at_work_until(choice, now, rows, posts):
    """When the firing that made `choice` was last at work: its sitting's ledger line, then what follows on it within ten
    minutes (the retakes, the post, what it measured again (scripts/repeat_moved.py), the lab unit's sitting and post). Without
    a line: the end of the device's log. On an iPhone the pairs of another version (beside-<key>) stand before the post."""
    key, whose, near, posting = choice.chosen[0], {choice.chosen[0], choice.only or "auto"}, datetime.timedelta(minutes=10), datetime.timedelta(minutes=30)
    first = next((r for r in rows if r["device"] in whose and r["ended"] >= choice.at and r["started"] <= choice.at + near), None)
    if first is None:
        other = min((r["started"] for r in rows if r["device"] == key and r["started"] > choice.at), default=now)     # not the next sitting's lines
        return device_log_end(key, choice.at, min(now, other - datetime.timedelta(seconds=1))) or choice.at
    end = first["ended"]
    spans = [(r["started"], r["ended"], near) for r in rows if r["device"] in {*whose, f"repeat-{key}", f"beside-{key}"} or r["device"].endswith("-ddp")]
    spans += [(p["at"], when(p.get("ended")) or p["at"], posting if f"-{key}-" in (p.get("dirs") or "") else near) for p in posts]
    for a, b, gap in sorted(spans):
        if first["started"] <= a <= end + gap:
            end = max(end, b)
    return end


def own_machine(schedule, key):
    """Whether a firing of its own is the only one that measures this device (job.HOST_RUNNERS): the shared one never does."""
    return (schedule["devices"].get(key) or {}).get("platform") in job.HOST_RUNNERS


def firings(schedule, only, since, now, seen, rows, posts, probes):
    """[(due, what, words)] of one firing's times: "came", "late", "absorbed" (its earlier run was still going: launchd
    starts no second one, and nothing says so), "died" (it chose a device and no line and no running sitting followed) or
    "missing"."""
    out, late = [], datetime.timedelta(minutes=LATE_START_MIN)
    mine = [c for c in seen if c.only == only]
    for due in slot_times(schedule, only, since, now - late):
        nxt = next((t for t in slot_times(schedule, only, due, due + datetime.timedelta(days=8))), now)
        run = [c for c in mine if due - datetime.timedelta(minutes=1) <= c.at < nxt]
        line = None if run else next((r for r in rows if r["device"] == (only or "auto")
                                      and due - datetime.timedelta(minutes=1) <= r["started"] <= due + late), None)
        if line:
            out.append((due, "came", f"{line['started']:%H:%M}, {line['verdict']}"))
            continue
        if not run or run[0].at - due > late:
            # any choice of the last hours: one made by hand meanwhile does not hide the firing that was at work
            before = next((c for c in reversed(mine) if c.chosen and datetime.timedelta(minutes=1) < due - c.at < datetime.timedelta(hours=12)
                           and (at_work_until(c, now, rows, posts) > due or probes.running(c.chosen[0]))), None)
            if before is not None:
                out.append((due, "absorbed", f"the firing of {before.at:%H:%M} was still at work"))
                continue
        if not run and nxt >= now and own_machine(schedule, only) and probes.running(only):
            out.append((due, "came", "at work now"))    # it writes no choice, and its line only when it ends
            continue
        if not run:
            out.append((due, "missing", "nothing started"))
            continue
        first = next((c for c in run if c.chosen), None)
        after = next((c.at for c in mine if c.at >= nxt - datetime.timedelta(minutes=1)), None)      # the next firing: its lines are not this one's
        until = after - datetime.timedelta(minutes=1) if after else nxt + datetime.timedelta(hours=1)
        took = {k for c in run if first and c.at - first.at < datetime.timedelta(hours=2) for k in c.chosen}    # one passed over, then the next
        if first is not None and not any(probes.running(k) for k in took) and not any(
                r["device"] in {*took, only or "auto"} and r["ended"] >= first.at and r["started"] < until for r in rows):
            crash, late_for = crashed(only, due, now), next(filter(None, (too_late(k, first.at) for k in sorted(took))), None)
            if late_for and not crash:
                out.append((due, "came", f"{first.at:%H:%M}, too late for every run left"))
                continue
            out.append((due, "died", f"it chose {first.chosen[0]} and left no result line; its log ends {at_work_until(first, now, rows, posts):%H:%M}"
                        + (f"; {crash}" if crash else "")))
            continue
        out.append((due, "late" if run[0].at - due > late else "came", f"{run[0].at:%H:%M}"))
    return out


def spares(schedule, only, since, now, seen, rows, posts, probes):
    """["firing p1 04:00 (spare): ..."]: what became of the phone's one more start of a night (job.spare_times), which no plan
    counts on: nobody is called when it does not come."""
    out, minute, late = [], datetime.timedelta(minutes=1), datetime.timedelta(minutes=LATE_START_MIN)
    mine = [c for c in seen if c.only == only]
    for at in job.spare_times(schedule, only):
        slots = {"slots": [{"at": at, "only": only}]}
        for due in slot_times(slots, only, since, now - late):
            run = next((c for c in mine if due - minute <= c.at <= due + late), None)
            before = next((c for c in reversed(mine) if c.chosen and minute < due - c.at < datetime.timedelta(hours=12)
                           and (at_work_until(c, now, rows, posts) > due or probes.running(c.chosen[0]))), None)
            words = (f"came, {run.at:%H:%M}" if run else f"no start, the firing of {before.at:%H:%M} was still at work" if before
                     else "no start, and no earlier firing was at work")
            out.append(f"firing {only} {due:%H:%M} (spare): {words}")
    return out


def plists(probes, label, said, first=""):
    """(command, `said`, what follows) that puts a launchd agent in place: its file is there, or it is made first."""
    if probes.installed(label):
        return f"launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{label}.plist", said, first
    return here("python3 scripts/dashboard_plists.py --out logs/plists"), said, f"{first}it prints the install line of {label}: type that one"


def crashed(only, due, now):
    """The exception that ended the firing's program, from the last lines of its error log when that was written since
    `due`; None without one. A stop by hand (KeyboardInterrupt) is none."""
    path = os.path.join(job.LOG_DIR, f"launchd{'.' + only if only else ''}.err")
    try:
        if not due.timestamp() <= os.path.getmtime(path) <= now.timestamp():
            return None
    except OSError:
        return None
    m = next((m for m in map(re.compile(r"^[\w.]*(Error|Exception)\b.*").match, reversed(read_lines(path)[-40:])) if m), None)
    return job.one_line(m.group(0), 160) if m else None


def passed_over(words):
    """{run (its tag, or its cells file): (why, nights until a person is needed)} that a sitting left out, from its ledger line."""
    out = {}
    for rx, why, nights in (*PASSED, (SKIPPED, "its side build is not on the phone", 1), (OWN_BUILD, "the phone's own build is not the pinned one", 1)):
        m = rx.search(words)
        out.update({x.strip(): (why, nights) for x in re.sub(r" \([^)]*\)", "", m.group(m.re.groups) or "").split(", ") if x} if m else {})
    return out


def rows_left_out(words):
    """[(run's tag, row, the tool it lacks)] of a sitting's ledger line: the rows its lists ran without."""
    m = ROWS_LEFT_OUT.search(words)
    return [(tag, *row.split(" needs ", 1)) for tag, rows in re.findall(r"(\S+) \(([^()]*)\)", m.group(1)) for row in rows.split("; ")] if m else []


def files_wanted(rows, cut, schedule):
    """[Finding]: the model files this computer lacked in the night, each once, whatever number of lists and phones it kept rows
    from. The night downloads nothing for a phone, so a person fetches the file; its rows then run by themselves. What a Mac's list
    lacks is fetched by the program that looks for it before a sitting. Files on a disk that is not mounted are one finding."""
    where = {}
    for r in rows:
        for m in NOT_HERE.finditer(r["words"]) if r["ended"] >= cut else ():
            for name, said in re.findall(r"(\S+ \S+) \(([^()]*)\)", m[1]):
                where.setdefault(name, []).append((r["device"], said))
    out, away = [], [name for name, got in where.items() if any(job.measured_files.AWAY in said for _, said in got)]
    macs = {k: d for k, d in schedule["devices"].items() if d.get("platform") == "mac"}
    for name, got in where.items():
        repo, file = name.split(" ", 1)
        file, _, at = file.partition("@")
        revision = f" --revision {shlex.quote(at)}" if at else ""
        said, then = "; ".join(dict.fromkeys(f"{dev}: {words}" for dev, words in got)), "its rows run by themselves in the next night of the week that finds the file"
        if name in away:
            if name == away[0]:
                out.append(Finding("file:disk", True, f"{len(away)} model file{'s are' if len(away) > 1 else ' is'} on a disk that is not mounted, so the rows were left out: "
                                   f"{', '.join(away)}", here(f"python3 scripts/measured_files.py find {shlex.quote(repo)} {shlex.quote(file.removesuffix('/*'))}{revision}"),
                                   "not mounted", "it names the disk: plug that in; the rows run by themselves in the next night"))
            continue
        lists = [f for dev, words in got if dev in macs for f in re.findall(r"rows? of (\S+?)(?:,|$)", words)]
        if all(dev in macs for dev, _ in got) and lists:
            dev = macs[got[0][0]]
            part = next((p for p in [*(dev.get("parts") or []), *(dev.get("monthly") or [])] if lists[0] in (p.get("cells"), *(p.get("rungs") or []))), {})
            catalog = part.get("extra_catalog") or (dev.get("env") or {}).get("BENCH_EXTRA_CATALOG")
            step = here(f"python3 scripts/prefetch_models.py {shlex.quote(lists[0])}" + (f" --extra-catalog {shlex.quote(catalog)}" if catalog else ""))
            then = "it fetches all that list lacks; the list is measured once more on a later day of this week, or with its next turn"
        elif file.endswith(".pte"):
            step = look("docs/executorch-arm-v1.md")
        else:       # a file that was cut short has its place in the cache, and is taken for whole without --force-download
            step = here(f"hf download {shlex.quote(repo)} " + ("--include " if file.endswith("/*") else "") + shlex.quote(file) + revision
                        + (" --force-download" if any("cut short" in words for _, words in got) else ""))
        alone = lists and all(dev in macs and LATER_TRY.search(words) for dev, words in got)       # tried again on a later day (once_more.py), and told when that fails too
        out.append(Finding(f"file:{repo} {file}", not alone, f"the model file {repo} {file} is not on this computer, so its rows were left out: {said}"
                           + ("; it is tried again by itself on a later day of the week" if alone else ""),
                           step, "not here", then))
    return out


def closes(r):
    """Whether a ledger line only tells how a firing ended that had nothing more to start: no sitting, and no failure by itself."""
    return r["verdict"] == "BUSY" and bool(CLOSES.match(r["words"]))


def lost_nights(schedule, key, since, seen, rows, fires, week=None):
    """[(time, cause, words)]: what kept the device from its runs since `since`, one entry a night: a sitting of a firing
    that ended otherwise than ok, a firing that ended (closes) with fewer runs than were planned for its night (`week`:
    Forecast), a firing that found it held or not there, a firing that died with it or never came, a choice that came too
    late for every run left, or
    every firing time it may be taken at went by while the firing before was still at work (CROWDED; only while the
    device had runs left, as the choice before says)."""
    def taken(r):       # a firing chose the phone for it
        return any(key in c.chosen and r["started"] - datetime.timedelta(seconds=30) <= c.at <= r["ended"] for c in seen)
    out, dev = {}, schedule["devices"][key]
    for r in rows:
        if r["started"] >= since and NO_START in r["words"] and r["device"] in (key, "auto"):
            out.setdefault(r["started"].date(), (r["started"], NO_START, begin(r["words"], 160)))
        if r["started"] < since or r["verdict"] == "OK":
            continue
        chosen = taken(r)
        if r["device"] == key and chosen and closes(r):
            begun = min([r["started"], *(c.at for c in seen if key in c.chosen and c.at.date() == r["started"].date())])
            ends = max(o["ended"] for o in rows if o["device"] == key and o["started"].date() == r["started"].date() and taken(o))
            less = week.short(key, begun, ends) if week else []
            some = any(o["device"] == key and o["verdict"] == "OK" and o["started"].date() == r["started"].date() for o in rows)
            if less:
                out.setdefault(r["started"].date(), (r["started"], SHORT if some else HELD if WAITED.search(r["words"]) else cause_of(r["words"]),
                                                     f"planned and not measured: {', '.join(less)}: {begin(r['words'], 160)}"))
        elif r["device"] == key and chosen:
            said = "; ".join(w for w, _ in signs_in(r))
            out.setdefault(r["started"].date(), (r["started"], said or cause_of(r["words"]),
                                                 f"{r['verdict']}: {begin(r['words'], 160)}" + (f" ({said})" if said else "")))
        elif r["device"] == "auto" and r["verdict"] == "DEVICE" and re.search(rf"\b{re.escape(key)}: ", r["words"]):
            out.setdefault(r["started"].date(), (r["started"], "the phone went away", f"DEVICE: {begin(r['words'], 160)}"))
    ran = {r["started"].date() for r in rows if r["device"] == key and r["verdict"] == "OK" and any(
        key in c.chosen and r["started"] - datetime.timedelta(seconds=30) <= c.at <= r["ended"] for c in seen)}
    for c in seen:
        state, detail = c.states.get(key, ("", ""))
        if c.at < since or c.at.date() in out or c.at.date() in ran or state not in ("busy", "not-ready"):
            continue
        if state == "busy" and OWN_SITTING.match(detail) and any(key in o.chosen and o.at.date() == c.at.date() for o in seen):
            continue        # what came of that sitting is told by its own line, or by the firing that left none
        out[c.at.date()] = ((c.at, HELD, f"held: {begin(detail.split(';')[0], 140)}") if state == "busy" else
                            (c.at, "not there", f"not ready: {begin(detail.split(';')[0], 140)}"))
    for c in seen:
        said = c.at >= since and c.at.date() not in out and c.at.date() not in ran and key in c.chosen and too_late(key, c.at)
        if said:
            out[c.at.date()] = (c.at, TOO_LATE, f"too late: {begin(said, 160)}")
    usable = collections.defaultdict(list)
    for due, what, words in fires:
        if due >= since and not job.outside_window(dev, due):
            usable[due.date()].append((due, what, words))
    for d, got in usable.items():
        if d in out or d in ran:
            continue
        gone = next((f for f in got if f[1] == "missing" or f[1] == "died" and f"chose {key} " in f[2]), None)
        said = next((c.states[key][1] for c in reversed(seen) if c.at <= got[-1][0] and key in c.states), "")
        if gone:
            out[d] = (gone[0], NO_FIRING if gone[1] == "missing" else NO_LINE, gone[2])
        elif all(f[1] == "absorbed" for f in got) and "pending this week" in said:
            out[d] = (got[-1][0], CROWDED, f"no turn at {got[-1][0]:%H:%M}: {got[-1][2]}")
    return sorted(out.values())


# the timers a device has beside its firing of the night, by the end of their label: (whether a person is needed when launchd does not hold it, what
# is missing then). The evening step stands in timer_findings: it depends on the schedule
TIMERS = {"day": (False, "nothing measures {k} by day; its nights go on"),
          "files": (False, "nobody looks at the files of {k}'s next lists the day before; its firing fetches what is missing itself"),
          "release": (False, "no release morning of {k} begins; a new release waits for its weekday")}


def timer_kind(label, k):
    """"evening" of <the label of the device's own firing>.evening, "" for that firing itself."""
    return label[len(job.firing_label(k)):].lstrip(".")


def timers(schedule):
    """[(label, phone or None)]: every launchd agent this checkout's own generator makes, and the firings of the slots."""
    out = {job.firing_label(k): k for k in [None, *dict.fromkeys(s["only"] for s in schedule.get("slots") or [] if s.get("only"))]}
    out.update({row[0]: row[1] for row in plist_maker.all_firings(schedule)} if plist_maker else {})
    return list(out.items())


def timer_findings(schedule, probes):
    """The agents launchd does not hold. Those that are off on purpose stand in ops/local-paths.json "timers_off": their
    names after the common part of the label ("shared" for the one without), with spaces between them."""
    out, off = [], set(job.local_path("timers_off").replace(",", " ").split())
    for label, k in timers(schedule):
        name = label[len(job.FIRING_LABEL):].lstrip(".") or "shared"
        if name in off or probes.loaded(label) is not False:
            continue
        phone = schedule["devices"].get(k, {}).get("platform") in ("android", "iphone")
        kind = timer_kind(label, k)
        if kind in TIMERS:
            person, words = TIMERS[kind][0], TIMERS[kind][1].format(k=k)
        elif kind == "evening":
            alone = bool(schedule.get("no_send_window"))
            person, words = alone, f"no model file is sent ahead to {k} in the evening, " + (
                "and the night sends none itself (no_send_window)" if alone else "the night sends its files itself")
        elif kind:
            person, words = True, f"scripts/dashboard_plists.py makes it for {k}, and what it does stays undone"
        elif k is None:
            person, words = True, "nothing fires at night"
        else:       # the shared firing takes a phone without a firing of its own, and no computer
            person, words = not phone, f"the shared firing takes {k}" if phone else f"nothing measures {k}, the shared firing takes phones only"
        out.append(Finding(f"agent:{label}", person, f"launchd does not hold {label}: {words}", *plists(probes, label, "not loaded")))
    return out


def checkout_finding(schedule, now, probes):
    """The firings run the scripts and lists of this checkout. That it was not brought to main's newest ones, or stands on
    a commit main does not have, shows in no result: one line on the first morning after such a night, a person from the second on."""
    c = probes.checkout()
    if not c or not (c["own"] or c["missing"]):
        return []
    evening = datetime.datetime.combine(now.date() - datetime.timedelta(days=1), evening_from(schedule) or datetime.time(20, 30))
    since = datetime.datetime.fromtimestamp(max(c["moved"] or 0, c["own"][0][0]) if c["own"] else c["missing"][0][0])
    if since >= evening:
        return []
    which = "scripts/, matrices/ or ops/"
    n, first = (len(c["own"]), c["own"][0]) if c["own"] else (len(c["missing"]), c["missing"][0])
    some = f"{n} commit{'' if n == 1 else 's'}"
    if c["own"]:
        said = f"since {since:%m-%d %H:%M} this checkout has {some} that main does not have and that change {which}"
        step, then = here(f"git log --oneline origin/main..HEAD -- {' '.join(RUNS_FROM)}"), "what it lists goes to main, or the checkout goes back to main; in the daytime, while nothing is measured"
    else:
        said = f"this checkout lacks {some} of main that change {which}"
        step, then = here("git pull --ff-only"), "in the daytime, while nothing is measured: the next firing runs with them"
    return [Finding("checkout", since < evening - datetime.timedelta(days=1), f"{said}, the first of {datetime.datetime.fromtimestamp(first[0]):%m-%d %H:%M} "
                    f"({first[1]} {job.one_line(first[2], 80)}): the night ran the scripts and lists of this checkout", step, "own" if c["own"] else "behind", then)]


def keys_missing():
    """The KEYS that are not set and that the job of this checkout knows, in one line, or ""."""
    text = "\n".join(read_lines(job.__file__))
    off = [f"{k} ({what})" for k, what in KEYS.items() if not (job.timing_run_file() if k == "mac_timing_lock" else job.local_path(k))
           and (k == "morning_call" or f'"{k}"' in text)]
    return f"off because the key is missing in ops/local-paths.json: {', '.join(off)}" if off else ""


def evening_steps(schedule, start, rows, now, cut):
    """([line], [(phone, line)] of those that never came): how the evening step of each phone with a firing of its own ended
    (`--evening-send`: the night's missing model files sent ahead), from its ledger line (`rows`), else from its log,
    <date>-<key>-evening.log. `start`: {phone: since when it has timers of its own}. A step that never came
    needs a person only where the night may send no model file itself (no_send_window)."""
    out, gone, at = [], [], evening_from(schedule)
    out += [f"{r['device']}: the evening step of {day(r['started'])}: {r['verdict']}, {r['started']:%H:%M}-{r['ended']:%H:%M}: {begin(r['words'], 300)}"
            for r in rows if r["ended"] >= cut]
    if at is None:
        return out, gone
    has = {k for label, k in timers(schedule) if timer_kind(label, k) == "evening"}
    for key in (k for k in start if k in has):
        for n in range((now.date() - cut.date()).days, -1, -1):
            due = datetime.datetime.combine(now.date() - datetime.timedelta(days=n), at)
            if not max(cut, start[key]) <= due <= now - datetime.timedelta(minutes=LATE_START_MIN) or any(
                    r["device"] == key and r["started"].date() == due.date() for r in rows):
                continue
            lines = [x for x in stamped(os.path.join(job.LOG_DIR, f"{due:%F}-{key}-evening.log"), now) if x[0] >= due - datetime.timedelta(minutes=1)]
            if lines:
                out.append(f"{key}: the evening step of {day(due)} {due:%H:%M}: {job.one_line(lines[-1][1], 200)} ({lines[-1][0]:%H:%M})")
            else:
                gone.append((key, f"{key}: the evening step of {day(due)} {due:%H:%M} never came (is {job.firing_label(key)}.evening loaded?)"))
    return out, gone


# ---------------------------------------------------------------- one run of the check, one state of what it reads

OPEN = io.open
ANSWERS = {}       # only while build() runs: {what was asked: (the question, the answer, what it broke with)}


def told(*args, **more):
    """What tells one question from another: a text, a number or a time by what it says, a table by being the same one."""
    return *(id(x) if isinstance(x, (dict, list, set, tuple)) else str(x) for x in (*args, *more.values())), *more


# the job's functions that read a file, or work over all records of it: {name: what tells its questions apart}
READERS = {**dict.fromkeys(("load_rows", "load_cells", "read_session_json", "has_row", "schedule_at"), told),
           "device_sessions": lambda schedule, *tables, **more: (*((k, d.get("platform"), d.get("identifier"), d.get("ddp_id")) for k, d in schedule["devices"].items()), *told(*tables, **more)),
           "built_forms": lambda rows, device, gone=(): (id(rows), device, str(gone)),
           "_typical": lambda s, own, key=None, st=None: (id(s.hist), str(own), str(key), str(st.replies_of(key[0]) if key and st is not None else None))}      # the phone's median launch


def kept(key, question, answer):
    """The answer to `key`, worked out at the first question of a run of the check. The question is kept with it: a table is known by its id."""
    if key not in ANSWERS:
        try:
            ANSWERS[key] = question, answer(), None
        except (OSError, ValueError) as e:
            ANSWERS[key] = question, None, e
    _, got, broke = ANSWERS[key]
    if broke:
        raise broke
    return got


def first_open(path, mode="r", buffering=-1, encoding=None, errors=None, newline=None, **more):
    """open() while build() runs: a file of this checkout that is read again is as it was the first time, whichever module reads it. One that the check itself
    writes is read anew."""
    name = os.path.abspath(path) if isinstance(path, (str, os.PathLike)) else ""
    if not name.startswith(ROOT + os.sep) or set(mode) & set("wax+"):
        ANSWERS.pop(("open", name), None)
        return OPEN(path, mode, buffering, encoding, errors, newline, **more)

    def held():
        with OPEN(path, "rb") as fh:
            return fh.read()
    raw = io.BytesIO(kept(("open", name), path, held))
    return raw if "b" in mode else io.TextIOWrapper(raw, encoding=encoding, errors=errors, newline=newline)


def one_state(build):
    """build() on one state of the files it reads, each read once. The looks ahead over the week ask the job's functions for every night of every phone, and each
    time they would read the summary, a list or a SESSION.json again: they answer from memory."""
    @functools.wraps(build)
    def run(*args, **more):
        places, times, plain = [(m, n, getattr(m, n)) for m in (job, job.hold_eta, job.hold_eta.Sitting) for n in READERS if hasattr(m, n)], job.parse_ts, (builtins.open, io.open)

        def asked(n, f):
            return functools.wraps(f)(lambda *a, **k: kept((f, *READERS[n](*a, **k)), (a, k), lambda: f(*a, **k)))
        ANSWERS.clear()
        try:
            builtins.open = io.open = first_open
            job.parse_ts = functools.lru_cache(None)(times)
            for m, n, f in places:
                setattr(m, n, asked(n, f))
            return build(*args, **more)
        finally:
            builtins.open, io.open = plain
            job.parse_ts = times
            for m, n, f in places:
                setattr(m, n, f)
            ANSWERS.clear()
    return run


# ---------------------------------------------------------------- the week run forward

def known_now():
    """What the records say now, for the job's functions that ask what a week still lacks (week_state, sitting_part,
    sitting_left): read once for all the nights that are asked for. The records of a session whose SESSION.json cannot be read are left out:
    a session without one is taken for a run by hand that covers the whole week."""
    for f in glob.glob(os.path.join(ROOT, "results", "raw", "*", "SESSION.json")):
        read_json(f, {})
    dumb = {os.path.dirname(n) for n in UNREAD if n.startswith("results/raw/")}
    f = os.path.join(ROOT, RECORDS)
    if not os.path.exists(f) or not os.path.getsize(f):        # the table has a head from its first day on: this is no week without a run
        UNREAD.setdefault(RECORDS, "it is empty" if os.path.exists(f) else "it is gone")
    rows, forms = [r for r in each(RECORDS, job.load_rows, other=[]) if r["campaign"] not in dumb], {}

    def forms_there(key, dev):
        if key not in forms:
            forms[key] = hold_eta.built_forms(rows, dev["identifier"], hold_eta.files_gone(job.LOG_DIR, key))
        return forms[key]
    job.forms_there = forms_there
    # (render_dashboard's own reader stops at a SESSION.json that holds something else than an object)
    return dict(rows=rows, admitted=(job.load_admission(job.regression_watch.load_admission(ROOT)) if dumb else job.load_admission()),
                skip=job.regression_watch.retake_sitting_dirs(ROOT), session_cells=job.load_session_cells(), session_gate=job.load_session_gate())


def without_records(week, monday):
    """The lines about this week's runs whose folder is not in this checkout, `week`: Forecast. One for those the last commit has
    (gone_runs.taken_away: no clone that was made without them), one for those that are nowhere."""
    def of_week(runs):
        return {c: f"{naive(t):%m-%d}" for got in runs.values() for t, c in got if naive(t) >= naive(monday)}

    def line(kind, runs, days, then):
        names = ", ".join(os.path.basename(c) for c in runs)
        what = f"a run of {days[runs[0]]} has" if len(runs) == 1 else f"{len(runs)} runs of this week have"
        return Finding(f"gone:{kind}", False, f"{what} no records here: {names}{then}", "", "")
    out, lost, days = [], of_week(week.lost), of_week(week.sessions)
    away = sorted(job.gone_runs.taken_away(ROOT, list(days)))
    if lost:
        why = job.gone_runs.unavailable(ROOT, lost) or "the last commit has none either"
        out.append(line("nowhere", sorted(lost), lost, f"; {why}, so no list counts as done by it and the week runs what it lacks"))
    if away:
        out.append(line("here", away, days, f"; the week counts by the last commit, which has them: `git checkout HEAD -- {' '.join(away)}` brings them back"))
    return out


def night_runs(schedule, key, dev, start, known, made):
    """[(Part, when it ends)]: the payload runs a firing of the phone at `start` makes, in the job's own order: the runs the
    week `start` falls in still lacks then, each that ends by the release_by after `start` as the evening step counts them
    (dashboard_job.night_plan: one that would end too late is passed over; no send counted). `known`: known_now(); `made`: the cells files a
    night before this one is taken to make. The phone is not asked: a side build it lacks is a finding of its own.
    schedule.json for_now counts by the time the night begins, as in the job."""
    schedule = job.schedule_at(schedule, start)
    at, dev = start.astimezone(), schedule["devices"][key]
    sessions = job.device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]
    if job.week_state(schedule, dev, sessions, known["session_cells"], job.week_start(at), known["session_gate"])[0]:
        return []
    args = argparse.Namespace(**dict(vars(ARGS), cells=None, one_part=True, skip_tonight=set(made), nights_before=set(made)))
    args.part_entry = job.sitting_part(schedule, key, dev, args, now=at, **known)[0]
    args.week_left = job.sitting_left(schedule, key, dev, args, now=at, **known)
    args.rerun_files = job.week_reruns(schedule, key, dev, args.week_left, start.date().isoformat())
    info = {"window_halves": True, "side_build_missing": {}} if dev.get("split") else {"side_build_missing": {}}
    deadline, t, out = job.release_deadline(dev, start), start, []
    s = job.planned_sitting(schedule, key, dev, args, info, deadline, send=False, start=start)
    for p in job.payload_plan(schedule, dev, args, info):
        if p.cells in made or p.cells in info.get("long", ()):      # too long for a night: the others run
            continue
        before, need = job.first_need(s, p.cells)
        wait = hold_eta.CAP_WAIT_S if out and dev["platform"] == "android" else 0.0
        end = t + datetime.timedelta(seconds=(before if not out else wait) + need + hold_eta.GATE_RESERVE_S)
        if deadline is not None and end > deadline:
            continue
        t = end
        out.append((p, t))
    return out


class Forecast:
    """The rest of the week by the job's own planning. `known`: known_now(), whose deferred re-runs are left
    out (the job would write their list; the report names them itself). Which newer releases a session has numbers of
    stays: a list that owes them goes before all others."""

    def __init__(self, schedule, known, probes, now, own=None):
        self.schedule, self.devices = schedule, schedule["devices"]
        self.now = now
        self.known = dict(known, session_gate={c: {"releases": g["releases"]} for c, g in known["session_gate"].items() if g.get("releases")})
        self.lost = {}
        self.sessions = job.device_sessions(schedule, known["rows"], known["admitted"], known["skip"], lost=self.lost)
        self.own = own if own is not None else {
            k: v["loaded"] for k, v in job.own_firings(schedule, loaded=lambda label: bool(probes.loaded(label))).items()}
        self.probes, self.new = probes, set()       # new: the lists that came into this checkout since the week began
        self.since = {}     # when a phone's own firing was put in place: before that the shared one took it
        self.phones = [k for k, d in self.devices.items()
                       if d.get("platform") in job.FIRING_PLATFORMS and d.get("auto") is not False]
        self.lengths, self.plans = {}, {}

        def once(log_dir, key, before=None, n=hold_eta.HISTORY_LOGS, want=None, deep=hold_eta.HISTORY_DEEP):
            # every run of the device's week is asked for at once: the logs are read one time
            if key not in self.lengths:
                self.lengths[key] = HISTORY(log_dir, key, before=before, n=n, deep=deep,
                                            want=set(want or ()) | {f"matrix|{c}" for c in self.tags(key)})
            return self.lengths[key]
        job.hold_eta.history = once

    def tags(self, key):
        """{cells file: tag} of every list of the device: its week's as it is now, the standing one's, and those of a
        change for some days (schedule.json for_now) whose nights are over."""
        return {f: t for at in (datetime.datetime.min, datetime.datetime.max, self.now) for f, t in self.week_cells(key, at).items()}

    @property
    def today(self):
        """{device: its entry of the schedule} as a sitting that begins now runs it."""
        return job.schedule_at(self.schedule, self.now)["devices"]

    def week_cells(self, key, at=None):
        """{cells file: tag} of the device's week for a firing at `at` (now), in its order."""
        at = at or self.now
        dev = job.schedule_at(self.schedule, at)["devices"][key]
        parts = job.device_parts(dev)
        if parts:
            return {p["cells"]: p["tag"] for p in parts}
        extras = {e["cells"]: e for e in dev.get("extra_cells") or []}
        files = [h["cells"] for h in dev.get("split") or []] or [dev.get("cells") or self.schedule["cells"]]
        return {f: job.run_tag(f, extras) if dev.get("split") or f in extras else "set" for f in [*files, *extras]}

    def left(self, key, monday, at=None):
        """{cells file: tag} of the runs with no admitted session since `monday`, of those the week holds at `at` (now)."""
        at = at or self.now
        schedule, cells = job.schedule_at(self.schedule, at), self.week_cells(key, at)
        dev = schedule["devices"][key]
        parts = job.device_parts(dev)
        if parts:
            covered = job.part_sessions(parts, self.sessions[key], self.known["session_cells"], schedule.get("cells"))
            todo = job.parts_pending(parts, covered, monday)
            return {f: t for f, t in cells.items() if t in todo}
        left = job.plan_left(schedule, dev, self.sessions[key], self.known["session_cells"], monday)
        split = [h["cells"] for h in dev.get("split") or []]
        whole = split or [f for f in cells if cells[f] == "set"]
        rest = whole if left["set"] == "whole" else left["set"] or []
        return {f: t for f, t in cells.items() if f in rest or f in left["extras"]}

    def night(self, key, start, made, known, of=None):
        """[(cells file, tag, end)] one firing of the device makes from `start` (`of`: by another schedule than today's)."""
        schedule, out, at = job.schedule_at(of or self.schedule, start), [], start      # the time the firing begins counts, for all of the night
        dev = schedule["devices"][key]
        if job.outside_window(dev, start):
            return out
        while True:
            runs = night_runs(schedule, key, dev, at, known, made | {f for f, _, _ in out})
            out += [(p.cells, p.tag, end) for p, end in runs]
            if not runs or not job.device_parts(dev):
                return out
            at = runs[-1][1]      # a device in parts is planned one part at a time

    def under_way(self, now, seen, rows, probes, young):
        """{key: (firing, {cells file: tag}, when it ends)} of the sittings a firing began and that run now: a run of theirs has no
        session yet and is not lost. The runs: the one whose records are there without a session (`young`: campaign dirs), and
        what the job's plan holds from the end of the firing's last whole run on. A sitting with its ledger line (`rows`) is over,
        though its post still runs."""
        out = {}
        for k in (k for k in self.phones if probes.running(k)):
            c = next((c for c in reversed(seen) if k in c.chosen and now - c.at < datetime.timedelta(hours=12)), None)
            if c is None:       # begun by hand: which list it measures is not known here
                continue
            if any(r["device"] == k and r["ended"] >= c.at and not r["words"].startswith("retake ") for r in rows):
                continue
            at = max([c.at] + [naive(t) for t, _ in self.sessions[k] if c.at <= naive(t) <= now])
            runs = self.night(k, at, set(), self.known)
            files = {f: t for f, t in self.week_cells(k, c.at).items() if any(f"-{k}-{t}-" in name for name in young)}
            out[k] = (c.only, {**files, **{f: t for f, t, _ in runs}}, max([now] + [end for _, _, end in runs]))
        return out

    def forward(self, start, known, last, until=None, running=None):
        """{key: {cells file: the night it is expected}} from `start` to the week's end, each firing as the job takes it:
        an own firing its phone, the shared one the phone measured longest ago whose first run still fits (`last`: key ->
        its last session), no firing while its last one is at work. `until`: only the firings up to then. `running`: what
        is measured at `start` (under_way)."""
        end = job.week_start(start) + datetime.timedelta(days=7)
        first, final = start - datetime.timedelta(minutes=1), until or end - datetime.timedelta(minutes=1)
        made = {k: {} for k in self.phones}
        last, busy = dict(last), {}
        for k, (only, files, end) in (running or {}).items():
            made[k], busy[only], last[k] = dict.fromkeys(files, start), end, end
        for t, only in sorted([(t, k) for k in [None, *self.own] for t in slot_times(self.schedule, k, first, final)],
                              key=lambda x: (x[0], x[1] or "")):
            own = {k for k in self.phones if self.own.get(k) and t >= self.since.get(k, t)}
            if only is None:
                keys = sorted((k for k in self.phones if k not in own), key=lambda k: (last.get(k) is not None, last.get(k) or t))
            elif only in own:
                keys = [only]
            else:
                continue
            if busy.get(only, start) > t:
                continue
            for k in keys:
                runs = self.night(k, t, set(made[k]), known)
                if runs:
                    made[k].update({f: t for f, _, _ in runs})
                    busy[only] = last[k] = runs[-1][2]
                    break
        return made

    def due(self, key, start):
        """{cells file: tag}: what the job's plan held for the firing of the phone at `start`, as things stood then: by the schedule
        this checkout had, else by today's without the lists that came later."""
        if (key, start) not in self.plans:
            known = dict(self.known, rows=[r for r in self.known["rows"] if (job.parse_ts(r["timestamp"]) or start.astimezone()) < start.astimezone()])
            then = self.probes.schedule_on(start) if self.probes else None
            try:
                if then:
                    job.device_ids.merge(then["devices"])
                got = self.night(key, start, set(), known, then) if then else None
            except Exception:       # noqa: BLE001 - an old schedule and today's code: whatever breaks there, the sheet is made
                got = None
            if got is None:
                got = self.night(key, start, self.probes.new_lists(start) if self.probes else set(), known)
            self.plans[key, start] = {f: t for f, t, _ in got}
        return self.plans[key, start]

    def short(self, key, start, end):
        """[tags] of due() that were not measured until `end`. None when as many others came in their place: the night was full,
        and the week takes the rest up."""
        plan, made = self.due(key, start), {self.known["session_cells"].get(c, c) for t, c in self.sessions[key] if start <= naive(t) <= end}
        return [t for f, t in plan.items() if f not in made] if len(made) < len(plan) else []

    def cost(self, plan):
        """[(name, [phones])], one entry a firing whose phones share its nights, and in plan[k]["lost"] the runs lost nights cost.
        A list that is new this week is none of them: the nights before it came could not have measured it."""
        shared = [k for k in plan if not self.own.get(k)]
        groups = ([("the phones", shared)] if shared else []) + [(k, [k]) for k in plan if self.own.get(k)]
        for _, group in groups:
            extra = sum(len(set(plan[k]["missing"]) - self.new) - len(set(plan[k]["never"]) - self.new) for k in group)
            for k in group:
                plan[k]["lost"] = [f for f in plan[k]["missing"] if f not in plan[k]["never"] and f not in self.new] if extra > 0 else []
        return groups

    def planned(self, start, now):
        """{key: [cells files]}: what the job's plan held for the firings between `start` and `now`, as things stood at
        `start`."""
        known = dict(self.known, rows=[r for r in self.known["rows"] if (job.parse_ts(r["timestamp"]) or now.astimezone()) < start.astimezone()])
        last = {k: next((naive(t) for t, _ in s if naive(t) < start), None) for k, s in self.sessions.items()}
        return {k: list(v) for k, v in self.forward(start, known, last, until=now).items()}

    def too_long(self, key, f, monday, known):
        """Whether a run fits into no firing of the phone in a whole week, though it is the only one left."""
        times = slot_times(self.schedule, key if self.own.get(key) else None, monday - datetime.timedelta(minutes=1), monday + datetime.timedelta(days=7, minutes=-1))
        rest = {x for t in times for x in self.week_cells(key, t) if x != f}
        return bool(times) and not any(f == x for t in {t.time(): t for t in times}.values() for x, _, _ in self.night(key, t, rest, known))

    def compare(self, now, running=None):
        """{key: {"left": {file: tag}, "expected": {file: night}, "missing": [tags], "never": [tags], "long": [tags]}}: the week from now
        (`running`: under_way), and what a week with nothing lost would have left out all the same (`never`; `long`: those that no week has room for)."""
        monday = job.week_start(now)
        self.new = self.probes.new_lists(monday) if self.probes else set()
        last = {k: naive(s[0][0]) if s else None for k, s in self.sessions.items()}
        before = {k: next((naive(t) for t, _ in s if naive(t) < monday), None) for k, s in self.sessions.items()}
        real = self.forward(now, self.known, last, running=running)
        clean = dict(self.known, rows=[r for r in self.known["rows"] if (job.parse_ts(r["timestamp"]) or now.astimezone())
                                       < monday.astimezone()])
        ideal = self.forward(monday, clean, before)
        out = {}
        for k in self.phones:
            cells, every = self.week_cells(k, now), self.tags(k)
            # a list that rests today and runs again later this week is left too: the forecast has it
            left = {**self.left(k, monday.astimezone(), now), **{f: every[f] for f in real[k]}}
            out[k] = {"left": left, "expected": {f: t for f, t in real[k].items() if f in left},
                      "missing": [f for f in left if f not in real[k]], "never": [f for f in cells if f not in ideal[k]]}
            out[k]["long"] = [f for f in out[k]["never"] if f in out[k]["missing"] and self.too_long(k, f, monday, clean)]
        return out


# ---------------------------------------------------------------- the sessions, and what holds them back

def load_sessions(since, top=None):
    """{campaign dir name: its SESSION.json, "at": when it ended} of the sittings that ended since `since`."""
    out = {}
    first = f"{since - datetime.timedelta(days=1):%F}"
    own = job.own_lists()       # the list as the schedule spells it: the plan is asked by that name
    local = job.gone_runs.sessions(top or ROOT)
    committed = job.gone_runs.of_commit(ROOT) if top is None else {}
    for camp in sorted(local.keys() | committed.keys()):
        name = os.path.basename(camp)
        if name[:10] < first or job.DASHBOARD_CAMPAIGN not in name:
            continue
        d = read_json(local[camp], {}) if camp in local else committed[camp]
        if d.get("campaign") in committed and d["campaign"] != camp:
            continue   # the same sitting under a new name
        if when(d.get("ended")) and when(d["ended"]) >= since:
            # a list that is only for the spread by chance has run, though no table takes its numbers
            out[name] = dict(d, at=when(d["ended"]), cells=own.get(f"results/raw/{name}", d.get("cells")), admitted=bool(d.get("admitted") or d.get("spread_only")))
    return out


def no_lines_beside(key, dev, sessions, monday):
    """[one line]: the lists of a phone that ran this week without their lines of a newer release beside the pinned ones, for want
    of room, time or a turn (scripts/beside_turns.py), unless another run of the week measured those lines. [] for none."""
    measured, waits = set(), {}
    for name, d in sorted(sessions.items(), key=lambda x: x[1]["at"]):
        if d.get("device_key") != key or d.get("phase") != "payload" or not d.get("admitted") or d["at"] < monday:
            continue
        left = {said["beside"]: said["cause"] for ln in d.get("skipped") or [] if isinstance(ln, str) and (said := beside_guard.read_line(ln))}
        for release, lines in job.beside_lines(d.get("cells") or "", dev).items():
            lines = {(release, line) for line in lines}
            if release not in left:
                measured |= lines
            elif left[release] in beside_guard.WAITS:
                waits[run_tag(name, d), release] = (left[release], lines)
    said = collections.defaultdict(list)
    for (tag, _), (cause, lines) in waits.items():
        if not lines <= measured and tag not in said[beside_guard.WAITS[cause]]:
            said[beside_guard.WAITS[cause]].append(tag)
    words = "; ".join(f"{', '.join(tags)}: {why}" for why, tags in said.items() if tags)
    return [f"{key}: no lines beside this week for {words}"] if words else []


def run_tag(name, d):
    """The run a payload campaign dir measured: "b1" of <date>-dashboard-v1-<key>-b1-android."""
    rest = name.split(job.DASHBOARD_CAMPAIGN, 1)[-1]
    rest = re.sub(r"-(android|ios|mac)$", "", rest)
    key = d.get("device_key") or ""
    return (rest[len(key):] if rest.startswith(key) else rest).strip("-") or "set"


def second_try_cut(key, sessions, monday, cut):
    """The words for the rows of the phone's lists that were due once more this week (dashboard_job.runs_once) and whose run was
    ended in the middle too, since `cut`: they are not tried a third time."""
    mine = [(n, d) for n, d in sessions.items() if d.get("device_key") == key and d.get("phase") == "payload" and d["at"] >= monday]
    out = []
    for n, d in mine:
        carried = d.get("carries") or []
        if d["at"] < cut or not carried or not job.runs_once(d.get("cells") or "") or d.get("verdict") not in ("TIMEOUT", "DEVICE"):
            continue
        of = [run_tag(m, e) for m, e in mine if e["at"] < d["at"] and set(job.not_run.due(e, job.not_run.ONCE)) & set(carried)]
        out.append(f"{key}: the second try of {len(carried)} row{'s' if len(carried) > 1 else ''} of {' and '.join(dict.fromkeys(of)) or 'its lists'} "
                   f"was ended on {day(d['at'])} too ({'the time limit' if d['verdict'] == 'TIMEOUT' else 'the phone went away'}): they wait "
                   "for next week's list")
    return out


def measured_again(week, key, monday, known):
    """The rows of a phone that wait for another measurement and are measured together with the engine they are compared with
    (job.rerun_sets; the second run for a drop in speed: retakes.json "together"), in words, or "". `known`: known_now(), the week's own
    leaves out what sessions left open."""
    home, watch = {}, job.regression_watch
    rows = job.week_rerun(week.sessions[key], known["session_cells"], monday.astimezone(), known["session_gate"], dev=week.today[key], home=home)
    said = [words for _, _, _, _, words, _ in job.rerun_sets(key, week.today[key], {"rerun": rows, "rerun_home": home}) if words]
    try:
        said += [e["together"] for e in watch.load_state(job.LOG_DIR, watch.RETAKES)
                 if e.get("device") == key and e.get("status") == "pending" and e.get("together")]
    except watch.Config:        # said by its own finding
        pass
    return f"again, all engines in one run: {', '.join(dict.fromkeys(said))}" if said else ""


def limit_cuts(week, key):
    """[(tag, how often, words)] of the lists of the phone's week whose time limit has ended them twice or more since their last
    whole run (hold_eta.history "stopped_alone": runs with the lines of a newer release do not count, those lines go first)."""
    lengths, out = job.hold_eta.history(job.LOG_DIR, key), []
    for f, tag in week.week_cells(key).items():
        n, whole = lengths["stopped_alone"].get(f"matrix|{f}", 0), lengths["rounds"].get(f"matrix|{f}")
        if n >= 2:
            took = f"its last whole run took {hold_eta.fmt_span(whole[0])}" if whole else "no whole run of it is on record"
            out.append((tag, n, f"{took}, the run that was ended last had {hold_eta.fmt_span(lengths['limit'][f'matrix|{f}'])}"))
    return out


def weekly_files(schedule):
    out = {schedule.get("cells")}
    changed = job.schedule_at(schedule, datetime.datetime.min)["devices"]       # with the lists of a change for some days
    for dev in [*schedule["devices"].values(), *changed.values()]:
        out.add(dev.get("cells"))
        for field in job.LIST_FIELDS:
            for e in dev.get(field) or []:
                out |= {e["cells"], *(e.get("rungs") or [])}
    return out - {None}


def held_list(now, top=ROOT, cut=None):
    """(what the post of a checkout holds back, as its own list has it: held_rows.listing, each with "kind" "row" or "sitting"; the
    campaign dirs a sitting of that list names or a person kept back for good). Without that list, or when it cannot be
    read: nothing, and the HOLD lines of the post's ledger are read."""
    try:
        entries = held_rows.load(top)
        kinds = {e["id"]: e.get("kind") for e in entries}
        listed = [x for x in held_rows.listing(top, now) if not x.get("finding")] + held_rows.release_findings(top, now, cut)
        out = [dict(x, kind=kinds.get(x["id"]), since=when(x["since"]) or now) for x in listed]
        for x in out:
            if x["person"]:
                x["step"], x["then"] = typed(x["step"], "logs/dashboard-job/autopilot-ledger.tsv", top)
        return out, {d for e in entries if e.get("status") in ("again", "person", "back") for d in e.get("dirs") or []}
    except (AttributeError, OSError, ValueError, KeyError, TypeError) as e:
        if not isinstance(e, AttributeError):       # that one is an older held_rows
            file = getattr(held_rows, "STATE_REL", None)
            UNREAD.setdefault((file if top == ROOT else os.path.join(top, file)) if isinstance(file, str) else "the post's own list of what it holds back", job.one_line(e, 200))
        return [], set()


def with_held(said):
    """The held dirs that a post's own one stays here with, from its push_bench column."""
    found = re.match(r"not pushed: held since \w+ commit \(REVIEW\.md in ([^)]+)\)", said)
    return found.group(1).split(", ") if found else []


ANOTHER_NIGHT = "nothing: another night or the weekly run measures it again"


def raw(names):
    """Campaign dirs as dashboard_post takes them: by their path."""
    return " ".join(f"results/raw/{n}" for n in names.split())


def review_rows(top, name, rule):
    """[(engine, model, newer release or None)] of the rows the findings of `rule` name in a session's REVIEW.md. The detail alone is read: the
    advice behind it names files and models of its own. The stamps of an engine name no model."""
    path, out = os.path.join(top, "results", "raw", name, "REVIEW.md"), []
    for ln in read_lines(path) if os.path.exists(path) else []:
        if f" | `{rule}` | " not in ln:
            continue
        detail = ln.split(f" | `{rule}` | ", 1)[1].rsplit(" | ", 1)[0]
        newer = re.search(r"\bbeside=([^\s;,)]+)", detail)
        row = None if rule == "engine-stamp" else next((m for m in ROW_NAMED.finditer(detail) if not NO_MODEL.search(m.group(2))), None)
        if newer or row:
            out.append((*(row.groups() if row else ("", "")), newer.group(1) if newer else None))
        elif rule == "engine-stamp" and ": " in detail:
            out.append((detail.split(": ")[0], "", None))
    return out


def held_for(top, name, k, rule, tag):
    """The causes of a hold of the session check, as narrow as its REVIEW.md names them: the engine and the model of each finding of the rule. A
    newer release whose row it was is two: what the release does, which its leaving the lists may have told, and that a sitting is held for it.
    Where nothing is named, the rule and the run."""
    out = []
    for engine, model, newer in review_rows(top, name, rule):
        out += [f"newer {newer}", f"held for {newer}"] if newer else [f"{k}: {rule}: {' '.join(filter(None, (engine, model)))}"]
    return list(dict.fromkeys(out)) or [f"{k}: {rule}: {tag}"]


def newer_rows(tag, key, sessions):
    """What the sittings of a phone say of a release they left out: how many times as long its launches took as the pinned ones beside them, and its rows; or ""."""
    guard, rows, times = job.beside_guard, [], []
    for d in sorted((d for d in sessions.values() if d.get("device_key") == key), key=lambda d: d["at"]):
        rows += [f"{x['arm']} {x['model']} {x['task']}" for x in map(guard.read_line, guard.lines_of(d, "skipped")) if x and x["beside"] == tag and x["cause"] in guard.LASTING]
        times += [n for m in map(guard.TIME.match, guard.newest(guard.lines_of(d, "beside"))) if m and m[2] == tag for n, fell in guard.read_slower(m[5]) if not fell]
    rows, times = list(dict.fromkeys(rows)), sorted(times)
    return (f", the middle launch {times[len(times) // 2]:.1f} times as long" if times and times[len(times) // 2] >= guard.SLOW_TIMES else "") + (
        f"; left out: {rows[0]}" + (f" and {len(rows) - 1} more" if len(rows) > 1 else "") if rows else "")


def newer_releases(rows, devices, now, cut, sessions):
    """What became of the newer releases measured beside the pinned ones, by the sittings' own lines -> ([lines of the night], [Finding],
    {(release, device)} left out for good). One that is left out for good is news and no call: the job did it by itself, and the pinned rows run on without it.
    A person is called when the job took more than one off within seven days (then something else is wrong), and for one that broke off on NEWER_TRIES nights
    of seven and is still on the lists. One that a later run of `sessions` measured on that phone is on its lists again."""
    lines, off, last, broke = [], collections.defaultdict(dict), {}, collections.defaultdict(dict)
    name = lambda k: ((devices.get(k) or {}).get("display") or k).replace("Galaxy ", "")        # noqa: E731
    for r in rows:
        for tag, n, of, words in NEWER.findall(r["words"]):
            gone, spent, why = NEWER_OFF.search(words), NEWER_TIME.search(words), re.split(r", left out ", words)[0]
            if gone and r["ended"] > now - datetime.timedelta(days=QUIET_DAYS + 1):
                off[tag].setdefault(r["device"], (gone.group(1) or f"{r['started']:%F}", why))
                last[tag, r["device"]] = max(r["ended"], last.get((tag, r["device"]), r["ended"]))
            if not gone and "left out for the rest of the sitting" in words and r["started"] > now - datetime.timedelta(days=QUIET_DAYS):
                broke[tag, r["device"]][r["started"].date()] = why, r["ended"]
            if gone or r["ended"] < cut:
                continue
            lines.append(f"{tag} on the {name(r['device'])}: all {of} lines ran" if int(n) >= int(of) else f"{tag} on the {name(r['device'])}: {n} of {of} lines; " + (
                f"newer releases had used up their {spent.group(1)} minutes of the night ({spent.group(2)} by this one)" if spent and spent.group(2) else
                f"another newer release had used up the {spent.group(1)} minutes of the night" if spent else f"{why}, the pinned rows ran on") + "; the next night measures it again")
    for (tag, k), at in last.items():
        if any(d.get("device_key") == k and tag in (d.get("releases") or ()) and d["at"] > at for d in sessions.values()):
            del off[tag][k]
    off = {tag: phones for tag, phones in off.items() if phones}
    found = []
    for tag, phones in off.items():
        (k, (_, why)), *_ = first = sorted(phones.items(), key=lambda x: x[1][0])
        found.append(Finding(f"newer:{tag}", False, f"{tag} is off the lists of {', '.join(f'{name(d)} (since {since[5:]})' for d, (since, _) in first)}: {why}{newer_rows(tag, k, sessions)}; "
                             "the job took it off by itself, the pinned release stands", "", ""))
    new = sorted((since, tag, k) for tag, phones in off.items() for since, k in [min((since, k) for k, (since, _) in phones.items())] if since > f"{now - datetime.timedelta(days=QUIET_DAYS):%F}")
    log = lambda k: look(f"logs/dashboard-job/{max(r['started'] for r in rows if r['device'] == k):%F}-{k}.log")        # noqa: E731
    if len(new) > 1:
        found.append(Finding("several:versions", True, f"{len(new)} newer versions were taken off lists within seven days: {', '.join(f'{tag} ({name(k)}, since {since[5:]})' for since, tag, k in new)}; "
                             "one can be at fault, for several there is another reason", log(new[-1][2]), "several", "what they have in common: the phone, the lists, or the way it is measured"))
    for (tag, k), nights in broke.items():
        why, at = nights[max(nights)]
        if len(nights) >= NEWER_TRIES and k not in off.get(tag, ()) and not any(        # not when it ran since
                d.get("device_key") == k and tag in (d.get("releases") or ()) and d["at"] > at for d in sessions.values()):
            found.append(Finding(f"sick:{tag}", True, f"{tag} broke off on the {name(k)} on {len(nights)} of the last {QUIET_DAYS} nights and is still on its lists: {why}", log(k), "on its lists",
                                 "the job takes a version off when the same cause comes back on a second night; this one costs time every night until a person takes it off"))
    return lines, found, {(tag, d) for tag, phones in off.items() for d in phones}


def held_now(schedule, now, sessions, rows, posts, probes, seen=(), top=None, cut=None):
    """What was captured and is not on main -> ([{"device", "what", "why", "since", "next", "person", "step", "then"}], by hand:
    [names]), or (None, []) when origin/main cannot be read. One place for both kinds: what the session check holds comes
    from the post's own list where that names it (held_list: a row that will be measured again by itself is nobody's
    step), else from the post ledger's HOLD lines; what never reached the post, or was committed
    and not pushed, is read here, whatever the reason: admitted, not on main and not held is always said. Of a sitting by
    hand (no firing of `seen` chose it) of a list that is not the week's only a refused push is a person's (every later
    push stands behind it); a hold of it is shown. A sitting whose list was measured again since, with that one on main,
    is no loss. A repeat of what moved (scripts/repeat_moved.py) is measured again by itself: only a refused push of one is a person's. That holds for a phone. A machine of its own has one
    morning for it (scripts/release_morning.py), so what is lost there is a person's like any list, and a list of what moved, which bears the
    week's cells file on Linux, does not stand for the whole one. `cut`: where the last sheet ended. `top`: another checkout, whose sessions, rows and posts these are: the phones fire by themselves from
    this checkout alone, so what is a phone's there was started by hand; what is a computer's is that checkout's work."""
    weekly = weekly_files(schedule)
    posts = [p for p in posts if not (p.get("note") or "").startswith(NEVER_BEGAN)]      # its sitting is owed as before
    posted = {n: p for p in posts for n in (p.get("dirs") or "").split()}     # the last post that had it

    def left_behind(n, d):
        """Whether the post of its sitting has been, without it: then none is to come."""
        mine = sitting_of(rows, d)
        return mine is not None and any(p["at"] >= d["at"] and any(m != n and m in sessions and sitting_of(rows, sessions[m]) is mine for m in (p.get("dirs") or "").split()) for p in posts)
    names = {n: d for n, d in sessions.items() if d.get("phase") == "payload" and d.get("admitted")
             and (n in posted or left_behind(n, d) or d["at"] <= now - datetime.timedelta(hours=POST_WAIT_H) and not (
                 top is None and now - d["at"] < datetime.timedelta(hours=POST_LONGEST_H) and probes.running(d.get("device_key"))))}     # its post waits or runs
    there = probes.on_main({n: d for n, d in sessions.items() if d.get("phase") == "payload" and d.get("admitted")})
    if there is None:
        return None, []

    def same(d):
        return d.get("device_key"), d.get("cells")
    newest = {}
    for n in there:
        d = sessions[n]
        if not d.get("release_again"):
            newest[same(d)] = max(d["at"], newest.get(same(d), d["at"]))
    out, listed = held_list(now, top or ROOT, cut) if held_rows else ([], set())
    by_hand = []
    for name, d in sorted(names.items(), key=lambda x: x[1]["at"]):
        if name in there or newest.get(same(d), d["at"]) > d["at"]:
            continue
        post = posted.get(name)
        row = sitting_of(rows, d)
        dev = schedule["devices"].get(d.get("device_key")) or {}
        fired = top is not None and dev.get("platform") not in job.FIRING_PLATFORMS or row and any(
            row["device"] in c.chosen and row["started"] - datetime.timedelta(seconds=30) <= c.at <= row["ended"] for c in seen)
        again = os.path.basename(d.get("cells") or "").startswith("repeat-")       # scripts/repeat_moved.py: another night measures it
        lost = again and dev.get("platform") in job.HOST_RUNNERS                    # a machine's one morning for it is over
        again = again and not lost
        trial = not fired and not lost and d.get("cells") not in weekly and not os.path.basename(d.get("cells") or "").startswith(("rerun-", "retake-"))
        if trial and post is None and not again:
            by_hand.append(name)
            continue
        dirs = post["dirs"] if post else " ".join(n for n, s in sorted(sessions.items(), key=lambda y: y[1]["at"]) if n == name or row
                                                  and s.get("device_key") == row["device"] and row["started"] <= s["at"] <= row["ended"])
        x = {"device": d.get("device_key"), "what": name, "since": d["at"], "next": "nothing before a person", "person": True}
        owed = post is None and top is None and next((o for o in job.owed_posts(d.get("device_key")) if f"results/raw/{name}" in o["dirs"]), None)
        route = dashboard_post.other.route(top or ROOT)
        key = route and route.matches(d)
        if key and not (post and re.search(r"=(HOLD|FAIL)\b", post.get("check") or "")):
            if name in listed:
                continue
            owed = next((o for o in job.owed_posts(key) if f"results/raw/{name}" in o["dirs"]), None)
            retry = owed and owed["tries"] < job.POST_TRIES
            x.update(why="waiting for the other repository", person=not retry,
                     next="the next firing tries again" if retry else "check the other repository and post again",
                     step=here(f"python3 scripts/dashboard_post.py {raw(dirs)}", top))
        elif owed and owed["tries"] < job.POST_TRIES:
            x.update(why="its post did not end", person=False, next="nothing, the next firing posts it by itself")
        elif post is None:
            ended = f": its sitting ended {row['verdict']}" if row and row["verdict"] != "OK" else ""
            fit = [n for n in dirs.split() if n not in sessions or sessions[n].get("admitted")       # one that was not admitted, or was cut, would hold them all
                   and (sessions[n].get("phase") != "payload" or whole(n, sessions[n], None, None))]
            x["causes"] = (f"{x['device']}: its sitting ended {row['verdict']}",) if ended else ()      # the third one is `repeat`
            x.update(why=f"never handed to the post{ended}", step=here(f"python3 scripts/dashboard_post.py {raw(' '.join(fit))} --allow-subset", top))
            if again:
                x.update(person=False, next=ANOTHER_NIGHT)
        elif re.search(r"=(HOLD|FAIL)\b", post.get("check") or ""):
            if name in listed:
                continue
            passed = [n for n in dirs.split() if check_of(post, n) == "PASS"]
            if name in passed and all(n in passed for n in dirs.split() if "-anchor-" in n):      # without its anchor phase no part is posted
                rest = ", ".join(run_tag(n, sessions.get(n) or {}) for n in dirs.split() if n not in passed)
                x.update(why=f"it passed the session check and waits only because {rest} of the same sitting did not",
                         step=here(f"python3 scripts/dashboard_post.py {raw(' '.join(passed))} --allow-subset", top))
                out.append(x)
                continue
            rules = re.search(r"\(rules: ([^)]*)\)", post.get("note") or "")
            x["causes"] = tuple(dict.fromkeys(c for r in rules.group(1).split(",") for c in held_for(top or ROOT, name, x["device"], r.strip(), run_tag(name, d)))) if rules else ()
            x["rules"] = rules.group(1) if rules else ""
            x.update(why=f"held by the session check: {rules.group(1) if rules else 'see REVIEW.md'}",
                     step=look(f"results/raw/{name}/REVIEW.md", top), then="when each finding there has its answer (measured again, or a line in "
                     f"ops/session-check/allow-list.tsv): {here(f'python3 scripts/dashboard_post.py {raw(dirs)}', top)}")
            if trial:       # whoever ran another list by hand and posted it was there when it was held
                x.update(person=False, next=ANOTHER_NIGHT if again else "whoever ran it by hand")
        elif kept := dashboard_post.held_since(top or ROOT, {*dirs.split(), *with_held(post.get("push_bench") or "")}):
            x.update(why=f"held since its commit: REVIEW.md in {', '.join(kept)}", step=look(f"results/raw/{kept[0]}/REVIEW.md", top),
                     then=f"take it away when it has its answer: {here(f'python3 scripts/dashboard_post.py {dirs}', top)}")
        else:
            said = job.one_line(post.get("push_bench") or post.get("note") or "", 200)
            if NOT_SENT in f"{said} {post.get('note')}" or re.match(r"would push|push off", said):
                x.update(why=f"{NOT_SENT}: the push is switched off", step=here(f"python3 scripts/dashboard_post.py {raw(dirs)}", top),
                         then="it pushes only with push_bench on in ops/autopilot/switch.local.json")
                if switch_state(top or ROOT)[2]:
                    x.update(person=False, next="nothing: its owner left the push off in switch.local.json")
            elif PUSH_CHECK in (post.get("note") or ""):       # its words, without what differs from day to day: one cause is one finding
                x.update(why=f"not pushed: {PUSH_CHECK}{cause_of(post['note'].split(PUSH_CHECK, 1)[1])}", step=look(f"results/raw/{name}/REVIEW.md", top),
                         then=f"when what stands there is answered: {here(f'python3 scripts/dashboard_post.py {raw(dirs)}', top)} (the post step tries it again once a day, while that file is there)")
            elif NO_NET.search(f"{post.get('push_bench')} {post.get('note')}") and now - d["at"] < datetime.timedelta(hours=MISSED_H):
                x.update(why="not pushed: this computer had no network", person=False, next="nothing: the next post pushes it too")
            elif said.startswith("pushed"):
                x.update(why="not pushed: its post says it was, and main does not have it",
                         step=here(f"git log --all --oneline -- results/raw/{name}", top), then="push the commit it names")
            else:
                x.update(why=f"not pushed: committed here, not public: {cause_of(re.split(r'[:(]', said)[0])}",
                         step=here("python3 scripts/dashboard_post.py --left", top),
                         then=f"when it says that they stay here, its words name the cause ({said})")
        out.append(x)
    return out, by_hand


def checkouts():
    """This checkout, then the others of this computer that measure (key "checkouts" of ops/local-paths.json: a list of
    folders), each with ledgers and records of its own."""
    more = read_json(job.LOCAL_PATHS, {}).get("checkouts")
    if more is not None and not isinstance(more, list):
        UNREAD.setdefault('"checkouts" in ops/local-paths.json', "it is no list")
        more = []
    tops = [os.path.realpath(os.path.expanduser(t)) for t in more or [] if isinstance(t, str)]
    return [ROOT] + [t for t in tops if t != os.path.realpath(ROOT)]


def switch_state(top):
    """(the switches of a checkout, what is wrong with its own file or None, whether its owner left the push off there).
    ops/autopilot/switch.local.json, which git never carries, stands on top of the committed switch.json; a file that is
    not valid (scripts/switches.py knows every key, where the checkout has it) turns everything off."""
    base, own = (os.path.join(top, "ops", "autopilot", n) for n in ("switch.json", "switch.local.json"))
    sw = read_json(base, {})
    sw = dict(sw) if isinstance(sw, dict) else {}
    if not os.path.exists(own):
        return sw, None if sw.get("push_bench") is True else "has no switch.local.json", False
    mine = read_json(own, None)
    try:
        said = switches.not_sent(base) if switches else ""
    except (AttributeError, OSError, ValueError, TypeError):
        said = ""
    if not isinstance(mine, dict) or "is not valid" in said:
        return dict(sw, push_bench=False, push_page=False, publish=False), "has a switch.local.json that is not valid", False
    sw.update(mine)
    return sw, None, sw.get("push_bench") is not True


def place_switch(path):
    """The command that puts the switch file in place on this computer (key "switch_place"), else a plain one."""
    return job.local_path("switch_place") or SWITCH_CMD.format(path=shlex.quote(path))


def not_sent(top, waiting, measured):
    """The finding of the first rank, or None: this checkout measures (`measured`) and the file with its switches is not
    there, so nothing it measures leaves it and the night looks like a good one. `waiting`: what of it is not on main."""
    wrong = switch_state(top)[1]
    if not wrong or not measured:
        return None
    path, mine = os.path.join(top, "ops", "autopilot", "switch.local.json"), [x for x in waiting if x["why"].startswith(NOT_SENT)]
    after = [x["step"] for x in mine]
    if "valid" in wrong:
        step, after = look(path), [f"correct it, or delete it and type: {place_switch(path)}", *after]
    else:
        step = place_switch(path)
    return Finding(f"switch:{os.path.basename(top)}", True, f"measured, not sent out: the checkout {os.path.basename(top)} {wrong}"
                   + (f"; waiting: {', '.join(x['what'] for x in mine)}" if mine else ""), step, wrong, "; ".join(dict.fromkeys(after)))


def left_off(top, waiting, now):
    """The finding for a push that is switched off on purpose, or None: a pause is short, and what has waited in the checkout for more
    than PUSH_OFF_H would stay there with nobody to notice. `waiting`: what of it is not on main. A computer whose pauses are made by a
    tool of its own names the way back in the key "switch_back"; it comes first, for this checkout."""
    mine = sorted((x for x in waiting if x["why"].startswith(NOT_SENT)), key=lambda x: x["since"])
    if not mine or not switch_state(top)[2] or now - mine[0]["since"] <= datetime.timedelta(hours=PUSH_OFF_H):
        return None
    path = os.path.join("ops", "autopilot", "switch.local.json")
    off = read_json(os.path.join(top, path), {}).get("push_bench") is False
    step = here(f"perl -pi -e 's/(\"push_bench\": *)false/${{1}}true/' {path}", top) if off else look(path, top)
    then = "; ".join(dict.fromkeys(x["step"] for x in mine))
    back = job.local_path("switch_back") if top == ROOT else ""
    if back:
        step, then = back, f"if the push is still off after it: {step.removeprefix(NO_COMMAND)}; then {then}"
    return Finding(f"switch:{os.path.basename(top)}:off", True, f"measured, not sent out: the push of the checkout {os.path.basename(top)} is switched off, and "
                   f"{len(mine)} captured session{'s wait' if len(mine) > 1 else ' waits'} there since {mine[0]['since']:%m-%d %H:%M}: "
                   + ", ".join(x["what"] for x in mine), step, "push off", then)


UPSTREAM_S = 30         # what has no answer by then is not known this morning
UPSTREAM = """import json, signal, sys
signal.alarm(int(sys.argv[2]))
sys.path.insert(0, sys.argv[1] + "/scripts")
import release_watch
found, places = release_watch.look(), {x.name: x.places for x in release_watch.WATCHED}
print(json.dumps({"releases": [dict(f._asdict(), places=places[f.name]) for f in found if f.name in places]}), flush=True)
import check_again
check_again.watch.look = lambda: found      # asked once
print(json.dumps({"again": check_again.report(sys.argv[1], False)}), flush=True)
import engine_defaults
print(json.dumps({"defaults": engine_defaults.report(sys.argv[1], found)}), flush=True)
"""


PUBLIC_FILES = os.path.join(ROOT, "scripts", "public_files.py")       # says for which files behind the numbers it is written down where anybody can fetch them
PUBLIC_FILES_S = 20
FILES_WAIT_DAYS = 14        # what an evening step found and no commit took for so long: the line says so


def beside(argv, limit):
    """Starts a program the sheet does not wait for -> a function that gives (its lines, its exit code, "" or why there is none), `limit` seconds after the start at the latest."""
    said, end = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace"), time.monotonic() + limit
    try:
        p = subprocess.Popen(argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=said, stderr=subprocess.STDOUT, start_new_session=True)
    except Exception:
        said.close()
        raise

    def answer():
        with said:
            why = ""
            try:
                p.wait(max(0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                why = f"no answer in {limit} s"
                try:
                    os.killpg(p.pid, signal.SIGKILL)        # what it started too
                except ProcessLookupError:
                    pass
                p.wait(timeout=.2)
            said.seek(0)
            return said.read().splitlines(), p.returncode, why
    return answer


RETRIES_S = 120      # shared by the week and the records step, while the sheet is being made


def ask_retries(probes):
    """Read the week while the rest of the report is being made."""
    if probes.given is not None:
        return lambda: probes.given.get("retries") or []
    try:
        asked = beside([sys.executable, os.path.join(ROOT, "scripts", "ask_again.py"), "--week"], RETRIES_S)
    except Exception as error:
        return lambda why=str(error): [f"not looked at: {why}"]

    def answer():
        try:
            lines, code, why = asked()
            if why or code or not lines:
                reason = why or (job.one_line(lines[-1], 200) if lines else "GitHub gave no answer")
                return [f"not looked at: {reason}"]
            return lines
        except Exception as error:
            return [f"not looked at: {job.one_line(error)}"]
    return answer


def ask_github(probes):
    """Give both optional lookups one deadline, independent of the live probes' budget."""
    if probes.given is not None:
        return lambda: dict(records=probes.record_findings(), retries=ask_retries(probes)())
    end = time.monotonic() + RETRIES_S
    threads, results = [], {}

    def collect(key, read):
        try:
            lines = read()
        except Exception as error:
            lines = [f"not looked at: {job.one_line(error)}"]
        if time.monotonic() <= end:
            results[key] = lines

    for key, read in (("records", Probes().record_findings), ("retries", lambda: ask_retries(probes)())):
        results[key] = [f"not looked at: no answer in {RETRIES_S} s"]
        try:
            thread = threading.Thread(target=collect, args=(key, read), daemon=True)
            thread.start()
            threads.append(thread)
        except Exception as error:
            results[key] = [f"not looked at: {job.one_line(error)}"]

    def answer():
        for thread in threads:
            thread.join(max(0, end - time.monotonic()))
        return results.copy()
    return answer


def ask_public_files(probes):
    """-> a function that gives the last line of `scripts/public_files.py --check` ("N of M files ..."), "" where this checkout has no such script."""
    if probes.given is not None or not os.path.exists(PUBLIC_FILES):
        return lambda: (probes.given or {}).get("public_files") or ""
    asked = beside([sys.executable, PUBLIC_FILES, "--check"], PUBLIC_FILES_S)

    def answer():
        lines, code, why = asked()
        last = job.one_line(lines[-1], 200) if lines else "it said nothing"
        if not why and code in (0, 1) and re.match(r"\d+ of \d+ files", last):        # 1: some have no line yet
            new = job.public_files_waiting()        # an evening step found them
            return f"{last.rstrip('.')}{f'; {len(new)} more in logs/dashboard-job/public-files.tsv, not committed yet' if new else ''}."
        return f"Where the model files can be fetched: not read ({why or f'exit {code}: {last}'})."
    return answer


ASK_S = 20


def ask_programs(probes):
    """Asks this computer's own programs whether a person has something to do (key "morning_asks": [{"name", "command", "step"}]) -> a function that gives their findings. One that
    ends with 1 says in its last line what; 0 and 2 (not known yet) are nothing. A Python program that breaks ends with 1 too."""
    if probes.given is not None:
        return lambda: [Finding(*x) for x in probes.given.get("asks") or []]
    asked = entries("morning_asks", lambda e: (e["name"], str(e.get("step") or ""), beside(["bash", "-c", e["command"]], ASK_S)))

    def answer():
        out = []
        for name, step, said in asked:
            lines, code, why = said()
            lines = [ln for ln in lines if ln.strip()]
            last = job.one_line(lines[-1], 500) if lines else "it said nothing"
            if why or code not in (0, 1, 2) or code == 1 and (not lines or any(ln.startswith("Traceback (most recent call last)") for ln in lines)):
                out.append(Finding(f"asks:{name}", False, f"{name}: not asked ({why or f'exit {code}: {last}'})", "", ""))
            elif code == 1:
                step, then = typed(step, "ops/local-paths.json")
                out.append(Finding(f"asks:{name}", True, f"{name}: {last}", step, cause_of(last), then))
        return out
    return answer


def ask_upstream(probes):
    """Ask for releases, the table of fastest forms and the makers' defaults in one process.
    Keep each answer as it comes, even if the next one takes us past UPSTREAM_S."""
    if probes.given is not None:        # as of another time
        return lambda: probes.given.get("upstream") or {}
    if not hasattr(release_watch, "look") or not hasattr(check_again, "report"):
        missing = ["not looked at: this checkout has no scripts/check_again.py yet"]
        return lambda: {"again": missing, "defaults": missing}
    asked = beside([sys.executable, "-c", UPSTREAM, ROOT, str(UPSTREAM_S + 5)], UPSTREAM_S)

    def answer():
        (lines, code, why), got = asked(), {}
        last = ""
        for ln in lines:
            if ln.startswith('{"'):
                try:
                    got.update(json.loads(ln))
                    last = ""
                    continue
                except ValueError:      # stopped in the middle of a line
                    pass
            last = job.one_line(ln, 200)
        reason = why or last or f"the process ended (exit {code}) before answering"
        missing = [f"not looked at: {reason}"]
        return {"again": missing, "defaults": missing, **got}
    return answer


def prepare_step(folder):
    """(the command, what follows) that prepares the request for a newer release. version-trigger reads the newest versions from
    a file, and refuses to write a request into the checkout it reads."""
    top = os.path.realpath(ROOT)
    if not folder or os.path.commonpath([top, os.path.realpath(folder)]) == top:
        return look("ops/local-paths.json"), "set version_requests there to a folder outside this checkout: the requests for new releases go into it"
    return (here(f"./bench release-watch --json /tmp/upstream.json; ./bench version-trigger run --upstream /tmp/upstream.json --out {shlex.quote(folder)}"),
            "a person's word on the request it writes; \"nothing to run\" means that the release comes with the move of its pin")


def documents(text):
    """The JSON objects of a text that holds several, one behind the other."""
    out, at, decoder = [], text.find("{"), json.JSONDecoder()
    while at >= 0:
        try:
            value, end = decoder.raw_decode(text, at)
        except ValueError:
            break
        out.append(value)
        at = text.find("{", end)
    return out


def named_by_engine(watched, probes, rows, folders):
    """-> f(engine, version): whether a pin, a record of `rows` or a request names this version of this engine. Two engines can have the same number, so a name in a pin
    file or of a folder belongs to the engine of `watched` with the longest name it begins with (mlx_swift is mlx-swift, not mlx)."""
    plain = lambda x: re.sub(r"[^a-z0-9]", "", str(x).lower())      # noqa: E731
    names = {plain(f["name"]) for f in watched}
    owner = lambda x: max((n for n in names if plain(x).startswith(n)), key=len, default=None)      # noqa: E731
    said = collections.defaultdict(set)

    def walk(value, whose=None):
        for k, v in value.items() if isinstance(value, dict) else ((None, v) for v in value) if isinstance(value, list) else ():
            mine = owner(k) if k and owner(k) else whose
            said[mine].add(str(k))
            if isinstance(v, (dict, list)):
                walk(v, mine)
            else:
                said[mine].add(str(v))
    for doc in [*documents(probes.pins()), *(read_json(os.path.join(ROOT, p), {}) for p in PIN_FILES)]:
        walk(doc)
    for r in rows:
        said[owner(r.get("runtime"))].add(str(r.get("engine_version")))
    for d in folders:
        for f in glob.glob(os.path.join(d, "*")):
            said[owner(os.path.basename(f))].add(os.path.basename(f))
    return lambda name, version: any(re.search(rf"(?<![\d.]){re.escape(version.lstrip('v'))}(?!\.?\d)", x) for x in said[plain(name)])


def release_findings(now, probes, rows, watched=(), road=False):
    """([Finding], [(version, line, whose turn)] of the releases of the last days) -> the first: new releases nobody's step has picked up within RELEASE_H (no pin, no
    request, no record of `rows` names them), and requests that wait for a person's word. `watched`: the newest version of each engine (ask_upstream); without it, or
    where one was not read, the repositories of RELEASES are asked one by one. `road`: the road of new releases is at work, and brings its engines onto the lists."""
    out, texts = [], sorted({str(r.get("engine_version")) for r in rows})
    for p in PIN_FILES:
        texts += read_lines(os.path.join(ROOT, p))
    built = "\n".join([probes.pins(), *texts])
    folders = [d for d in (job.local_path("version_requests"), os.path.join(ROOT, "logs", "releases")) if d]
    text = "\n".join([probes.pins(), *texts] + [os.path.basename(f) for d in folders for f in glob.glob(os.path.join(d, "*"))])
    step, after = prepare_step(job.local_path("version_requests"))
    came, read, new, named = [], set(), [], named_by_engine(watched, probes, rows, folders) if watched else None
    for f in watched:
        if not f.get("newest") or f["places"][0].endswith("@main"):     # not read; or a branch, which has no releases
            continue
        read |= {p.split(":", 1)[1] for p in f["places"] if p.startswith("github:")}
        if not f.get("behind"):
            continue
        word, since = f"{f['name']} {f['newest']}", when(f"{f.get('day')} 00:00:00")
        line = f"{word} is out" + (f" since {since:%m-%d}" if since else "") + f", we measure {', '.join(f['pins'])}"
        by_itself, taken = road and f["name"] in getattr(release_road, "PHONE_RUNTIMES", ()), named(f["name"], f["newest"])
        if not by_itself and not taken and (not since or now - since >= datetime.timedelta(days=2)):        # its hour is not known: a whole day is over
            new.append((word, line))
        if since and now - since < datetime.timedelta(days=QUIET_DAYS + 1):
            came.append((f["newest"] if by_itself else word, line, "nobody's step, it comes onto the lists by itself" if by_itself else
                         "nobody's step, a pin or a request names it" if taken else "a person's step, its request"))
    if new:
        out.append(Finding("release:new", True, f"{'a new release is' if len(new) == 1 else f'{len(new)} new releases are'} out and no step has picked "
                           f"{'it' if len(new) == 1 else 'them'} up: " + "; ".join(line for _, line in new), step, "; ".join(w for w, _ in new),
                           f"{after}; what each engine needs: {here('./bench release-watch')}"))
    for repo in (x for x in RELEASES if x not in read):
        r = probes.release(repo)
        if r and now.timestamp() - r[1] > RELEASE_H * 3600 and not re.search(rf"(?<![\d.]){re.escape(r[0].lstrip('v'))}(?!\.?\d)", text):
            out.append(Finding(f"release:{repo}", True, f"{repo} {r[0]} is out since {day(datetime.datetime.fromtimestamp(r[1]))} and no step "
                               "has picked it up", step, r[0], after))
    lock = probes.lock()
    for engine, repo in DAILY.items():
        pins = lock.get(engine) or {}
        old = min((t for _, t in pins.values()), default=now)
        r = probes.release(repo) if now - old > datetime.timedelta(days=PIN_OLD_DAYS) else None
        if r and datetime.datetime.fromtimestamp(r[1]) > old:
            out.append(Finding(f"pin:{engine}", True, f"{engine} is measured at " + ", ".join(sorted({f"{v} (pinned {t:%m-%d})" for v, t in pins.values()}))
                               + f", {(now - old).days} days old; {r[0]} is out since {day(datetime.datetime.fromtimestamp(r[1]))}",
                               step, "old", after))
    for engine, pins in lock.items():
        newest = max(pins.values(), key=lambda p: p[1])
        behind = {where: p for where, p in pins.items() if p[0] != newest[0]}
        if behind and now - newest[1] > datetime.timedelta(days=APART_DAYS):
            out.append(Finding(f"apart:{engine}", False, f"{engine} stands at {newest[0]} on {', '.join(w for w in pins if w not in behind)} since {newest[1]:%m-%d} and still at "
                               + ", ".join(f"{v} on {w}" for w, (v, _) in behind.items()), look("environment.lock.json"),
                               "; ".join(sorted(behind)), "build it for the platform that is behind, or note there why it stays"))
    if probes.signed_out:
        out.append(Finding("signin:gh", True, f"gh has no valid sign-in on this computer, so no release of any engine is looked at: {probes.signed_out}",
                           here("gh auth login -h github.com"), "signed out", "this check, ./bench release-watch and ./bench version-trigger read the releases with it"))
    elif probes.unread:
        out.append(Finding("unread:releases", False, f"the newest release of {', '.join(probes.unread)} could not be read: {next(iter(probes.unread.values()))}",
                           f"gh api repos/{next(iter(probes.unread))}/releases/latest", "", "it shows the error whole; until it is gone no new release is seen"))
    for d in sorted(d for top in folders for d in glob.glob(os.path.join(top, "*")) if os.path.isdir(d) and not os.listdir(d)):       # empty: a step has it in hand
        since = datetime.datetime.fromtimestamp(os.path.getmtime(d))
        if now - since > datetime.timedelta(days=HAND_DAYS):
            out.append(Finding(f"hand:{os.path.basename(d)}", True, f"{os.path.basename(d)} was taken up on {since:%m-%d} and no request came of it since",
                               here(f"rmdir {shlex.quote(d)}"), "in hand", "the empty folder says that a step works on it; without it the release is taken up again"))
    for f in sorted(f for d in folders for f in glob.glob(os.path.join(d, "*", "REQUEST.json"))):
        folder = os.path.dirname(f)
        name, word = os.path.basename(folder), os.path.join(folder, "WORD.json")
        if os.path.exists(word):
            version, said = str(read_json(f, {}).get("version") or "").lstrip("v"), str(read_json(word, {}).get("at") or "")[:19]
            said = when(said.replace("T", " ")) or datetime.datetime.fromtimestamp(os.path.getmtime(word))
            if version and now - said > datetime.timedelta(days=WORD_DAYS) and not re.search(rf"(?<![\d.]){re.escape(version)}(?!\.?\d)", built):
                out.append(Finding(f"word:{name}", True, f"the request for {name} got its word on {said:%m-%d} and no pin and no record names {version} yet",
                                   look(os.path.join(folder, "SUMMARY.md")), "no build", "its last lines have the commands that put it to work"))
        else:
            out.append(Finding(f"request:{name}", True, f"the request for {name} waits for a person's word (first read {folder}/SUMMARY.md)",
                               here(f'./bench version-trigger approve {shlex.quote(folder)} --by "$USER"'), "waits"))
    return out, came


def page_job(now):
    """(line for the sheet, Finding or None) of the page's own job, from the state it leaves (logs/dashboard-job/
    page-job.json): "at" is its last run, "trouble" what holds the page and since when."""
    state = read_json(os.path.join(job.LOG_DIR, "page-job.json"), {})
    if not isinstance(state.get("at"), (int, float)):
        return "the page's own job: not installed yet (it left no page-job.json)", None
    last, old = datetime.datetime.fromtimestamp(state["at"]), datetime.timedelta(hours=PAGE_JOB_H)
    line = f"the page's own job: last run {last:%m-%d %H:%M}"
    trouble = state.get("trouble") if isinstance(state.get("trouble"), dict) else None
    why = job.one_line((trouble or {}).get("why") or "", 300)
    since = datetime.datetime.fromtimestamp(trouble.get("since") or state["at"]) if trouble else None
    if trouble:
        line += f"; held since {since:%m-%d %H:%M}: {why}"
    if now - last > old:
        return line, Finding("page", True, f"the page's own job does not run: its last run was {last:%m-%d %H:%M}" + (f" ({why})" if why else ""),
                             here("python3 scripts/page_job.py"), "silent", "if that ends well, its launchd agent is not loaded: "
                             "ops/dashboard-v1/com.edge-llm-bench.page-job.plist.template has the lines")
    if trouble and now - since > old:
        m = BY_PERSON.search(why)
        return line, Finding("page", True, f"the page's own job runs and is stuck since {since:%m-%d %H:%M}: {why}",
                             *(lambda x: (x[0], cause_of(why), x[1]))(typed(m.group(1).strip(), "logs/dashboard-job/autopilot-ledger.tsv") if m else
                                                                      (here("python3 scripts/page_job.py --again"), "once what it names is corrected")))
    return line, None


def page_off(now, probes, shut):
    """(a line for the top of the sheet, Finding or None) for a page's own job that launchd does not hold. When it was switched off stands nowhere: what counts is
    its last run or the last page a post built here, whichever is later, and not a page that somebody put out by hand. A page that is renewed
    without it needs none, and neither does a computer that never built one.
    `shut`: the switches of the page that are off as well."""
    state = read_json(os.path.join(job.LOG_DIR, "page-job.json"), {})
    at = state.get("at") if isinstance(state, dict) else None
    done = [p["at"] for p in post_rows(datetime.datetime.min, now) if p.get("page_commit")] + ([datetime.datetime.fromtimestamp(at)] if isinstance(at, (int, float)) else [])
    n = (now.date() - max(done).date()).days if done else 0
    if n < 1:
        return "", None
    since = max(done)
    lacks = [k for k in ("page_host", "page_host_dir", "page_clone") if not job.local_path(k)]
    said = (f"the page's own job is off, and nothing here has renewed the page since {since:%m-%d %H:%M} ({n} day{'' if n == 1 else 's'})"
            + (f"; it builds nothing without {', '.join(lacks)} in ops/local-paths.json" if lacks else "")
            + (f"; {' and '.join(shut)} in ops/autopilot/switch.local.json {'are' if len(shut) > 1 else 'is'} off too" if shut else ""))
    file = f"~/Library/LaunchAgents/{PAGE_JOB}.plist"
    on = f"launchctl enable gui/$(id -u)/{PAGE_JOB}; launchctl bootstrap gui/$(id -u) {file}"
    if not probes.installed(PAGE_JOB):
        on = ('sed "s#__REPO__#$PWD#g; s#__HOME__#$HOME#g; s#__PYTHON__#$(command -v python3)#g" '
              f"ops/dashboard-v1/{PAGE_JOB}.plist.template > {file} && {on}")
    on = here(job.local_path("switch_page") or on)
    if n < PAGE_OFF_DAYS:
        return f"{sentence(said, 600)}. On again: `{on}`", None
    return "", Finding("page:off", True, said, on, "off", "it starts every ten minutes from then on")


def page_finding(posts, built, main_at, off=False):
    """The page that was not renewed: a page check that failed on the last post that built one, or a page PAGE_LAG_H
    older than the records on main (not while it is switched `off`: no post renews it then)."""
    said = next((p for p in reversed(posts) if p.get("page") or "page held" in (p.get("note") or "")), None)
    if said and (built is None or built < said["at"].timestamp()):
        m = re.search(r"which cannot start: (.*)$", said.get("page") or "")
        if m:       # some of the page host's keys are there and cannot be used: no page is built, here or there
            return Finding("page", True, f"no page is built since the post of {said['at']:%m-%d %H:%M}: {job.one_line(m.group(1), 160)}",
                           look("ops/local-paths.json"), cause_of(m.group(1)),
                           f"once that is corrected: {here('python3 scripts/page_job.py --again')}")
        m = re.search(r"FAIL (.*)$", said.get("page") or "") or re.search(r"page held: ([^;]*)", said.get("note") or "") \
            or re.search(r"not published \(([^)]*)\)", (said.get("publish") or "") + (said.get("note") or ""))
        if m:
            return Finding("page", True, f"the page was not renewed by the post of {said['at']:%m-%d %H:%M}: {job.one_line(m.group(1), 160)}",
                           here("python3 scripts/dashboard_post.py --page-again"), cause_of(m.group(1)), "once what it names is corrected")
    if built and main_at and main_at - built > PAGE_LAG_H * 3600 and not off:
        return Finding("page", True, f"the page is of {datetime.datetime.fromtimestamp(built):%m-%d %H:%M}, the newest records on main of "
                       f"{datetime.datetime.fromtimestamp(main_at):%m-%d %H:%M}",
                       here("python3 scripts/dashboard_post.py --page-again"), "old",
                       "when it does not help: the last lines of logs/dashboard-job/autopilot-ledger.tsv")
    return None


def pairs(now):
    """([Finding], [line]) of the pairs of versions that the check for drops lined up: what a person can type, and what runs by itself."""
    entries = (read_json(os.path.join(job.LOG_DIR, job.regression_watch.RETAKES), {}) or {}).get("retakes") or []
    told = job.regression_watch.open_pairs(entries, ROOT, now)
    return ([Finding(f"pair:{x['id']}", True, x["words"], look("android/README.md") if x["command"].startswith("android/README.md") else here(x["command"]),
                     x["words"], x["then"]) for x in told if x["command"]], [x["words"] for x in told if not x["command"]])


SKIPPED_CHECKS = re.compile(r"; skipped (\w+ \(.*)")
LESS = (re.compile(r"WARN the parts and (\S+) differ, the weekly job misses what no part holds: (.*)"),
        re.compile(r"WARN retake state unusable, no retake this sitting: (.*)"))
UNKNOWN_FLAG = re.compile(r"run flag '([^']+)' is not in TABLE")


def drops(posts, now):
    """[Finding] of the check for drops in speed (scripts/regression_watch.py), which each post starts over its sittings and which orders a second run
    for a drop: it has ended with an error since a post, so the results are out and nobody looks for a drop in them; a second run that two sittings
    did not bring, or that found no turn in a week."""
    out, broke = [], [(p["at"], words, (p.get("dirs") or "").split()) for p, words in dashboard_post.unlooked(posts)]
    watch = job.regression_watch
    state = {n: read_json(os.path.join(job.LOG_DIR, n), {}) for n in (watch.RETAKES, watch.REQUESTS)}
    bad = next((n for n in (f"logs/dashboard-job/{x}" for x in state) if n in UNREAD), None)
    if broke:
        why = UNREAD.pop(bad, None) if bad else None
        at, words, dirs = broke[0][0], broke[-1][1], " ".join(broke[-1][2])
        out.append(Finding("drops", True, f"the check for drops in speed has not worked since the post of {at:%m-%d %H:%M} ({len(broke)} post{'s' if len(broke) > 1 else ''}): "
                           f"{f'{bad} cannot be read: {why}' if why else begin(words, 300)}. The results are out, and no drop of these nights gets its second run",
                           here(f"python3 -m json.tool {bad}" if why else f"python3 scripts/regression_watch.py --respond {dirs} --dry-run"), cause_of(words),
                           f"repair it, or begin a new one (the second runs it holds are forgotten): {here(f'mv {bad} {bad}.broken')}; the next post looks into these nights too" if why else
                           "it says the error whole; once it ends without one, the next post looks into these nights too"))
    groups = collections.defaultdict(list)
    for e in state[watch.RETAKES].get("retakes") or []:
        ended = when(f"{e.get('ended') or ''}:00"[:19]) if isinstance(e, dict) else None
        if ended and e.get("status") in ("abandoned", "expired") and now - ended < datetime.timedelta(days=LOOKBACK_DAYS):
            groups[e["status"], e.get("device"), e.get("retake_cells") if e["status"] == "abandoned" else None].append((ended, e))
    for (status, key, cells), got in groups.items():
        what = "; ".join(" ".join(str(e.get(x)) for x in ("model", "backend", "task") if e.get(x)) for _, e in got)
        last = (got[-1][1].get("attempts") or [{}])[-1].get("reason") or "why is not on record"
        if status == "expired":
            if now - got[-1][0] < datetime.timedelta(days=1):
                out.append(Finding(f"second:{key}:expired", False, f"{key}: no turn in seven days for the second run of a drop in speed ({what}); the week's own list measures it again", "", ""))
            continue
        out.append(Finding(f"second:{key}:{cells}", True, f"{key}: the second run for a drop in speed was given up after {watch.RETAKE_MAX_ATTEMPTS} sittings ({what}): {begin(last, 200)}",
                           here(f"./bench dashboard-job {key} --cells {shlex.quote(cells)} --suffix again") if cells and os.path.exists(os.path.join(ROOT, cells))
                           else look(f"logs/dashboard-job/{watch.RETAKES}"), cause_of(last), "in the daytime, with the cause gone: until then nobody knows whether the drop is real",
                           tuple(sorted(str(e.get("id")) for _, e in got))))
    return out


FIRST_NIGHT = re.compile(r"(?:^|; )(\S+): first night, (\d+) of (\d+) pairs measured(.*?)(?=; \S+: first night, |$)")


FILE_DAYS = 7


def without_file(name, now):
    """([(version, line)], [Finding]) of the phones a newer version has no file for. The job looks for the file at every start, so it is a line; one call, once, when
    a phone had none for FILE_DAYS, whatever versions came out meanwhile."""
    lines, out = [], []
    for x in getattr(release_road, "waiting_files", lambda _: [])(ROOT):
        phones, since = [name(k) for k in x["phones"]], str(x.get("since") or "")
        lines.append((x["tag"], f"{x['tag']}: the {' and the '.join(phones)} wait{'s' if len(phones) == 1 else ''} for its file {x['file']}"
                      + (f" since {since[5:10]}" if since else "") + "; the other phones measure it"))
        first = str(x.get("waits_since") or since)[:10]
        if first and now - datetime.datetime.strptime(first, "%Y-%m-%d") >= datetime.timedelta(days=FILE_DAYS):
            step = (here(f"gh release view {x['tag']} -R {DAILY['llama.cpp']} --json assets --jq '.assets[].name'") if re.fullmatch(r"b\d+", x["tag"]) else look("logs/releases"))
            out.append(Finding(f"nofile:{first}", True, f"no new version brought a file for the {' and the '.join(phones)} since {first[5:]} ({x['tag']} has no {x['file']}): "
                               f"{'this phone stays' if len(phones) == 1 else 'these phones stay'} on the pinned version until somebody looks", step, "; ".join(sorted(x["phones"])),
                               "it lists the files that version has: one for this phone under another name goes into scripts/release_road.py; with none there is nothing to do"))
    return lines, out


def iphone_apps(devices, now):
    """One line per iPhone with a numbered week's app, and one call for a build that stopped or an app that has waited for a week."""
    lines, findings = [], []
    for key, dev in devices.items():
        plan = dev.get("beside")
        if dev.get("platform") != "iphone" or not plan:
            continue
        import iphone_app
        import iphone_beside
        from pathlib import Path
        root = Path(ROOT)
        shelf = iphone_app.Shelf(key, root)
        number = (shelf.weekly() or {}).get("number")
        if not number:
            continue
        old = iphone_beside.build_ios_apps.app_of(number, root)[1]
        for note in (shelf.read(shelf.path.with_suffix(".due")) or {}).values():
            if note["commit"] == old["commit"] and note["failed"]:
                what = f"{key} could not build {note['release']} twice from {old['commit'][:9]}: {note['why']}"
                findings.append(Finding(f"iphone-app:{key}:{note['release']}:{old['commit']}", True, what,
                                        look(str(shelf.path.with_suffix(".due"))), note["why"]))
        waiting = []
        for app, engine, _ in iphone_beside.due(root, shelf, root / plan["cells"], plan["sittings"]):
            if iphone_beside.pairs_of(root, number, app)[1]:
                continue
            info = iphone_beside.build_ios_apps.app_of(app, root)[1]
            built = datetime.datetime.fromisoformat(info["built"])
            words = f"{info['beside']} (app {app}) since {built:%Y-%m-%d %H:%M}"
            waiting.append(words)
            if now - naive(built) >= datetime.timedelta(days=7):
                findings.append(Finding(f"iphone-app:{key}:{app}", True, f"{key} has not run {words} yet",
                                        look("logs/dashboard-job"), app))
        lines.append(f"{key}: " + ("waiting for a first run: " + ", ".join(waiting) if waiting else "no app waits for its first run"))
    return lines, findings


def versions(rows, sessions, devices, plan, now, cut, lines, found, off, came=()):
    """The block on newer versions -> ([line], [Finding]). For each version on a list of the week: the phones that have it and the runs of the night that measured it,
    what went wrong, what is missing, and, last, whose turn it is. `lines`, `found`, `off`: newer_releases and not_built; `came`: release_findings. A run that measured all lines of a version
    leaves no word of it in its ledger line (beside_guard.said_of): SESSION.json "releases" has it. `rows` also holds the nights that measure a new version's pairs
    again under the name repeat-<phone>."""
    name = lambda k: ((devices.get(k) or {}).get("display") or k).replace("Galaxy ", "")        # noqa: E731
    out, turn, lists, ran, short = collections.defaultdict(list), {}, {}, {}, set()
    for k, p in plan.items():
        for f in p["tags"]:
            for tag in job.beside_tags(f, k):
                lists.setdefault(tag, {})[k] = True
    for n, x in sorted(sessions.items(), key=lambda x: x[1]["at"]):
        r = sitting_of(rows, x)
        for tag in (x.get("releases") or []) if (r["ended"] if r else x["at"]) >= cut else ():
            ran.setdefault(tag, {}).setdefault(x.get("device_key"), []).append(run_tag(n, x))
    for r in (r for r in rows if r["ended"] >= cut):
        short |= {(tag, r["device"]) for tag, *_ in NEWER.findall(r["words"])}
    for tag in sorted({*lists, *ran}):
        words = []
        for k in lists.get(tag) or ran[tag]:
            got = ran.get(tag, {}).get(k)
            what = [f"measured in {', '.join(dict.fromkeys(got))}"] if got else []
            what += ["off its lists"] if (tag, k) in off else ["not whole, see below"] if (tag, k) in short else []
            words.append(f"the {name(k)} ({'; '.join(what) or 'in no run of the night'})")
        out[tag].append(f"{tag} is on the lists of {', '.join(words)}" if tag in lists else f"{tag}: {', '.join(words)}; no list of the week has it any more")
    for tag, ln, whose in came:
        out[tag].insert(0, ln)
        turn.update({} if tag in lists else {tag: whose})
    for x in each("what the road of new releases waits for", getattr(release_road, "news", lambda *_: []), ROOT, f"{cut:%F %T}", other=[]):
        folder, _, words = x["what"].partition(": ")
        tag = (re.search(r"-(b\d+|v?\d[\w.]*)$", folder) or [folder, folder])[1]
        out[tag].append(f"{folder} waits for a person since {x['since']}" if x["person"] else f"{tag}, {str(x['since'])[5:16]}: {begin(words, 200)}")
        if x["person"]:
            turn[tag] = "a person's step (its call)"
    for ln in lines:
        out[ln.split(" ")[0]].append(ln)
    for r in rows:
        if r["device"].startswith("repeat-") and r["ended"] >= cut:
            for tag, n, of, rest in FIRST_NIGHT.findall(r["words"]):
                why = re.search(r"no sitting: (.*)|were not measured whole: [^:]*: (.*)", rest)
                out[tag].append(f"{tag} on the {name(r['device'][len('repeat-'):])}: first night, {n} of {of} pairs measured"
                                + (f", no sitting: {begin(why.group(1), 160)}" if why and why.group(1) else f", the last ones not whole: {begin(why.group(2), 160)}" if why else "")
                                + ("; the others on the next nights or with their lists" if int(n) < int(of) else ""))
    for f in (f for f in found if not f.id.startswith("several:")):
        tag = f.id.split(":", 1)[1]
        out[tag].append(f.what)
        if f.id.startswith(("unbuilt:", "sick:")):
            turn[tag] = "a person's step (its call)"
    waits, calls = each("the files a newer release does not have", without_file, name, now, other=([], []))
    for tag, ln in waits:
        out[tag].append(ln)
    for tag in out:
        has, gone = set(lists.get(tag) or ()), {k for x, k in off if x == tag}
        turn.setdefault(tag, "nobody's step, " + ("no list of the week has it any more" if not has else "it is off the lists of each phone that had it" if has <= gone else
                                                  "the other phones measure on" if gone else "the coming nights measure on")
                        + (", and the job looks for the file at every start" if tag in dict(waits) else ""))
    return [ln for tag, got in sorted(out.items()) for ln in [*got, f"{tag}: next: {turn[tag]}"]], calls


def release_mornings(schedule, key, dev, now):
    """The machine's next chance at each release, including a wait for its own weekday."""
    import release_morning as morning
    if dev["platform"] == "windows":
        import windows_week as pc
        named = {p["cells"]: pc.releases_of(pc.windows_rows(pc.ROOT / p["cells"])) for p in job.device_parts(dev)}
    else:
        import linux_week
        named = {p["cells"]: linux_week.named_releases(p["cells"]) for p in job.device_parts(dev)}
    weekly = job.slot_times(schedule, key)
    times = weekly + job.release_mornings(schedule, key)
    at = job.next_firing(times, now.astimezone())
    if not at:
        return "no morning scheduled"
    here = morning.Morning(schedule, key, dev, named, at)
    first = {(rt, t) for new in here.due.values() for rt, tags in new.items() for t in tags}
    second = {(rt, t) for rt, tags in here.again.items() for t in tags}
    own = job.next_firing(weekly, now.astimezone())
    if len(here.tried()) >= morning.MORNINGS:
        at = own
    elif here.extra() and len(here.taken()) >= morning.TAKEN:
        monday = job.week_start(at) + datetime.timedelta(days=7)
        at = min(own, job.next_firing(times, monday - datetime.timedelta(minutes=1)))
    out = []
    for rt, t in sorted(first):
        when = at if t in here.asks.get(rt, ()) else own
        out.append(f"{rt} {t} first {when:%a %m-%d %H:%M}")
    out += [f"{rt} {t} second {at:%a %m-%d %H:%M}" for rt, t in sorted(second)]
    return ", ".join(out)


def mac_releases(schedule, key, dev, now, cut, known):
    """The next shared firing that can queue each pair. The stacker may get there first."""
    import release_sitting as mac
    times = job.slot_times(schedule)
    at = job.next_firing(times, now.astimezone())
    if not at:
        return "no shared firing scheduled"
    sessions = job.device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]
    _, todo, _ = job.week_state(schedule, dev, sessions, known["session_cells"], job.week_start(at), known["session_gate"])
    turns = {}
    turn = at
    weekly_tags = {p["tag"] for p in dev["parts"]}
    for tag in todo:
        if tag not in weekly_tags:
            continue
        turns[tag] = turn
        turn = job.next_firing(times, turn)
    plan = mac.due(job, schedule, key, dev, at, (), known["rows"], known["admitted"])
    if len(plan.days) >= dev["release_sitting"]["a_week"]:
        at = job.next_firing(times, job.week_start(at) + datetime.timedelta(days=7) - datetime.timedelta(minutes=1))
    elif f"{at:%F}" in plan.days:
        at = job.next_firing(times, at.replace(hour=23, minute=59))
    out, programs, models = [], {}, {}
    ahead = False
    for pair in plan.first + plan.second:
        c = pair.cell
        name = f"{c['runtime']} {c['opts']['beside']}"
        weekly = turns.get(pair.part["tag"])
        if not pair.second and weekly and weekly <= at + datetime.timedelta(days=1):
            words = f"first with part {pair.part['tag']} {weekly:%a %m-%d %H:%M}"
        else:
            why = mac.missing(job, dev, pair, programs, models)
            when = max(at, turn) if pair.second and not ahead else at
            if not pair.second and not why:
                ahead = True
            words = "second" if pair.second else "first"
            words += f" waits ({job.one_line(why)})" if why else f" in the queue {when:%a %m-%d %H:%M}"
        out.append(f"{name} {words}")
    for pair, since, why in plan.left:
        c = pair.cell
        if cut < since <= now:
            out.append(f"{c['model_id']} {c['base_arm']} {c['task']} {c['opts']['beside']} {why}, left to part {pair.part['tag']}")
    return ", ".join(dict.fromkeys(out))


def computer_releases(schedule, now, cut, known):
    """One line per computer that takes releases outside its week."""
    out = []
    for key, dev in schedule["devices"].items():
        if dev.get("release_sitting"):
            what = each(f"{key} release sitting", mac_releases, schedule, key, dev, now, cut, known, other="cannot read the pairs")
        elif (dev.get("release_mornings") or {}).get("on"):
            what = each(f"{key} release mornings", release_mornings, schedule, key, dev, now, other="cannot read the lists")
        else:
            continue
        out.append(f"{key} releases: {what or 'none waiting'}")
    return out


def older_answers(rows, cut, before=None):
    """A pair has one final ledger line. Only the first sheet after it carries the answer."""
    return [r["words"] for r in rows if r["device"].startswith("older-") and r["ended"] >= cut and (not before or r["ended"] > before)]


def open_falls():
    """[line] of the falls between two versions that no session has settled yet, from the file the news leave here. A fall in memory is not stated as one."""
    out = []
    for x in read_json(os.path.join(job.LOG_DIR, "open-falls.json"), {}).get("falls") or []:
        row = x.get("row") if isinstance(x, dict) else None
        if not isinstance(row, dict) or not all(row.get(n) for n in ("model", "device", "processor", "task")) or not x.get("older") or not x.get("newer"):
            continue
        memory = x.get("metric") == "mem_peak_mb"
        said = x.get("said") or ("not stated (memory peaks of two versions are not compared here)" if memory else
                                 f"first seen {str(x.get('told'))[5:10]}, " + (f"measured in {x['pairs']} sessions that had both" if x.get("pairs") else "not measured in one session yet"))
        out.append(f"{row['model']} {row.get('label') or ''}".rstrip() + f", {row.get('device')} {row.get('processor')}, {row.get('task')}, "
                   f"{'memory' if memory else str(x.get('metric')).removesuffix('_tps')}, {x['older']} against {x['newer']}: {said}")
    return out


def not_built(devices, plan, now, cut):
    """[Finding] of the newer releases whose rows the evening step or a sitting left out because their build is not to be had here: one for each
    release, by the phone's last word in its log."""
    out = {}
    for k in plan:
        last, name = {}, (devices[k].get("display") or k).replace("Galaxy ", "")
        for d in sorted({cut.date(), now.date()}):
            for t, text in stamped(os.path.join(job.LOG_DIR, f"{d}-{k}.log"), now):
                m = NOT_BUILT.search(text) if t >= cut else None
                for f in re.findall(r"needs engines/([^/\s;)]+)", m.group(1)) if m else ():
                    last.setdefault(f, []).append((text.split(": ", 1)[0], m.group(2)))
        for f, said in last.items():
            tag = (re.match(r"b\d+|v?\d+(?:\.\d+)+", f) or re.match(".*", f)).group(0)
            why = "its build is not registered" if "has no entry" in said[-1][1] else f"its build is not to be had here: {begin(said[-1][1], 160)}"
            out.setdefault(tag, {}).setdefault(why, {}).setdefault(name, []).append(f"engines/{f} for {', '.join(dict.fromkeys(x for x, _ in said))}")
    return [Finding(f"unbuilt:{tag}", True, f"{tag} has not run " + "; ".join(
                    f"on the {' and the '.join(phones)}: {why} ({'; '.join(dict.fromkeys(x for xs in phones.values() for x in xs))})" for why, phones in whys.items()),
                    look("android/engine-pins.json"), "; ".join(sorted({p for phones in whys.values() for p in phones})),
                    "android/README.md, \"Side builds\", says how its entry is made; the next evening sends the build") for tag, whys in out.items()]


def less_than_asked(plan, rows, posts, now, cut):
    """[Finding] of what a night left out, though it ended well, and said in a log or a note alone: rows no part of a phone holds, a second run that could
    not be prepared, runs that count in no number because of a flag nobody has explained."""
    out, seen = [], {}
    for k in plan:
        d = cut.date()
        while d <= now.date():
            for t, text in stamped(os.path.join(job.LOG_DIR, f"{d}-{k}.log"), now):
                for i, pattern in enumerate(LESS):
                    m = pattern.match(text) if t >= cut else None
                    if m:
                        seen[k, i] = (d, m)
            d += datetime.timedelta(days=1)
    for (k, i), (d, m) in seen.items():
        if i == 0:
            out.append(Finding(f"parts:{k}", True, f"{k}: rows of {m.group(1)} stand in none of its parts, so no night measures them: {begin(m.group(2), 300)}",
                               look("ops/dashboard-v1/schedule.json"), cause_of(m.group(2)), "each row of the set goes into one part of the phone"))
        elif not os.path.exists(os.path.join(job.LOG_DIR, job.regression_watch.RETAKES)) or read_json(os.path.join(job.LOG_DIR, job.regression_watch.RETAKES), {}):
            out.append(Finding(f"second:{k}", True, f"{k}: the second run for a drop in speed could not be prepared: {begin(m.group(1), 300)}",
                               look(f"logs/dashboard-job/{d}-{k}.log"), cause_of(m.group(1)), "until then nobody knows whether the drop is real"))
    flags = collections.defaultdict(set)
    for who, words in [*((r["device"], r["words"]) for r in rows if r["ended"] >= cut), *((None, p.get("note") or "") for p in posts if p["at"] >= cut)]:
        for flag in UNKNOWN_FLAG.findall(words):
            if job.run_flags.lookup(flag)[0] == job.run_flags.UNKNOWN:
                flags[flag] |= {who} - {None}
    out += [Finding(f"flag:{flag}", True, f"no number counts a run with the flag {flag}{' (' + ', '.join(sorted(who)) + ')' if who else ''} until its meaning is written down",
                    look("scripts/run_flags.py"), "unknown", "one line in its TABLE: whether the flag ends the run") for flag, who in flags.items()]
    return out


def other_programs(devices, rows, now, cut):
    """What works beside the phones' job and says so in lines -> (lines of the night, [Finding]):
    - ledger lines whose device is none of the schedule's (a computer with a day of its own, the road of new releases:
      every push it made onto main stands there with the command that takes it out). They are shown whole, also when all
      went well; the last one of each asks for a person when it says so.
    - the programs this machine names in ops/local-paths.json, "morning_logs": [{"name", "log": a file with lines
      `<date> <time> <what> <step> <text>`, or "ledger": its device column in ledger.tsv, "last": a file that starts with
      the time of the last complete run, "silent_hours", "person": {word: days}, "errors": the file its errors go to}]. A
      step that begins with a word of `person` on that many days of the last seven, the last of them this night, is a
      person's. Whether a program runs is judged by the time of its last complete run (`last`, else its ledger line, else
      its log's last line), never by an error that is not there: older than silent_hours, or none = it does not run, and
      why is what its log says, else the last line of `errors` since then."""
    lines, out = [], []
    for key in dict.fromkeys(r["device"] for r in rows if r["device"] not in devices and r["device"] != "auto"):
        mine = [r for r in rows if r["device"] == key]
        for (verdict, words), same in itertools.groupby((r for r in mine if r["ended"] >= cut), key=lambda r: (r["verdict"], r["words"])):
            same = list(same)
            lines.append(f"{key}: {verdict}, {same[0]['started']:%H:%M}-{same[-1]['ended']:%H:%M}" + (f", {len(same)} times" if len(same) > 1 else "")
                         + f": {job.one_line(words, 1200)}")
        words, m = mine[-1]["words"], BY_PERSON.search(mine[-1]["words"])
        if key == getattr(release_road, "NAME", None):
            try:
                waits = [x for x in release_road.news(ROOT, f"{cut:%F %T}") if x["person"]]
            except (AttributeError, OSError, ValueError, KeyError, TypeError) as e:
                waits = []
                if hasattr(release_road, "news"):       # else it is an older release_road
                    UNREAD.setdefault("what the road of new releases waits for", f"{type(e).__name__}: {job.one_line(e, 200)}")
            for x in waits:
                step, after = typed(x["step"], "logs/dashboard-job/ledger.tsv")
                if step.startswith(NO_COMMAND):     # its own words say what to do first; then it tries again
                    step = here(f"python3 scripts/release_road.py retry {shlex.quote(x['what'])}")
                out.append(Finding(f"person:{key}:{x['what']}", True, f"{x['what']} waits for a person since {x['since']}: {job.one_line(x['why'], 300)}",
                                   step, cause_of(x["why"]), after and f"once this is done: {after}"))
            if waits:
                continue
        if m or "waits for a person" in words:
            step, after = typed(m and m.group(1).strip(), "logs/dashboard-job/ledger.tsv")
            out.append(Finding(f"person:{key}", True, f"{key}: {job.one_line(words, 400)}", step, cause_of(words), after))
    programs = entries("morning_logs", named_program, rows, now, cut)
    # A release held for new licence matter needs one line on the morning sheet.
    held = os.environ.get("BENCH_NOTICES_LOG") or os.path.expanduser("~/.cache/edge-llm-bench/release-notices.log")
    if os.path.exists(held):
        notices = {"name": "release notices", "log": held, "person": {"waits": 1}, "quiet": True}
        programs.append(named_program(notices, rows, now, cut))
    for more, found in programs:
        lines, out = lines + more, out + found
    return lines, out


def entries(key, f, *args):
    """[f(entry, *args)] for each entry of a list in ops/local-paths.json. One that was typed wrong is named, and the others count."""
    named = read_json(job.LOCAL_PATHS, {}).get(key)
    if named is not None and not isinstance(named, list):
        UNREAD.setdefault(f'"{key}" in ops/local-paths.json', "it is no list")
        named = []
    got = [each(f'entry {i} of "{key}" in ops/local-paths.json', f, e, *args) for i, e in enumerate(named or [], 1)]
    return [x for x in got if x is not None]


def named_program(e, rows, now, cut):
    """(lines of the night, [Finding]) of one entry of "morning_logs"."""
    lines, out = [], []
    name, path, steps = e["name"], os.path.expanduser(e.get("log") or ""), []
    for ln in read_lines(path):
        t, said = when(ln), ln[20:].split(" ", 1)
        if t and len(said) == 2 and t <= now:
            steps.append((t, *said))
    lines += [f"{name}: {t:%H:%M} {what} {job.one_line(text, 300)}" for t, what, text in steps if t >= cut]
    for word, days in (e.get("person") or {}).items():
        hits = collections.defaultdict(list)
        for t, what, text in steps:
            if t > now - datetime.timedelta(days=7) and text.startswith(word):
                hits[what].append((t, text))
        for what, got in hits.items():
            on = len({t.date() for t, _ in got})
            if on >= days and got[-1][0] >= cut:
                step, after = typed(e.get("step"), path)
                out.append(Finding(f"log:{name}:{what}:{word}", True, f"{name}: {what} {job.one_line(got[-1][1], 300)}"
                                   + (f" (on {on} days)" if days > 1 else ""), step, word, after))
    if e.get("last"):
        said = " ".join(read_lines(os.path.expanduser(e["last"]))[:1])
        life = when(said)
    elif e.get("ledger"):
        said, life = "", max((r["ended"] for r in rows if r["device"] == e["ledger"]), default=None)
    else:
        said, life = "", steps[-1][0] if steps else None
    if life and not e.get("quiet"):
        lines.append(f"{name}: last complete run {life:%m-%d %H:%M} {said[20:]}".rstrip())
    if e.get("silent_hours") and (life is None or now - life > datetime.timedelta(hours=float(e["silent_hours"]))):
        why = next((text for t, _, text in reversed(steps) if text.startswith("stopped") and (life is None or t > life)), None)
        errors = os.path.expanduser(e.get("errors") or "")
        if why is None and (life is None or (written(errors) or life) > life):
            why = next((ln for ln in reversed(read_lines(errors)) if ln.strip()), None)
        step, after = typed(e.get("start"), path or "logs/dashboard-job/ledger.tsv")
        out.append(Finding(f"silent:{name}", True, f"{name} does not run to its end: "
                           + (f"last complete run {life:%m-%d %H:%M}" if life else "no complete run on record")
                           + (f"; it says: {job.one_line(why, 300)}" if why else "; it says nothing: not loaded, or it waits for its turn"),
                           step, "silent", after))
    return lines, out


def written(path):
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path))
    except OSError:
        return None


def older_cloud_runs(schedule, now):
    """When the dashboard job's own runs on rented phones of the last seven days began, while its switch lets them begin."""
    if not switch_state(ROOT)[0].get("ddp_weekly"):
        return []
    return [r["started"] for r in ledger_rows(now - datetime.timedelta(days=7), now)
            if (schedule["devices"].get(r["device"]) or {}).get("platform") == "ddp" and r["campaign"] and not no_sitting(r)]


def cloud_week(now, probes):
    """(line or None, [Finding]): the week on rented phones (./bench cloud-week): whether its timer started it, whether it
    ended, what it cost. It is read from what the run leaves on this computer: the log of its launchd agent, whose last
    line begins with CLOUD_END, and the SESSION.json files of its results folder. Without the agent there is nothing to say:
    a week that another computer starts leaves its state in the bucket alone, which week_news asks."""
    agent = probes.agent(CLOUD)
    if not agent:
        return None, []
    args, top, log = agent.get("ProgramArguments") or [], agent.get("WorkingDirectory") or ROOT, agent.get("StandardOutPath") or ""
    path = args[args.index("--settings") + 1] if "--settings" in args[:-1] else os.path.join(top, "cloud-week.json")
    again, s, at = f"./bench cloud-week --settings {shlex.quote(path)}", read_json(path, {}), agent.get("StartCalendarInterval") or {}
    results = os.path.join(os.path.dirname(path), os.path.expanduser(s.get("results") or "cloud-week-results"))
    due = datetime.datetime.combine(now.date(), datetime.time(at.get("Hour", 0), at.get("Minute", 0)))
    due -= datetime.timedelta(days=0 if due <= now - datetime.timedelta(minutes=LATE_START_MIN) else 1)
    since, wrote, out = probes.installed(CLOUD), written(log), []
    lines = [ln.strip() for ln in read_lines(log) if ln.strip()][-400:]
    ends = [ln[len(CLOUD_END):] for ln in lines if ln.startswith(CLOUD_END)]
    ended = bool(lines) and lines[-1].startswith(CLOUD_END)
    if since and due >= since and (wrote is None or wrote < due - datetime.timedelta(minutes=1)):
        out.append(Finding("cloud:start", True, f"the cloud week was not started by its timer at {due:%m-%d %H:%M}: "
                           + (f"its last start was heard of {wrote:%m-%d %H:%M}" if wrote else "it never was"),
                           here(f"{again.replace(' --settings', ' --install-schedule --settings')}", top), "start",
                           "it puts the timer in again; the computer has to be on and logged in at that hour"))
    elif lines and not ended:
        heard = max(filter(None, [wrote, *(written(f) for f in glob.glob(os.path.join(results, "log", "*.txt")))]))
        if now - heard > datetime.timedelta(hours=CLOUD_SILENT_H):
            out.append(Finding("cloud:end", True, f"the cloud week did not end: last heard of {heard:%m-%d %H:%M}: {job.one_line(lines[-1], 200)}",
                               here(again, top), "end", "it takes the run up where it stopped, and nothing is billed twice"))
    if ended and len(ends) > 1 and not any(CLOUD_GOOD.match(x) for x in ends[-2:]):
        out.append(Finding("cloud:settings", True, f"the cloud week measures nothing, two starts in a row: {job.one_line(ends[-1], 300)}",
                           here(again, top), cause_of(ends[-1]), f"once what it names is corrected (the settings are {path})"))
    runs = []
    for f in glob.glob(os.path.join(results, "raw", "*", "SESSION.json")):
        d = read_json(f, {})
        t = job.parse_ts(d.get("ended"))
        if t and naive(t) <= now:
            runs.append((naive(t), d))
    runs.sort(key=lambda x: x[0])
    days = s.get("days_between_runs") or 7
    whole = [t for t, d in runs if d.get("state") != "failed"]
    begun = max(filter(None, [since, whole[-1] if whole else None]), default=None)
    if not out and begun and now - begun > datetime.timedelta(days=days + 2):
        out.append(Finding("cloud:old", True, f"the cloud week has brought no result since {begun:%m-%d %H:%M}, one is due every {days} days"
                           + (f"; it says: {job.one_line(ends[-1], 200)}" if ends else ""), look(log), "old", f"then: {here(again, top)}"))
    for f in sorted(glob.glob(os.path.join(results, "log", "f*-news-*.txt"))):
        run, told = os.path.basename(f).split("-")[0], written(f)
        if told and datetime.timedelta() <= now - told < datetime.timedelta(hours=MISSED_H):      # in the sheet of the morning after it
            out += [Finding(f"cloud:look:{run}", False, f"the cloud week, run {run}: {job.one_line(line, 400)}", look(f), "look")
                    for line in job.read_lines(f) if line.startswith(CLOUD_LOOK)]
    paid = sum((d.get("money") or {}).get("billed") or 0 for t, d in runs if t > now - datetime.timedelta(days=7))
    said = "no start yet" if not (wrote and lines) else f"its last start, {wrote:%m-%d %H:%M}: " + (
        job.one_line(ends[-1], 200) if ended else "it runs, or was cut off")
    if runs:
        last = [d for _, d in runs if d.get("run") == runs[-1][1].get("run")]
        said = (f"run {last[-1].get('run')} of {runs[-1][0]:%m-%d}: " + ", ".join(f"{d.get('device_name') or d.get('device')} {d.get('state')}" for d in last)
                + f"; {paid:.2f} dollars in 7 days" + (f" of {s['dollars_per_week']:g}" if s.get("dollars_per_week") else "") + f"; {said}")
    return f"the cloud week: {said}", out


def newest_cloud_week(folders, settings, now):
    """The newest dated folder of this named week on main, or (None, None)."""
    name = settings.get("name", "week")
    runs = []
    for folder in folders or ():
        date, sep, rest = folder.partition(f"-cloud-{name}-")
        if sep and rest and len(date) == 10:
            t = when(f"{date} 00:00:00")
            if t and t <= now:
                runs.append((t, folder))
    return max(runs, default=(None, None))


def cloud_week_import(now, probes, settings, rows):
    """The last completed look and newest week on main, with a call per cause and day."""
    try:
        with open(settings, encoding="utf-8") as fh:
            s = json.load(fh)
    except (OSError, ValueError):
        s = None
    done = sorted((r for r in rows if r["verdict"] in job.CLOUD_WEEK_VERDICTS.values() or r["verdict"] == "TIMEOUT"),
                  key=lambda r: r["ended"])
    last = done[-1] if done else None
    again = here("./bench dashboard-job auto --take-weeks")
    out = []

    def call(cause, words, step=again, then=""):
        out.append(Finding(f"cloud-import:{cause}:{now:%F}", True, words, step, cause, then))

    looked = f"{last['ended']:%F %H:%M} ({last['verdict']})" if last else "never"
    if last and last["verdict"] != "OK":
        call(last["verdict"], f"the cloud week import ended {last['verdict']}: {last['words']}")
    installed = probes.installed(job.firing_label(job.CLOUD_WEEK))
    last_at = last["ended"] if last else installed
    if last_at is None or now - last_at > datetime.timedelta(hours=30):
        words = f"last look {last['ended']:%F %H:%M}, more than 30 hours ago" if last else "no look is recorded"
        call("late", f"the cloud week import has not looked lately ({words})")

    folders = probes.main_folders() if isinstance(s, dict) else None
    newest, name = newest_cloud_week(folders, s, now) if folders is not None else (None, None)
    week = name or ("none" if folders is not None else "unknown")
    if folders is not None:
        days = s.get("days_between_runs", 7)
        limit = (days if type(days) is int and days >= 1 else 7) + 3
        since = newest or min(filter(None, [installed, done[0]["ended"] if done else None]), default=None)
        if since and (now.date() - since.date()).days > limit:
            words = f"the newest is {name}" if name else f"none on main since the import was set up on {since:%F}"
            call("old", f"no cloud week has reached main for more than {limit} days ({words})",
                 here(f"python3 scripts/cloud_week_import.py --new {shlex.quote(settings)} --check"),
                 "look at the weekly run's Actions page on GitHub")
    return f"cloud week import: last look {looked}; newest on main: {week}", out


def pair_directions(now):
    """(the line of the counts, [a phone whose launches began to lean with the newest night]): where the directions of all pairs of launches may
    decide between two versions (changed.by_signs), from the records of this checkout's last DIRECTION_DAYS days."""
    try:
        rows = count_moves.phone_rows(ROOT, since=f"{now - datetime.timedelta(days=DIRECTION_DAYS):%F}")
        changed.learn({}, count_moves.directions(rows), count_moves.folders(rows))
        return "; ".join(changed.signs_lines()) or "no launches on record", changed.signs_lines(since=now.astimezone() - datetime.timedelta(days=1))
    except (AttributeError, OSError, ValueError, KeyError, TypeError) as e:
        return f"not read ({type(e).__name__})", []


def standing_marks(now):
    """[Finding]: files another program leaves when it stands still, and says no more about. ops/local-paths.json,
    "morning_marks": [{"name", "files": a pattern, "hours": how old one may be, "step": the command a person types; {file} is
    the file's path}]. One finding for each file older than that: since when, and its first line."""
    def marks(e):
        out, name = [], e["name"]
        for path in sorted(glob.glob(os.path.expanduser(e["files"]))):
            try:
                since = datetime.datetime.fromtimestamp(os.path.getmtime(path))
            except OSError:     # gone meanwhile: repaired
                continue
            if now - since > datetime.timedelta(hours=float(e.get("hours", 24))):
                said = next((ln.strip() for ln in read_lines(path) if ln.strip()), "")
                step, after = typed(str(e.get("step") or "").replace("{file}", path), path)
                out.append(Finding(f"mark:{name}:{os.path.basename(path)}", True, f"{name}: {os.path.basename(path)} stands since {since:%m-%d %H:%M}"
                                   + (f": {begin(said, 300)}" if said else ""),
                                   step, cause_of(said) or "stands", after or f"when it is repaired: rm {shlex.quote(path)}"))
        return out
    return [x for got in entries("morning_marks", marks) for x in got]


def rows_without_number(sessions, session_cells, monday):
    """How many rows of this week's newest run of each list have no number and are not named as left out (gate_deferred): a machine
    whose runner measures a whole list or nothing only counts them."""
    seen, short = set(), 0
    for t, camp in sessions:        # newest first
        if t < monday or session_cells.get(camp) in seen:
            continue
        seen.add(session_cells.get(camp))
        try:
            with open(os.path.join(job.ROOT, camp, "SESSION.json"), encoding="utf-8") as fh:
                s = json.load(fh)
            short += 0 if s.get("gate_deferred") else max(0, s["cells_expected"] - s["cells_with_records"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return short


def machine_week(schedule, key, at, known):
    """(when the last list of this week was measured or None, what the week still lacks, "" = nothing) of a machine of its own.
    From the records, as its own firing asks (week_state): a firing that measured nothing may end OK too."""
    dev, monday = schedule["devices"][key], job.week_start(at.astimezone())
    sessions = job.device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]
    _, todo, _ = job.week_state(schedule, dev, sessions, known["session_cells"], monday, known["session_gate"])
    rows = len(job.week_rerun(sessions, known["session_cells"], monday, known["session_gate"], dev=dev))
    left = [f"the list{'s' if len(todo) > 1 else ''} {', '.join(todo)}"] if todo else []
    left += [f"{rows} row{'s' if rows > 1 else ''} that {'were' if rows > 1 else 'was'} left out"] if rows else []
    short = rows_without_number(sessions, known["session_cells"], monday)
    left += [f"{short} row{'s' if short > 1 else ''} without a number"] if short else []
    return naive(sessions[0][0]) if sessions and sessions[0][0] >= monday else None, " and ".join(left)


def uncleared(rows):
    """What this week's newest list says when a machine's other work was not kept off for it (linux_week.UNCLEARED), or ""."""
    found = [re.search(r"the machine was not cleared for this list( \([^)]*\))?", r["words"]) for r in rows]
    return next((f"; {m[0]}" for m in reversed(found) if m), "")


def retakes_waiting(key):
    """What the job noted of a device's retakes that it left out of a sitting (dashboard_job.queue_sittings), or ''."""
    try:
        entries = job.regression_watch.load_state(job.LOG_DIR, job.regression_watch.RETAKES)
    except job.regression_watch.Config as e:
        return f"; its retakes cannot be read: {job.one_line(str(e), 160)}"
    waits = [e["waits"] for e in entries if e.get("device") == key and e.get("status") == "pending" and e.get("waits")]
    return f"; retakes that wait since {min(w['since'] for w in waits)[:16]}: {len(waits)} ({waits[-1]['why']})" if waits else ""


def turn_ends(dev, t):
    """When a computer's own firing of `t` is over at the latest: its release_by, or the wait for its turn and the work after it."""
    wait, work = dev.get("wait_minutes") or 0, (dev.get("measure") or {}).get("minutes")
    return job.release_deadline(dev, t) or t + datetime.timedelta(minutes=max(LATE_START_MIN, wait + max(wait, work + 30 if work else 0)))


def other_keys(schedule, now, rows, known, probes, seen=(), placed=lambda key: None):
    """(verdicts, findings) of slots whose "only" is no phone of the schedule (a computer with a day of its own). What the week of a
    machine of the schedule still lacks comes from its records (machine_week), that of another key from its lines. A turn is judged
    when its firing has left its line or its time is over; the last turn of a week also in the week after, until that one's first,
    unless nothing shows that there was a firing then: `placed` tells when its timer was put in place."""
    verdicts, out, monday, week = [], [], job.week_start(now), datetime.timedelta(days=7)
    minute, late = datetime.timedelta(minutes=1), datetime.timedelta(minutes=LATE_START_MIN)
    phones = {k for k, d in schedule["devices"].items() if d.get("platform") in job.FIRING_PLATFORMS}
    for key in dict.fromkeys(s["only"] for s in schedule.get("slots") or [] if s.get("only") and s["only"] not in phones):
        dev, due = schedule["devices"].get(key) or {}, slot_times(schedule, key, monday - minute, monday + week - minute)
        mine = [r for r in rows if r["device"] == key]
        got, last = [r for r in mine if r["started"] >= monday], [r for r in mine if monday - week <= r["started"] < monday]
        begun = next((t for t in reversed(due) if t <= now < turn_ends(dev, t) and not any(r["started"] >= t - late for r in got)), None)
        nxt = next((t for t in due if t > now), None)
        said = f"{got[-1]['verdict']}: {begin(got[-1]['words'], 160)}" if got else "no line at all"
        if dev:
            at, left = machine_week(schedule, key, now, known)
        else:
            at = next((r["ended"] for r in reversed(got) if r["verdict"] == "OK"), None)
            left = "" if at else "the whole week"
        ago = slot_times(schedule, key, monday - week - minute, monday - minute)
        there = ago and (last or any(c.only == key and monday - week <= c.at < monday for c in seen) or (placed(key) or now) <= ago[-1])
        if there and not at and now < (due or [monday + week])[0] and not any(r["verdict"] == "OK" for r in last):
            was = f"{last[-1]['verdict']}: {begin(last[-1]['words'], 160)}" if last else "no line at all"
            out.append(Finding(f"behind:{key}:{monday - week:%F}", True, f"{key}: last week ended and it was not measured ({was})",
                               here(f"./bench dashboard-job {key}" if dev else f"./bench dashboard-job auto --only {key}"), cause_of(was), after=() if last else ((f"firing:{key}",),)))
        lacks = f": {left}" if dev else ""
        if not left:
            verdicts.append((key, "done", f"measured {day(at or now)}{uncleared(got)}"))
        elif probes.running(key):
            verdicts.append((key, "to come", f"at work now; the week lacks {left}"))
        elif begun:
            verdicts.append((key, "to come", f"its firing of {day(begun)} {begun:%H:%M} has left no line yet and has time until {turn_ends(dev, begun):%H:%M}{lacks}"))
        elif nxt:
            verdicts.append((key, "to come", f"{day(nxt)} {nxt:%H:%M}{lacks}" + (f" (last: {said})" if got else "")))
        elif due:
            verdicts.append((key, "behind", f"this week lacks {left} ({said})" if dev else f"not measured this week ({said})"))
            out.append(Finding(f"behind:{key}:{monday:%F}", True, f"{key}: its time of this week is over and it " + (
                f"lacks {left} ({said})" if dev else f"was not measured ({said})"), here(f"./bench dashboard-job {key}" if dev else f"./bench dashboard-job auto --only {key}"), cause_of(said),
                               after=() if got else ((f"firing:{key}",),)))
    return verdicts, out


def ended_short(week, monday, known):
    """The runs the week before `monday` ended without and had room for: {device: {cells file: tag}}."""
    last = monday - datetime.timedelta(minutes=1)
    old = Forecast(week.schedule, dict(known, rows=[r for r in known["rows"] if (job.parse_ts(r["timestamp"]) or monday.astimezone())
                                                    < monday.astimezone()]), None, last, own=week.own)
    old.since, old.probes = week.since, week.probes
    plan = old.compare(last)
    old.cost(plan)
    out = {k: {f: old.tags(k)[f] for f in p["lost"]} for k, p in plan.items() if p["lost"]}
    for k in (k for k, d in old.devices.items() if d.get("queue")):
        left = old.left(k, (monday - datetime.timedelta(days=7)).astimezone(), last)
        out.update({k: left} if left else {})
    return out


# ---------------------------------------------------------------- the findings

def lists_mark(schedule):
    """A mark that changes with the schedule and with what stands in the lists of the week."""
    h = hashlib.sha256(json.dumps(schedule, sort_keys=True).encode())
    for f in sorted(filter(None, weekly_files(schedule))):
        h.update("\n".join([f, *read_lines(os.path.join(ROOT, f))]).encode())
    return h.hexdigest()[:16]


@one_state
def build(schedule, now, probes, before=None, earlier=None):
    """The facts of the sheet, from the last whole report (`before`; at least a day, at most a week) to now -> {"first": the
    numbers that are watched, "head": the night in one line, "should", "ran", "pages", "stopped", "next": [lines],
    "verdicts": [(key, verdict, words)], "findings": [Finding], "counts": [(name, words)], "left_out": {"week", "mark", "lists"}: what
    never had room in this week, "silent": the ids standing() leaves out, "since": the names first_days() keeps}. `earlier`: the "left_out" of the week before."""
    UNREAD.clear()
    local_keys()
    schedule, missing = job.without_gone(schedule)
    monday, a_day = job.week_start(now), now - datetime.timedelta(days=1)
    upstream, files, programs = ask_upstream(probes), ask_public_files(probes), ask_programs(probes)
    news = week_news.ask(now, probes, MORNING, older_cloud_runs(schedule, now)) if week_news else lambda: ([], [])      # first of all: the sign-in alone may take five seconds
    cut = max(min(before or a_day, a_day), now - datetime.timedelta(days=7))
    last_week = monday - datetime.timedelta(days=7)
    since = now - datetime.timedelta(days=LOOKBACK_DAYS)
    settings = job.local_path("cloud_week_settings", os.path.join(ROOT, "ops", "local-paths.json"))
    rows = ledger_rows(since, now, older_device=job.CLOUD_WEEK if settings else None)
    cloud_rows = [r for r in rows if r["device"] == job.CLOUD_WEEK]
    rows, posted = [r for r in rows if r["device"] != job.CLOUD_WEEK], post_rows(since, now)
    seen, sessions = choices(since, now), load_sessions(since)
    unlisted, rows = [r for r in rows if r["verdict"] == job.NO_LIST], [r for r in rows if r["verdict"] != job.NO_LIST]     # no sittings
    posts = [p for p in posted if p.get("dirs") != "page job"]      # the page's own job writes into the same ledger
    old = [r for r in rows if STAYED in r["words"] and not of_gap(r)]      # the week's line of that firing says why
    refused = [r for r in rows if NO_START in r["words"]]
    lines = rows
    rows = [r for r in lines if not no_sitting(r)]
    weekly = [r for r in rows if not of_gap(r)]
    evening = [r for r in lines if r["verdict"] == "EVENING" or r["verdict"] != "NOTHING" and r["words"].startswith("evening step")]
    devices, findings, stopped, verdicts = schedule["devices"], [], [], []
    known = known_now()
    # records of a sitting that has no SESSION.json yet: it runs now, or it was cut off. The job reads a campaign with no
    # SESSION.json as a hand run that covers the whole week; until it is half a day old it is no session here
    young = collections.defaultdict(lambda: None)
    for r in known["rows"]:
        if job.DASHBOARD_CAMPAIGN in r["campaign"] and r["campaign"] not in known["admitted"]:
            young[r["campaign"]] = max(filter(None, (young[r["campaign"]], job.parse_ts(r["timestamp"]))), default=None)
    young = {c for c, t in young.items() if t and now - naive(t) < datetime.timedelta(hours=12) and job.gone_runs.is_here(ROOT, c)}
    known["rows"] = [r for r in known["rows"] if r["campaign"] not in young]
    week = Forecast(schedule, known, probes, now)
    with_change, schedule = schedule, job.schedule_at(schedule, now)        # `with_change`: the lists for some days in it too
    devices = schedule["devices"]

    # 1. what should have run: the firings due and what the job's plan held for the night
    keys = [None, *week.own]
    fires = {None: firings(schedule, None, last_week, now, seen, lines, posts, probes)}
    start = {}      # since when a phone has timers of its own: before that the shared firing took it
    for k in (k for k in week.own if week.own[k]):
        due = slot_times(schedule, k, last_week, now)
        first = [c.at for c in seen if c.only == k and any(abs(c.at - t) <= datetime.timedelta(minutes=LATE_START_MIN) for t in due)]
        first += [c.at for c in seen if k in c.own]     # the shared firing says so each time; the agent's file may have been written again since
        start[k] = min([t for t in (probes.installed(job.firing_label(k)), *first) if t], default=last_week) - datetime.timedelta(minutes=1)
        fires[k] = [f for f in firings(schedule, k, last_week, now, seen, lines, posts, probes) if f[0] >= start[k]]
    week.since = start
    running = week.under_way(now, seen, rows, probes, young)
    plan = week.compare(now, running)
    for k in plan:
        plan[k]["tags"] = week.tags(k)
    sharing = week.cost(plan)

    def took(k):
        """The firings that had to take a phone, night by night."""
        return sorted([f for f in fires[None] if f[0] < start[k]] + fires[k]) if k in start else fires[None]
    planned = week.planned(max(cut, monday), now)
    should = [f"firing {k or 'shared'} {due:%H:%M}: {what}, {words}" for k, got in fires.items() for due, what, words in got if due >= cut]
    should += [said for k in start for said in spares(schedule, k, max(cut, start[k]), now, seen, lines, posts, probes)]
    should += [f"{k}: {', '.join(plan[k]['tags'][f] for f in files)}" for k, files in planned.items() if files]
    findings += timer_findings(schedule, probes) + without_records(week, monday) + each('"morning_asks" in ops/local-paths.json', programs, other=[])
    for k, got in fires.items():
        last = [f for f in got if f[0] >= cut]
        machine = k is not None and devices.get(k, {}).get("platform") not in job.FIRING_PLATFORMS
        # a computer has a day or two of the week: what never came stands until it was measured, by a firing or by hand
        stands = machine and got and not any(r["device"] == k and r["started"] >= got[-1][0] and not no_sitting(r) for r in rows)
        gone = [f for f in last or (got[-1:] if stands else ()) if f[1] == "missing"]
        if gone:
            findings.append(Finding(f"firing:{k or 'shared'}", not last or len(gone) == len(last), f"the firing of {k or 'the shared label'} due "
                                    f"{', '.join(f'{f[0]:%m-%d %H:%M}' for f in gone)} never came",
                                    f"launchctl print gui/$(id -u)/{job.firing_label(k)}", "missing",
                                    "it says whether the agent is there and how it ended last; nothing fires while the computer sleeps or is off"
                                    + (f". Until it fires, by hand: {here(f'./bench dashboard-job {k}')}" if machine and k in devices else "")))
        stopped += [f"the firing {k or 'shared'} of {due:%H:%M}: {words}" for due, what, words in last if what in ("died", "late")]
        for due, what, words in last:
            crash = what == "died" and crashed(k, due, now)
            if crash:
                findings.append(Finding(f"crash:{k or 'shared'}", True, f"the job itself broke at the firing {k or 'shared'} of {due:%m-%d %H:%M}: {crash}",
                                        here(f"tail -n 40 logs/dashboard-job/launchd{'.' + k if k else ''}.err"), cause_of(crash), AGAIN))

    said = [(r["ended"], f"{r['device']}, the firing of {r['started']:%m-%d %H:%M}: {begin(r['words'], 300)}") for r in refused]
    said += [(p["at"], f"since the post of {p['at']:%m-%d %H:%M}: the {part.strip()}") for p in posts
             for part in (p.get("note") or "").split("; the ")[1:] if NO_START in part]
    said = [x for x in said if x[0] >= cut and not any(r["verdict"] == "OK" and r["started"] > x[0] for r in weekly)]     # measured since: repaired
    if said:
        findings.append(Finding("start", True, max(said)[1],
                                here("./bench dashboard-job auto --dry-run"), NO_START,
                                "it shows what does not start; repair that on main, or check out the last commit that starts: "
                                "tonight's firings do not start before"))
    for k in dict.fromkeys(r["device"] for r in rows if r["verdict"] == "DIED" and r["ended"] >= cut):
        r = next(r for r in reversed(rows) if r["device"] == k and r["verdict"] == "DIED")
        how = DIED.search(r["words"])
        if not how or how.group(1) == "exit":       # a signal is a computer going down, or a hand: the next firing starts again
            findings.append(Finding(f"crash:{k}", True, f"the job itself broke, {k}, {r['started']:%m-%d %H:%M}: {begin(r['words'], 400)}",
                                    here(f"tail -n 40 logs/dashboard-job/launchd{'' if k == 'auto' else '.' + k}.err"), cause_of(how.group(2) if how else r["words"]), AGAIN))
    stopped += [f"{r['device']}: the firing of {r['started']:%m-%d %H:%M}{'' if r['words'].startswith('NOT PUBLIC') else ' measured nothing'}: {begin(r['words'], 200)}"
                for r in lines if r["verdict"] == "NOTHING" and r["ended"] >= cut and r not in refused
                and "; counting for up to " not in r["words"]
                and not r["words"].startswith(dashboard_post.NO_DROPS)]        # drops() says that, from the post's own line
    for r in lines:         # a firing that measured, or began another count, can have lost one
        faults = [part for part in r["words"].split("; ") if UNCOUNTED.search(part)]
        if faults and r["ended"] >= cut and r not in refused:
            stopped.append(f"{r['device']}: the firing of {r['started']:%m-%d %H:%M}, the counts of right answers: {begin('; '.join(faults), 200)}")
    stopped += dict.fromkeys(f"{r['device']}: {job.one_line(r['words'], 300)}" for r in unlisted if r["ended"] >= cut)
    for path in dict.fromkeys(p for lists in missing.values() for p in lists):
        findings.append(Finding(f"list:{path}", True, f"{path} is not in this checkout, so {', '.join(k for k in missing if path in missing[k])} "
                                "cannot measure it; the other lists run", f"git -C {shlex.quote(ROOT)} log --oneline -3 -- {shlex.quote(path)}", "missing",
                                "the first line is the commit that took it away: bring the file back, or take its entry out of ops/dashboard-v1/schedule.json"))
    for k in devices:       # the evening before, nothing could start on the phone, and no sitting came after it
        r = next((r for r in reversed(evening) if r["device"] == k and r["ended"] >= cut and NOTHING_TONIGHT.search(r["words"])), None)
        if r and not any(x["device"] == k and x["started"] >= r["ended"] and x["verdict"] in RAN for x in rows):
            why = NOTHING_TONIGHT.search(r["words"])[1]
            findings.append(Finding(f"nothing:{k}", True, f"{k} measured nothing after the evening of {day(r['started'])}: {begin(why, 300)}",
                                    here(f"./bench dashboard-job auto --only {k} --evening-send --dry-run"), cause_of(why),
                                    "it says what the phone lacks now; the next evening step sends what this computer has, a phone that adb does not list needs its cable or network"))
    for k in devices:       # the lists the phone had no room for, whatever else goes: the evening step asks again every evening
        r = next((r for r in reversed(evening) if r["device"] == k and r["ended"] >= cut and NO_ROOM.search(r["words"])), None)
        short = [(tag, float(free), float(needs), int(n)) for tag, free, needs, n in NO_ROOM.findall(r["words"]) if int(n) > 1] if r else []
        if short:
            findings.append(Finding(f"room:{k}", True, f"{k} has no room for " + ", ".join(
                f"{tag} ({free:.1f} GB free, {needs:.1f} GB needed, {n} evenings in a row)" for tag, free, needs, n in short),
                look(f"logs/dashboard-job/{r['started']:%F}-{k}-evening.log"), "; ".join(tag for tag, *_ in short),
                f"free {', '.join(f'{needs - free:.1f} GB for {tag}' for tag, free, needs, n in short)} on {k}; it then runs by itself the next night"))
    findings += files_wanted(rows, cut, schedule)
    if old and old[-1]["ended"] >= cut:
        why = job.one_line(old[-1]["words"].split(STAYED, 1)[1].lstrip(": "), 200)
        stopped.append(f"the checkout {STAYED} at the firing of {old[-1]['started']:%m-%d %H:%M}, so it measured the lists it had: {why}")
        days = {r["started"].date() for r in old if r["ended"] > now - datetime.timedelta(days=7)}
        if len(days) >= SAME_CAUSE:
            findings.append(Finding("stayed", True, f"on {len(days)} of the last 7 days the job could not begin on the newest commit and measured the "
                                    f"lists it had: {why}", f"git -C {shlex.quote(ROOT)} status --short", cause_of(why),
                                    "what it lists keeps the checkout from origin/main: commit it or put it away"))

    stopped += filter(None, [keys_missing()])
    findings += [Finding(f"part:{name}", True, f"scripts/{name}.py does not load, so what it knows is missing here: {said}",
                         here(f"python3 scripts/{name}.py --help"), cause_of(said)) for name, said in BROKEN.items()]

    # 2. what ran
    (ran, gone), got_runs = evening_steps(schedule, start, evening, now, cut), collections.defaultdict(set)
    for k, words in gone:
        if any(f.id == f"agent:{job.firing_label(k)}.evening" for f in findings):        # not loaded: said above, with the command
            stopped.append(words)
        elif schedule.get("no_send_window"):
            findings.append(Finding(f"evening:{k}", True, f"{words}; the night sends no model file itself (no_send_window), so a run whose copies are not on "
                                    "the phone is left out", f"launchctl print gui/$(id -u)/{job.firing_label(k)}.evening", "missing",
                                    "it says whether the agent is there and how it ended last; nothing fires while the computer sleeps or is off"))
        else:
            stopped.append(f"{words}; the night sends its files itself")
    for r in rows:
        if r["ended"] < cut or r["device"] not in devices:
            continue
        mine = {n: d for n, d in sessions.items() if d.get("device_key") == r["device"] and d.get("phase") == "payload"
                and r["started"] - datetime.timedelta(minutes=1) <= (when(d.get("started")) or d["at"]) <= r["ended"]}
        if r["device"] not in plan:
            got_runs[r["device"]] |= {d.get("cells") for d in mine.values() if d.get("admitted")}
        fired = any(r["device"] in c.chosen and abs((c.at - r["started"]).total_seconds()) < 7200 for c in seen) \
            or devices[r["device"]].get("platform") == "ddp" or devices[r["device"]].get("queue") or asked_for(r, seen)
        tags = ", ".join(run_tag(n, d) for n, d in sorted(mine.items(), key=lambda x: x[1]["at"])) or "no run"
        ran.append(f"{r['device']}: {tags}: {r['verdict']}, {r['started']:%H:%M}-{r['ended']:%H:%M}" + ("" if fired else " (by hand)")
                   + (f"; {begin(r['words'][4:], 200)}" if r["words"].startswith("ok; ") else ""))
    of = {(k, f) for k, files in planned.items() for f in files}

    ran += older_answers(rows, cut, before)
    ran += [line for k, dev in devices.items() if dev.get("platform") == "android" for line in no_lines_beside(k, dev, sessions, monday)]
    more, f = each("what works beside the phones' job", other_programs, devices, rows, now, cut, other=([], []))
    ran, findings = ran + more, findings + f + each('"morning_marks" in ops/local-paths.json', standing_marks, now, other=[])
    more, told = beside_job.look(now, probes.given, MORNING) if beside_job else ([], [])
    ran, findings = ran + more, findings + [Finding(*x) for x in told]
    line, f = each("the week on rented phones", cloud_week, now, probes, other=("", []))
    ran, findings = ran + ([line] if line else []), findings + f
    if settings:
        line, f = cloud_week_import(now, probes, os.path.join(ROOT, settings), cloud_rows)
        ran.append(line)
        findings += f
    more, told = news()      # the same week as its bucket has it, whichever computer ran it
    ran, findings = ran + more, findings + [Finding(*x) for x in told if not f or x[0] in week_news.RESULTS]

    # 3. pages
    page = switch_state(ROOT)[0].get("page_repo")
    page = job.local_path("page_clone") or os.path.expanduser(page if isinstance(page, str) else "")      # the page's own job keeps a clone of its own
    built, main_at = probes.page_at(page), probes.main_at()
    mine = [p for p in posts if p["at"] >= cut]
    held = [p for p in mine if re.search(r"=(HOLD|FAIL)\b", p.get("check") or "")]
    built_now = [p for p in posted if p["at"] >= cut and p.get("page_commit")]
    out = [p for p in posted if p["at"] >= cut and (p.get("publish") or "").startswith("published")]
    pages = [f"{len(mine)} posts: {len(held)} held by the session check, {sum((p.get('push_bench') or '').startswith('pushed') for p in mine)} pushed, "
             f"{len(built_now)} pages built, {len(out)} published" + (f" (last {out[-1]['at']:%m-%d %H:%M})" if out else ""),
             f"the page is of {datetime.datetime.fromtimestamp(built):%m-%d %H:%M}" if built else "the page's age was not read"]
    pages += [f"{p['dirs']}: {p['push_bench']}" for p in mine if re.search("other repository|not published here", p.get("push_bench") or "")]
    pages += dict.fromkeys(f"marked by the session check, not held for it: {job.one_line(text, 300)}"
                           for p in mine for text in MARKED.findall(p.get("note") or ""))
    gone = probes.loaded(PAGE_JOB) is False and PAGE_JOB.rpartition(".")[2] not in job.local_path("timers_off").replace(",", " ").split()
    line, f = ("", None) if gone else each("logs/dashboard-job/page-job.json", page_job, now, other=("the page's own job: its note cannot be read", None))
    pages += [line] if line else []
    sw, wrong, _ = switch_state(ROOT)
    off = [] if wrong else [k for k in ("push_page", "publish") if sw.get(k) is False]
    if off:
        pages.append(f"the page is switched off here ({' and '.join(off)} in ops/autopilot/switch.local.json): no post renews it until {'they are' if len(off) > 1 else 'it is'} on again")
    idle = ""
    if gone:
        idle, f = each("logs/dashboard-job/page-job.json", page_off, now, probes, off, other=("The page's own job is off, and its note cannot be read", None))
        pages += [] if idle or f else ["the page's own job is off"]
    f = f or page_finding(posted, built, main_at, bool(off or idle))      # a page that is off is old by itself
    m = next((m for m in (SKIPPED_CHECKS.search(p.get("page") or "") for p in reversed(posted) if p["at"] >= cut) if m), None)
    pages += [f"the page went out without a check: {begin(m.group(1), 300)}"] if m else []
    beside, waiting_pairs = each("the pairs of versions", pairs, now, other=([], []))
    fell = each("the second runs of the check for drops", drops, posts, now, other=[])
    if f and any(x.id == "drops" for x in fell) and "regression comparison" in f.what:       # one cause: that check is what held the page
        f = None
    findings += beside + fell + ([f] if f else [])
    unread = {m[1]: (m[0], p) for p in mine for m in CPU_PART_UNREAD.finditer(p.get("note") or "")}
    findings += [Finding(f"cpu-part:{phone}", True, words, look(f"results/raw/{(p.get('dirs') or '').split(' ')[0]}/app-path-android"), phone,
                         "a llama.cpp log there has no CPUPART line above its output: android/bench/run_cell.py sampler_shell writes it")
                 for phone, (words, p) in sorted(unread.items())]

    asked = {k: probes.phone(k, devices[k]) for k in plan}      # before the releases: a slow net leaves no phone unknown
    for k, p in asked.items():
        floor = job.free_floor_gb(devices[k])
        if p and floor and p.get("free_gb") is not None:       # the job takes its own copies off itself where a run needs the room
            p["short"] = p["free_gb"] + (p.get("copies_gb") or 0) < floor

    # 4. what stopped: each device's nights, then what is held back
    attempts = sorted(weekly + [r for r in refused if r not in weekly], key=lambda r: r["started"])
    lost = {k: lost_nights(schedule, k, now - datetime.timedelta(days=7), seen, attempts, took(k), week) for k in plan}
    for k in plan:
        # what became known since the last report: a sitting that began before it may have ended after it
        known_at = {r["started"]: r["ended"] for r in rows if r["device"] in (k, "auto")}
        stopped += [f"{k}, night of {day(t)}: {text}" for t, _, text in lost[k] if known_at.get(t, t) >= cut]
        ago = [x for x in lost[k] if x[1] == CROWDED]
        if len(ago) >= SAME_CAUSE and ago[-1][0] >= cut and k not in start:     # one that has timers of its own by now is helped
            findings.append(Finding(f"crowded:{k}", True, f"{k}: on {len(ago)} of the last 7 nights its firing time went by while the firing before it was "
                                    "still at work (launchd starts no second one and leaves no line)",
                                    *plists(probes, job.firing_label(k), CROWDED, f"\"only\": \"{k}\" slots in ops/dashboard-v1/schedule.json come first; ")))
        ago = lost[k][-SAME_CAUSE:]
        if len(ago) == SAME_CAUSE and all(c == HELD for _, c, _ in ago) and ago[-1][0] >= cut and not any(
                r["device"] == k and r["verdict"] == "OK" and r["started"] > ago[0][0] for r in weekly):
            findings.append(Finding(f"held:{k}", True, f"{k} was held by other work at its firings {SAME_CAUSE} nights in a row ({ago[-1][2]})",
                                    look(devices[k].get("hold") or "logs/dashboard-job/ledger.tsv"), HELD, f"it names the holder: agree on a night for {k}"))
    nights = {text for k in plan for _, _, text in lost[k]}       # a night's own line says it
    stopped = [x for x in stopped if not (x.startswith("the firing ") and x.split(": ", 1)[-1] in nights)]
    blocked = {}
    for k, dev in devices.items():
        if dev.get("platform") == "ddp":
            if case := lab_case(k, job.ddp_tried(k, job.ddp_window(dev, now.astimezone())[1], rows=known["rows"])):
                findings.append(case)
        mine = [r for r in rows if r["device"] == k]
        if not mine:
            continue
        last = next((r for r in reversed(mine) if not of_gap(r)), dict(mine[0], verdict="", words=""))
        m = SKIPPED.search(last["words"])
        if m and last["started"] >= monday and k in plan:
            files = sorted(f.strip() for f in m.group(1).split(","))
            blocked[k] = {f for f in plan[k]["left"] if os.path.basename(f) in files}
            findings.append(Finding(f"build:{k}", True, f"{k}: a side build is not on the phone, so {', '.join(files)} is skipped every night",
                                    look("android/README.md"), ",".join(files), f"its part 'Side builds' has the lines that put the build on {k}"))
        m = OWN_BUILD.search(last["words"])
        if m and last["started"] >= monday and k in plan:
            files = sorted(f.strip() for f in (m.group(2) or "").split(",") if f.strip())
            # the evening step before that night says so when it could not change the build: the next one finds the same then
            tried = next((r for r in reversed(evening) if r["device"] == k and r["started"] < last["started"] and OTHER_BUILDS in r["words"]
                          and last["started"] - r["started"] < datetime.timedelta(hours=24)), None)
            if tried:
                blocked[k] = {f for f in plan[k]["left"] if not files or os.path.basename(f) in files}
            findings.append(Finding(f"build:{k}", bool(tried), f"{k}: the phone's own build is not the pinned one ({m.group(1)}), so "
                                    f"{', '.join(files) or 'every list'} was left out; the next evening step tries again",
                                    here("./bench setup android --replace") if tried else look("docs/dashboard-recurring-job-v1.md"), m.group(1),
                                    f"with the phone's --serial; why the evening step could not: logs/dashboard-job/{tried['started']:%F}-{k}-evening.log"
                                    if tried else "its section 13 says how the evening step puts the pinned build on the phone"))
        # the pinned build that lacks a file leaves no list out: that no evening can make it whole, only the evenings themselves say
        lately = [r for r in evening if r["device"] == k and OTHER_BUILDS in r["words"] and now - r["started"] < datetime.timedelta(hours=48)]
        if len({f"{r['started']:%F}" for r in lately}) > 1 and not any(f.id == f"build:{k}" for f in findings):
            why = re.search(re.escape(OTHER_BUILDS) + r"[^(]*\((.*?)\): left out until", lately[-1]["words"])
            findings.append(Finding(f"build:{k}", True, f"{k}: two evenings in a row could not put the pinned build on the phone "
                                    f"({job.one_line(why.group(1), 300) if why else 'no reason given'})", here("./bench setup android --replace"), "evenings",
                                    f"with the phone's --serial; the whole reason: logs/dashboard-job/{lately[-1]['started']:%F}-{k}-evening.log"))
        # a gap run can leave something for a person too, and the next one's line does not take that back
        since_last = [r for r in reversed(mine) if of_gap(r) and r["started"] >= last["started"]]
        said, m = next(((r, m) for r in [last, *since_last] if (m := BY_PERSON.search(r["words"]))), (None, None))
        if m:
            step, after = typed(m.group(1).strip(), f"logs/dashboard-job/{said['started']:%F}-{k}.log")
            findings.append(Finding(f"person:{k}", True, f"{k}: {begin(said['words'], 200)}", step, cause_of(said["words"]), after))
        if last["verdict"] == "CONFIG" and "holds a sitting already" not in last["words"]:     # tomorrow's has a name of its own
            findings.append(Finding(f"config:{k}", True, f"{k}: the job could not run as set: {begin(last['words'], 200)}",
                                    look(f"logs/dashboard-job/{last['started']:%F}-{k}.log"), cause_of(last["words"]),
                                    "correct what it names in ops/dashboard-v1/schedule.json or in the call"))
        # a fault of the gap runs themselves: no other line says it, and a later one of theirs does not take it back
        fault = next((r for r in reversed(mine) if of_gap(r) and r["verdict"] == "CONFIG" and r["ended"] >= cut), None)
        if fault:
            m = re.search(r"; next: ([^;]+)", fault["words"])
            step, after = typed(m and m.group(1).strip(), f"logs/dashboard-job/{fault['started']:%F}-{k}.log")
            findings.append(Finding(f"gap:{k}", True, f"{k}: the runs for the page's open cells do not work: {job.one_line(fault['words'], 200)}",
                                    step, cause_of(fault["words"]), after))
        for r in mine:
            if r["ended"] >= cut:
                for words, step in signs_in(r):
                    findings.append(Finding(f"sign:{k}:{words}", True, f"{k}: {words} (sitting of {r['started']:%m-%d %H:%M}, its ledger line says "
                                            f"{r['verdict']} {begin(r['words'], 80)})",
                                            look(f"logs/dashboard-job/{r['started']:%F}-{k}.log"), words, f"{k}: {step}"))
    # runs that sittings left out though they ended ok, night after night
    over, named = {}, collections.defaultdict(set)      # named: the lists such a call names
    for k in plan:
        nights, tags = collections.defaultdict(set), {plan[k]["tags"][f] for f in plan[k]["left"]}
        room = " ".join(f.what for f in findings if f.id == f"room:{k}")
        due = collections.defaultdict(set)
        for r in (r for r in rows if r["device"] == k and r["started"] >= monday):
            for tag, why in ({} if went_away(r) else passed_over(r["words"])).items():
                if tag in tags:
                    nights[(tag, *why)].add(r["started"].date())
                    if tag in week.due(k, r["started"]).values():
                        due[tag].add(r["started"].date())
        over[k] = {tag: why for tag, why, _ in nights}
        out = []        # one call for the phone, whatever kept its lists out
        for why, need in sorted({x[1:] for x in nights}):
            n = {x[0]: len(got) for x, got in nights.items() if x[1] == why and not re.search(rf"\b{re.escape(x[0])}\b", room)}
            words = ", ".join(f"{tag} ({x} night{'s' if x > 1 else ''})" for tag, x in sorted(n.items()))
            # a night sends only what it can measure: one that waits for its turn is not left out
            call = {t: x for t, x in n.items() if need < 2 or len(due[t]) >= need}
            if call:
                n, words = call, ", ".join(f"{tag} ({x} night{'s' if x > 1 else ''})" for tag, x in sorted(call.items()))
                named[k] |= set(n)
                out.append((f"{words}: {why}", [f"{t}: {why}" for t in n], "copies" in why))
            elif n:
                stopped.append(f"{k} left out {words}: {why}; a person is called when it was planned for {need} of them, or when a second week in a row ends without it")
        if out:
            type_it, room = here(f"./bench dashboard-job {k}"), not all(copies for *_, copies in out)
            findings.append(Finding(f"passed:{k}", True, f"{k} left out this week, though its sittings ended ok: {'; '.join(words for words, *_ in out)}",
                                    look(f"logs/dashboard-job/{max(max(x) for x in nights.values()):%F}-{k}.log") if room else type_it, "; ".join(sorted(x for _, xs, _ in out for x in xs)),
                                    f"free space on {k}: model copies no weekly list names go first" + (f"; then, in the daytime, {type_it}" if any(copies for *_, copies in out) else "") if room else
                                    "in the daytime: it sends the copies first, then measures"))
    # rows a list ran without: a line for each, so that no list gets shorter in silence
    for k in plan:
        short = collections.defaultdict(set)
        for r in (r for r in rows if r["device"] == k and r["started"] >= monday):
            for said in rows_left_out(r["words"]):
                short[said].add(r["started"])
        for (tag, row, tool), got in sorted((x, got) for x, got in short.items() if max(got) >= cut):
            n = len({t.date() for t in got})
            words = f"{k} {tag}: {row} was not measured ({n} night{'s' if n > 1 else ''}): {tool} is not on the phone as android/engine-pins.json has it"
            if n >= ROWS_NIGHTS:
                findings.append(Finding(f"row:{k}:{tag}:{row}", True, words, look(f"logs/dashboard-job/{max(got):%F}-{k}.log"), tool,
                                        "the build goes on the phone by hand: android/README.md, 'Side builds'"))
            else:
                stopped.append(f"{words}; the evening step sends it when this host has it; a person is called when it happens on {ROWS_NIGHTS} nights")
    # lists that were ended in the middle, twice
    for k in plan:
        stopped += second_try_cut(k, sessions, monday, cut)
        findings += [Finding(f"limit:{k}:{tag}", True, f"{k}: its time limit ended list {tag} {n} times running: {words}", look("ops/dashboard-v1/schedule.json"),
                             f"{tag} {n}", "timeout_hours of that list, when a night has more room; else the list is split in two")
                     for tag, n, words in limit_cuts(week, k)]
    # the same cause again and again, over all the phones: the first try and its retries
    failed = [(t, k, c) for k in plan for t, c, text in lost[k] if c not in (HELD, CROWDED, NO_FIRING, TOO_LATE, NO_START, SHORT)]
    failed += [(r["started"], r["device"], cause_of(r["words"])) for r in rows if (devices.get(r["device"]) or {}).get("platform") == "ddp"
               and r["verdict"] not in ("OK", "CONFIG") and r["started"] > now - datetime.timedelta(days=7)]
    whose = {}      # finding -> the devices it is about
    for cause, n in collections.Counter(c for _, _, c in failed).items():
        hit = sorted(x for x in failed if x[2] == cause)
        if n >= SAME_CAUSE and hit[-1][0] >= cut:
            whose[f"repeat:{cause}"] = {k for _, k, _ in hit}
            findings.append(Finding(f"repeat:{cause}", True, f"\"{cause}\" ended {n} sittings in 7 days ("
                                    + ", ".join(f"{k} {t:%m-%d}" for t, k, _ in hit) + "): the retries do not cure it",
                                    look(f"logs/dashboard-job/{hit[-1][0]:%F}-{hit[-1][1]}.log"), cause, causes=(cause,),
                                    after=tuple((f"phone:{k}",) for k in sorted({k for _, k, _ in hit})) if cause in ("not there", WENT) else ()))
    told = {(k, t.date()) for k in plan for t, _, _ in lost[k]}       # the phone's own line says it with the cause
    stopped += [f"the firing of {r['started']:%H:%M} measured nothing: {r['verdict']} {begin(r['words'], 160)}" for r in rows
                if r["device"] == "auto" and r["ended"] >= cut and r["verdict"] != "OK" and not (r["words"].startswith("busy: ") and all(
                    (k, r["started"].date()) in told for k in r["words"][6:].split("; ")[0].split(", ")))]
    waiting, by_hand = held_now(with_change, now, sessions, rows, posts, probes, seen, cut=cut)
    lines, newer, off = newer_releases(rows, devices, now, cut, sessions)
    findings += newer
    for x in waiting or []:
        of_newer = x.get("kind") == "row" and re.match(r"\S+ \S+ \S+ at (\S+) of ", x["what"])
        if of_newer:
            x["causes"] = (f"newer {of_newer.group(1)}",)
            if x["person"] and (of_newer.group(1), x["device"]) in off:
                x.update(person=False, next="nothing: that release is off the phone's lists")
        k, d, broke = x["device"], sessions.get(x["what"]) or {}, x["why"].startswith(("held by the session check", "never handed to the post"))
        if broke and k in plan and (d.get("runner_exit") or d.get("failures") or not whole(x["what"], d, None, None)):
            row = sitting_of(rows, d)
            words, cause = cut_words(row, sessions, x["what"], d)
            again = row and row["verdict"] != "OK" and cause_of(row["words"])
            x["after"] = ((f"repeat:{again}", f"cause {again}"),) if again else ()
            x["why"] = f"{words}; {x['why']}"
            x["causes"] = (f"{k}: {cause}",) if cause else x.get("causes") or ()
            later = [s["at"] for s in sessions.values() if s.get("phase") == "payload" and s.get("admitted") and s["at"] > d["at"]
                     and (s.get("device_key"), s.get("cells")) == (k, d.get("cells"))]
            if later:       # that one speaks for itself, whatever came of it
                x.update(person=False, next=f"nothing: the same list ran again on {max(later):%m-%d}")
            elif d.get("cells") in plan[k]["left"]:
                x.update(person=False, next=by_itself(k, plan, asked, [d["cells"]], cause))
            elif d.get("cells") not in plan[k]["tags"]:       # a list the week does not have any more: what its REVIEW.md says
                x.update(broke=run_tag(x["what"], d))
            else:
                x.update(broke=plan[k]["tags"][d["cells"]], step=here(f"./bench dashboard-job {k} --cells {d['cells']} --suffix again"),
                         then="in the daytime" + {WENT: ", once the phone is back", FULL: ", once there is room on the phone"}.get(cause, "")
                         + "; it measures the part whole and posts it: the job counts the part as measured this week, so no firing does")
    # one rule, three runs and two phones in a week, let out since or not: no phone is the reason, so it is one thing. Crashes are one only where
    # they name the same engine
    def engines(n, rules):
        return {e for r in rules.split(", ") for e, _, _ in review_rows(ROOT, n, r)} or {""} if BY_ENGINE & set(rules.split(", ")) else {""}
    alike = collections.defaultdict(set)
    for p in posts:
        rules = re.search(r"\(rules: ([^)]*)\)", p.get("note") or "")
        if rules and p["at"] > now - datetime.timedelta(days=QUIET_DAYS):
            for n in (p.get("dirs") or "").split():
                if (sessions.get(n) or {}).get("phase") == "payload" and check_of(p, n) in ("HOLD", "FAIL"):
                    for e in engines(n, rules.group(1)):
                        alike[rules.group(1), e].add((sessions[n].get("device_key"), n))
    for x in waiting or []:
        like = {e: alike.get((x["rules"], e), set()) for e in engines(x["what"], x["rules"])} if x.get("rules") else {}
        if like and all(len(got) >= SAME_CAUSE and len({k for k, _ in got}) > 1 for got in like.values()) and not any(c.startswith("newer ") for c in x["causes"]):
            got = set().union(*like.values())
            x.update(causes=tuple(f"{x['rules']} on several phones" + (f": {e}" if e else "") for e in sorted(like)),
                     why=f"{x['why']} ({len(got)} runs of {len({k for k, _ in got})} phones in {QUIET_DAYS} days, so no phone is the reason)")
    late = [x for x in waiting or [] if x["since"] >= cut and x.get("kind") != "row"]
    f = not_sent(ROOT, waiting or [], bool(rows)) or left_off(ROOT, waiting or [], now)
    findings += [f] if f else []
    unsent = [dict(x, person=False, next="a person: the push of this checkout first") for x in waiting or [] if f and x["why"].startswith(NOT_SENT)]
    waiting = [x for x in waiting if not f or not x["why"].startswith(NOT_SENT)] if waiting is not None else None
    for top in checkouts()[1:]:
        name, theirs = os.path.basename(top), ledger_rows(since, now, top)
        there = load_sessions(since, top)
        got, hand = held_now(with_change, now, there, theirs, post_rows(since, now, top), probes, top=top, cut=cut)
        stopped += [f"{n}: a sitting by hand in {name}, not on main" for n in hand if there[n]["at"] >= cut]
        late += [x for x in got or [] if x["since"] >= cut]
        f = not_sent(top, got or [], bool(theirs)) or left_off(top, got or [], now)
        findings += [f] if f else []
        waiting = (waiting or []) + [dict(x, why=f"{x['why']}, in {name}") for x in got or []
                                     if not f or not x["why"].startswith(NOT_SENT)] if waiting is not None else None
    if waiting is None:
        findings.append(Finding("unread:main", False, "origin/main could not be read: which sessions did not reach it is not known",
                                here("git ls-tree --name-only origin/main"), "", "it shows git's own words"))
    groups, broken = collections.defaultdict(list), []
    for x in waiting or []:
        stopped.append(f"not on main since {x['since']:%m-%d %H:%M}: {x['what']}, {x['why']}; next: {x['next']}")
        if x.get("broke"):
            broken.append(Finding(f"unposted:{x['what']}", x["person"], f"{x['device']} {x['broke']}: {x['why']}", x["step"], x["what"], x["then"], (), x["causes"], x["after"]))
        elif x["person"]:
            groups[x["why"]].append(x)
    for why, xs in groups.items():
        kept = all(x.get("kind") == "row" for x in xs)
        findings.append(Finding(f"unposted:{why}", True, f"{len(xs)} {'row' if kept else 'captured session'}{'s' if len(xs) > 1 else ''} not on main, {why}: "
                                + ", ".join(x["what"] for x in xs), xs[0]["step"],
                                why if why.startswith(("not pushed", NOT_SENT)) else "; ".join(x["what"] for x in xs),
                                "; ".join(filter(None, [xs[0].get("then"), len(xs) > 1 and f"when it is through, {here('./bench night-report --print-only')} "
                                                        "names the command for the next of them"])), (),
                                tuple(dict.fromkeys(c for x in xs for c in x["causes"])) if all(x.get("causes") for x in xs) else ()))
    findings += broken

    def said_by(k, t, c):
        """The ids of the findings that say why the night of `t` was lost to `c`."""
        near = datetime.timedelta(hours=12)
        return (f"repeat:{c}", f"sign:{k}:{c}", *(f"unposted:{n}" for n, d in sessions.items() if d.get("device_key") == k and abs(d["at"] - t) < near),
                *{"not there": [f"phone:{k}"], WENT: [f"phone:{k}"], CROWDED: [f"crowded:{k}"], NO_START: ["start", "stayed"],
                  NO_FIRING: [f"firing:{k}", "firing:shared"], NO_LINE: [f"crash:{k}", "crash:shared"]}.get(c, []))

    # behind: what the lost nights cost, in one finding per firing that shares its nights. That a night was over before its last run,
    # or that others had the phone, asks nobody for anything: the next week measures those runs again (`twice`: when it did not either).
    # One firing that came too late for every run left is such a night. A second one in the week is not: the job takes the runs to need
    # more time than this sheet does.
    # What a night left out for its copies or for room calls by itself, on its second night (`passed:`)
    for name, group in sharing:
        def reasons(k):
            return sorted({c for t, c, _ in lost[k] if t >= monday} | {f"left out: {over[k][plan[k]['tags'][f]]}" for f in plan[k]["lost"] if plan[k]["tags"][f] in over[k]})
        ks, says = [], {}
        for k in (k for k in group if plan[k]["lost"]):
            why = reasons(k)        # of its own nights alone: what kept another phone of the same firing left this one more time, not less
            nights = [(t, c) for t, c, _ in lost[k] if t >= monday]
            asks = {c for _, c in nights} - {SHORT, HELD, *([TOO_LATE] if sum(c == TOO_LATE for _, c in nights) < 2 else [])}
            after = tuple(dict.fromkeys(said_by(k, t, c) for t, c in nights if c in asks))
            after += tuple((f"passed:{k}" if tag in named[k] else f"passed:{k}:{tag}",) for tag in (plan[k]["tags"][f] for f in plan[k]["lost"]) if tag in over[k]) if after else ()      # the second: never told
            new = not why and week.new & set(plan[k]["tags"])       # the new lists took the room of the old ones
            ahead = [t for j in (None, k) for t in slot_times(schedule, j, now, monday + datetime.timedelta(days=7, minutes=-1))]
            if after or not (why or new or ahead):      # with no reason on record a person looks, once no night is left that may still make it
                ks.append(k)
                says[k] = why, after
            else:
                stopped.append(f"{k}: this week will end without {', '.join(plan[k]['tags'][f] for f in plan[k]['lost'])}: "
                               + ("its week got new lists" if new else "; ".join(why) or "as it looks now, for no reason on record (longer runs, retakes)")
                               + "; the next week's nights measure them again")
        if ks:
            words = {k: "; ".join(says[k][0]) or "nothing on record (longer runs, retakes)" for k in ks}
            alike_all = len(set(words.values())) == 1       # one reason for all of them, else each phone has its own beside it
            what = "; ".join(f"{k} {', '.join(plan[k]['tags'][f] for f in plan[k]['lost'])}" + ("" if alike_all else f" ({words[k]})") for k in ks)
            findings.append(Finding(f"behind:{name}:{monday:%F}", True, f"this week will end without: {what}" + (f". Nights lost to: {words[ks[0]]}" if alike_all else ""),
                                    here(f"./bench dashboard-job {ks[0]}"), "; ".join(f"{k} {n}" for k in ks for n in LOSS_STEPS if n <= len(plan[k]["lost"])),
                                    "in the daytime, with the cause gone" + "".join(f"; the same for {k}" for k in ks[1:]),
                                    tuple(f"{k} {plan[k]['tags'][f]}" for k in ks for f in plan[k]["lost"]), (),
                                    # it follows from what was told only where that holds for every phone in it
                                    tuple(dict.fromkeys(x for k in ks for x in says[k][1])) if all(says[k][1] for k in ks) else ()))
    if cut < monday:        # what the last sheet of a week still expected may not have come
        short = ended_short(week, monday, known)
        stopped += [f"last week ended without: {'; '.join(k + ' ' + ', '.join(x.values()) for k, x in short.items())}; this week's nights measure them again"] if short else []
        once = ended_short(week, last_week, known) if any(k in plan for k in short) else {}
        came = probes.new_lists(last_week - datetime.timedelta(days=7)) if once else set()      # not there for two weeks
        both = {k for k in plan if {last_week, last_week - datetime.timedelta(days=7)} <= {naive(job.week_start(t)) for t, _ in week.sessions[k]}}
        twice = [(k, f, t) for k, x in short.items() if k in both for f, t in x.items() if f in once.get(k, ()) and f not in came]
        if twice:
            (k, f, _), *more = twice
            findings.append(Finding(f"twice:{monday:%F}", True, "two weeks running ended without: " + "; ".join(
                                    f"{d} {', '.join(t for x, _, t in twice if x == d)}" for d in dict.fromkeys(x for x, _, _ in twice)),
                                    here(f"./bench dashboard-job {k} --cells {f}"), "; ".join(f"{d} {t}" for d, _, t in twice),
                                    "in the daytime" + "".join(f"; the same for {d} with --cells {x}" for d, x, _ in more[:5])
                                    + "; or fewer lists, or more hours, for the phone in ops/dashboard-v1/schedule.json"))
    # a run that was made all the same (in the daytime, by hand) is no shortage any more
    never = {k: [plan[k]["tags"][f] for f in plan[k]["never"] if f in plan[k]["missing"]] for k in plan}
    # that some lists have no room is known from the schedule, and nobody has to act on it in the morning. More of them than
    # the week before, with the same lists and hours, is news: the runs take longer
    left_out = {"week": f"{monday:%F}", "mark": lists_mark(with_change), "lists": sorted(f"{k} {plan[k]['tags'][f]}" for k in plan for f in plan[k]["never"])}
    same = isinstance(earlier, dict) and earlier.get("mark") == left_out["mark"]
    had = collections.Counter(x.split(" ")[0] for x in earlier.get("lists") or []) if same else {}     # by number: which ones they are changes with the order
    most = earlier.get("most") if same and isinstance(earlier.get("most"), dict) else {}        # and the number does too: long lists come first in one week, short ones in the next
    had = {k: max(had[k] if same else 0, most.get(k) or 0) for k in plan}
    left_out["most"] = {k: max(had[k], len(plan[k]["never"])) for k in plan}
    if any(never.values()):
        text = "; ".join(f"{k} {', '.join(v)}" for k, v in never.items() if v)
        more = [x for k, v in never.items() if len(v) > had[k] for x in (f"{k} {t}" for t in v) if x not in (earlier.get("lists") or [])] if same else []
        findings.append(Finding("plan", bool(more), f"the week has no room for: {text} (also when no night is lost)"
                                + (f"; the week before had room for {', '.join(more)}, with the same lists and the same hours" if more else ""),
                                look("ops/dashboard-v1/schedule.json"), "; ".join(more), "the runs take longer than they did: shorten the lists or give the phones more hours there"))

    for k in plan:
        tags = [plan[k]["tags"][f] for f in plan[k]["long"]]
        if tags:
            findings.append(Finding(f"long:{k}", True, f"{k}: {', '.join(tags)} can never start: no firing of {k} has as much time as it takes, also when nothing else is left",
                                    look("ops/dashboard-v1/schedule.json"), "; ".join(tags), "split the list into two there, or give the firing more time before release_by"))

    # the verdicts
    person = {f.id.split(":")[1] for f in findings if f.person and f.id.startswith(("build:", "person:", "config:", "ddp:", "held:"))}
    for k, dev in devices.items():
        if dev.get("auto") is False:
            verdicts.append((k, "by hand", "not in the weekly job"))
        elif k in plan:
            p, nights = plan[k], collections.defaultdict(list)
            for f, t in sorted(p["expected"].items(), key=lambda x: x[1]):
                if f not in blocked.get(k, ()):
                    nights[day(t)].append(p["tags"][f])
            bits = [f"without a person never: {', '.join(sorted(p['tags'][f] for f in blocked[k]))}"] if blocked.get(k) else []
            bits += [f"will be missing: {', '.join(p['tags'][f] for f in p['lost'])}"] if p["lost"] else []
            bits += [f"{d} {', '.join(n)}" for d, n in nights.items()]
            short = [p["tags"][f] for f in p["missing"] if f not in p["lost"]]
            bits += [f"no room this week: {', '.join(short)}"] if short else []
            bits += list(filter(None, [each(f"the rows that {k} measures again", measured_again, week, k, monday, known, other="")]))
            verdicts.append((k, "stopped" if k in person else "behind" if p["lost"] else "to come" if p["left"] else "done",
                             "; ".join(bits) or f"{len(p['tags'])} runs"))
        elif dev.get("platform") == "ddp":
            due, why = job.ddp_due(k, dev, now.astimezone(), week.sessions[k], True, None)
            verdicts.append((k, "stopped" if k in person else "to come" if due else "done", job.one_line(why, 160)))
        elif dev.get("queue"):
            todo = list(week.left(k, monday.astimezone(), now).values())
            turns, since = len(slot_times(schedule, None, now, monday + datetime.timedelta(days=7, minutes=-1))), queued(k, now, rows)
            # after the week's last firing one that has stood there for a day is not counted on any more
            taken = probes.running(k) or since and (turns or now - since < datetime.timedelta(days=1))
            still = f"; one waits in the timing queue since {day(since)} {since:%H:%M}" if since and not taken else ""
            verdicts.append((k, "done" if not todo else "behind" if len(todo) > turns + bool(taken) else "to come",
                             (f"left: {', '.join(todo)}; " + ("one waits in the timing queue or runs; " if taken else "")
                              + f"{turns} firings put one part each into the timing queue" if todo else "every part")
                             + retakes_waiting(k)))
            if len(todo) > turns + bool(taken):
                findings.append(Finding(f"behind:{k}:{monday:%F}", True, f"{k}: {len(todo)} parts of the week are left ({', '.join(todo)}) and {turns} "
                                        f"firings to queue them{still}", here(f"./bench dashboard-job {k} --part {todo[0]}"), k,
                                        "; ".join(f"the same with --part {t}" for t in todo[1:])))
    v, f = other_keys(schedule, now, rows, known, probes, seen, lambda k: probes.installed(job.firing_label(k)))
    verdicts, findings = verdicts + v, findings + f
    up = each("the newest versions of the engines", upstream, other={})
    f, came = each("the requests for new versions", release_findings, now, probes, known["rows"], up.get("releases") or (), any(
        r["device"] == getattr(release_road, "NAME", None) and r["ended"] > now - datetime.timedelta(days=2) for r in rows), other=([], []))
    findings += f
    unbuilt = each("the builds of newer releases", not_built, devices, plan, now, cut, other=[])
    findings += unbuilt
    block, f = each("what stands on newer versions", versions, rows, sessions, devices, plan, now, cut, lines, [*newer, *unbuilt], off, came, other=([], []))
    findings += f
    apps, alerts = each("the iPhone apps", iphone_apps, devices, now, other=([], []))
    block += apps
    findings += alerts
    block += computer_releases(schedule, now, before or cut, known)
    blocked_mornings = each("the release mornings of a computer", lambda: getattr(job, "release_mornings_off", lambda _: {})(schedule), other={})
    findings += [Finding(f"mornings:{k}", True, f"{k}: its mornings for a new release are switched on, and not all they need is in place: {begin(why, 300)}", look("ops/dashboard-v1/schedule.json"), "off",
                         "put in place what is missing, or switch release_mornings of that device off there") for k, why in blocked_mornings.items()]
    more = each("what the nights left out", less_than_asked, plan, rows, posts, now, cut, other=[])
    findings += [f for f in more if not f.id.startswith("flag:") or not any("unknown-flag" in x.id for x in findings)]      # that one holds the session, and is named with it
    if not any(f.id == "stayed" for f in findings):       # the job said itself why it could not move
        findings += checkout_finding(schedule, now, probes)

    # the phones and the disk, as they are now
    for k in plan:
        dev, p = devices[k], asked[k]
        night = lost[k][-1] if lost[k] and lost[k][-1][0] >= cut else None
        if p is None and k in probes.unknown and night and AWAY.search(night[2]):
            p = {"state": f"no answer in time, and the night did not find it either: {night[2]}"}
        if p is None:
            continue
        if p.get("state") != "device":
            nxt = next(iter(slot_times(schedule, k if k in start else None, now, now + datetime.timedelta(days=8))), None)
            findings.append(Finding(f"phone:{k}", bool(plan[k]["left"]), f"{k} does not answer ({p.get('state') or 'not in the list of this host'})"
                                    + (f": without it the firing of {day(nxt)} {nxt:%H:%M} measures nothing" if nxt and plan[k]["left"] else ""),
                                    "xcrun devicectl list devices" if dev.get("platform") == "iphone" else "adb devices -l", str(p.get("state")).split(",")[0],
                                    f"{k} is to stand in that list as " + ("connected or available" if dev.get("platform") == "iphone" else "device")
                                    + ": cable, unlocked, this computer trusted"))
        floor = job.free_floor_gb(dev)
        if floor and p.get("free_gb") is not None and p["free_gb"] < floor:
            copies = p.get("copies_gb") or 0
            findings.append(Finding(f"space:{k}", p["short"], f"{k} has {p['free_gb']:.1f} GB free, under its floor of {floor:.1f} GB: "
                                    + (f"the job takes its own model copies off first ({copies:.1f} GB)" if not p["short"] else
                                       "no run will start" + (f", also without the {copies:.1f} GB of the job's own copies" if copies else "")),
                                    f"adb -s {dev['serial']} shell df -h /data" if dev.get("serial") else f"{NO_COMMAND}Settings, General, Storage on {k}",
                                    "under the floor", f"free space on {k}: model copies no weekly list names go first"))
        h = p.get("hold") or {}
        by = job.release_deadline(dev, when(h.get("started")) or a_day)
        if job.LINE_SCRIPT in str(h.get("script")) and by and now > by + datetime.timedelta(hours=HOLD_PAST_H) and (when(h.get("started")) or now) < by:
            findings.append(Finding(f"hold:{k}", True, f"{k} is still held by the job since {h.get('started')}, {(now - by).total_seconds() / 3600:.1f} h "
                                    "after its time", f"ps -o pid,etime,args -p {h.get('pid')}", "held",
                                    f"its log is logs/dashboard-job/{str(h.get('started'))[:10]}-{k}.log; when it is the job's and does nothing "
                                    f"any more: kill {h.get('pid')}"))
        elif h:
            stopped.append(f"{k} is held now by {h.get('script') or '?'} since {h.get('started') or '?'}")
    free = probes.mac_free_gb()
    if free is not None and free < MAC_FREE_GB:
        findings.append(Finding("space:this computer", True, f"this computer has {free:.1f} GB free, the next night and its post need {MAC_FREE_GB:g}",
                                f"df -h {shlex.quote(ROOT)}", "under the need", "free space on that disk"))
    stopped += [f"{n}: a sitting by hand, not on main" for n in by_hand if sessions[n]["at"] >= cut]
    stopped += [f"{c}: records and no SESSION.json, a sitting that runs now or was cut off; not counted" for c in sorted(young)]

    # the night part by part: only what was measured to its end is made
    parts, good = parts_of(now, cut, rows, sessions, posts, plan, planned, lost, probes.on_main(sessions), asked, (waiting or []) + unsent, young)
    for k in plan:
        got_runs[k] |= good[k]
    made = {(k, f) for k, f in of if f in got_runs[k]}

    # a full phone is one thing to do, whether the log of the night says it or the phone as it is now
    full = {f.id.split(":")[1] for f in findings if f.person and f.id.startswith("space:")}
    findings = [f for f in findings if not (f.id.startswith("sign:") and f.print == "no space left on the device" and f.id.split(":")[1] in full)]

    # 5. who moves next, by itself: the next firing of each label
    nxt = []
    for k in fires:
        t = next(iter(slot_times(schedule, k, now, now + datetime.timedelta(days=8))), None)
        nxt += [f"{day(t)} {t:%H:%M}: the firing {k or 'shared'}"] if t else []
    seven = [p for p in posts if p["at"] > now - datetime.timedelta(days=7)]
    both = {k: lost_nights(schedule, k, last_week, seen, attempts, took(k), week) for k in plan}
    hands = hand_nights(schedule, last_week, now, seen, weekly, posts, sessions, both, probes.on_main(sessions), {k: plan[k]["left"] for k in plan},
                        {k for k in plan if probes.running(k)}, week)
    empty = empty_cells(schedule, probes.page_cells(page))
    for k, got in hands.items():
        ran += [f"{k}, night of {day(d)}: {v}" + (f", {why}" if why else ", no hand on it") for d, (v, why) in got.items() if d == now.date()]
    no_summary = left_out_here(os.path.join(ROOT, "results", "summary", "device-runs.csv"), root=ROOT)  # then "never" would be a guess
    again = [begin(x, 300) for x in up.get("again") or []]
    counts = [("nights without a hand, this week", hand_words(schedule, hands, monday.date(), now.date() + datetime.timedelta(days=1))),
              ("nights without a hand, last week", hand_words(schedule, hands, last_week.date(), monday.date())),
              ("posts held by the session check in 7 days", f"{sum(bool(re.search(r'=(HOLD|FAIL)', p.get('check') or '')) for p in seven)} of {len(seven)}"),
              ("cells of the page without a number", empty),
              ("days since the last admitted session", f"not known: {no_summary}" if no_summary else "; ".join(
                  f"{k} {(now - naive(week.sessions[k][0][0])).days}" if week.sessions[k] else f"{k} never"
                  for k, d in devices.items() if d.get("auto") is not False)),
              ("whole rehearsals passed", rehearsals())]
    line, turned = pair_directions(now)
    counts.append(("the directions of pairs of launches decide", line))
    counts += [("the table of fastest forms", x) for x in again[:4] + ([f"{len(again) - 4} more like it"] if len(again) > 4 else [])]
    counts += [("the makers' defaults", x) for x in up.get("defaults") or []]
    stopped += turned
    if probes.silent:
        stopped.append(f"did not answer in time: {'; '.join(dict.fromkeys(probes.silent))}"
                       + (f"; so it is not known whether {' and '.join(sorted(probes.unknown))} can be reached now" if probes.unknown else ""))
    at_work = {(k, f) for k, (_, files, _) in running.items() for f in files} - made
    head = (f"the night made {len(made)} of the {len(of)} runs planned for it" + (" so far" if at_work else "") if of else "no run was planned for the night")
    if of - made - at_work:
        head += ": not " + "; ".join(f"{k} {', '.join(plan[k]['tags'][f] for f in planned[k] if (k, f) in of - made - at_work)}"
                                     for k in planned if any((k, f) in of - made - at_work for f in planned[k]))
    if running:
        head += "; measured now: " + "; ".join(f"{k} {', '.join(files.values())}".strip() for k, (_, files, _) in running.items())
    besides = {k: [t for f, t in plan[k]["tags"].items() if f in got_runs[k] and (k, f) not in of] for k in plan}
    if any(besides.values()):       # another phone's turn, because the one planned was held
        head += "; made besides: " + "; ".join(f"{k} {', '.join(tags)}" for k, tags in besides.items() if tags)
    # Today's note is written after the sheet. Keep it on a second report, and carry yesterday's to this one.
    renewals = []
    for i in range(4):
        path = os.path.join(job.LOG_DIR, f"lines-{now - datetime.timedelta(days=i):%F}.txt")
        line = " ".join(each(path, read_lines, path, other=[]))
        renewals.append(line or ("Line renewal failed. It did not finish." if i and os.path.exists(path) else ""))
    if all(line.startswith("Line renewal failed.") for line in renewals[1:]):
        findings.append(Finding("renew_lines", True, "comparison line renewal failed three mornings in a row",
                                here("./bench lines --check"), "failed", "check the count and the last renewal below"))
    days = day_notes()
    findings, unsure = unread_findings(findings, days, now)
    files = each("scripts/public_files.py", files, other="")
    if files and each("logs/dashboard-job/public-files.tsv", job.public_files_waiting, other=[]):
        unsure = [*unsure, "line public files"]
        begun = days.get(unsure[-1], {}).get("since")
        if begun and (now.date() - datetime.date.fromisoformat(begun)).days > FILES_WAIT_DAYS:
            files += f" New lines have waited there since {begun[5:]}: they go into models/public-files.tsv with a commit of their own."
    if RECORDS in UNREAD:       # what the week still lacks is not known then, and no phone is called behind for it
        findings = [f._replace(person=False) if f.id.startswith(("behind:", "plan")) else f for f in findings]
    findings.sort(key=lambda f: next((n for n, kinds in enumerate(URGENT) if f.id.split(":")[0] in kinds), len(URGENT)))
    if late:
        head += f"; measured and not on main: {len(late)} session{'' if len(late) == 1 else 's'}"
    first = f"Nights without a hand, this week: {counts[0][1]}; last week: {counts[1][1].split(', ')[-1]}. Empty cells of the page: {empty}."
    # what `standing` leaves out: the nights a week has lost (their cause is a finding of its own), and a phone somebody took with a word: a hold
    # with a name, not the job's own, or a line in phones_lent
    lent = lent_out()
    for k in sorted(lent):
        begun = days.get(f"lent {k}", {}).get("since")
        if begun and now.date() - datetime.date.fromisoformat(begun) > datetime.timedelta(days=LENT_DAYS):
            stopped.append(f"{k}: lent since {begun} (phones_lent in ops/local-paths.json); when it is back, its name goes out of that key")
    held = {k: str(((asked.get(k) or {}).get("hold") or {}).get("script") or "") for k in plan}
    silent = []
    for name, group in sharing:     # it counts only while the phone itself keeps losing its nights, for a cause of its own
        night = [(c, text) for k in group for t, c, text in lost[k][-1:] if t >= cut]
        if all(c in (HELD, "not there", "the phone went away") or AWAY.search(text) for c, text in night):
            silent.append(f"behind:{name}:{monday:%F}")
    silent += [f"phone:{k}" for k in plan if k in lent or held[k] and job.LINE_SCRIPT not in held[k]]
    away = {f.id.split(":", 1)[1] for f in findings if f.id.startswith("phone:")}
    silent += [i for i, ks in whose.items() if ks <= away]       # the same nights once more: the phone's own finding counts, or is left out
    return {"since": sorted([*unsure, *(f"lent {k}" for k in lent)]), "silent": silent, "left_out": left_out, "first": first, "page_off": idle, "files": files, "head": head, "parts": parts, "versions": block, "falls": each("logs/dashboard-job/open-falls.json", open_falls, other=[]), "should": should, "ran": ran, "pages": pages, "stopped": stopped, "verdicts": verdicts, "next": nxt + waiting_pairs,
            "findings": findings, "counts": counts, "renewal": renewals[1], "renewed_today": renewals[0]}


GOOD, HAND, LOST, UNKNOWN = "good", "hand", "lost", "not known"


def hand_nights(schedule, since, now, seen, rows, posts, sessions, lost, there, left, running=(), week=None):
    """{phone: {date: (GOOD | HAND | LOST | UNKNOWN, words)}} for the nights a sitting of the phone was planned: a firing
    chose it, or it lost the night (lost_nights). GOOD: every sitting was started by the firing and ended ok, each of its
    sessions reached main by the sitting's own post, or was held by a named rule and its list was planned again by
    itself, and until then nobody put a hand to it: no sitting of the phone started by hand, no post or push by hand, no
    allow-list line that names it, no line in manual-fixes.tsv. What the records do not show is UNKNOWN, never GOOD. A
    file copied by hand leaves no record but manual-fixes.tsv. `left`: {phone: files the week still lacks}; `running`: the
    phones whose firing is still at work (it measures, or its post runs): that night is not over and not counted yet.
    `week`: Forecast: a line that only closes a night counts when the night was short of a run, a run left out for its copies
    or its space when it was planned for that night."""
    out, near = {}, datetime.timedelta(minutes=10)
    poll = datetime.timedelta(minutes=float((schedule.get("retry") or {}).get("busy_window_minutes", 120)) + 10)
    dues = {k: slot_times(schedule, k, since - datetime.timedelta(minutes=1), now) for k in {c.only for c in seen}}
    allowed = "\n".join(ln for ln in read_lines(os.path.join(ROOT, "ops", "session-check", "allow-list.tsv")) if not ln.startswith("#"))
    fixes = [when(ln) for ln in read_lines(os.path.join(job.LOG_DIR, "manual-fixes.tsv"))]
    fixes += [datetime.datetime.strptime(ln[:16], "%Y-%m-%d %H:%M") for ln in read_lines(os.path.join(job.LOG_DIR, "manual-fixes.tsv"))
              if re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d(?!:)", ln)]
    fired = [c for c in seen if any(due - datetime.timedelta(minutes=1) <= c.at <= due + poll and any(
        o.only == c.only and abs(o.at - due) <= near for o in seen) for due in dues.get(c.only, ()))]

    def its_log(p, n):
        """(name of the log, its lines before the one the job writes when the post `p` ends), None when no log has that line: a post by hand. The line stands in the log
        that was open then: the auto log or that of whichever phone the firing measured, by the day on which it was opened. `n`: one of the post's folders."""
        end, found = when(p.get("ended")) or p["at"], []
        for name in ("auto", *schedule["devices"]):
            for d in (end, end - datetime.timedelta(days=1)):
                lines = sorted(stamped(os.path.join(job.LOG_DIR, f"{d:%F}-{name}.log"), now), key=lambda x: x[0])
                i = next((i for i, (t, text) in enumerate(lines) if text.startswith("post exit ") and abs((t - end).total_seconds()) <= 60), None)
                if i is not None:
                    found.append((n in next((text for _, text in reversed(lines[:i]) if text.startswith("post: $ ")), ""), name, lines[:i]))
        return max(found, key=lambda x: x[0])[1:] if found else None

    def begun(p, k, name, lines):
        """Who began the job that made the post `p`: None for a firing of the timers, else (HAND or UNKNOWN, words). `lines`: its_log. A firing writes a choice into the
        auto log, a job typed for one phone none; the first === line of either in a phone's log is its start, and before its posts it says that it is done. One that came long
        after it was due looks like a job somebody typed."""
        by = next((r for r in rows if r["device"] == k and r["started"] <= p["at"] <= r["ended"] + near and r not in by_firing
                   and not any(abs(c.at - r["started"]) <= near and c.only in (None, k) for c in seen)), None)
        if by:
            return HAND, f"by a job begun by hand at {by['started']:%H:%M}"
        mine, minute = [c for c in seen if c.only in (None, k) and c.at <= p["at"] + datetime.timedelta(minutes=1)], datetime.timedelta(minutes=1)
        starts = [i for i, (_, text) in enumerate(lines) if re.match(r"=== (?!done)", text)] if name != "auto" else []
        if starts:
            over = [i for i, (_, text) in enumerate(lines) if text.startswith("=== done")]
            first = starts[-1]
            while (before := [i for i in starts if i < first]) and not any(before[-1] < i < first for i in over):       # another try, or its retakes
                first = before[-1]
            done = max((lines[i][0] for i in over if i < first), default=datetime.datetime.min)
            mine = [c for c in seen if name in c.chosen and done <= c.at <= p["at"] + minute]
            if not mine:
                return HAND, f"by a job begun by hand at {lines[first][0]:%H:%M}"
        if not mine:
            return HAND, "by a job begun by hand"
        c = mine[-1]
        if any(f.only == c.only and f.at <= c.at <= max(f.at, at_work_until(f if f.chosen else f._replace(chosen=[k]), now, rows, posts)) + 2 * minute for f in fired):
            return None
        due = max((t for t in dues.get(c.only, ()) if t <= c.at), default=None)
        if due and not any(o.only == c.only and due - minute <= o.at < c.at for o in seen):
            return UNKNOWN, f"by a job begun at {c.at:%H:%M}: the firing of {due:%H:%M}, late, or a hand"
        return HAND, f"by a job begun by hand at {c.at:%H:%M}"

    def still_out(week_of, tonight):
        """What of a night without a result line is on main all the same: a later firing posted it."""
        got = [run_tag(n, s) for n, s in sorted(week_of.items(), key=lambda x: x[1]["at"]) if there and n in there and tonight and tonight[0][0] <= s["at"] <= tonight[-1][1] + near]
        return f"; {', '.join(got)} on main" if got else ""

    def sittings(k):
        """[(start, end of its post, [rows])] of the firings that chose the phone."""
        got = []
        for c in fired:
            if k in c.chosen:
                end = at_work_until(c._replace(chosen=[k]), now, rows, posts)
                got.append((c.at, end, [r for r in rows if r["device"] == k and r["ended"] >= c.at and r["started"] <= end]))
        return got
    for k in lost:
        mine, nights = sittings(k), {}
        by_firing = [r for _, _, rs in mine for r in rs]
        week_of = {n: d for n, d in sessions.items() if d.get("device_key") == k and d.get("phase") == "payload"}
        for d in sorted({a.date() for a, _, _ in mine} | {t.date() for t, _, _ in lost[k] if t >= since}):
            tonight = [x for x in mine if x[0].date() == d]
            gone = next((x for x in lost[k] if x[0].date() == d), None)
            if k in running and not gone and tonight and tonight[-1] is mine[-1]:
                continue
            if gone and (not tonight or not any(rs for _, _, rs in tonight)):
                nights[d] = (UNKNOWN, gone[2] + still_out(week_of, tonight)) if gone[1] == NO_LINE else (LOST, gone[2])
                continue
            theirs = next((r for r in rows if r["device"] == k and not closes(r) and tonight and r["started"] < tonight[0][0] - near < r["ended"] - near
                           and not any(k in c.chosen and abs(c.at - r["started"]) <= near for c in seen)), None)
            if theirs and not any(r["verdict"] == "OK" for _, _, rs in tonight for r in rs if r["started"] >= tonight[0][0] - near):
                nights[d] = (HAND, f"a sitting begun before the firing, at {theirs['started']:%H:%M}, had the phone")
                continue
            if gone and gone[1] == SHORT:
                nights[d] = (LOST, gone[2])
                continue
            told = [r for _, _, rs in tonight for r in rs]
            less = week.short(k, tonight[0][0], max(r["ended"] for r in told)) if week and told else []
            if told and not less and all(closes(r) for r in told):
                continue        # nothing was planned for it
            bad = next((r for _, _, rs in tonight for r in rs if r["verdict"] != "OK" and (less or not closes(r))), None)
            if bad or not any(rs for _, _, rs in tonight):
                nights[d] = (LOST, gone[2] if gone and gone[1] == SHORT else f"{bad['verdict']}: {begin(bad['words'], 100)}") if bad else (
                    UNKNOWN, "chosen, and no result line" + still_out(week_of, tonight))
                continue
            lines = [r for _, _, rs in tonight for r in rs]
            done = [(n, os.path.basename(s.get("cells") or "")) for n, s in week_of.items() if any(r["started"] <= s["at"] <= r["ended"] for r in lines)]
            left_out = {x: why for r in lines for x, (why, need) in passed_over(r["words"]).items()
                        if (need < 2 or not week or x in week.due(k, tonight[0][0]).values()) and not any(x == cells or f"-{x}-" in n for n, cells in done)}
            if left_out:
                nights[d] = (LOST, "; ".join(f"left out {x}: {why}" for x, why in left_out.items()))
                continue
            start, reached, said = tonight[0][0], [], []
            for a, end, rs in (x for x in tonight if not all(closes(r) for r in x[2])):
                names = {n: s for n, s in week_of.items() if s.get("admitted") and any(
                    r["started"] - datetime.timedelta(minutes=1) <= (when(s.get("started")) or s["at"]) <= r["ended"] for r in rs)}
                if not names:
                    said.append((UNKNOWN, "ended ok, and no session is on record"))
                for n, s in names.items():
                    those = [p for p in posts if n in (p.get("dirs") or "").split() and a <= p["at"]]
                    own = next((p for p in those if p["at"] <= end + near), None)
                    later = None if own and (own.get("push_bench") or "").startswith("pushed") else next(
                        ((p, log) for p in those if p is not own and (p.get("push_bench") or "").startswith("pushed") and (log := its_log(p, n))), None)
                    other = later and begun(later[0], k, *later[1])
                    if later and not other:        # a later firing makes up for a post that did not go out
                        own = later[0]
                    again = any(o.get("cells") == s.get("cells") and o["at"] > s["at"] and job.week_start(o["at"]) == job.week_start(s["at"])
                                and any(r["started"] <= o["at"] <= r["ended"] for r in by_firing) for o in week_of.values()) \
                        or job.week_start(s["at"]) == job.week_start(now) and s.get("cells") in left.get(k, ())
                    if other:
                        said.append((other[0], f"{n} was posted {other[1]}"))
                    elif own is None:
                        said.append((HAND, f"{n} was put on main by hand") if there and n in there else (LOST, f"{n} was never handed to the post"))
                    elif (own.get("push_bench") or "").startswith("pushed"):
                        reached.append(when(own.get("ended")) or own["at"])
                    elif re.search(rf"\b{re.escape(n)}\b.*?=(HOLD|FAIL)|=(HOLD|FAIL)", own.get("check") or ""):
                        rule = re.search(r"\(rules: ([^)]*)\)", own.get("note") or "")
                        if there and n in there:
                            said.append((HAND, f"{n} was held and posted by hand"))
                        elif not (rule and again):
                            said.append((LOST, f"{n} was held ({rule.group(1) if rule else 'no rule named'}) and not planned again"))
                    else:
                        said.append((HAND, f"{n} was pushed by hand") if there and n in there else (LOST, f"{n} was not pushed"))
                    if n in allowed:
                        said.append((HAND, f"an allow-list line names {n}"))
            until = max(reached) if reached and not said else min(now, start + datetime.timedelta(hours=24))
            by_hand = next((r for r in rows if r["device"] == k and start <= r["started"] <= until and r not in by_firing
                            and not asked_for(r, seen)), None)
            if by_hand:
                said.append((HAND, f"a sitting was started by hand at {by_hand['started']:%H:%M}"))
            if any(t and start <= t <= until for t in fixes):
                said.append((HAND, "manual-fixes.tsv has a line of that time"))
            if there is None:
                said.append((UNKNOWN, "origin/main could not be read"))
            order = [LOST, HAND, UNKNOWN]
            nights[d] = min(said, key=lambda x: order.index(x[0])) if said else (GOOD, "")
        out[k] = nights
    return out


def hand_words(schedule, nights, lo, hi):
    """"Per-phone and joint counts" for the nights from `lo` to before `hi` (dates)."""
    bits, every = [], collections.defaultdict(list)
    for k, got in nights.items():
        got = {d: v for d, (v, _) in got.items() if lo <= d < hi}
        for d, v in got.items():
            every[d].append(v)
        unknown = sum(v == UNKNOWN for v in got.values())
        name = (schedule["devices"][k].get("display") or k).replace("Galaxy ", "")
        bits.append(f"{name} {sum(v == GOOD for v in got.values())} of {len(got)}" + (f" ({unknown} not known)" if unknown else ""))
    return ", ".join(bits + [f"all phones {sum(set(v) == {GOOD} for v in every.values())} of {len(every)}"])


def empty_cells(schedule, text):
    """How many cells of the page hold no number, and how many of them can be measured at all: by the class the night's
    filler gives each cell of a phone (gap_fill: a row of the week's lists, or one a night can take) where the checkout has
    it and this machine names a page; else only how many are on a phone that has nights."""
    try:
        words = [c.word for c in gap_fill.Book(job, schedule, phone=False).classes()] if gap_fill else None
        can = (gap_fill.WEEKLY, gap_fill.GAP) if gap_fill else ()
    except Exception:       # noqa: BLE001 - no page here, or another form of it: the plain count says as much as is known
        words = None
    if words is not None:
        return f"{len(words)} on the phones, of them {sum(w in can for w in words)} can be measured"
    if text is None:
        return "not read (no page here)"
    rows = [r for r in csv.DictReader(text.splitlines()) if (r.get("status") or "").startswith("not measured")]
    nights = {d.get("display") for d in schedule["devices"].values() if d.get("auto") is not False}
    return f"{len(rows)}, of them {sum(r.get('device_display') in nights for r in rows)} on devices with nights (which of those can run at all: not known)"


def rehearsals():
    lines = [ln for ln in read_lines(os.path.join(ROOT, "logs", "rehearsal", "passes.tsv")) if ln.strip()]
    return f"{len(lines)}, last {lines[-1].split(chr(9))[0]}" if lines else "none on record"


# ---------------------------------------------------------------- whom it calls, and the report

def to_call(findings, state, now):
    """(the findings to call for now, the new state): one a person is needed for, called for the first time, or when
    its `print` ("; " between its parts) has a part that was not told, or its `names` are other ones (one that was told is
    not there any more, one that was not told is), or again after QUIET_DAYS (CALL_AGAIN for some). One whose `causes` are known goes
    by them alone: it is called when one of them was not called for in the last QUIET_DAYS, also when the cause was gone for a
    while; what else it hits meanwhile stands in the sheet. Two of one morning with the same new cause are one call, with the words of both. One that
    follows from others (`after`) goes with them once each is told, as long as it does not grow. `state`: {id: {"print", "at", "seen", "names",
    "by": its cause was told, itself never}}, {"cause <words>": the same}."""
    out, new, stamp, tells = {}, {}, now.isoformat(timespec="minutes"), {}

    def parts(f):
        return set(f.print.split("; "))
    def silent(f, old, at):       # not called: its cause was told
        new[f.id] = dict({"print": sorted(parts(f)), "at": at, "seen": stamp}, **({"by": True} if not old or old.get("by") else {}), **({"names": sorted(f.names)} if f.names else {}))
    for n, f in sorted(enumerate(findings), key=lambda x: bool(x[1].after)):
        if not f.person:
            continue
        old = state.get(f.id)
        quiet = datetime.timedelta(days=CALL_AGAIN.get(f.id.split(":")[0], QUIET_DAYS))
        young = old and (f.id.startswith("iphone-app:") or now - datetime.datetime.fromisoformat(old["at"]) < quiet)
        if f.after and old and young and parts(f) <= set(old["print"]) and old.get("by"):
            silent(f, old, old["at"])
            continue
        if f.after and not (young and parts(f) <= set(old["print"])):
            by = [next((new.get(i) or state[i] for i in ids if i in new or i in state), None) for ids in f.after]
            if all(by):
                silent(f, old, max(x["at"] for x in by))
                continue
        if f.causes:
            known = {c: state[f"cause {c}"] for c in f.causes if f"cause {c}" in state
                     and now - datetime.datetime.fromisoformat(state[f"cause {c}"]["at"]) < quiet}
            if young and not old.get("by") and parts(f) <= set(old["print"]):       # told itself, by a state from before the causes were kept or for another one
                known = {**{c: old for c in f.causes}, **known}
            fresh = [c for c in dict.fromkeys(f.causes) if c not in known]
            new.update({f"cause {c}": {"print": [], "at": known[c]["at"] if c in known else stamp, "seen": stamp} for c in f.causes})
            if fresh and all(c in tells for c in fresh):
                out[tells[fresh[0]]] = (g := out[tells[fresh[0]]])._replace(what=f"{g.what}; of the same cause: {f.what}")
            elif fresh:
                out[n] = f
                tells.update(dict.fromkeys(fresh, n))
            if fresh:
                new[f.id] = {"print": sorted(parts(f)), "at": stamp, "seen": stamp}
            else:
                silent(f, old, max(known[c]["at"] for c in f.causes))
            continue
        told = set(old.get("names", f.names)) if old else set()      # a state from before the names were kept: as told
        if young and parts(f) <= set(old["print"]) and not (set(f.names) - told and told - set(f.names)):
            new[f.id] = dict(old, seen=stamp, **({"names": sorted(told)} if f.names else {}))
        else:
            out[n] = f
            new[f.id] = dict({"print": sorted(parts(f)), "at": stamp, "seen": stamp}, **({"names": sorted(f.names)} if f.names else {}))
    for i, old in state.items():
        cause = i.startswith("cause ")
        if i not in new and now - datetime.datetime.fromisoformat(old["at" if cause else "seen"]) < datetime.timedelta(days=QUIET_DAYS if cause else RETURN_DAYS):
            new[i] = old
    return [out[n] for n in sorted(out)], new


def things(f):
    """What a finding is about, as names that stay the same from day to day: its captured sessions, its `names`, else its id without the week."""
    if f.id.startswith("release:"):
        return [f"{f.id} {version}" for version in f.print.split("; ")]
    if f.id.startswith("unposted:"):
        return re.findall(r"(?<![/\w])\d{4}-\d\d-\d\d-[\w-]+", f"{f.id} {f.what}") or [f.id]
    return [re.sub(r":\d{4}-\d\d-\d\d$", "", f.id)] if f.id.startswith("behind:") else [f"{f.id} {n}" for n in f.names or ()] or [f.id]


def standing(findings, notes, now, told=True, silent=(), *, week=None, carry=False):
    """Whether to write W, and the new notes of each thing's first and latest days.
    With the report's weekly record, also count days that needed a person and remember which releases and requests had their W.
    Without that record only the days of individual findings are known."""
    today = now.date()
    date = str(today)
    recent = str(today - datetime.timedelta(days=QUIET_DAYS - 1))

    def since(text):
        return (today - datetime.date.fromisoformat(text)).days

    once = dict(week.get("once", {})) if week is not None and isinstance(week.get("once"), dict) else {}
    new, old_enough, waiting = {}, [], []
    needs_help = False
    for f in findings:
        if not f.person or f.id in silent:
            continue
        kind = f.id.split(":", 1)[0]
        mail_once = week is not None and kind in MAIL_ONCE
        if kind in STANDS and not mail_once:
            continue
        needs_help |= not mail_once
        for k in things(f):
            old = notes.get(k)
            gap = QUIET_DAYS if k.startswith("behind:") and not f.names else RETURN_DAYS
            kept = old and since(old["seen"]) <= gap
            n = new[k] = dict(old if kept else {"since": date}, seen=date)
            if since(n["since"]) >= STANDING_DAYS:
                if not mail_once:
                    old_enough.append(k)
                elif k not in once:
                    waiting.append(k)

    said = max((n["said"] for n in notes.values() if recent <= n.get("said", "") <= date), default="")
    busy = False
    if week is not None:
        last = week.get("day")
        if isinstance(last, str) and recent <= last <= date:
            said = max(said, last)
        calls = week.get("calls")
        calls = {d for d in calls if isinstance(d, str) and recent <= d < date} if isinstance(calls, list) else set()
        if needs_help:
            calls.add(date)
        week["calls"] = sorted(calls)
        busy = needs_help and len(calls) >= 4

    out = told and carry
    if told and not out and not said and (old_enough or busy or waiting):
        out = True
        for k in old_enough:
            new[k]["said"] = date
        if week is not None:
            week["day"] = date
            once.update(dict.fromkeys(waiting, date))
            week["once"] = once
    elif told and not out and said == date:
        out = (busy or any(new[k].get("said") == date for k in old_enough)
               or any(once.get(k) == date for k in new))
    return out, {**{k: n for k, n in notes.items() if since(n["seen"]) <= QUIET_DAYS}, **new}


def carry_week(week, now, sheet_at, probes):
    """Keep an unread W for the next sheet without changing the day that began its week."""
    try:
        after = datetime.datetime.fromisoformat(week.get("pending"))
    except (TypeError, ValueError):
        return False
    if after.astimezone().date() >= now.date():
        return week.get("day") != f"{now:%F}"     # another report of a morning that already carried it
    seen = probes.watched(after, sheet_at.astimezone())
    if seen is None:
        unread = week.get("unread")
        week["unread"] = 2 if unread in (1, 2) else 1
        return unread != 2
    week.pop("unread", None)
    if seen:
        week.pop("pending", None)
    return not seen


def lent_out():
    """The phones that are lent out (key "phones_lent": their names, also as a list)."""
    named = read_json(job.LOCAL_PATHS, {}).get("phones_lent") or ""
    return set(" ".join(map(str, named)).split() if isinstance(named, list) else str(named).replace(",", " ").split())


def first_days(notes, things, now):
    """The notes with the first morning of each of `things`, names that begin with "lent " (a phone in the key) or "line " (a finding that is
    a line at first). What is not among them has no such note: when it comes back, it starts anew."""
    return {**{k: n for k, n in notes.items() if not k.startswith(("lent ", "line "))},
            **{k: {"since": notes.get(k, {}).get("since", f"{now:%F}"), "seen": f"{now:%F}"} for k in things}}


def unread_findings(findings, days, now):
    """(`findings` with one for each thing of UNREAD in front, the names first_days keeps). origin/main or the releases unread for one morning is a line:
    the net comes back by itself. From the third morning on nobody knows what they hide, and a person is called."""
    out, held = [], []
    for f in findings:
        if f.id.startswith("unread:"):
            held.append(f"line {f.id}")
            begun = days.get(held[-1], {}).get("since")
            if begun and now.date() - datetime.date.fromisoformat(begun) >= datetime.timedelta(days=UNREAD_DAYS):
                f = f._replace(person=True, what=f"{f.what}; so since {begun}", print="unread")
        out.append(f)
    names, more = list(UNREAD)[:UNREAD_MOST], list(UNREAD)[UNREAD_MOST:]
    if len(more) == 1:
        names, more = names + more, []
    new = []
    for n in names:
        file = "ops/local-paths.json" if n.endswith("in ops/local-paths.json") else n
        what, then = "", "it shows what stands there; the rest of the sheet was made without it"
        if file.endswith("/SESSION.json"):
            what = "; its runs are not counted until it can be read, and the nightly job may take them for a run by hand that covers the week, or stop at it"
        elif n == "ops/local-paths.json":
            what = f"; its keys are taken from the copy of the last whole report, {os.path.relpath(job.LOCAL_PATHS, ROOT)}" if job.LOCAL_PATHS.startswith(MORNING) else "; no key of it counts"
            then = f"repair it, or put the copy in its place: cp {shlex.quote(job.LOCAL_PATHS)} {shlex.quote(os.path.join(ROOT, n))}" if job.LOCAL_PATHS.startswith(MORNING) else then
        is_file = os.path.exists(os.path.join(ROOT, file))
        new.append(Finding(f"input:{n}", True, f"{n} cannot be read: {UNREAD[n]}{what}",
                           here(f"{'python3 -m json.tool' if file.endswith('.json') else 'ls -l'} {shlex.quote(file)}" if is_file or file.endswith(".json")
                                else "python3 scripts/night_report.py --print-only"), cause_of(UNREAD[n]), then))
    if more:
        new.append(Finding("input:more", True, f"{len(more)} more cannot be read: {'; '.join(f'{n}: {UNREAD[n]}' for n in more[:20])}", look(more[0]), f"{len(more)}"))
    return new + out, held


def day_notes():
    """morning/since.json without what is no note of a day."""
    notes = read_json(os.path.join(MORNING, "since.json"), {})
    return {k: n for k, n in notes.items() if isinstance(n, dict) and {"since", "seen"} <= set(n) and isinstance(n.get("causes", []), list) and all(
        re.fullmatch(r"\d{4}-\d\d-\d\d", str(v)) and when(f"{v} 00:00:00") for x, v in n.items() if x != "causes")} if isinstance(notes, dict) else {}


def call_text(calls, now, night=""):
    """`night`: what the night made, in a few words. The most urgent finding comes first: whoever passes the text on may cut its end."""
    return "\n".join([f"Bench, {now:%F %H:%M}: a person is needed ({len(calls)})." + (f" {night}." if night else "")]
                     + [f"{i}. {f.what}\n   {f.step if f.step.startswith(NO_COMMAND) else 'Type: ' + f.step}" + (f"\n   Then: {f.then}" if f.then else "")
                        for i, f in enumerate(calls, 1)]) + "\n"


def typed_line(f):
    return (f.step if f.step.startswith(NO_COMMAND) else f"**Type:** `{f.step}`") + (f"\nThen: {f.then}" if f.then else "")


def sentence(words, n):
    """`words` as the beginning of a line, in at most `n` characters."""
    words = job.one_line(words, n)
    return words[:1].upper() + words[1:]


KEPT = re.compile(r"(\S+) (.+?): kept, (?:whole|all (\d+) rows), (.*)")
BY_ITSELF = re.compile(r"(.+?): (.*); next: nothing, (.*)")


def night_lines(parts, called):
    """The night's parts in few lines: the whole ones of one state share a line, and so do those that go on by themselves. One that waits for something else
    keeps its own. `called`: a person is, so the command stands above."""
    whole, alone, later, since = {}, [], [], []
    for x in parts:
        short = re.sub(r"a person, (in the daytime, )?(look at \S+|`[^`]*`)", r"a person, \1see above", x) if called else x
        m, n = KEPT.fullmatch(short), BY_ITSELF.fullmatch(x)
        if m:
            whole.setdefault(m.group(4), {}).setdefault(m.group(1), []).append((m.group(2), int(m.group(3) or 0)))
        elif n and n.group(3).startswith("it was measured since"):
            since.append(n.group(1))
        elif n:
            later.append(f"{n.group(1)} ({begin(n.group(2), 70)})")
        else:
            alone.append(short)
    out = []
    for state, phones in whole.items():
        rows = [n for got in phones.values() for _, n in got]
        out.append(f"whole, {state}: {'; '.join(k + ' ' + ', '.join(t for t, _ in got) for k, got in phones.items())}"
                   + (f" ({len(rows)} parts, {sum(rows)} rows)" if len(rows) > 1 and all(rows) else ""))
    return out + alone + ([f"not whole, and taken up again by itself: {'; '.join(later)}"] if later else []) + ([f"not whole, and measured since: {'; '.join(since)}"] if since else [])


def render(facts, calls, state, now, untold=""):
    """The sheet (`untold`: why the call did not go out). First what a person has to do, each with its command; then what the night measured; the rest is
    folded away, always in this order: what should have run, what ran, the pages, what stopped, who moves next, the week, the counts."""
    order = {"stopped": 0, "behind": 1, "to come": 2, "done": 3, "by hand": 4}
    new = {f.id for f in calls}
    person = sorted((f for f in facts["findings"] if f.person), key=lambda f: f.id not in new)      # new ones first, each group as build ranks it
    fresh, old = [f for f in person if f.id in new], [f for f in person if f.id not in new]      # by name: two findings may share one
    since = {f.id: f"{'its cause was ' if state.get(f.id, {}).get('by') else ''}told {state.get(f.id, {}).get('at', '')[5:10]}" for f in old}

    def part(title, lines, none):
        return ["", f"## {title}", ""] + ([f"- {x}" for x in lines] or [none])
    still = f"{len(old)} told before still stand{'s' if len(old) == 1 else ''}" if old else ""
    title = f"# {day(now)} {now:%H:%M}: "
    out = [title + "nobody was told", "", f"The call did not go out: {untold}. The command that makes it is morning_call in {os.path.join(ROOT, 'ops', 'local-paths.json')}; "
           "it is made again with the next report.", ""] if untold else []
    out += [("" if untold else title) + ("nobody is needed" if not person else f"nothing new for a person, {still}" if not new else
                                            f"a person is needed ({len(new)} new{', ' + still if still else ''})"), ""]
    for i, f in enumerate(fresh, 1):
        out += [f"{i}. {f.what}.\n   " + typed_line(f).replace("\n", "\n   ")]
    out += [""] if fresh else []
    out += [f"Told before, and still so ({'its command stands' if len(old) == 1 else 'their commands stand'} below, under 5):", "",
            *(f"- {since[f.id]}: {begin(f.what, 160)}" for f in old), ""] if old else []
    out += ["## New versions", "", *(f"- {x}" for x in facts["versions"] if x not in {f.what for f in fresh}), ""] if facts["versions"] else []
    out += ["## Falls between two versions, not settled yet", "", *(f"- {x}" for x in facts["falls"]), ""] if facts["falls"] else []
    out += (["## What the night measured", ""] if person or facts["versions"] or facts["falls"] else []) + [f"{sentence(facts['head'], 2000)}.", ""]
    if facts.get("renewal"):
        out += [f"The comparison tables, yesterday: {facts['renewal']}", ""]
    short = night_lines(facts["parts"], person)
    out += [*(f"- {x}" for x in short), ""] if short else []
    week = {v: [k for k, w, _ in facts["verdicts"] if w == v] for v in order if v != "by hand"}
    out += ["The week: " + "; ".join(f"{v} {', '.join(ks)}" for v, ks in week.items() if ks) + ".", ""] if any(week.values()) else []
    out += [facts["page_off"], ""] if facts.get("page_off") else []
    out += [facts["files"], ""] if facts.get("files") else []
    if facts.get("retries"):
        out += part("Failed steps in the last seven days", facts["retries"], "") + [""]
    out += [facts["first"], "", "<details>", "<summary>The rest: what should have run, what ran, the pages, what stopped, who moves next, the week, the counts</summary>"]
    out += part("1. Should have run", facts["should"], "Nothing was due.")
    out += part("2. Ran", facts["ran"] + (facts["parts"] if short != facts["parts"] else []), "Nothing.")
    out += part("3. Pages published", facts["pages"], "None.")
    out += part("4. What stopped", facts["stopped"] + [f.what for f in facts["findings"] if not f.person and f.what not in facts["versions"]], "Nothing.")
    out += part("5. Who moves next", ([f"**a person**: the {'one' if len(fresh) == 1 else len(fresh)} at the top"] if fresh else [])
                + [f"**a person** ({since[f.id]}): {f.what}.\n  " + typed_line(f).replace("\n", "\n  ") for f in old]
                + [f"by itself: {x}" for x in facts["next"]], "Nobody.")
    out += ["", "| device | this week | |", "|---|---|---|"]
    out += [f"| {k} | {v} | {w.replace('|', '/')} |" for k, v, w in sorted(facts["verdicts"], key=lambda x: order.get(x[1], 9))]
    out += part("Counts", [f"{k}: {v}" for k, v in facts["counts"]], "")
    if facts.get("forms"):
        out += part("The fastest public form of each runtime", facts["forms"], "")
    if facts.get("records"):
        out += part("Records and lists to look at", facts["records"], "")
    out += ["", "</details>"]
    if facts.get("renewed_today"):
        out += ["", facts["renewed_today"]]
    return "\n".join(out) + "\n"


def told_before():
    """morning/state.json without what is no note of a call."""
    state = read_json(os.path.join(MORNING, "state.json"), {})
    return {i: v for i, v in state.items() if isinstance(v, dict) and {"print", "at", "seen"} <= set(v)} if isinstance(state, dict) else {}


def write_whole(path, text):
    """The file whole or as it was."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def call_out(text):
    """(whether the text is with the person, words). The command gets it on its standard input."""
    local_keys()
    cmd = job.local_path("morning_call")
    if not cmd:
        print(text, end="")
        return sys.stdout.isatty(), "printed (no morning_call in ops/local-paths.json)"      # into a log: nobody was told
    try:
        p = subprocess.run(["/bin/sh", "-c", cmd], input=text, text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"the call-out command did not end: {type(e).__name__}"
    return p.returncode == 0, f"called (exit {p.returncode})" + (f": {job.one_line(p.stderr, 160)}" if p.returncode else "")


def send_heartbeat():
    """The file that is read from outside (scripts/heartbeat.py) goes out in a process of its own, after the sheet and the call.
    Nothing waits for it, and nothing here changes when it is missing, broken or refused. It reads last.json, so after a check
    that broke the old time goes out."""
    try:
        with open(os.path.join(job.LOG_DIR, "morning-check.out"), "a") as out:
            subprocess.Popen([sys.executable, os.path.join(ROOT, "scripts", "heartbeat.py"), "--send"], cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"the heartbeat was not started ({type(e).__name__})", file=sys.stderr)


ELSEWHERE = """The nights belong to the machine of this repository's owner; in your clone they are off, and that is right.
What they measure and how: docs/dashboard-recurring-job-v1.md; one measurement by hand: README.md."""


def elsewhere():
    """Whether the nights are none of this computer's: its settings (ops/local-paths.json) are not here and never were (each whole report keeps a copy), nor are its own
    switches, no sitting left a line in its ledger, and launchd has no agent of this repository. A settings file that got lost on the computer of the nights is a thing to call about, not this."""
    own = [os.path.join(ROOT, "ops", "local-paths.json"), os.path.join(MORNING, "local-paths.json"), os.path.join(ROOT, "ops", "autopilot", "switch.local.json"),
           os.path.join(job.LOG_DIR, "ledger.tsv")]
    return not any(map(os.path.exists, own)) and not glob.glob(os.path.expanduser("~/Library/LaunchAgents/com.edge-llm-bench.*"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print-only", action="store_true", help="write no file and call nobody")
    ap.add_argument("--if-missed", action="store_true", help=f"nothing when a whole report is younger than {MISSED_H} h")
    ap.add_argument("--at", metavar="'YYYY-MM-DD HH:MM'", help="as of this time (with --probes)")
    ap.add_argument("--probes", metavar="FILE", help="what the live machine would say (JSON)")
    ap.add_argument("--schedule", default=job.SCHEDULE)
    args = ap.parse_args(argv)
    if bool(args.at) != bool(args.probes):
        ap.error("--at and --probes go together: the live machine only knows now")
    if not args.at and elsewhere():
        print(ELSEWHERE)
        return 0
    now = datetime.datetime.strptime(args.at, "%Y-%m-%d %H:%M") if args.at else datetime.datetime.now()
    UNREAD.clear()
    last = read_json(os.path.join(MORNING, "last.json"), {})
    before = when(str(last.get("at", "")).replace("T", " "))
    if args.if_missed and before and now - before < datetime.timedelta(hours=MISSED_H):
        return 0
    t0 = time.monotonic()

    slow = []
    waiting_for_github = False

    def over(_, frame):
        left = BUDGET_S - (time.monotonic() - t0)
        if left > 0:
            slow.append("waiting for GitHub" if waiting_for_github else place(frame))
            signal.setitimer(signal.ITIMER_REAL, left, 3)
            return
        raise Overrun(f"not over after {BUDGET_S} s, at {place(frame)}")
    signal.signal(signal.SIGALRM, over)
    signal.setitimer(signal.ITIMER_REAL, min(SLOW_S, BUDGET_S), 3)     # again every 3 s: a broad except on the way may swallow one
    try:
        schedule = read_json(args.schedule, {})
        if not schedule:
            raise ValueError(f"{args.schedule} cannot be read: {next(iter(UNREAD.values()), 'it is not there')}")
        job.device_ids.merge(schedule["devices"])
        job.register_devices(schedule)
        probes = Probes(read_json(args.probes, {}) if args.probes else None)
        out = last.get("left_out") if isinstance(last.get("left_out"), dict) else {}
        earlier = last.get("left_out_before") if out.get("week") == f"{job.week_start(now):%F}" else out        # of the week before, whichever day it is
        github = ask_github(probes)
        facts = build(schedule, now, probes, before, earlier)
        if before and now - before > datetime.timedelta(hours=MISSED_H):
            facts["stopped"].insert(0, f"this check itself made no report between {before:%m-%d %H:%M} and now; this one covers the time since")
        if check_fastest_forms:
            facts["forms"] = check_fastest_forms.report(ROOT, whole=now.weekday() == 0)     # the list once a week, on Monday
        waiting_for_github = True
        facts.update(github())
        waiting_for_github = False
        if slow:
            elapsed = time.monotonic() - t0
            if slow[0] == "waiting for GitHub":
                message = f"after {SLOW_S} s the sheet was waiting for GitHub"
            else:
                message = f"this check itself was slow: {elapsed:.0f} s; after {SLOW_S} s it was at {slow[0]}"
            facts["stopped"].insert(0, f"{message} (over {BUDGET_S} s there is no sheet)")
        calls, state = to_call(facts["findings"], told_before(), now)
        text = render(facts, calls, state, now)
        if args.print_only:
            print(text, end="")
            return 0
        sheet_at = now if args.at else datetime.datetime.now()
        write_whole(os.path.join(MORNING, f"{now:%F}.md"), text)
        sent = None         # there was nothing to tell
        if calls:
            sent, words = call_out(call_text(calls, now, sentence(facts["head"], 160)))
            if not sent:    # not with the person: the sheet, FAILED and the exit code say so, and the next report calls again
                write_whole(os.path.join(MORNING, f"{now:%F}.md"), render(facts, calls, state, now, words))
                state = told_before()
                print(words, file=sys.stderr)
                with open(os.path.join(MORNING, "FAILED"), "a", encoding="utf-8") as fh:
                    fh.write(f"{now:%F %H:%M}\tnobody was told of {len(calls)} finding{'s' if len(calls) > 1 else ''}: {words}\n")
        write_whole(os.path.join(MORNING, "state.json"), json.dumps(state, indent=1))
        own = [f for f in facts["findings"] if not (f.after and state.get(f.id, {}).get("by"))]      # what follows from another one waits with it
        week = dict(last["week"]) if isinstance(last.get("week"), dict) else {}
        if not week and before and last.get("standing"):
            week["day"] = f"{before:%F}"
        carry = sent is not False and carry_week(week, now, sheet_at, probes)
        stands, notes = standing(own, day_notes(), now, sent is not False, facts["silent"], week=week, carry=carry)
        seconds = round(time.monotonic() - t0, 1)
        if stands and str(week.get("pending"))[:10] != f"{now:%F}":
            week["pending"] = (now + datetime.timedelta(seconds=seconds)).astimezone().isoformat(timespec="seconds")
            if not carry:
                week.pop("unread", None)
        if stands and not args.at:
            # Keep the letter before recording that this week has had its reminder.
            # The report can die before the separate sender ever sees last.json.
            try:
                import heartbeat
                heartbeat.queue_week(now, seconds)
            except (ImportError, OSError, ValueError) as error:
                print(f"weekly heartbeat could not be queued: {error}", file=sys.stderr)
                notes, week = day_notes(), last.get("week", {})  # retry on the next report
        write_whole(os.path.join(MORNING, "since.json"), json.dumps(first_days(notes, facts["since"], now), indent=1))
        write_whole(os.path.join(MORNING, "last.json"), json.dumps({"at": now.isoformat(timespec="seconds"), "left_out": facts["left_out"], "left_out_before": earlier,
                                                                   "seconds": seconds, "called": len(calls) if sent else 0,
                                                                   "sent": sent, "standing": stands, "week": week, **({"untold": len(calls)} if sent is False else {})}))
        if not job.LOCAL_PATHS.startswith(MORNING) and read_json(job.LOCAL_PATHS, {}):      # what the next one uses if this file cannot be read then
            write_whole(os.path.join(MORNING, "local-paths.json"), json.dumps(read_json(job.LOCAL_PATHS, {}), indent=1))
        if os.path.exists(os.path.join(MORNING, "broken.json")):
            os.remove(os.path.join(MORNING, "broken.json"))
        return 1 if sent is False else 0
    except Exception as e:  # noqa: BLE001 — whatever it was, the failure leaves its line
        signal.setitimer(signal.ITIMER_REAL, 0)
        words = f"{now:%F %H:%M}\t{type(e).__name__}: {job.one_line(e, 300)}"
        print(f"night_report failed: {words}", file=sys.stderr)
        if not args.print_only:
            try:
                os.makedirs(MORNING, exist_ok=True)
                with open(os.path.join(MORNING, "FAILED"), "a", encoding="utf-8") as fh:
                    fh.write(words + "\n")
            except OSError as full:      # a disk with no room is what a person has to hear of
                print(f"morning/FAILED was not written: {full}", file=sys.stderr)
            told = told_before()
            whole = f"of {before:%m-%d %H:%M}" if before else "none yet"
            calls, state = to_call([Finding("self", True, f"the morning check itself broke, its last whole report is {whole}: {type(e).__name__}: "
                                            f"{job.one_line(e, 200)}", here("python3 scripts/night_report.py --print-only"),
                                            "broken", "it shows the error whole")], told, now)
            sent = call_out(call_text(calls, now))[0] if calls else True       # told on an earlier morning
            for name, value in (("state", state if calls and sent else None), ("broken", {"at": now.isoformat(timespec="seconds"), "sent": sent})):
                try:
                    if value is not None:
                        write_whole(os.path.join(MORNING, f"{name}.json"), json.dumps(value, indent=1))
                except OSError as full:      # told, and told again the next morning
                    print(f"morning/{name}.json was not written: {full}", file=sys.stderr)
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if not (args.print_only or args.at):
            send_heartbeat()


if __name__ == "__main__":
    sys.exit(main())

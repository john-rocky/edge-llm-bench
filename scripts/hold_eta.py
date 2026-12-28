#!/usr/bin/env python3
"""hold_eta — when a dashboard sitting expects to free its device, written into the device hold.

  python3 scripts/hold_eta.py history <device-key> [--before YYYY-MM-DD] [--json]
  python3 scripts/hold_eta.py replay <job log> <device-key> [--before YYYY-MM-DD] [--halves]
                                     [--skip CELLS]... [--history JSON] [--cells-dir DIR]

While a sitting of scripts/dashboard_job.py holds a device through the host's device-lock tools
(hold_cli.py's one-line JSON: pid, script, device, started), the job keeps three more keys in that
file (docs/dashboard-recurring-job-v1.md §10):

  expected_release   "YYYY-MM-DD HH:MM", local time: when the sitting expects to release the hold
  release_basis      what that time adds up: the stage running and its progress, then every stage
                     still to run with its minutes (the gate's block re-runs, the extra sessions)
  release_updated    "YYYY-MM-DD HH:MM:SS": when the job last wrote them

Why: on 2026-10-26 the Galaxy S26 was read as free early four times: in the 09:40s and at 09:30, the end of the main matrix's round 3/3 taken for the
sitting's end, then twice at about 12:00, with the ONNX Runtime (20 min) and NPU (2 h 06 min)
sessions after it but not the gate's re-runs of four collapsed cells (09:27-10:22). The hold was
released at 12:47:58. The sitting knows its own stages: a waiter reads the hold (`queue_cli.py
list`), never adds them up.

How the time is made, from what the job log says as it is written (the job's own [timestamp]
lines and the runner's: `=== <launch> (HH:MM:SS)`, `run i/N`, `--- round k/N complete`, the
gate's lines):
- the plan: the runs the sitting makes in order (the anchor phase, the payload whole or in its
  storage halves, the extra sessions, a retake's profile pair), a file whose side build is missing
  left out; a `skipping` line takes a file out on the way;
- an Android run counts launches: each cells row owes its launches (an anchor row one block of
  its runs, any other row one launch per round), each at the length that launch took earlier in
  this sitting, else its median in the device's recent job logs, else the device's median launch;
- the gate: the runner names a cell it will re-run as soon as the cell's last round is over
  (`gate ahead:`) and all of them before the first re-run (`gate plan:`; android/bench/
  run_campaign.py), each GATE_COOLDOWN_S plus a block of the cell's runs; a cell still to finish
  its last round may add one, and the basis says so;
- any other run (the Mac and iPhone runners print no rounds) counts as a whole: its length in the
  device's recent logs, else the device's expected_hours (schedule.json) shared out;
- a stage that runs past its length is taken to end now: the time slips as it overruns;
- what the phone spent waiting for this host (`phone host <step>: waited N s`, scripts/phone_host_gate.py) is in no
  length: a night is planned with the time the phone works (2026-12-18, iPhone 18 Pro: 61 of the 174 minutes on
  record for its second part were such waits, and the next night read it as too long to start);
- a device with a release_by (schedule.json, docs/dashboard-recurring-job-v1.md §11): a run not yet
  started whose end would pass it is not started and a shorter one after it is (dashboard_job.attempt), so
  the time counts the runs that fit and the basis names those left for a later firing (Sitting.start_length is the
  length the job tests a run by: the run's rounds, and CAP_WAIT_S when it follows a payload run); the
  Android runner starts a gate re-run only when it ends by release_by less GATE_RESERVE_S
  (BENCH_GATE_DEADLINE, android/bench/run_campaign.py) and defers the others (`gate: ... re-run
  deferred`), so the gate's re-runs are counted up to that time and no further.

The job writes the keys only into a hold it took itself (never a keeper's) and only while it still
names the job's pid, in one write into the file it read (phone_line.update_hold: a hold another process
has taken since is another file, and is not touched). Every reader of these files (device_hold.py, queue_cli.py,
hold_cli.py, dashboard_job.check_holds, other processes' drivers and gate scripts) reads them as JSON
by key or prints them whole: a key they do not know is ignored.
"""
import argparse
import collections
import datetime
import glob
import itertools
import json
import marshal
import os
import re
import statistics
import sys
import typing

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import beside_guard  # noqa: E402
from beside_guard import launch_label  # noqa: E402
import phone_line  # noqa: E402
from render_dashboard import arm_of, load_cells  # noqa: E402

FIELDS = ("expected_release", "release_basis", "release_updated")
RELEASE_FMT = "%Y-%m-%d %H:%M"
# android/bench/run_campaign.py GATE_COOLDOWN: the wait before each block re-run, or the row's cooldown= where that is longer
GATE_COOLDOWN_S = 180
# release_by less this is the runner's BENCH_GATE_DEADLINE (dashboard_job.attempt): after the runner's last line
# the job reads the phone's storage, judges the session and writes SESSION.json before it gives the hold back
# (2026-11-02 Galaxy S26, the summary and the dashboard still among these steps: the runner's last run ended about
# 08:07:40, `bench matrix exit` 08:07:50, hold released 08:07:52)
GATE_RESERVE_S = 120
# Reserve time for the CPU clock ceiling to recover when a payload follows another payload.
# The runner enforces its own wait limit (android/bench/phone_settings.py CLOCK_WAIT).
CAP_WAIT_S = 300
DEFAULT_LAUNCH_S = 300.0   # no launch on record at all
DEFAULT_LEAD_S = 30.0      # a run's start to its first launch, none on record
MIN_SHARE_S = 600.0        # a whole run with no length on record gets at least this
PROFILE_S = 600.0          # a retake's profile pair, none on record (2026-10-20 S26: 2 min 54 s)
# one row of a rerun run counted whole (an iPhone's): the longest iPhone row with its cooldown in the 2026-11-06 and
# 11-07 parts was 9.1 min (Qwen3 4B ONNX 1K, 300 s + 248 s); the session anchor row counts as one
RERUN_ROW_S = 600.0
REST_S = 120               # android/bench/run_campaign.py COOLDOWN: the rest before a launch whose row has no cooldown=
RESTS = 300, REST_S        # the cooldown= of the weekly lists' rows, the longest first
HISTORY_LOGS = 16          # the device's newest job logs read for lengths (a week's sitting among by-hand days)
HISTORY_DEEP = 120         # and older ones, for a planned run those have no length of (history `want`)
HISTORY_KEEP = 5           # newest lengths per launch / run kept for the median
# when the job rewrites the hold besides its events (a run's start and end, a round, the gate):
WRITE_MOVED_S = 600        # the time moved this much since the last write
WRITE_EVERY_S = 1800       # or this long without a write

JOB_LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$")
RUN_START = re.compile(r"^\$ gtimeout --kill-after=\d+ (\d+) \S*bench (matrix|profile) (\S+) ")
RUN_EXIT = re.compile(r"^bench (matrix|profile) exit (-?\d+)")
SKIP_FILE = re.compile(r"^skipping (\S+): ")    # the job starts no run of this file (side build, space, send)
SKIP_HALF = re.compile(r" for (\S+) — skipping this half")
RELEASED = re.compile(r"^hold released")
# a beside=<tag> row's launch (a newer release beside the pinned row) has its tag in its label: the release may be slower than
# the pinned row, or end at once, and must not change what the pinned row is taken to need
BESIDE = r"(?: beside=\S+)?"
LABEL = r"\S+ \S+ \S+(?: file=\S+)?" + BESIDE
LAUNCH = re.compile(r"^=== (" + LABEL + r") \((\d\d):(\d\d):(\d\d)\)\s*$")
RUN_LINE = re.compile(r"^run \d+/(\d+)\b(?:.* passes=(\d+)\s*$)?")
ROUND = re.compile(r"^--- round (\d+)/(\d+) complete")
GATE_AHEAD = re.compile(r"^gate ahead: (" + LABEL + r") \(")
GATE_PLAN = re.compile(r"^gate plan: re-run (\d+) of \d+ payload cells[^:]*(?::\s*(.*))?$")
GATE_RERUN = re.compile(r"^gate: .*?(?: cooldown (\d+)s,)? re-run once")
GATE_DEFER = re.compile(r"^gate: .* re-run deferred")
# the iPhone runner (scripts/bench_matrix_iphone.sh): one launch per cell with all its runs, the gate's re-run
# right after it; the gate line has no time of its own, the re-run's CELL line follows its cooldown
IOS_CELL = re.compile(r"^=== CELL (\S+) / (\S+) / (\S+) runs=(\d+) .*\((\d\d):(\d\d):(\d\d)\) ===$")
IOS_COOL = re.compile(r"^=== cooldown (\d+)s ===$")
IOS_PAUSE = re.compile(r"^=== previous capture saw serious/critical thermal — pausing (\d+)s more before this cell ===$")
IOS_GATE = re.compile(r"^=== gate: (.*?) — quarantine flagged capture, cooldown (\d+)s, re-run once ===$")
IOS_DEFER = re.compile(r"^=== gate: .* re-run deferred")
# a step that waited for this host's measurement window while the phone was held (phone_host_gate.wait_for_step)
HOST_WAIT = re.compile(r"^(?:WARN )?phone host .+?(?:: waited | after )(\d+(?:\.\d+)?) s(?:, continuing)?$")
IOS_VERDICT = re.compile(r"^pulled=\d+ verdict=(.*)$")
# scripts/bench_matrix_iphone.sh THERMAL_COOLDOWN / SERIOUS_COOLDOWN: the wait before an iPhone re-run
IOS_GATE_COOLDOWN_S, IOS_SERIOUS_S = 240, 600


def block_launches(runs):
    """How many of the cell's round launches a block of `runs` runs in one launch (an anchor row, a
    gate re-run) counts for when it has no length of its own on record: runs - 1. A round launch
    pays its own 120 s cooldown, thermal wait and engine setup; a block pays them once. 2026-10-26
    Galaxy S26: the gate's four re-runs (3 runs each) took 58 min after round 3/3, and 180 s plus
    two of each cell's round launches reads 64 min."""
    return max(runs - 1, 1)


def fmt_span(seconds):
    m = int(round(max(seconds, 0) / 60.0))
    return f"{m // 60}h{m % 60:02d}m" if m >= 60 else f"{m}m"


def _median(values):
    return statistics.median(values) if values else None


def _serious(verdict):
    """Whether a gate verdict's thermal states reached serious or critical (bench_matrix_iphone.sh's pause)."""
    return "serious" in verdict or "critical" in verdict


class Row(typing.NamedTuple):
    """A row of a cells file as the time of its launches needs it: `rest` = the seconds the phone rests in one launch of it
    (a llama-bench run is two processes and rests before each), `beside` = the build of a newer release's line beside the
    pinned one (beside_guard.build_of), None for a pinned row."""
    label: str
    runs: int
    anchor: bool
    rest: int = REST_S
    beside: typing.Optional[str] = None      # Python 3.9 reads it when it starts


class Launch:
    __slots__ = ("label", "start", "runs", "end", "rerun", "tail", "before_gate", "waited", "passes")

    def __init__(self, label, start, runs, rerun, tail=False):
        self.label, self.start, self.runs, self.rerun = label, start, runs, rerun
        self.tail = tail           # a gate re-run after the last round (not an anchor row's)
        self.end = None
        self.before_gate = False   # its end is the gate's start, not a launch's: no length
        self.waited = 0.0          # of it, the phone waited for this host
        self.passes = 1            # how often it replied, as its run line says (passes=); 1 when that says nothing

    def seconds(self):
        return max((self.end - self.start).total_seconds() - self.waited, 0.0)

    @property
    def key(self):
        return (self.label, self.runs)


class Replies(typing.NamedTuple):
    """How often a row's launches reply now, by the runner's own rules (phone_replies), beside a launch from a log that does not
    say how often it did."""
    before: tuple       # seconds the phone may have rested up to the next launch: the next row's of the list, the row's own, REST_S
    between: float      # and between two replies of one launch
    now: int            # the replies of a launch
    then: int           # those of a launch whose run line does not say


def _old_labels(rows):
    """Old labels of a list. An empty value means more than one row could have run."""
    names = {}
    for row in rows:
        old = re.sub(r" file=\S+", "", row.label)
        names[old] = row.label if old not in names else ""
    return names


def _saved_lengths(stages, lengths):
    """The oldest saved histories predate per-list launch counts. Use only unique labels in the replay plan."""
    if "made" in lengths or not any(" file=" in r.label for s in stages for r in s.rows or ()):
        return lengths
    names = _old_labels(r for s in stages for r in s.rows or ())

    def renamed(table):
        out = {}
        for key, values in table.items():
            label, sep, runs = key.rpartition("|")
            name = names.get(label, label)
            if name:
                out[name + sep + runs] = values
        return out

    return {**lengths, **{k: renamed(lengths[k]) for k in ("launches", "rests", "replies") if k in lengths}}


class Stage:
    """One run of the sitting: `bench matrix <cells>` (or a retake's `bench profile <cells>`)."""

    def __init__(self, kind, cells, tag, rows=None, expected=None):
        self.kind, self.cells, self.tag = kind, cells, tag
        self.rows = rows            # [Row] of an Android run, else None
        self.expected = expected    # seconds: a run counted whole, or what an Android run's pinned rows are said to take
        self.replies, self.caches = {}, {}      # phone_replies of its cells file
        self.start = self.end = self.rc = None
        self.limit = None           # seconds after which the clock stops the run, as its command line has them
        self.skipped = False
        self.again = False          # started once more after one slow run (dashboard_job.long_list): counts by its median
        self.launches = []
        self.rounds = self.rounds_total = 0
        self.ahead = []             # cells the runner said the gate will re-run (`gate ahead:`)
        self.gate = None            # the labels the gate plan names; None = no plan line
        self.announced = 0          # re-runs the gate announced (`gate: ... re-run once`)
        self.announced_at = None
        self.cooled = []            # the seconds before each announced re-run, as its line says
        self.old_labels = None
        self.rests = {}             # {launch label: its row's cooldown=}, of an Android run
        self.deferred = 0           # re-runs the gate did not start (`gate: ... re-run deferred`, release_by)
        self.deferred_late = 0      # of them, announced first (deferred after the cooldown)
        self.anchor_gate = False    # an anchor row's re-run announced before the rounds: its block is next
        self.in_gate = False
        self.waited = 0.0           # seconds the phone waited for this host (HOST_WAIT), all of the run
        self.lead_waited = self.gate_waited = 0.0   # of them, before its first launch / in the gate's re-runs after the rounds
        # an iPhone run, counted whole (rows None): its CELL lines and gate re-runs as the runner prints them
        self.ios = False            # the plan's: an iPhone matrix run (plan_stages)
        self.ios_cells = 0          # CELL lines, re-runs aside
        self.ios_reruns = 0         # gate re-runs started, of payload rows
        self.ios_rerun_s = 0.0      # what those cost: the gate line to the re-run's end, the pause its capture owed
        self.ios_open = None        # the gate's re-run under way or announced
        self.ios_label = None       # the cell of the newest CELL line
        self.ios_cool = self.ios_pause = 0   # the cooldown and pause lines since the newest CELL line
        self.ios_anchors = None     # the cells file's anchor rows ("<runtime> <model-id> <task>"): never deferred
        self.listed = self.hours = None     # of a part of the week: the rows of its file now, the seconds the schedule gives it

    @property
    def key(self):
        return f"{self.kind}|{self.cells}"

    def resolve(self, label):
        """Use an old launch only if its list points to one row. Keep its time boundary either way."""
        if self.old_labels is None:
            rows = self.rows
            if rows is None:
                rows, self.rests = _log_rows(self.cells)
            self.old_labels = _old_labels(rows)
        return self.old_labels.get(label, label)

    def anchor_runs(self, label):
        return next((r.runs for r in self.rows or () if r.anchor and r.label == label), None)

    def runs_of(self, label):
        return next((r.runs for r in self.rows or () if r.label == label), 3)

    def gate_rest(self, label):
        return max(GATE_COOLDOWN_S, self.rests.get(label, 0))

    def owed(self, beside=True):
        """Counter of the launches the run's rows owe, by Launch.key: an anchor row one block, any other row one a round.
        beside=False: the pinned rows alone."""
        out = collections.Counter()
        for r in self.rows or ():
            if beside or not r.beside:
                out[(r.label, r.runs if r.anchor else 1)] += 1 if r.anchor else r.runs
        return out

    def with_rows(self, rows):
        """This run, not started, with `rows` in place of its own."""
        out = Stage(self.kind, self.cells, self.tag, rows=rows, expected=self.expected)
        out.replies, out.caches = self.replies, self.caches
        return out

    def replies_of(self, label):
        """The Replies of a launch, None for one that replies once. A newer release's line that the file does not have yet
        (PhoneWeek.need) replies as its pinned row does."""
        return self.replies.get(label) or self.replies.get(label.split(" beside=")[0])

    def made(self):
        """Counter of the launches made, by Launch.key, the gate's re-runs left out."""
        return collections.Counter(l.key for l in self.launches if l.label and not l.rerun)


def _kind(label):
    """(task, engine) of a launch's label."""
    words = label.partition(" file=")[0].split(" ")
    return words[-1], words[0]


class Sitting:
    """A sitting's runs as its job log tells them, and what is left of them at a time.

    stages: the plan in order (plan_stages); a run the log starts that the plan does not name is
    added where it starts (a history log is read with no plan at all). lengths: history(). deadline:
    the device's release_by for this sitting (dashboard_job.release_deadline), or None. send: {stage
    key: seconds} the model copies a run still sends take before it measures (a slow link,
    dashboard_job.send_seconds), added to its start length."""
    _lengths = _launches = None     # _typical: the lengths it last read, and what it answered on them

    def __init__(self, stages=(), lengths=None, deadline=None, send=None):
        self.stages = list(stages)
        self.hist = _saved_lengths(self.stages, lengths) if lengths else {"launches": {}, "stages": {}, "leads": {}}
        self.deadline = deadline
        self.send = dict(send or {})
        # the Android runner's BENCH_GATE_DEADLINE: no gate re-run ends past it
        self.gate_deadline = (deadline - datetime.timedelta(seconds=GATE_RESERVE_S)
                              if deadline is not None else None)
        self.current = None
        self.clock = None           # the newest time the log has said
        self.released = None
        self.events = 0             # parsed lines that move the estimate (a run, a round, the gate)

    # ------------------------------------------------------------ reading the log
    def _at(self, hh, mm, ss):
        """A launch line's HH:MM:SS on the day of the newest [timestamp] (a sitting crosses midnight)."""
        if self.clock is None:
            return None
        t = self.clock.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        if t < self.clock - datetime.timedelta(hours=12):
            t += datetime.timedelta(days=1)
        elif t > self.clock + datetime.timedelta(hours=12):
            t -= datetime.timedelta(days=1)
        return t

    def _tick(self, t):
        if t is not None and (self.clock is None or t > self.clock):
            self.clock = t

    def observe(self, now):
        """The live reader's clock (HoldNote): lines without a time (a round's end, the gate's) are
        read as said at the newest of the log's times and `now`."""
        self._tick(now)

    def _close_launch(self, t, timed=True):
        """End the running launch at `t`; ended by a line with no time of its own (a round's end, the
        gate's), it has no length: its end is only known to the poll (or not at all in a replay)."""
        st = self.current
        if st and st.launches and st.launches[-1].end is None and t is not None:
            st.launches[-1].end = t
            if not timed:
                st.launches[-1].before_gate = True

    def feed(self, line):
        """Read one line of the job log -> True when it moved the sitting past a mark: a run's start
        or end, a round, the gate's plan or re-run, a skipped file, the release (a launch moves the
        estimate too, but is not a mark: the job rewrites the hold at marks)."""
        line = line.rstrip("\n")
        m = JOB_LINE.match(line)
        if m:
            try:
                t = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return False
            self._tick(t)
            self._host_wait(m.group(2))
            return self._job_line(m.group(2), t)
        st = self.current
        if st is None or self._host_wait(line):
            return False
        moved = self._ios_line(st, line) if st.ios else None
        if moved is not None:
            return moved
        m = LAUNCH.match(line)
        if m:
            t = self._at(int(m.group(2)), int(m.group(3)), int(m.group(4)))
            if t is None:
                return False
            self._tick(t)
            self._close_launch(t)
            label = st.resolve(m.group(1))
            if st.in_gate:
                runs, rerun, tail = st.runs_of(label), True, True
            elif st.anchor_gate:
                # an anchor row's block re-run (apply_gate right after the row's block, before the rounds)
                runs, rerun, tail = st.anchor_runs(label) or st.runs_of(label), True, False
                st.anchor_gate = False
            else:
                runs = st.anchor_runs(label)
                if runs and any(l.label == label and l.runs == runs for l in st.launches):
                    runs = None   # the anchor's block ran; another launch of it is a round's
                runs, rerun, tail = (runs or 1), False, False
            st.launches.append(Launch(label, t, runs, rerun, tail))
            return False
        m = RUN_LINE.match(line)
        if m and st.launches and st.launches[-1].end is None:
            st.launches[-1].runs = int(m.group(1))
            st.launches[-1].passes = int(m.group(2) or 1)
            return False
        m = ROUND.match(line)
        if m:
            st.rounds, st.rounds_total = int(m.group(1)), int(m.group(2))
            if st.rounds == st.rounds_total:
                # the last round's last launch is over; the next line with a time is the gate's
                # first re-run or the run's exit, so its length is not a launch's
                self._close_launch(self.clock, timed=False)
            self.events += 1
            return True
        m = GATE_AHEAD.match(line)
        if m:
            st.ahead.append(st.resolve(m.group(1)).split(" beside=")[0])
            self.events += 1
            return True
        m = GATE_PLAN.match(line)
        if m:
            names = [st.resolve(x.strip()).split(" beside=")[0] for x in (m.group(2) or "").split(" | ") if x.strip()]
            st.gate = names if len(names) == int(m.group(1)) else [None] * int(m.group(1))
            st.in_gate = True
            self._close_launch(self.clock, timed=False)
            self.events += 1
            return True
        m = GATE_RERUN.match(line)
        if m:
            self._close_launch(self.clock, timed=False)
            self.events += 1
            if st.gate is None and not (st.rounds_total and st.rounds == st.rounds_total):
                # before the rounds end: an anchor row's re-run, not the payload's gate
                st.anchor_gate = True
                return True
            st.in_gate = True
            st.announced += 1
            st.announced_at = self.clock
            st.cooled.append(int(m.group(1) or GATE_COOLDOWN_S))
            return True
        if GATE_DEFER.match(line):
            started = sum(1 for l in st.launches if l.tail)
            if st.announced > started + st.deferred_late:
                st.deferred_late += 1   # the announced re-run, deferred after its cooldown
            st.in_gate = True
            st.deferred += 1
            self._close_launch(self.clock, timed=False)
            self.events += 1
            return True
        return False

    def _host_wait(self, line):
        """Count a finished wait of the phone for this host off the lengths -> whether the line says one."""
        m = HOST_WAIT.match(line)
        st = self.current
        if m is None or st is None:
            return m is not None
        s = float(m.group(1))
        st.waited += s
        if st.ios_open is not None and st.ios_open.get("start") is not None:
            st.ios_open["waited"] = st.ios_open.get("waited", 0.0) + s
        if not st.launches:
            st.lead_waited += s
        elif st.launches[-1].end is None:
            st.launches[-1].waited += s
        if st.in_gate:
            st.gate_waited += s
        return True

    def _ios_anchor(self, st, label):
        """Whether `label` is an anchor row (an anchor row's re-run is never deferred, so its time is the run's
        own): any row of the anchor phase (matrices/anchors.cells, whatever id a row had then: the 17 Pro's
        anchors of 2026-09-09 ran litert-community/Qwen3-0.6B, renamed since), else an anchor row of the run's
        cells file."""
        if st.tag == "anchor" or os.path.basename(st.cells) == "anchors.cells":
            return True
        if st.ios_anchors is None:
            try:
                st.ios_anchors = {f"{c['runtime']} {c['model_id']} {c['task']}"
                                  for c in load_cells(os.path.join(ROOT, st.cells))
                                  if c["platform"] == "ios" and c["anchor"]}
            except (OSError, ValueError, KeyError):
                st.ios_anchors = set()
        return label in st.ios_anchors

    def _ios_close(self, st, end, pause=0):
        """The gate's re-run under way ended at `end`: a payload row's counts into the run's re-run time, with
        the pause before the next cell when its capture saw serious and the first capture did not (that
        capture's own pause comes whether or not the cell is re-run)."""
        o, st.ios_open = st.ios_open, None
        if not o or o.get("start") is None or end is None or o["anchor"]:
            return
        caused = pause if (_serious(o.get("retry") or "") and not _serious(o["first"])) else 0
        st.ios_rerun_s += o["cool"] + max((end - o["start"]).total_seconds() - o.get("waited", 0.0), 0.0) + caused

    def _ios_line(self, st, line):
        """An iPhone runner line (bench_matrix_iphone.sh) -> True / False as feed() returns, None when it is not
        one. A CELL line after a gate line, of the same cell, is the re-run's; any other closes the re-run (its
        end: that CELL line less its cooldown and pause)."""
        m = IOS_CELL.match(line)
        if m:
            t = self._at(int(m.group(5)), int(m.group(6)), int(m.group(7)))
            if t is None:
                return False
            self._tick(t)
            label = f"{m.group(1)} {m.group(2)} {m.group(3)}"
            o = st.ios_open
            if o is not None and o.get("start") is None and label == st.ios_label:
                o["start"] = t
                st.ios_reruns += 0 if o["anchor"] else 1
            else:
                if o is not None:
                    self._ios_close(st, t - datetime.timedelta(seconds=st.ios_cool + st.ios_pause), st.ios_pause)
                st.ios_cells += 1
                st.ios_label = label
            st.ios_cool = st.ios_pause = 0
            return False
        m = IOS_COOL.match(line)
        if m:
            st.ios_cool = int(m.group(1))
            return False
        m = IOS_PAUSE.match(line)
        if m:
            st.ios_pause = int(m.group(1))
            return False
        m = IOS_GATE.match(line)
        if m:
            st.ios_open = {"first": m.group(1), "cool": int(m.group(2)), "start": None, "retry": None,
                           "anchor": self._ios_anchor(st, st.ios_label or "")}
            self.events += 1
            return True
        if IOS_DEFER.match(line):
            st.deferred += 1
            self.events += 1
            return True
        m = IOS_VERDICT.match(line)
        if m:
            o = st.ios_open
            if o is not None and o.get("start") is not None and o.get("retry") is None:
                o["retry"] = m.group(1)
            return False
        return None

    def _job_line(self, msg, t):
        m = RUN_START.match(msg)
        if m:
            limit, kind, cells = m.groups()
            if self.current is not None:
                # a run that never said its exit (stopped, or a dry run's command line) is over
                self._close_launch(t, timed=False)
                self._ios_close(self.current, t)
                self.current.end = t
                self.current = None
            st = next((s for s in self.stages if s.kind == kind and s.cells == cells
                       and s.start is None and not s.skipped), None)
            if st is None:
                # not in the plan (or no plan: a history log): the run is added where it starts
                st = Stage(kind, cells, os.path.basename(cells).replace(".cells", ""))
                idx = self.stages.index(self.current) + 1 if self.current in self.stages else len(self.stages)
                self.stages.insert(idx, st)
            st.start, st.limit = t, int(limit)
            # an iPhone run (a history log's too): bench_matrix_iphone.sh's lines (_ios_line); the Mac runner's
            # CELL lines look alike and stay unread
            st.ios = st.ios or (kind == "matrix" and " --platform iphone " in f"{msg} ")
            self.current = st
            self.events += 1
            return True
        m = RUN_EXIT.match(msg)
        if m and self.current is not None and self.current.kind == m.group(1):
            st = self.current
            self._close_launch(t)
            self._ios_close(st, t)
            st.end, st.rc = t, int(m.group(2))
            self.current = None
            self.events += 1
            return True
        m = SKIP_FILE.match(msg) or SKIP_HALF.search(msg)
        if m:
            for s in self.stages:
                if s.cells == m.group(1) and s.start is None:
                    s.skipped = True
                    self.events += 1
                    return True
            return False
        if RELEASED.match(msg):
            self.released = t
            self.events += 1
            return True
        return False

    # ------------------------------------------------------------ lengths
    def own_lengths(self):
        """{(label, runs): [seconds]} of this sitting's finished launches (a gate start is no end)."""
        out = collections.defaultdict(list)
        for l in self._ended():
            out[l.key].append(l.seconds())
        return out

    def _ended(self):
        return [l for st in self.stages for l in st.launches if l.label and l.end is not None and not l.before_gate]

    def _records(self, name, key, st, rests=()):
        """[(a length on record of the launch `name` ("<label>|<runs>"), the replies it says, the seconds a launch of `key` in the
        run `st` takes more: _added)], newest first."""
        said, rested = ((self.hist.get(what) or {}).get(name, []) for what in ("replies", "rests"))
        out = []
        for i, s in enumerate(self.hist["launches"].get(name, [])):
            n, rest = (said[i] if i < len(said) else None), (rested[i] if i < len(rested) else None)
            out.append((s, n, self._added(key, s, st, rests if rest is None else (rest, *RESTS)) if n == 1 else self._over(key, s, st, n)))
        return out

    def _over(self, key, seconds, st, had):
        """Seconds, below 0, that a launch of `key` takes less in the run `st` than the `seconds` of one with `had` replies: an
        anchor row replies twice in the anchor sitting and once in a list of other rows. 0 where it replies as often or more."""
        row = st.replies_of(key[0]) if key and st is not None else None
        if row is None or not had or had <= row.now:
            return 0.0
        more, rest = had - row.now, key[1] * REST_S if key[1] > 1 else 0.0
        worked = max(seconds - rest - key[1] * (had - 1) * row.between, 0.0)
        return -(worked * more / had + key[1] * more * row.between)

    def _on_record(self, name, key, st, rests=()):
        """The newest lengths on record of the launch `name`, each as long as a launch of `key` in the run `st` is with all its
        replies."""
        return [s + more for s, _, more in self._records(name, key, st, rests)[:HISTORY_KEEP]]

    def _added(self, key, seconds, st, rests=()):
        """Seconds a launch of `key` takes beyond the `seconds` of one whose log says no number of replies: the replies it makes
        more, each as long as one of those was, and the rests between them. `rests`: how long the phone
        may have rested in those seconds (history "rests"), by the rows of `st` when no log says it. The engine's start is counted with each
        reply, so this is on the long side."""
        row = st.replies_of(key[0]) if key and st is not None else None
        if row is None:
            return 0.0
        runs = key[1]
        rest = next((r for r in rests or row.before if r <= seconds), 0.0) if runs == 1 else runs * REST_S
        worked = max(seconds - rest, 0.0)
        return worked * max(row.now - row.then, 0) / row.then + runs * (row.now - 1) * row.between

    def _lacks(self, name, key, st):
        """Seconds a launch of the run `st` takes more than the same one (`name` = `key`) did in a run of one reply: by the logs
        of that form alone, for another list may have run the row since with all its replies."""
        once = [more for _, n, more in self._records(name, key, st) if n == 1][:HISTORY_KEEP]
        return _median(once) if once else self._added(key, self.length(key, {}), st)

    def _known(self, key, own, st=None):
        took = own.get(key)
        if took and any(x.key == key and self._over(key, x.seconds(), st, x.passes) for x in self._ended()):
            # this sitting's launches of an anchor row, each as long as one of the run `st`
            took = [x.seconds() + self._over(key, x.seconds(), st, x.passes) for x in self._ended() if x.key == key]
        return _median(took or self._on_record(f"{key[0]}|{key[1]}", key, st))

    def _typical(self, own, key=None, st=None):
        """A launch of the device with REST_S of rest in it, for a row that was never measured there: the median of its rows with the
        engine and the task of `key`, of those with its task where fewer than LIKE_IT have both, else of all. Each row counts once
        and without what it rests beyond REST_S. Those of a newer release (BESIDE) are apart: a slow one says nothing of a pinned
        row. Kept for the same question on the same lengths: a plan asks it once for each row of each list."""
        row = st.replies_of(key[0]) if key and st is not None else None
        try:
            lengths = marshal.dumps((dict(own), *(self.hist.get(table) for table in ("launches", "rests", "replies"))))
        except ValueError:      # not plain numbers and texts: counted each time
            return self._median_launch(own, key, st)
        if lengths != self._lengths:
            self._lengths, self._launches = lengths, {}
        asked = key and (*_kind(key[0]), key[1]), row
        if asked not in self._launches:
            self._launches[asked] = self._median_launch(own, key, st)
        return self._launches[asked]

    def _median_launch(self, own, key, st):
        rows = collections.defaultdict(list)
        for (label, runs), v in own.items():
            if runs == 1 and " beside=" not in label:
                rows[label] += v
        for name in self.hist["launches"]:
            label, runs = name.rsplit("|", 1)
            if runs == "1" and " beside=" not in label:
                rested = (self.hist.get("rests") or {}).get(name, [])
                rows[label] += [s - max((r or REST_S) - REST_S, 0)
                                for s, r in itertools.zip_longest(self._on_record(name, key, st, RESTS), rested[:HISTORY_KEEP]) if s is not None]
        for near in ((lambda x: _kind(x) == _kind(key[0]), lambda x: _kind(x)[0] == _kind(key[0])[0]) if key else ()):
            found = [_median(v) for x, v in rows.items() if v and near(x)]
            if len(found) >= LIKE_IT:
                return _median(found)
        return _median([_median(v) for v in rows.values() if v]) or DEFAULT_LAUNCH_S

    def length(self, key, own, st=None):
        """Seconds one launch of `key` = (label, runs) takes, one of the list `st`. One of a newer release (BESIDE): as long as
        its pinned row's at least, however soon it ended before."""
        pinned = key[0].split(" beside=")[0]
        if pinned != key[0]:
            return max(self._known(key, own, st) or 0.0, self.length((pinned, key[1]), own, st))
        v = self._known(key, own, st)
        if v is not None:
            return v
        label, runs = key
        single = self._known((label, 1), own, st)
        if single is None:
            # never measured: the row's own rests, and for the work what the device's median launch has over its rest
            single = self._typical(own, (label, 1), st) + max(self.rest(label, st) - REST_S, 0)
        return single if runs <= 1 else single * block_launches(runs)

    def _built(self, label, then, st):
        """Whether a launch of this sitting or on record has built the cache of the row `label`; `then`: one that replied as
        often as launches did when their logs did not say it has. A log that names no launch of the run says nothing on it."""
        replies, passes = self.hist.get("replies"), (self.hist.get("passes") or {}).get(st.key, [])[:1]
        if replies is None or passes == [0]:
            return True
        said = [n for name, v in replies.items() if name.rsplit("|", 1)[0] == label for n in v]
        said += [x.passes for s in self.stages for x in s.launches if x.label == label and x.end is not None]
        made = ((self.hist.get("made") or {}).get(st.key) or [{}])[0]       # an older log's, where the newest ones have none
        if any(name.rsplit("|", 1)[0] == label for name in made):
            said += passes
        return any(then or n > 1 for n in said)

    def _builds(self, st, own, had=None):
        """Seconds of the launches that only build an engine's cache: one for each cache that is not there yet, and it counts for
        no number, so the runner makes one more (run_cell.py). The caches of a newer release's lines go after each run. `had`:
        the launches of the run on record that this comes on top of (Stage.owed), when it made such launches too, which one of a
        single reply a launch did not: it built those of the lines it had."""
        owed, beside = st.owed(), {r.label: r.beside for r in st.rows or ()}
        uses = [(form, {label: then for label, then in labels.items() if label in beside}) for (*_, form), labels in st.caches.items()]
        known = {label for _, labels in uses for label in labels}
        # a line that the file does not have yet (PhoneWeek.need) builds one as its pinned row does
        uses += [(None, {label: None}) for label, build in beside.items()
                 if build and label not in known and label.split(" beside=")[0] in known]
        forms, done = self.hist.get("forms"), {x.label for x in st.launches if x.end is not None}

        def there(form, labels):
            if None in labels.values():
                return had and all(had[x, 1] >= owed[x, 1] for x in labels)
            if forms and form:      # the records say it for this very file, build and context, a new pin's first night included
                return form in forms or not done.isdisjoint(labels)
            return any(self._built(label, then, st) for label, then in labels.items())
        return sum(max(self.length((label, 1), own, st) for label in labels) for form, labels in uses
                   if labels and not there(form, labels))

    def rest(self, label, st=None):
        """Seconds the phone rests in one launch of `label`, by the rows of its list `st`; 0 for a label it has no row of. A
        label may omit a file. Another list can have the same model at more bits, with a longer rest. Without `st`: the longest
        of the sitting's lists."""
        label = label.split(" beside=")[0]
        return max((r.rest for s in ([st] if st else self.stages) for r in s.rows or ()
                    if r.label.split(" beside=")[0] == label and not r.anchor), default=0)

    def cut_off(self, st, own):
        """Seconds of a run's launches that it does not make: once the newer releases took SLOW_BUDGET_S more than their pinned
        rows, all of them together, none of them runs any more (beside_guard)."""
        more = collections.Counter()
        for r in st.rows or ():
            if r.beside:
                more[r.beside] += r.runs * (self.length((r.label, 1), own, st) - self.length((r.label.split(" beside=")[0], 1), own, st))
        return max(sum(max(s, 0.0) for s in more.values()) - beside_guard.SLOW_BUDGET_S, 0.0)

    def rests(self, st, launches):
        """Seconds the phone rests in these launches of `st` (Stage.owed), between their replies too: no run of them is shorter."""
        return sum(n * ((runs * REST_S if (label, runs) == (label, st.anchor_runs(label)) else self.rest(label, st))
                        + runs * self.between(label, st)) for (label, runs), n in launches.items())

    def between(self, label, st):
        """Seconds the phone rests between the replies of one launch of `label` in the run `st`."""
        row = st.replies_of(label)
        return (row.now - 1) * row.between if row else 0

    def unmeasured(self):
        """What a plan says first when it rests on no length of the device's own; "" where the logs have one of a launch or a run."""
        if any(self.hist.get(table) for table in ("launches", "rounds", "stages")):
            return ""
        return (f"no launch of this phone on record: the lengths are guesses, {DEFAULT_LAUNCH_S:.0f} s a launch and more where it "
                "rests longer")

    def _for_rows(self, st, what):
        """The lengths on record of the run's file (`what`: "stages" or "rounds"), newest first. An iPhone run is counted whole: one
        that had fewer rows than the file has now is taken as longer by their share, up to the hours the schedule gives the part."""
        had, rows = ((self.hist.get(name) or {}).get(st.key) or [] for name in (what, "cells"))
        if not st.listed or not st.hours:
            return had
        return [max(s, min(s * st.listed / n, st.hours)) if n and n < st.listed else s
                for s, n in itertools.zip_longest(had, rows[:len(had)])]

    def _whole(self, st):
        v = self._for_rows(st, "stages")
        return _median(v[:3]) if v else st.expected

    def _lead(self, st):
        v = self.hist["leads"].get(st.key)
        return _median(v[:HISTORY_KEEP]) if v else DEFAULT_LEAD_S

    # ------------------------------------------------------------ the estimate
    def stage_left(self, st, now, own):
        """(seconds left in the run at `now`, its progress words, whether the gate is still uncounted)."""
        rounds, gate, words, gate_open = self.stage_split(st, now, own)
        return rounds + gate, words, gate_open

    def stage_split(self, st, now, own):
        """(seconds left at `now` of the run's rounds, of its gate re-runs, its progress words, whether the gate
        is still uncounted)."""
        if st.rows is None:
            whole = self._whole(st) or MIN_SHARE_S
            if st.ios and st.kind == "matrix" and st.tag != "anchor":
                return self._ios_split(st, now, whole)
            if st.start is None:
                return whole, 0.0, "", False
            gone = (now - st.start).total_seconds()
            return max(whole - (gone - st.waited), 0.0), 0.0, f"{fmt_span(gone)} in", False
        done, owed = st.made(), st.owed()
        for key, n in list(done.items()):       # a launch that built a cache and the one more it was made with ("run 1/2")
            if key not in owed:
                done[(key[0], 1)] += n
        left = sum(max(n - done[key], 0) * self.length(key, own, st) for key, n in owed.items())
        left += self._builds(st, own) if not st.rounds else 0.0
        gate = 0.0
        cur = st.launches[-1] if st.launches else None
        if cur is not None and cur.end is None:
            cur_left = max(self.length(cur.key, own, st) - ((now - cur.start).total_seconds() - cur.waited), 0.0)
            if cur.tail:
                gate += cur_left
            else:
                left += cur_left
        payload = any(not r.anchor for r in st.rows)
        gate_open = False
        started = sum(1 for l in st.launches if l.tail)
        if st.gate is not None:
            # each gate line resolves the plan's next cell: a re-run started, or one deferred (release_by)
            for label in st.gate[started + st.deferred:]:
                if label:
                    gate += st.gate_rest(label) + self.length((label, st.runs_of(label)), own, st)
                else:   # a plan line whose names did not parse: the device's median launch
                    gate += GATE_COOLDOWN_S + self._typical(own) * block_launches(3)
            if st.announced > started + st.deferred_late and st.announced_at is not None:
                # the announced re-run is in its cooldown
                gate -= min((now - st.announced_at).total_seconds(), st.cooled[-1])
        elif st.in_gate:
            # a runner that names no plan: only the re-run it announced is counted
            if st.announced > started + st.deferred_late and st.announced_at is not None:
                gate += max(st.cooled[-1] - (now - st.announced_at).total_seconds(), 0.0) \
                    + self._typical(own) * block_launches(3)
        else:
            # the rounds still run: the re-runs the runner already named (`gate ahead:`), and the
            # cells still to finish their last round may add more
            for label in st.ahead:
                gate += st.gate_rest(label) + self.length((label, st.runs_of(label)), own, st)
            gate_open = payload   # until the plan line (seconds after the last round) names them all
        if st.start is None:
            left += self._lead(st) - self.cut_off(st, own)
        if st.start is None:
            words = ""
        elif st.in_gate:
            n = len(st.gate) if st.gate is not None else st.announced
            words = (f"round {st.rounds}/{st.rounds_total} done, gate re-runs "
                     + (f"{started}/{n} started" if st.gate is not None else f"{started} so far, no plan line")
                     + (f", {st.deferred} deferred (release_by)" if st.deferred else ""))
        else:
            n = len([l for l in st.launches if not l.rerun])
            words = (f"round {st.rounds}/{st.rounds_total} done" if st.rounds
                     else f"{n} launch{'' if n == 1 else 'es'} in")
            if st.ahead:
                words += f", {len(st.ahead)} gate re-run{'s' if len(st.ahead) > 1 else ''} ahead"
        return max(left, 0.0), max(gate, 0.0), words, gate_open

    def _rounds_of(self, st):
        v = self._for_rows(st, "rounds")
        return _median(v[:3]) if v else None

    def _ios_split(self, st, now, whole):
        """An iPhone payload run (bench_matrix_iphone.sh re-runs a flagged cell right after it): its whole length
        on record as its cells (history "rounds", the median) and the gate's re-runs (the rest of it). Once it
        runs, the re-runs it made come off the second, the time of its cells off the first; the gate stays open
        to its last cell."""
        base = min(self._rounds_of(st) or whole, whole)
        gate_all = max(whole - base, 0.0)
        if st.start is None:
            return base, gate_all, "", True
        gone = (now - st.start).total_seconds()
        o = st.ios_open
        spent = st.ios_rerun_s
        if o is not None and not o["anchor"]:
            # the re-run under way: its cooldown began at the gate line (its CELL line less the cooldown)
            began = (o["start"] - datetime.timedelta(seconds=o["cool"])) if o.get("start") else self.clock
            spent += max((now - began).total_seconds() - o.get("waited", 0.0), 0.0) if began else 0.0
        words = f"{fmt_span(gone)} in, {st.ios_cells} cell{'' if st.ios_cells == 1 else 's'}"
        if st.ios_reruns or st.deferred:
            words += (f", {st.ios_reruns} gate re-run{'' if st.ios_reruns == 1 else 's'}"
                      + (f", {st.deferred} deferred (release_by)" if st.deferred else ""))
        return max(base - (gone - st.waited - spent), 0.0), max(gate_all - spent, 0.0), words, True

    def follows_payload(self, st):
        """Whether a payload run of this sitting comes before `st` (the anchor phase is no payload run)."""
        idx = self.stages.index(st) if st in self.stages else len(self.stages)
        return any(p.kind == "matrix" and p.tag != "anchor" and not p.skipped for p in self.stages[:idx])

    def start_length(self, st, own=None):
        """Seconds a run not yet started is taken to need when the job decides whether to start it before
        the device's release_by: its rounds, counted (stage_split: the launches its rows owe, the lead) or,
        when longer, the newest length on record of the file's rounds (history "rounds": the file's last
        run on this device that exited 0, to the end of its last round), and CAP_WAIT_S on an Android run
        that follows a payload run of the sitting; never less than its launches rest. That length is of the rows the file had then: the launches of
        rows it did not have yet are added to it, those of rows it has no more are taken off (history "made"). A run whose
        launches replied less often than they do now is longer by what each of them takes more (_added), and by the launches
        that build a cache first (_builds); one with a passes= in its lines has them in its length. The same goes for a
        file without a run on record: its expected_hours are of one reply a launch. They
        are its pinned rows': a newer release's lines are added too.
        Not the gate's re-runs: on a device with a release_by
        the runner starts one only when it ends by then (BENCH_GATE_DEADLINE), so the run's rounds are
        the part that cannot give way (2026-11-02 S26 b1: rounds 2h11m, then two re-runs to 2h33m). The
        newest, not a median: a cells file grows (the S26's whole set took 3.3 h in September, 8.2 h on
        2026-10-26), and a median of both is neither. A history without rounds lengths (written before
        2026-11-02) gives its newest whole length."""
        cap = CAP_WAIT_S if st.rows is not None and st.kind == "matrix" and self.follows_payload(st) else 0.0
        lengths = self.run_lengths(st, own)
        return (_median(lengths[:3]) if st.again else lengths[0]) + cap + self.send.get(st.key, 0.0)

    def run_lengths(self, st, own=None):
        """[seconds], newest first: what the file's runs on record say its rounds take, each as start_length counts the
        newest; one value (its rounds counted, or its expected time) for a file that has none."""
        own = self.own_lengths() if own is None else own
        counted = self.stage_split(st, datetime.datetime.now(), own)[0] if st.start is None else 0.0
        rounds = self.hist.get("rounds")
        found = list(self._for_rows(st, "rounds" if rounds is not None else "stages"))
        made = [collections.Counter({(k.rsplit("|", 1)[0], int(k.rsplit("|", 1)[1])): n for k, n in had.items()})
                for had in (self.hist.get("made") or {}).get(st.key) or ()]
        passes = (self.hist.get("passes") or {}).get(st.key) or []
        planned = not found and st.rows is not None
        if planned:
            found, made, passes = [st.expected], [st.owed(beside=False)], [1]
        for i, took in enumerate(found if st.rows else ()):
            if took:
                had = made[i] if i < len(made) else None
                once = passes[i:i + 1] == [1]
                if once:        # each launch it had takes more now
                    took += sum(n * self._lacks(f"{key[0]}|{key[1]}", key, st) for key, n in (had or st.owed()).items())
                found[i] = took + (self.changed_rows(st, took, had, own, planned) if had else 0.0) + self._builds(st, own, None if once else had)
        return [max(counted, s or 0.0, self.rests(st, st.owed())) for s in found or [None]]

    def changed_rows(self, st, took, had, own, planned=False):
        """Seconds the run of `st` takes more than `took`, which were the launches `had` (Stage.owed): each launch it owes
        now and did not make then, less each it made and owes no more. One that was never measured is taken at the pace
        of the others, their time by their rests: a model that needs long for its answer does so in the new line too. The
        launches of a newer release come off as long as they were, and are added as length() and cut_off() have them."""
        # The native lists' expected_hours are reckoned from the payload alone (native_hours_case). Only a measured
        # run includes the anchor block in the time whose share a new line gets.
        pace = {k: n for k, n in had.items() if not st.anchor_runs(k[0])} if planned and st.tag.startswith("native-") else had
        rests = self.rests(st, pace)
        owed, more = st.owed(), 0.0
        for label, runs in owed.keys() | had.keys():
            one = self.length((label, runs), own, st)
            pinned = label.split(" beside=")[0]
            if rests and all(self._known((x, n), own) is None for x in (label, pinned) for n in (runs, 1)):
                one = max(one, (self.rest(label, st) + self.between(label, st)) * took / rests)
            was = one if pinned == label else self._known((label, 1), own, st) or one     # with all its replies, as `took` is by now
            more += owed[label, runs] * one - had[label, runs] * was
        return more - self.cut_off(st, own)

    def beside_growth(self, st):
        """How many times as long the run of `st` takes with the lines of a newer release as without them."""
        if not any(r.beside for r in st.rows or ()):
            return 1.0
        own = self.own_lengths()
        return max(self.run_lengths(st, own)[0] / self.run_lengths(st.with_rows([r for r in st.rows if not r.beside]), own)[0], 1.0)

    def estimate(self, now):
        """(expected release datetime, basis) at `now`. With a deadline (release_by), a run not yet started
        counts its start_length, the length the job tests it by, and one that would end past the deadline from the time
        the runs before it are taken to end is left out: the job does not start it (dashboard_job.attempt), and the basis
        names it. A retake's profile pair goes with its matrix run, and no run goes without the anchor phase."""
        own = self.own_lengths()
        total, parts, open_gates, cut, bounded, late = 0.0, [], [], [], False, set()
        open_ios, bounded_ios = [], False
        gd = self.gate_deadline
        for st in self.stages:
            if st.skipped or st.end is not None:
                continue
            if late & {st.cells, self.stages[0].cells}:
                cut.append(st.tag)
                continue
            rounds, gate, words, gate_open = self.stage_split(st, now, own)
            if self.deadline is not None and st.start is None:
                rounds, gate = self.start_length(st, own), 0.0
                need = rounds + (0.0 if st.kind == "profile" else sum(
                    self.start_length(p, own) for p in self.stages
                    if p.kind == "profile" and p.cells == st.cells and p.start is None and not p.skipped))
                if st.kind != "profile" and now + datetime.timedelta(seconds=total + need) > self.deadline:
                    cut.append(st.tag)
                    late.add(st.cells)
                    continue
            if gd is not None and (st.rows is not None or st.ios) and gate > 0:
                # the runner starts a re-run only when it ends by the gate deadline: none is counted past it
                room = max((gd - now).total_seconds() - total - rounds, 0.0)
                if gate > room:
                    gate = room
                    if st.ios:
                        bounded_ios = True
                    else:
                        bounded = True
            left = rounds + gate
            total += left
            if gate_open:
                (open_ios if st.ios else open_gates).append(st.tag)
            # an iPhone run counts its re-runs as its record has them (_ios_split), bounded above: say how much
            rr = f", re-runs ~{fmt_span(gate)} of it as on record" if st.ios and gate >= 60 else ""
            if st.start is not None:
                parts.append(f"{st.tag}: {words + ', ' if words else ''}~{fmt_span(left)} left{rr}")
            else:
                parts.append(f"{st.tag} ~{fmt_span(left)}{rr}")
        tail = (f"; release_by {self.deadline:%H:%M}: {', '.join(cut)} not started, left for a later firing"
                if cut else "")
        if not parts:
            return now, "nothing left to run" + tail
        basis = parts[0] + ("; then " + ", ".join(parts[1:]) if len(parts) > 1 else "")
        if open_gates:
            basis += (f" (+ any re-run the gate adds for a cell of {', '.join(open_gates)} still to finish "
                      f"its last round: {GATE_COOLDOWN_S // 60} min + a block of the cell's runs each"
                      + (f", only one that ends by {gd:%H:%M}" if gd is not None else "") + ")")
        if open_ios:
            basis += (f" (+ any re-run the gate adds for a cell of {', '.join(open_ios)}: "
                      f"{IOS_GATE_COOLDOWN_S // 60} min, {IOS_SERIOUS_S // 60} after a serious capture, + the cell's "
                      "runs again each"
                      + (f", only one that ends with the cells after it by {gd:%H:%M}" if gd is not None else "") + ")")
        if bounded:
            basis += (f" (the gate re-runs a cell only when the re-run ends by {gd:%H:%M}: a later one is deferred, "
                      "its cell left for a later sitting this week)")
        if bounded_ios:
            basis += (f" (the gate re-runs a cell only when the re-run and the cells after it end by {gd:%H:%M}: a "
                      "later one is deferred, its cell left for a later sitting this week)")
        return now + datetime.timedelta(seconds=total), basis + tail


# ---------------------------------------------------------------- history and the plan

def history(log_dir, key, before=None, n=HISTORY_LOGS, want=None, deep=HISTORY_DEEP):
    """Lengths from the device's newest job logs (logs/dashboard-job/<date>-<key>.log, at most n,
    dated before `before` when given) -> {"launches": {"<label>|<runs>": [s, ...]},
    "stages": {"<kind>|<cells>": [s, ...]}, "leads": {...}, "rounds": {"<kind>|<cells>": [s, ...]}},
    newest first ("rounds": a run to the end of its last round, its gate re-runs left out; "made": the
    launches of that run, {"<kind>|<cells>": [{"<label>|<runs>": n}, ...]}, beside each of them; "replies" and "passes": how
    often a launch replied, beside each of "launches" and of "stages": 1 where its line does not say, 0 for a run whose log
    has no launch; "rests": the rest at the end of each of "launches", which ends where the next one starts, None when the list
    of that run no longer says it; "cells": how many rows an iPhone run had, beside each of its "stages"), each without the
    time the phone waited for this host (HOST_WAIT). Only runs
    that exited 0 count ("stopped", {"<kind>|<cells>": n}: how often the clock has stopped the file's run, exit 124, since
    the newest of them; "limit": the seconds the newest of those runs was given, "ended": the day of its log; "stopped_alone": how
    many of those runs launched no line of a newer release); a launch whose end is the gate's start does not. `want`: the runs ("<kind>|<cells>")
    the caller plans; one the n newest logs have no length of is looked for in older logs, up to `deep`
    logs in all, so a part that ran last more than n logs ago still starts by its measured length
    (only its own lengths are taken there: a launch length stays the newest logs')."""
    out = {"launches": collections.defaultdict(list), "stages": collections.defaultdict(list),
           "leads": collections.defaultdict(list), "rounds": collections.defaultdict(list),
           "made": collections.defaultdict(list), "stopped": collections.Counter(),
           "stopped_alone": collections.Counter(), "limit": {}, "ended": {},
           "replies": collections.defaultdict(list),
           "passes": collections.defaultdict(list), "rests": collections.defaultdict(list), "cells": collections.defaultdict(list)}
    paths = sorted(glob.glob(os.path.join(log_dir, f"*-{key}.log")), reverse=True)
    if before:
        paths = [p for p in paths if os.path.basename(p)[:10] < before]
    missing = None
    for i, path in enumerate(paths[:max(n, deep if want else n)]):
        if i >= n:
            missing = {k for k in want if k not in out["rounds"]} if missing is None else \
                {k for k in missing if k not in out["rounds"]}
            if not missing:
                break
        s = Sitting()
        try:
            with open(path, errors="replace") as fh:
                for ln in fh:
                    s.feed(ln)
        except OSError:
            continue
        for st in reversed(s.stages):     # newest first within the file too
            if st.rc == 124 and st.key not in out["rounds"] and (missing is None or st.key in missing):
                out["stopped"][st.key] += 1
                out["limit"].setdefault(st.key, st.limit)
                out["ended"].setdefault(st.key, os.path.basename(path)[:10])
                out["stopped_alone"][st.key] += not any(" beside=" in l.label for l in st.launches)
            if st.end is None or st.rc != 0 or st.start is None:
                continue
            if missing is not None and st.key not in missing:
                continue
            worked = max((st.end - st.start).total_seconds() - st.waited, 0.0)
            out["stages"][st.key].append(worked)
            out["passes"][st.key].append(max((x.passes for x in st.launches), default=0))
            if st.ios:
                # an iPhone run: its cells without the gate's re-runs of its payload rows (each re-run follows
                # its cell at once, bench_matrix_iphone.sh), which BENCH_GATE_DEADLINE bounds
                out["rounds"][st.key].append(max(worked - st.ios_rerun_s, 0.0))
                out["cells"][st.key].append(st.ios_cells)
                continue
            # to the end of the last round: the first re-run after it began GATE_COOLDOWN_S before its launch
            tail = next((l for l in st.launches if l.tail), None)
            rounds_end = min(tail.start - datetime.timedelta(seconds=(st.cooled or [GATE_COOLDOWN_S])[0]), st.end) if tail else st.end
            out["rounds"][st.key].append(max((rounds_end - st.start).total_seconds() - (st.waited - st.gate_waited), 0.0))
            out["made"][st.key].append({f"{label}|{runs}": n for (label, runs), n in st.made().items()})
            if missing is not None:
                continue    # an older log: the run's own lengths only, the launches' stay the newest logs'
            if st.launches:
                out["leads"][st.key].append(max((st.launches[0].start - st.start).total_seconds() - st.lead_waited, 0.0))
            for l, then in reversed([*zip(st.launches, [*st.launches[1:], None])]):
                if l.label and l.end is not None and not l.before_gate:
                    out["launches"][f"{l.label}|{l.runs}"].append(l.seconds())
                    out["replies"][f"{l.label}|{l.runs}"].append(l.passes)
                    out["rests"][f"{l.label}|{l.runs}"].append(None if then is None or then.rerun else st.rests.get(then.label))
    return {k: dict(v) for k, v in out.items()}


def launch_row(platform, runtime, model_id, task, opts):
    """The Row of a cells row; a beside=<tag> row's label is its pinned row's with the tag (BESIDE)."""
    backend, engine = opts.get("backend"), runtime
    if platform == "android" and {"ynnpack", "drafter", "native-prompt"} & opts.keys():
        runtime, backend = arm_of(platform, runtime, opts), None
        if opts.get("native-prompt") == "text":
            runtime += "-prompt-text"
    # two processes a run: android/bench/run_cell.py llama_bench_two_launch
    processes = 2 if runtime == "llama.cpp" and task.startswith("native-benchmark-") else 1
    label = launch_label(runtime, backend, model_id, task, opts.get("file"), opts.get("beside"))
    return Row(label, int(opts.get("runs", "3")), opts.get("anchor") == "1", int(opts.get("cooldown", REST_S)) * processes,
               beside_guard.build_of({"runtime": engine, "opts": opts}))


def stage_rows(cells_path, platform_token, key, out=(), phone=None):
    """[Row] of an Android cells file as the runner runs it on device `key`:
    its android rows minus exclude= / manual=1 rows and the rows exclude-on= names for the device. `out`: the builds of a
    newer release that the run leaves out (beside_guard), by the names they have on `phone` (ro.product.model): it may run
    another file of the release than the list says (android/bench/phone_settings.py)."""
    rows, cells = [], load_cells(cells_path)
    if phone:
        folder = os.path.join(ROOT, "android", "bench")
        if folder not in sys.path:
            sys.path.append(folder)
        import phone_settings
        cells = phone_settings.on_phone(cells, phone)
    for c in cells:
        if c["platform"] != platform_token or c["exclude"] or (key and key in c["exclude_on"]) or beside_guard.build_of(c) in out:
            continue
        rows.append(launch_row(platform_token, c["runtime"], c["model_id"], c["task"], c["opts"]))
    return rows


def releases_beside(cells_path, key):
    """The newer releases an Android cells file has lines of beside the pinned one (beside=) that phone `key` runs."""
    try:
        return {c["opts"]["beside"] for c in load_cells(cells_path)
                if "beside" in c["opts"] and c["platform"] == "android" and not c["exclude"] and key not in c["exclude_on"]}
    except (OSError, ValueError, KeyError):
        return set()


RELEASE_NOTE = re.compile(r"# beside twins \((\d{4}-\d\d-\d\d)\): each line with beside=(\S+) runs ")


def release_days(cells_path):
    """{newer release: the day (date) its lines came into a cells file}, from the note above them (version_trigger.py queue_twins)."""
    try:
        with open(cells_path, encoding="utf-8") as fh:
            notes = [m for m in map(RELEASE_NOTE.match, fh) if m]
    except OSError:
        return {}
    days = {}
    for m in sorted(notes, key=lambda m: m[1], reverse=True):
        try:
            days[m[2]] = datetime.date.fromisoformat(m[1])
        except ValueError:      # a day that does not exist, typed by hand: as if the note were not there
            continue
    return days


def _log_rows(cells_path):
    """Android rows and rests of the list named by a log. The list may have gone away."""
    try:
        cells = [c for c in load_cells(os.path.join(ROOT, cells_path)) if c["platform"] == "android"]
        rows = [launch_row("android", c["runtime"], c["model_id"], c["task"], c["opts"]) for c in cells]
        return rows, {r.label: int(c["opts"].get("cooldown", REST_S)) for r, c in zip(rows, cells)}
    except (OSError, ValueError, KeyError):
        return [], {}


def cache_form(arm, model_file, engine_sum, context):
    """The name of the cache a LiteRT-LM launch builds, as android/bench/run_cell.py names its marker: another file, another build
    of the engine or another context has one of its own."""
    return "|".join((arm, model_file, engine_sum, str(context)))


LIKE_IT = 3         # rows on record that are like one that was never measured, before they speak for it (Sitting._typical)
# a line of a phone's logs (its firings' and its evening step's) after which a model file, or the marker of a cache of it, is new or gone
FILE_GONE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (?:android prune: deleted \S*/(?:models|markers)/(\S+) |\S+: sent (\S+) \()")


def files_gone(log_dir, key, n=2 * HISTORY_LOGS):
    """[(local time, name)] of the model files, and of the markers of their caches (named <file>.<...>), that phone `key` lost or was
    sent anew, by its `n` newest logs: what was built from such a file before is not there any more."""
    out = []
    for path in sorted(glob.glob(os.path.join(log_dir, f"*-{key}.log")) + glob.glob(os.path.join(log_dir, f"*-{key}-evening.log")), reverse=True)[:n]:
        try:
            with open(path, errors="replace") as fh:
                out += [(m[1], m[2] or m[3]) for m in map(FILE_GONE.match, fh) if m]
        except OSError:
            continue
    return out


def built_forms(rows, device, gone=()):
    """The caches that launches on record have built on `device` (cache_form) and that are still there, from the summary's `rows`;
    None when no record of the device has one: the logs' word counts then. `gone`: files_gone. Not a newer release's lines: their
    caches lie in that build's own folder and go after each run, so the pin's own are new once it moves there. Not a forced count
    or an endurance run: their markers name no build and no context (run_cell.py)."""
    last = {}
    for r in rows:
        if (r.get("device") == device and str(r.get("runtime")).startswith("litert-lm-")
                and r.get("model_file") and r.get("engine_artifact") and r.get("context_tokens")
                and "__beside" not in (r.get("source") or "") and not (r.get("task") or "").startswith(("native-", "endurance-"))):
            form = r["model_file"], cache_form(r["runtime"], r["model_file"], r["engine_artifact"], r["context_tokens"])
            last[form] = max(last.get(form, ""), r.get("timestamp") or "")
    if not last:
        return None
    lost = {f: max((at for at, name in gone if name == f or name.startswith(f + ".")), default="") for f, _ in last}
    return sorted(form for (f, form), at in last.items() if not lost[f] or _local(at) > lost[f])


def _local(stamp):
    """A record's time (UTC) as the logs write theirs; "" for none."""
    try:
        return f"{datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone():%Y-%m-%d %H:%M:%S}"
    except ValueError:
        return ""


def phone_replies(cells_path, key):
    """What android/bench/run_cell.py does with the text rows of a cells file on the phone `key`, and with its warm native rows on the
    CPU when these rest between their two iterations (BENCH_WARM_REST), asked of it, so that a changed
    number of replies or a changed rest is planned as it runs -> ({launch label: Replies}, {(a cache an engine builds in its first
    launch, its cache_form or None): {label of a row that uses it: whether its launches built it before their logs said how often
    they reply; None for a newer release's and for the warm native rows, whose caches go after each run}})."""
    folder = os.path.join(ROOT, "android", "bench")
    if folder not in sys.path:
        sys.path.append(folder)
    import run_cell
    replies, caches, pins = {}, {}, run_cell.load_pins()
    rows = [c for c in load_cells(cells_path) if c["platform"] == "android" and not c["exclude"] and not (key and key in c["exclude_on"])]
    rest = [int(c["opts"].get("cooldown", REST_S)) for c in rows if not c["anchor"]] or [REST_S]
    for c in rows:
        runtime, opts = c["runtime"], c["opts"]
        own, n = int(opts.get("cooldown", REST_S)), sum(not x["anchor"] for x in rows[:rows.index(c)])
        rested = run_cell.warm_rest(runtime, opts.get("regime"), opts.get("backend"))
        if not (rested or run_cell.counts_second_pass(runtime, c["task"])):
            continue
        label = launch_row("android", runtime, c["model_id"], c["task"], opts)[0]
        backend, build, context = (opts.get(k) for k in ("backend", "engine-build", "context-tokens"))
        # a LiteRT-LM row that names its context has always replied twice, without a rest
        then = 2 if run_cell.context_prompt(runtime, c["task"], context) else 1
        now = run_cell.WARM_ITERATIONS if rested else 1 if run_cell.first_pass_only(c, rows) else run_cell.PASSES
        row = Replies((rest[(n + 1) % len(rest)], own, REST_S), rested or run_cell.second_pass_rest(runtime, backend, build), now, then)
        other = replies.get(label, row)     # two files of one model: the longer of the two
        replies[label] = Replies(other.before, max(row.between, other.between), max(now, other.now), min(then, other.then))
        if rested:      # the first launch of a file on the CPU writes the cache that its other CPU rows read (run_cell.py makes one more)
            caches.setdefault((runtime, backend, "warm", opts.get("file") or c["model_id"], build, context, None), {})[label] = None
        elif runtime == "litert-lm" or build and backend == "gpu":
            there = then > 1 or runtime != "litert-lm" or backend == "npu"      # else the cache goes by the context it now names
            if "beside" in opts:
                there = None        # its caches go after each run (dashboard_job.drop_beside_caches)
            form, npu = None, backend == "npu"
            context = context or (str(run_cell.SHORT_CHAT_CONTEXT) if c["task"] == "short-chat" and not npu else None)
            engine = pins.get(runtime, {}).get(build or pins.get("android_pins", {}).get(runtime), {}).get("litert_lm_advanced_main_sha256")
            if engine and context and opts.get("file") and not npu:
                form = cache_form(arm_of("android", runtime, opts), f"{c['model_id']}/{os.path.basename(opts['file'])}".replace("/", "_"), engine, context)
            caches.setdefault((runtime, backend, opts.get("ynnpack"), opts.get("file") or c["model_id"], build, context, form), {})[label] = there
    return replies, caches


def _rows(cells_path, platform_token, key):
    try:
        return len(stage_rows(cells_path, platform_token, key))
    except (OSError, ValueError, KeyError):
        return 0


def _launches(cells_path, platform_token, key):
    try:
        return sum(r.runs for r in stage_rows(cells_path, platform_token, key))
    except (OSError, ValueError, KeyError):
        return 0


def plan_stages(runs, dev, key, lengths, root=ROOT, platform_token="android", budget_s=None, out=lambda cells: ()):
    """The Stage list for runs = [(kind, cells, tag)] (dashboard_job.sitting_runs). An Android run is
    counted by launches (its cells rows). Any other is counted whole: its median length in the logs;
    else, in the weekly set (budget_s = the device's expected_hours), an even share of what the runs
    counted otherwise leave of it; else its rows' runs at DEFAULT_LAUNCH_S each. A retake's profile
    pair: the median of the pairs on record, else PROFILE_S. `out`: a cells file -> the builds of a newer release its run
    leaves out from its first launch on, which cost nothing."""
    stages = []
    for kind, cells, tag in runs:
        rows = None
        if platform_token == "android" and kind == "matrix":
            try:
                rows = stage_rows(os.path.join(root, cells), "android", key, out(cells), dev.get("identifier"))
            except (OSError, ValueError, KeyError):
                rows = None
        st = Stage(kind, cells, tag, rows=rows)
        if rows is not None:
            st.replies, st.caches = phone_replies(os.path.join(root, cells), key)
            st.rests = {launch_row("android", c["runtime"], c["model_id"], c["task"], c["opts"])[0]: int(c["opts"].get("cooldown", 0))
                        for c in load_cells(os.path.join(root, cells)) if c["platform"] == "android"}
            # until a log has a length of this run, the release_by test takes its entry's expected_hours
            # (schedule.json extra_cells, split): DEFAULT_LAUNCH_S a launch is short for a list's long runs. The hours are the
            # pinned rows'; what a newer release's lines add is counted (Sitting.run_lengths), never written there
            hours = next((e.get("expected_hours") for e in (*(dev.get("extra_cells") or ()), *(dev.get("split") or ()))
                          if e.get("cells") == cells), None)
            st.expected = float(hours) * 3600 if hours else None
        st.ios = platform_token == "ios" and kind == "matrix"
        part = next((p for p in dev.get("parts") or () if p["cells"] == cells and p.get("expected_hours")), None) if st.ios else None
        if part:
            st.listed, st.hours = _rows(os.path.join(root, cells), platform_token, key), float(part["expected_hours"]) * 3600
        stages.append(st)
    profiles = [x for k, v in lengths["stages"].items() if k.startswith("profile|") for x in v[:HISTORY_KEEP]]
    whole = [s for s in stages if s.rows is None]
    for s in whole:
        if s.tag == "rerun" and s.kind == "matrix":
            # the rows left open earlier this week (dashboard_job.write_rerun_cells: a new file each
            # time, never on record): RERUN_ROW_S each, the session anchor row among them
            s.expected = max(_rows(os.path.join(root, s.cells), platform_token, key) * RERUN_ROW_S, MIN_SHARE_S)
        elif s.kind == "profile":
            s.expected = _median(lengths["stages"].get(s.key, [])[:3]) or _median(profiles) or PROFILE_S
        else:
            s.expected = _median(lengths["stages"].get(s.key, [])[:3])
    unknown = [s for s in whole if s.expected is None]
    if unknown and budget_s:
        # the runs counted by launch and the runs with a length on record take their part first
        counted = Sitting(stages, lengths)
        spent = sum(counted.stage_left(s, datetime.datetime.now(), {})[0] for s in stages if s.rows is not None)
        spent += sum(s.expected for s in whole if s.expected is not None)
        for s in unknown:
            s.expected = max((budget_s - spent) / len(unknown), MIN_SHARE_S)
    for s in unknown:
        if s.expected is None:
            s.expected = max(_launches(os.path.join(root, s.cells), platform_token, key) * DEFAULT_LAUNCH_S,
                             MIN_SHARE_S)
    return stages


def night_holds(needs, room):
    """How many of the runs a phone's firing makes in their order, one session each, end within `room` seconds of its
    start (None: no end): `needs` = the seconds of each with its anchor phase, GATE_RESERVE_S on top of each. It stops
    at the first that does not fit; fill() passes over it, as the job does."""
    t = 0.0
    for n, need in enumerate(needs):
        t += need + GATE_RESERVE_S
        if room is not None and t > room:
            return n
    return len(needs)


def fill(runs, rooms):
    """The turns a phone's runs get, as the job gives them (dashboard_job.night_plan, day_plan). `runs`: [(seconds as the first
    run of a sitting, seconds behind another run of it, whether it is a sitting of its own)] in the order the job takes them.
    `rooms`: the seconds of each night and of each day's hours, the next one first (None: no end). A run goes while it ends in
    its room. One that would not is passed over for those behind it, and is asked first again in the next room.
    -> ([[the runs' numbers] of each room], [the numbers left])."""
    left, out = list(range(len(runs))), []
    for room in rooms:
        t, took = 0.0, []
        for n in left:
            first, behind, apart = runs[n]
            end = t + (behind if took and not apart and not runs[took[-1]][2] else first)
            if room is None or end <= room:
                t = end
                took.append(n)
        left = [n for n in left if n not in took]
        out.append(took)
    return out, left


# What the lines of a newer release leave of a phone's week (PhoneWeek.left_out): these seconds of every night and of every
# day's hours stay free, and a list that has not run yet as it runs now counts so many times as long.
WEEK_FREE_S = 600
NOT_RUN_YET = 1.5


def ran_so(lengths, run):
    """Whether the newest run on record of the list `run` made its launches (a newer release's aside) as they are made now, each
    with all its replies."""
    had, passes = (((lengths.get(what) or {}).get(run.key) or [None])[0] for what in ("made", "passes"))
    owed = run.owed(beside=False)
    now = max((row.now for label, _ in owed for row in [run.replies_of(label)] if row), default=1)
    return bool(had) and (passes or 0) >= now and all(had.get(f"{label}|{runs}", 0) >= n for (label, runs), n in owed.items())


class PhoneWeek:
    """A phone's weekly runs, one session each in the firing's order, by the lengths of its job logs: whether a night
    holds a run and how many nights they all take, with rows added to them too (scripts/version_trigger.py). `lengths` may
    have the phone's hours by day of a week (dashboard_job.week_hours) as "by_day"."""

    def __init__(self, schedule, key, lengths, root=ROOT):
        dev, self.lengths = schedule["devices"][key], lengths
        self.anchor, *self.runs = plan_stages(_replay_runs(schedule, dev, True, ()), dev, key, lengths, root=root)
        # the groups of a week's order (dashboard_job.week_order): the storage halves, the every_week lists, the others
        halves, weekly = ({e["cells"] for e in dev.get(k) or () if k == "split" or e.get("every_week")} for k in ("split", "extra_cells"))
        self.groups = [0 if r.cells in halves else 1 if r.cells in weekly else 2 for r in self.runs]
        slots = schedule.get("slots") or []
        first = min([s["at"] for s in slots if s.get("only") == key] or [s["at"] for s in slots if not s.get("only")]
                    or [None], key=str)
        self.room, self.by_day = None, lengths.get("by_day") or ()
        if first and dev.get("release_by"):
            a, b = (datetime.timedelta(hours=int(x[:2]), minutes=int(x[3:])) for x in (first, dev["release_by"]))
            self.room = (b - a).total_seconds() % 86400

    def need(self, run, rows=()):
        """Seconds of a run (one of self.runs) with its anchor phase, `rows` (stage_rows' form) beside its own."""
        run = run.with_rows([*run.rows, *rows])
        s = Sitting([self.anchor, run], self.lengths)
        return s.start_length(self.anchor) + s.start_length(run)

    def rooms(self, kept_back):
        """[(night, seconds)] of a week in their order: the nights 1 to 7, Monday's first, each before the hours by day of its
        date. Hours the schedule keeps back ("only": "behind") are among them with `kept_back` alone."""
        return [room for day in range(7) for room in (
            (day + 1, self.room), *((day + 1, seconds) for d, seconds, behind in self.by_day if d == day and (kept_back or not behind)))]

    def _runs(self, needs):
        """The runs in the form fill() takes."""
        anchor = Sitting([self.anchor], self.lengths).start_length(self.anchor)
        return [(n + GATE_RESERVE_S, n - anchor + CAP_WAIT_S + GATE_RESERVE_S, False) for n in needs]

    def _week(self, runs, free=0.0, reserve=True):
        """A week of these runs: (its rooms, what each takes, the runs without a turn: fill). `free`: seconds left free in every
        room. The hours kept back are taken in a week that is short without them, but not without `reserve`."""
        for kept_back in (False, True) if reserve else (False,):
            rooms = self.rooms(kept_back)
            took, over = fill(runs, [None if seconds is None else seconds - free for _, seconds in rooms])
            if not over:
                break
        return rooms, took, over

    def ran_so(self, run):
        return ran_so(self.lengths, run)

    def left_out(self, needs, first=()):
        """The tags of the lists that a week has no turn for, [] when each has one, counted for the lines of a newer release:
        with WEEK_FREE_S free in every room, each list that has not run in its present form NOT_RUN_YET times as long, and the
        hours kept back left for what a night did not get to. `needs`: need() of each of self.runs; `first`: the numbers of the runs that go before the others."""
        anchor = Sitting([self.anchor], self.lengths).start_length(self.anchor)
        needs = [n if self.ran_so(run) else anchor + NOT_RUN_YET * (n - anchor) for run, n in zip(self.runs, needs)]
        order = [*first, *(i for i in range(len(needs)) if i not in first)]
        runs = self._runs(needs)
        return [self.runs[order[n]].tag for n in self._week([runs[i] for i in order], WEEK_FREE_S, reserve=False)[2]]

    def turns(self, needs, order=None):
        """{number of a run: the night of the week it comes in, or whose day it comes in}, as the job makes them (fill). `needs`:
        need() of each of self.runs; `order`: their numbers in the order of the week, else the schedule's. 8 and more: this week
        has no time for it. A run that is too long for every night and every day comes after all others, on a night of its own."""
        runs, left, out, week = self._runs(needs), list(range(len(needs)) if order is None else order), {}, 0
        while left:
            rooms, took, over = self._week([runs[i] for i in left])
            out.update({left[n]: 7 * week + night for (night, _), some in zip(rooms, took) for n in some})
            if len(over) == len(left):
                out.update({i: 7 * week + n for n, i in enumerate(left, 1)})
                break
            left, week = [left[n] for n in over], week + 1
        return out

    def nights(self, needs):
        """The nights the week's runs (`needs`: need() of each of self.runs) take as the job makes them (turns); its hours by day
        are none of them. The first week goes in the schedule's order, the next begin inside each group with what the one
        before had no time for: the most nights of the second and the third week."""
        order, most = list(range(len(needs))), 0
        for week in range(3):
            at = self.turns(needs, order)
            most = max([most, *at.values()]) if week else 0
            order.sort(key=lambda i: (self.groups[i], i if self.groups[i] == 1 else 0, at[i] <= 7))
        return most


# ---------------------------------------------------------------- the hold file

def note_hold(path, pid, fields):
    """Write the estimate's `fields` into the hold at `path` while it names `pid` -> True when written
    (phone_line.update_hold: into the file that was read, its own keys first; a hold that is gone, is not
    a JSON object or names another pid is left as it is)."""
    return phone_line.update_hold(path, pid, fields, drop=FIELDS)


class HoldNote:
    """The live side: read the job log from `offset` as it grows and keep the estimate in the hold.
    `warn` takes one line for the job log (dashboard_job.log); nothing here raises into the sitting."""

    def __init__(self, hold_path, pid, sitting, log_path, offset, warn=print, then=None):
        self.path, self.pid, self.sitting = hold_path, pid, sitting
        self.log_path, self.offset, self.warn = log_path, offset, warn
        self.then = then              # a words tail: what follows this hold (a retake sitting's weekly set)
        self.partial = b""            # a line the runner has not finished writing
        self.last = None              # (time written, expected release, events seen)
        self.off = False

    def _read(self, now):
        """Feed the log's complete new lines (bytes from `offset`: a read can end inside a line, or
        inside a character)."""
        self.sitting.observe(now)
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read()
        except OSError:
            return
        self.offset += len(chunk)
        lines = (self.partial + chunk).split(b"\n")
        self.partial = lines.pop()
        for ln in lines:
            self.sitting.feed(ln.decode("utf-8", errors="replace"))

    def update(self, now=None, force=False):
        """Read the new log lines and rewrite the hold when the sitting moved (a run, a round, the
        gate), the time moved WRITE_MOVED_S, or WRITE_EVERY_S passed -> the (release, basis) written,
        or None."""
        if self.off:
            return None
        try:
            now = now or datetime.datetime.now()
            self._read(now)
            eta, basis = self.sitting.estimate(now)
            if self.then:
                basis += f"; {self.then}"
            last = self.last
            due = (force or last is None or self.sitting.events != last[2]
                   or abs((eta - last[1]).total_seconds()) >= WRITE_MOVED_S
                   or (now - last[0]).total_seconds() >= WRITE_EVERY_S)
            if not due:
                return None
            fields = {"expected_release": eta.strftime(RELEASE_FMT), "release_basis": basis,
                      "release_updated": now.strftime("%Y-%m-%d %H:%M:%S")}
            if not note_hold(self.path, self.pid, fields):
                self.warn(f"WARN hold release estimate not written: {self.path} is gone or not this "
                          f"pid's ({self.pid}); no more estimates this sitting")
                self.off = True
                return None
            self.last = (now, eta, self.sitting.events)
            self.warn(f"hold release estimate: {fields['expected_release']} ({basis})")
            return eta, basis
        except Exception as e:  # noqa: BLE001 — the estimate never stops a sitting
            self.warn(f"WARN hold release estimate off for this sitting: {type(e).__name__}: {e}")
            self.off = True
            return None

    def stop(self):
        """No write after this (the job calls it before it releases the hold)."""
        self.off = True


# ---------------------------------------------------------------- command line

# schedule.json platform -> cells-file platform token (dashboard_job.PLATFORM_TOKEN)
REPLAY_TOKEN = {"mac": "mac", "iphone": "ios", "android": "android"}


def _schedule(path):
    with open(path) as fh:
        return json.load(fh)


def _replay_runs(schedule, dev, halves, skip):
    runs = [("matrix", schedule["anchors"], "anchor")]
    files = [(h["cells"], re.sub(r"^.*-android-|\.cells$", "", os.path.basename(h["cells"])))
             for h in dev.get("split", [])] if halves else [(schedule["cells"], "set")]
    for e in dev.get("extra_cells", []):
        files.append((e["cells"], e.get("tag") or re.sub(r"^.*-android-|\.cells$", "", os.path.basename(e["cells"]))))
    runs += [("matrix", f, t) for f, t in files if f not in skip]
    return runs


def replay(log_path, key, schedule, lengths, halves=False, skip=(), cells_root=ROOT, deadline=None):
    """Feed a sitting's job log line by line -> [(time, the line that moved it, release, basis)], and
    the time its hold was released (None if the log never says). `deadline`: the sitting's release_by
    (a datetime), as the job hands it to the estimate."""
    dev = schedule["devices"][key]
    sitting = None
    rows = []
    with open(log_path, errors="replace") as fh:
        lines = fh.readlines()
    for ln in lines:
        m = JOB_LINE.match(ln.rstrip("\n"))
        if sitting is None:
            if m and m.group(2).startswith("hold taken"):
                stages = plan_stages(_replay_runs(schedule, dev, halves, skip), dev, key, lengths, root=cells_root,
                                     platform_token=REPLAY_TOKEN.get(dev.get("platform"), dev.get("platform")),
                                     budget_s=float(dev.get("expected_hours") or 0) * 3600 or None)
                sitting = Sitting(stages, lengths, deadline=deadline)
                sitting.feed(ln)
                eta, basis = sitting.estimate(sitting.clock)
                rows.append((sitting.clock, "hold taken", eta, basis))
            continue
        if sitting.feed(ln):
            if sitting.released:
                break
            eta, basis = sitting.estimate(sitting.clock)
            rows.append((sitting.clock, ln.strip()[:90], eta, basis))
    return rows, (sitting.released if sitting else None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("history", help="the lengths the estimate reads from the device's job logs")
    h.add_argument("key")
    h.add_argument("--before", help="only logs dated before YYYY-MM-DD")
    h.add_argument("--log-dir", default=os.path.join(ROOT, "logs", "dashboard-job"))
    h.add_argument("--json", action="store_true")
    r = sub.add_parser("replay", help="the estimate after each line of a sitting's log that moves it")
    r.add_argument("log")
    r.add_argument("key")
    r.add_argument("--schedule", default=os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"))
    r.add_argument("--before", help="history from logs dated before YYYY-MM-DD (default: the log's date)")
    r.add_argument("--log-dir", default=os.path.join(ROOT, "logs", "dashboard-job"))
    r.add_argument("--history", help="a history JSON (`history --json`) instead of the logs")
    r.add_argument("--halves", action="store_true", help="the sitting ran the storage halves")
    r.add_argument("--skip", action="append", default=[], help="a cells file the sitting skipped")
    r.add_argument("--cells-dir", default=ROOT, help="where the cells files' paths resolve")
    r.add_argument("--deadline", help="the sitting's release_by, YYYY-MM-DD HH:MM")
    args = ap.parse_args(argv)
    if args.cmd == "history":
        lengths = history(args.log_dir, args.key, before=args.before)
        if args.json:
            print(json.dumps(lengths, indent=1, sort_keys=True))
        else:
            for kind in ("stages", "rounds", "leads", "launches"):
                for k, v in sorted(lengths[kind].items()):
                    print(f"{kind:8} {k}: median {fmt_span(_median(v[:HISTORY_KEEP]))} of {len(v)}")
        return 0
    before = args.before or os.path.basename(args.log)[:10]
    if args.history:
        with open(args.history) as fh:
            lengths = json.load(fh)
    else:
        lengths = history(args.log_dir, args.key, before=before)
    rows, released = replay(args.log, args.key, _schedule(args.schedule), lengths, halves=args.halves,
                            skip=args.skip, cells_root=args.cells_dir,
                            deadline=datetime.datetime.strptime(args.deadline, RELEASE_FMT) if args.deadline else None)
    for t, what, eta, basis in rows:
        off = f"{(eta - released).total_seconds() / 60:+.0f} min" if released else "?"
        print(f"{t:%H:%M:%S}  release {eta:%H:%M} ({off})  {what}\n          {basis}")
    print(f"hold released: {released:%Y-%m-%d %H:%M:%S}" if released else "hold released: not in the log")
    return 0


if __name__ == "__main__":
    sys.exit(main())

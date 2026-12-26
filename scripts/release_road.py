#!/usr/bin/env python3
"""release_road — from "a new release is out" to "tonight's lists hold it beside the pinned version".

  python3 scripts/release_road.py tick [--dry-run]        # the next step of every release, then end
  python3 scripts/release_road.py status                  # one line per release, and per prepared pin move that waits
  python3 scripts/release_road.py drop RELEASE [--why W] [--platform P]  # take its lines beside the pin out, in one commit
  python3 scripts/release_road.py retry RELEASE           # try again what waits for a person
  python3 scripts/release_road.py take llama.cpp-b13642   # this build of llama.cpp next, not the newest one

RELEASE is <runtime>-<version>, a folder of logs/releases/ (litert-lm-v0.21.0). A tick can be started at any time and twice:
one runs at a time, and each step is done once. Design: releases/README.md, "The release road".

  read     the release index and the pins as they are on origin/main, the newest named releases of ExecuTorch and MLX, and
           llama.cpp (scripts/release_watch.py --json; llama_build). A version newer than its pin gets a folder and a
           STATE.json, but one version of a runtime a week: while the last one is beside the pin for less than seven days, or
           was found less than seven days ago and still has to get there, a newer one waits (turn). A build of llama.cpp that a
           person named (`take`) does not wait, and nothing waits for lines that a person put onto main: those are followed from the
           next tick on as they stand, without checks, and nothing is added to them
  prepare  scripts/version_trigger.py run at origin/main: on road_host or, without it, page_host (ops/local-paths.json),
           or here without those keys. The request comes back whole, with a list of its files' sums, or not at all. A connection
           that is cut costs nothing: the next look, or the next tick, finds the same run there. A build of llama.cpp is tried
           first: the phones' own launch script around its server and the pinned one (scripts/llama_release_check.py)
  word     a person's (WORD.json, `./bench version-trigger approve`), or the switch beside_auto in the checkout's own
           ops/autopilot/switch.local.json.
           The switch allows less than a person can: every check of the workflow ran and passed, and the change is lines beside
           the pin with the release's own builds, nothing else (limits). It never moves a pin and writes no WORD.json. It is true,
           or a list of names: a platform (android, iphone, mac, windows, linux), or one phone (android:pixel8a). The other
           phones stand in the exclude-on= of each line then. A name that is not known lands nothing, and the line says so
  land     the beside patch onto origin/main, as one commit, made without a working tree, and by 20:25 or after the night
           (the evening step sends the builds of the lists it finds at its start; evening()). It lands only when every file it
           changes is still byte for byte the one it was made from, when the change adds nothing but lines beside the pin and
           the new release's own builds (only_beside), and when each other prepared pin move that still waits (pending_moves)
           goes on after it as it does without it. A move whose patch does not apply to main as it is has to be made again
           anyway: nothing waits for that one. Nothing is pushed in the hours that no_push names. Commits that touch only
           results/ in between change nothing of that; after any other commit the patch is made again there: the same bytes keep
           the word and are checked again on that tree, other bytes are a new request. The firing's line then says what went on,
           how many lines, by whom, the checks, and how to take it out
  follow   how the first nights went. Lines that failed on every phone in its first two nights, or a build that kept a phone's
           list from running on two nights, are taken out again (lines a person put there: the line asks the person)
  wanted   logs/releases/WANTED.tsv: the pairs of a release beside the pin that had no time in a phone's week, with both rows word
           for word, the page's first table first; for runs in a phone's free hours (wanted()). A pair stands there for
           seven days from its first night, or fourteen from the landing without one, and leaves with the release
  numbers  NUMBERS.md in the request: old against new per device and model, by the one rule the page has too (changed.py). The word
           about the pin is asked with it, not before, and not while one night leaves a number open (slower on one night only,
           too few runs, or a device nobody has a history of): one more night is measured first. This script never moves a pin
  page     the last step: a build of the page holds old against new, read from dist/index.html on the main of your page's repository.
           Until then the line names the link that is missing. Further version comparisons are written for the page by a program
           of your own, the one that `version_exporter` in ops/local-paths.json names, when the switch export_versions is on and the page can take them

A LiteRT-LM release that is out for some platforms only does not wait for the others: the platforms that have it get their lines at
once. When more of them have it, the same version gets a second entry, <runtime>-<version>-round2, with a request, checks, a word
and a landing of its own: the lines of the platforms that came later, nothing twice, and the patch that moves the pin once every
platform has the release. What the second entry waits for never holds the lines of the first. Lines that need a step by hand
before the push (ExecuTorch on the Mac) get an entry of their own as well, and a person's word, once the phones' lines are on main.
`drop RELEASE --platform mac` takes the lines of one platform out and leaves the others.

The lists of the Mac, the Windows PC and the Linux machine name a release only when its program is on record (PROGRAM_PINS). That program
can come hours or days after the release, so each has a round of its own, once the switch names it and its program is
there: published in releases/index.json for the Mac, on main already, or given by scripts/release_programs.py. The facts of
the program and the lines go onto main in one commit.

What stops a step stands in STATE.json and in the firing's line of logs/dashboard-job/ledger.tsv (device column: release-road).
The same cause is tried again at the next two ticks; then the release waits for a person and the line says so once. `person` in
STATE.json is what a person has to do now, or null.

The checks take half an hour to four hours, and other work goes on where they run. A computer of their own (checks_host) is asked
first, the main host after it: has it the memory and the disk for them (checks_free_gb, checks_disk_gb), does somebody keep it quiet
(road_host_quiet or page_host_quiet), is
something measured there (quiet_mark), or has somebody booked it for an hour that they would reach (quiet_hours)? The first that is
free gets them, and they book their time there. When neither is they wait, the firing's line says for what, and the morning sheet says
it once. A measurement goes before them at any time: they end at once, and begin again on the main host. Checks that take longer
than one tick go on at the commit that they were begun at, whatever comes onto main meanwhile (made_at).

Keys of ops/local-paths.json it reads: road_host, road_host_dir, road_host_quiet (in place of the three page keys),
page_host, page_host_dir, page_host_quiet, quiet_hours, quiet_mark, checks_host,
checks_host_minutes, checks_minutes, checks_free_gb, checks_disk_gb, mac_timing_lock (git and the reading of the
numbers wait while that file holds a line), pending_moves (a folder of <name>.ready files, each naming a prepared patch, with
<name>.landed or <name>.restored beside it once it is on main or taken back), version_exporter, checks_at_once, no_push (a list
of "Sunday 10:00-12:00", for every week, and of ["YYYY-MM-DD HH:MM", "YYYY-MM-DD HH:MM"]: from the first to the second nothing is
pushed, in this computer's time).

Exit codes: 0 every release is as far as it can go by itself; 1 something new is held (the line says what); 2 usage.
"""
import argparse
from collections import Counter
import contextlib
import datetime
import fcntl
import glob
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "release-road"
STATES_REL = os.path.join("logs", "releases")
LEDGER_REL = os.path.join("logs", "dashboard-job", "ledger.tsv")
LEDGER_HEAD = ("started", "ended", "device", "campaign", "verdict", "reason", "exit", "minutes", "attempt")
OWN_REF = "refs/release-road/main"
PINS = "android/engine-pins.json"
MAC_PINS = "ops/beside-pins.json"
WORKFLOW = ".github/workflows/data-pipeline.yml"
STEP_LISTS = ".github/release-checks.tsv"               # what a red or a missing check means for a landing by the switch
NEEDS_A_MAC, NEEDS_POWERSHELL, ALWAYS_HOLDS = "needs-a-mac", "needs-powershell", "always-holds"       # its three lists
SWITCH = "the switch beside_auto"
# the names in beside_auto and after --platform -> the platform as the lists call it
AUTO_NAMES = {"android": "android", "iphone": "ios", "mac": "mac", "windows": "windows", "linux": "linux"}
PHONE_RUNTIMES = ("litert-lm", "llama.cpp")     # whose lines the Android driver runs beside the pin (version_trigger.twin_options)
LLAMA = "llama.cpp"
NAMED_REL = os.path.join(STATES_REL, "named.json")      # the build of llama.cpp that `take` named, until it has its folder
FOUND = "found on main"             # not by this script's push: it never takes such lines out by itself
# the registries of the machines whose lists name a release only when its program is on record
PROGRAM_PINS = {"windows": "windows/engine-pins.json", "linux": "ops/linux-engines.json", "mac": MAC_PINS}
SWITCH_BUILDS = (PINS, *PROGRAM_PINS.values())    # where the switch may add the new release's own builds, beside its lines
NOTHING_TO_RUN = 11             # version_trigger.py run: a release was found, and no line would run beside its pin
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")      # of no_push, whatever this computer's language
WISH = "DROP.json"              # in a release's folder: `drop`, typed while a tick worked
LOG_CHARS = 200000              # of a failed preparation's log that are kept
BY_COMMAND = "taken out with the drop command"
STALE = "does not apply to main as it is: its patch is made again before it lands, and nothing waits for it until then"
TRIES = 3                       # the first and two more for one cause, then a person
A_VERSION_EACH = datetime.timedelta(days=7)     # a runtime gets another version beside the pin this long after the last one
WANTED_REL = os.path.join(STATES_REL, "WANTED.tsv")
WANTED_HEAD = ("phone", "release", "until", "cells", "pinned", "beside", "why")
WANTED_DAYS = 7, 14             # from a pair's first night; from the landing, for a pair without one
ONLY_HERE = "refs/release-road/"        # commits that no other computer needs, kept from git's own cleaning
ROUNDS = 4                      # how often one tick makes the patch again because main moved under it
AGAIN_S = 300                   # when main moves behind the checks, those that took so long and passed do not run again before the push:
#                                 GitHub runs all of them on the commit that lands, and one that the lines break there takes them out
NIGHTS = 2                      # a phone's first nights that decide about the lines
CI_DAYS = 2                     # so long after the push GitHub is asked for its own run of the commit
PLACES = {"windows": "the Windows PC", "linux": "the Linux computer", "mac": "the Mac"}
QUIET_DAYS = 15                 # two weekly sessions of a computer: by then a release's lines there have given a run or a failure
NO_WORD_BEFORE = "GitHub has no answer about the commit before"
NEVER = "it never began"         # a job for which GitHub found no machine
ASKED_AGAIN = 3                 # so often GitHub is asked to run a job again that gave no answer,
ASKED_APART = datetime.timedelta(minutes=10)                    # and so long after the last time at the earliest
FOLLOW_DAYS = 21                # two weekly rounds and some days: after that the numbers are as whole as they get
NOT_YET_DAYS = 7                # so long something may stand against moving the pin before a person is told
NO_ROOM_SAID = "no room for it and its weight caches"       # the evening step's words for a build that it did not send (dashboard_job.py)
NO_ROOM_NIGHTS = 3              # nights in a row without room on a phone for a release's lines, before it is said
TICK_S = 3 * 3600               # one tick waits this long for a preparation; it goes on there, and the next tick finds it
HOST_LIMIT_S = 15 * 3600        # one preparation there: a step that hangs takes its time limit in the three trees, and once more in each
START_LIMIT_S = 3600            # a host that is not free, or a timing run here, is waited for this long
NO_ANSWER = "it does not answer"
GAVE_WAY = "gave way"           # END's kind when a measurement took the computer
CUT_OFF = "its first process was ended from outside"        # END's words then, of no kind: a try that failed
RUN_MARK = "BENCH_ROAD_RUN"     # in the environment of all that a preparation starts there: its folder
AWAY = ".away"                  # a run's folder that the next run takes away
PWSH = os.path.expanduser("~/pwsh/pwsh")      # PowerShell 7 for the tests that need it, unpacked in the home folder of a computer that has none
MEASURED_BEFORE_S = 90          # the checks are gone so long before an hour that somebody has booked
LIGHT_MINUTES, MORE_MINUTES = 10, 30        # booked by a preparation without checks; and by checks that take longer than they had booked
WATCH_S, SLEPT_S, TERM_S = 2, 30, 2         # a look; so long without one: the login slept; so long to end by themselves
BEFORE_EVENING = datetime.timedelta(minutes=5)      # a push has this long to be on main before the evening step reads it
AFTER_FIRING = datetime.timedelta(minutes=15)       # and a phone's last firing of the night this long to have taken its lists
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
       "-o", "ServerAliveCountMax=4", "-o", "ControlPath=none")
REQUEST_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class Held(Exception):
    """What stops a step. `person`: trying again does not help."""

    def __init__(self, why, person=False):
        super().__init__(why)
        self.person = person


class Waits(Exception):
    """A step that waits for something that comes by itself, or (`person`) for a word: no failure, no count."""

    def __init__(self, words, person=False):
        super().__init__(words)
        self.person = person


def log(text):
    print(f"[{time.strftime('%F %T')}] {NAME}: {text}", flush=True)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    with open(path, "rb") as fh:
        return sha(fh.read())


def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write(path, data):
    """Whole or not at all."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        fh.write(data if isinstance(data, str) else json.dumps(data, indent=1) + "\n")
    os.replace(path + ".tmp", path)


def now():
    return datetime.datetime.now()


def steady(text):
    """The words without what differs from one try to the next: numbers and commits."""
    return re.sub(r"[0-9a-f]{7,40}|\d+", "#", text)


def night_of(started):
    """The day on which the night of a sitting began: what starts before noon belongs to the evening before."""
    day = datetime.date.fromisoformat(started[:10])
    return day if re.match(r"[T ](?:1[2-9]|2)", started[10:]) else day - datetime.timedelta(days=1)


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------- whether a computer is free for the checks, and that they give way there

def lines_in(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except (FileNotFoundError, TypeError):
        return None


def own_run(line):
    """Whether the checks that wrote this line into the quiet file still run; None for somebody else's line."""
    mine = re.search(rf"(?:^|\s){NAME} pid (\d+) (\S+)$", line)
    if not mine:
        return None
    said = subprocess.run(["ps", "-ww", "-o", "args=", "-p", mine[1]], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    return mine[2] in said.stdout.split()


def take_out(path, gone, empty=False):
    """Every line GONE(line) says out of a file, the others word for word. A file without a line is removed, unless EMPTY."""
    lines = lines_in(path)
    if lines is None or not any(map(gone, lines)):
        return
    left = [line for line in lines if not gone(line)]
    if left or empty:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("".join(f"{line}\n" for line in left))
    else:
        os.remove(path)


def booked(ask, seconds):
    """The first line of ASK's file `hours` that meets the SECONDS from now -> (from, to), or None. A line is "START END words" in
    seconds since 1970; one that begins with # is for people only."""
    start = time.time()
    for line in lines_in(ask.get("hours")) or []:
        hours = re.match(r"(\d{9,11})(?:\.\d+)? (\d{9,11})(?:\.\d+)?(?: |$)", line)
        if hours and int(hours[1]) < start + seconds and int(hours[2]) > start:
            return int(hours[1]), int(hours[2])
    return None


STEP_TMP = "bench-step-"        # how the name of a step's temporary folder begins, before the number of the process that runs the step


def short_tmp():
    """Where the temporary folders of the checks' steps lie (version_trigger.own_tmp): right in /tmp, as on a fresh machine, or right in
    /dev/shm when this run's own are in there, so that they leave a slow disk alone."""
    shm = "/dev/shm"
    return shm if os.path.realpath(tempfile.gettempdir()).startswith(shm + "/") else os.path.realpath("/tmp")


def clear_tmp():
    """Take away those that runs left there which were ended by force: the process whose number the name holds is gone, and nobody holds
    the lock on the folder (version_trigger.own_tmp). In a container that shares /tmp with a run outside, that run's number says nothing."""
    for left in glob.glob(f"/tmp/{STEP_TMP}*-*") + glob.glob(f"/dev/shm/{STEP_TMP}*-*"):
        number = os.path.basename(left).removeprefix(STEP_TMP).split("-")[0]
        try:
            if number.isdigit() and not os.path.islink(left) and os.stat(left).st_uid == os.getuid():
                os.kill(int(number), 0)
        except ProcessLookupError:
            with contextlib.suppress(OSError):      # held, or gone in this moment
                held = os.open(left, os.O_RDONLY)
                try:
                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    shutil.rmtree(left, ignore_errors=True)
                finally:
                    os.close(held)
        except (OSError, OverflowError):
            pass        # gone in this moment, or the process is another user's


def measured(ask):
    """Whether something is measured on this computer, or begins in a moment."""
    return bool(ask.get("mark") and os.path.lexists(ask["mark"]) or booked(ask, MEASURED_BEFORE_S))


def free_here(ask):
    """What keeps the checks from beginning on this computer now -> {} or {"why": words, "from": .., "to": ..}. ASK: three files (`quiet`:
    while it is there nothing begins; `mark`: it is there while something is measured; `hours`: booked()), the `minutes` that the checks
    take, `gb` of free memory, `disk`: GB free where this file lies. The line of checks that were cut off is taken out of `quiet` first."""
    take_out(ask.get("quiet"), lambda line: own_run(line) is False)
    quiet = lines_in(ask.get("quiet"))
    if quiet is not None and (not quiet or any(own_run(line) is None for line in quiet)):
        return dict(why="it is kept quiet")
    if ask.get("mark") and os.path.lexists(ask["mark"]):
        return dict(why="something is measured there")
    hours = booked(ask, ask.get("minutes", 0) * 60)
    if hours:
        return {"why": "it is booked", "from": hours[0], "to": hours[1]}
    if ask.get("gb"):
        with open(os.environ.get("BENCH_ROAD_MEMINFO", "/proc/meminfo")) as fh:
            free = int(re.search(r"^MemAvailable:\s+(\d+) kB", fh.read(), re.M)[1]) // 1024 ** 2
        if free < ask["gb"]:
            return dict(why=f"{free} GB of memory are free there and the checks need {ask['gb']}")
    if ask.get("disk"):
        room = shutil.disk_usage(os.path.dirname(os.path.abspath(__file__))).free // 1024 ** 3
        if room < ask["disk"]:
            return dict(why=f"{room} GB of disk are free there and the checks need {ask['disk']}")
    return {}


class Kept:
    """The computer is kept for the checks: a line of theirs in `quiet`, which goes at their end, and one in `hours`, which says its own
    end. That one is for people: a line with hours at its beginning would refuse the measurements, which go before the checks."""

    def __init__(self, ask, folder):
        self.path, self.line, self.hours = ask.get("quiet"), f"{NAME} pid {os.getpid()} {folder}", ask.get("hours")
        self.name, self.until = os.path.basename(folder), time.time()
        if self.path:
            self.empty = lines_in(self.path) == []
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(f"{self.line}\n")
        self.book(ask.get("minutes", 0))

    def book(self, minutes):
        begins, self.until = self.until, self.until + minutes * 60
        if self.hours:
            words = "-".join(time.strftime(form, time.localtime(at)) for form, at in (("%m-%d %H:%M", begins), ("%H:%M %Z", self.until)))
            with open(self.hours, "a+b") as fh:        # added to only: others write into it at any moment
                fh.seek(max(0, fh.seek(0, os.SEEK_END) - 1))
                start = b"" if fh.read() in (b"", b"\n") else b"\n"
                fh.write(start + f"# road {begins:.0f} {self.until:.0f} {words} the checks of {self.name}; they end by themselves for a measurement\n".encode())

    def let_go(self):
        if self.path:       # without a line the file keeps everything away: it stays so only when it was there like that before
            with contextlib.suppress(FileNotFoundError):
                take_out(self.path, self.line.__eq__, empty=self.empty)


def processes_of(folder):
    """{number: when it began} of the processes of the preparation in FOLDER: all that have its mark in their environment, or that of a
    preparation which one of its checks has started in a folder below, and what these have started, but this one. Its login says
    nothing: others may share it."""
    began, parents, found, mark = {}, {}, set(), f"{RUN_MARK}={folder}".encode()
    for number in (int(name) for name in (os.listdir("/proc") if os.path.isdir("/proc") else ()) if name.isdigit()):
        try:
            with open(f"/proc/{number}/stat", "rb") as fh:
                facts = fh.read().rpartition(b")")[2].split()
            parents[number], began[number] = int(facts[1]), facts[19]
            with open(f"/proc/{number}/environ", "rb") as fh:
                if any(value == mark or value.startswith(mark + b"/") for value in fh.read().split(b"\0")):
                    found.add(number)
        except OSError:         # it has ended, or it is another user's
            continue
    while True:
        more = {number for number, parent in parents.items() if parent in found} - found
        if not more:
            return {number: began[number] for number in found - {os.getpid()}}
        found |= more


def end_all(folder, first, known):
    """Ends the processes KNOWN of the preparation in FOLDER at once, and those that come meanwhile. The FIRST, which begins the steps and
    takes the files away, goes before the others and without a word: nothing new begins, and the disk has no work either. One that
    sleeps, because the whole login does, ends too."""
    for number, how in [(first, signal.SIGKILL)] * (first in known) + [(n, signal.SIGTERM) for n in known if n != first]:
        with contextlib.suppress(ProcessLookupError):
            os.kill(number, how)
    limit = time.monotonic() + TERM_S
    while True:
        left = {n: at for n, at in {**known, **processes_of(folder)}.items() if began_at(n) == at}
        if not left or time.monotonic() > limit + 60:
            return
        if time.monotonic() > limit:
            for number in left:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(number, signal.SIGKILL)
        time.sleep(0.2)


def make_room(folder, why, kind=GAVE_WAY):
    """Ends the preparation in FOLDER and says so in its END, unless that is there: it had come to its end by itself then. The one that
    sits there and a look from outside can both be at it: the first one's words count, and so do the processes that it had found, as
    one whose parent has ended since then is not found again."""
    end, said = (os.path.join(folder, name) for name in ("END", "ENDING"))
    ask, mine = read(os.path.join(folder, "free.json")), f"{said}.{os.getpid()}"
    with open(os.path.join(folder, "pid")) as fh:
        first = int(fh.read())
    write(mine, dict(kind=kind, why=why, known={number: at.decode() for number, at in processes_of(folder).items()}))
    with contextlib.suppress(FileExistsError):
        os.link(mine, said)
    os.remove(mine)
    begun = read(said)
    known = {**{int(number): at.encode() for number, at in begun.pop("known").items()}, **processes_of(folder)}
    known.pop(os.getpid(), None)
    end_all(folder, first, known)
    take_out(ask.get("quiet"), lambda line: line.endswith(f" pid {first} {folder}"))
    if os.path.exists(end):
        return
    with open(os.path.join(folder, "log"), errors="replace") as fh:
        ended = len(re.findall(r"^\w+: (?:PASS|FAIL\(.*?\)) in \d+ s", fh.read(), re.M))
    write(end, dict(rc=1, **begun, ended=ended, run=os.path.basename(folder)))       # last: who reads it takes the folder away


def began_at(number):
    """When the process NUMBER began, None when it has ended (also one that nobody has asked for its end yet)."""
    try:
        with open(f"/proc/{number}/stat", "rb") as fh:
            facts = fh.read().rpartition(b")")[2].split()
        return None if facts[0] == b"Z" else facts[19]
    except OSError:
        return None


def watch(folder, kept, parent):
    """Beside a preparation, in a process of its own: a look every WATCH_S. For a measurement it ends the preparation. A measurement can
    put this whole login to sleep before that look: then the caller's look ends it (look_here), or this one when it wakes. When the
    first process has ended, by itself or by somebody's hand, nothing that it started goes on: nobody would end that any more."""
    ask, looked = read(os.path.join(folder, "free.json")), time.monotonic()
    while os.getppid() == parent:
        slept, looked = time.monotonic() - looked > SLEPT_S, time.monotonic()
        if slept or measured(ask):
            return make_room(folder, "it slept beside a measurement" if slept else "something is measured there")
        if time.time() > kept.until:            # longer than was booked
            if booked(ask, MORE_MINUTES * 60):
                return make_room(folder, "its time was over, and the computer is booked soon")
            kept.book(MORE_MINUTES)
        time.sleep(WATCH_S)
    if os.path.exists(os.path.join(folder, "END")) or not os.path.isdir(folder):
        end_all(folder, parent, processes_of(folder))
    else:
        make_room(folder, CUT_OFF, None)


def look_here(folder):
    """There.look, on that computer. "gone" only when nothing of the preparation is left there."""
    home, run = os.path.dirname(os.path.dirname(folder)), os.path.basename(folder)
    ask = os.path.join(folder, "free.json")
    if not (os.path.exists(ask) and measured(read(ask))):
        clear_tmp()
    found = Here(home).look(run)
    if found not in ("runs", "gone") or not os.path.exists(os.path.join(folder, "pid")):
        return found
    left = found == "runs" or processes_of(folder)
    if left and measured(read(os.path.join(folder, "free.json"))):
        make_room(folder, "something is measured there")
    elif left and found == "gone":
        make_room(folder, CUT_OFF, None)
    return Here(home).look(run)         # its END can have come since the first look


# ---------------------------------------------------------------- the preparation, on the main host or here

def give_way():
    """This process and what it starts take the processor after everybody else's."""
    os.nice(10)


def prepare_there(folder):
    """The part that runs on the main host (or here without one), in FOLDER with job.json and the inputs: a clean checkout of the
    base commit in a clone of its own, the version trigger, the checks. Leaves back/ with SUMS.json, then END."""
    job = read(os.path.join(folder, "job.json"))
    home = os.path.dirname(os.path.dirname(folder))
    end = dict(rc=1, kind=None, why="the preparation stopped without a word")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    write(os.path.join(folder, "pid"), str(os.getpid()))
    if os.path.isfile(PWSH) and "BENCH_PWSH" not in os.environ:       # a login over ssh does not have it on its search path
        os.environ["BENCH_PWSH"] = PWSH
    # nothing of a caller's git: a hook's or a job's GIT_DIR would point every command at another repository
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        del os.environ[name]

    said = []

    def sh(*cmd, cwd=None, ok=(0,), wanted=None, gentle=True, env=None):
        print(f"$ {' '.join(map(str, cmd))[:300]}", flush=True)
        lines = []
        with subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors="replace", env={**os.environ, **(env or {})}, preexec_fn=give_way if gentle else None) as p:
            try:
                for line in p.stdout:           # into the log as it comes: at_work reads it there
                    print(line, end="", flush=True)
                    lines.append(line)
            except BaseException:
                p.kill()
                raise
        print(f"[rc {p.returncode}]", flush=True)
        said.append("".join(lines))
        if p.returncode not in ok or (wanted and p.returncode not in (0, NOTHING_TO_RUN) and not os.path.exists(wanted)):
            last = next((ln for ln in reversed(said[-1].splitlines()) if ln.strip()), "")
            what = " ".join(os.path.basename(str(c)) for c in cmd if c != "-B")
            raise Held(f"{what[:60]}: exit {p.returncode}: {last[:160]}")
        return said[-1]

    sh.said = said
    work, ask, kept = os.path.join(folder, "work"), read(os.path.join(folder, "free.json")), None
    try:
        if ask:
            kept = Kept(ask, folder)
            taken = free_here({**ask, "gb": 0, "disk": 0})      # looked at again: two that ask in the same moment both see it free
            if taken:
                end = dict(rc=1, kind=GAVE_WAY, why=taken["why"], ended=0)
                return 0
            parent = os.getpid()
            if os.fork() == 0:
                try:
                    signal.signal(signal.SIGTERM, signal.SIG_DFL)
                    watch(folder, kept, parent)
                except BaseException:       # noqa: BLE001 - the log has it; the caller's looks go on without this one
                    traceback.print_exc()
                finally:
                    os._exit(0)
        for old in glob.glob(os.path.join(glob.escape(os.path.dirname(folder)), "*" + AWAY)):       # now: nothing is measured
            shutil.rmtree(old, ignore_errors=True)
        with open(os.path.join(home, "lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)        # one preparation at a time in this folder; the caller has the time limit
            bench = os.path.join(home, "bench")
            if not os.path.isdir(bench):
                shutil.rmtree(bench + ".new", ignore_errors=True)
                sh("git", "clone", "-q", "--no-checkout", job["url"], bench + ".new")
                os.rename(bench + ".new", bench)
            for left in ("index.lock", "HEAD.lock"):        # of a run that was killed; nobody else works in this clone
                if os.path.exists(os.path.join(bench, ".git", left)):
                    os.remove(os.path.join(bench, ".git", left))
            sh("git", "-C", bench, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
            if os.path.isfile(os.path.join(folder, "base.bundle")):
                sh("git", "-C", bench, "fetch", "-q", os.path.join(folder, "base.bundle"), f"+{ONLY_HERE}*:{ONLY_HERE}*")
            sh("git", "-C", bench, "checkout", "-q", "--force", "--detach", job["base"])
            os.makedirs(work)
            end = prepared(job, folder, bench, work, sh)
    except Held as e:
        end = dict(rc=1, kind=None, why=str(e))
    except SystemExit:
        end = dict(rc=1, kind=None, why="the preparation was stopped")
        raise
    except Exception as e:          # noqa: BLE001 - END says it, the caller reads it
        traceback.print_exc()
        end = dict(rc=1, kind=None, why=f"{type(e).__name__}: {e}"[:200])
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if kept:
            kept.let_go()
        write(os.path.join(folder, "END"), dict(end, run=os.path.basename(folder)))
    runs = sorted((e.stat().st_mtime, e.path) for e in os.scandir(os.path.dirname(folder)) if e.is_dir())
    for _, old in runs[:-20]:
        shutil.rmtree(old, ignore_errors=True)
    return 0


def prepared(job, folder, bench, work, sh):
    """-> END's words: kind "request" (a request in back/), "same" (the approved patch comes out of this base byte for byte; the
    checks on this base with it are in back/CHECKS.json) or "none" (nothing would run beside the pin: no request)."""
    name = f"{job['runtime']}-{job['version']}"
    back = os.path.join(folder, "back")
    if os.path.isfile(os.path.join(folder, "last.json")):       # beside the new request, where version_trigger.last_lengths looks
        os.makedirs(os.path.join(work, "whole", "last"))
        shutil.copyfile(os.path.join(folder, "last.json"), os.path.join(work, "whole", "last", "REQUEST.json"))

    def trigger(out, *more):
        request = os.path.join(out, name, "REQUEST.json")       # its exit is 2 too when only another runtime could not be read
        sh(sys.executable, "-B", os.path.join(bench, "scripts", "version_trigger.py"), "run", "--root", bench,
           "--index", os.path.join(folder, "index.json"), "--upstream", os.path.join(folder, "upstream.json"),
           "--lengths", os.path.join(folder, "lengths.json"), "--date", job["date"], "--only", job["runtime"], "--release", job["version"],
           "--programs", os.path.join(folder, "programs.json"), *(f"--on={name}" for name in job.get("on") or ()),
           *(f"--over={tag}" for tag in job.get("over") or ()),
           "--out", out, "--work", os.path.join(work, "tmp"), *more, cwd=folder, ok=(0, 2, 10, NOTHING_TO_RUN), wanted=request)
        return os.path.dirname(request) if os.path.isfile(request) else None

    def hand_over(source):
        shutil.copytree(source, back + ".part")
        write(os.path.join(back + ".part", "SUMS.json"),
              {n: digest(os.path.join(back + ".part", n)) for n in sorted(os.listdir(back + ".part"))})
        os.rename(back + ".part", back)

    # the patches alone take seconds, the checks most of an hour: first see what there is to check
    quick = trigger(os.path.join(work, "quick"), "--no-checks")
    if not quick:
        why = next((ln for ln in reversed(sh.said[-1].splitlines()) if ln.strip()), "the version trigger prepared nothing")
        return dict(rc=0, kind="none", why=f"nothing would run beside the pin: {why[:300]}")
    request = read(os.path.join(quick, "REQUEST.json"))
    patch = os.path.join(quick, "beside.patch")
    if not request["beside"]["patch"] and not (job.get("round", 1) > 1 and request["move"]["patch"]):
        reasons = {}
        for stats in request["platforms"].values():
            for why, n in stats["reasons"].items():
                reasons[why] = reasons.get(why, 0) + n
        most = sorted(reasons.items(), key=lambda r: -r[1])
        return dict(rc=0, kind="none", why="nothing would run beside the pin: " + (
            "; ".join(f"{plural(n, 'line')}, {why}" for why, n in most[:3]) or "no weekly list has a line of this runtime"))
    if job.get("approved") and os.path.isfile(patch) and digest(patch) == job["approved"]:
        sys.path.insert(0, os.path.join(bench, "scripts"))
        import version_trigger as vt
        from pathlib import Path
        give_way()
        scratch, result = Path(work) / "again", Path(work) / "result"
        result.mkdir()
        vt.git(bench, "clone", "-q", "--shared", "--no-checkout", bench, str(scratch))
        vt.git(scratch, "checkout", "-q", "--detach", job["base"])
        vt.git(scratch, "apply", "--index", patch)
        ref = vt.commit(scratch, f"{name} beside twins again")
        results = vt.check_trees(scratch, {"base": job["base"], "beside": ref}, Path(work), result, job["at_once"],
                                 vt.last_lengths(Path(work) / "whole"), *([job["leave"]] if job.get("leave") else []))
        checks = dict(base=job["base"], patch=job["approved"], without=results["base"], beside=results["beside"])
        write(str(result / "CHECKS.json"), checks)
        hand_over(result)
        return dict(rc=0, kind="same", why="the same patch")
    if not job["checks"]:           # its lines are on main already: the request says what they are, and nobody asks what the checks say
        hand_over(quick)
        return dict(rc=0, kind="request", why="a new request without checks")
    if job["runtime"] == LLAMA:
        # its server beside the pinned one, by the script that starts it on the phones: a word that changed in what it says at its start
        # would cost every launch of the night. It has a time limit, so it does not give way to others.
        # Without its yes there is no request: it is asked again at the next ticks, then a person is. What it makes lies in WORK, which
        # goes with the run also when a measurement ends it
        os.makedirs(os.path.join(work, "tmp"), exist_ok=True)
        sh(sys.executable, "-B", os.path.join(bench, "scripts", "llama_release_check.py"), job["version"], "--pinned", request["pinned"],
           "--cache", os.path.join(os.path.dirname(os.path.dirname(folder)), "engines"), cwd=folder, gentle=False,
           env={"TMPDIR": os.path.join(work, "tmp")})
    whole = trigger(os.path.join(work, "whole"), "--at-once", str(job["at_once"]))
    if not whole:
        raise Held("the version trigger wrote the patches but no request with checks")
    hand_over(whole)
    return dict(rc=0, kind="request", why="a new request")


class Here:
    """Where a preparation runs: this computer."""
    name, words = "", "this computer"

    def __init__(self, folder):
        self.home = os.path.expanduser(folder)

    def busy(self, ask):
        """Why nothing may begin there now, or None."""
        return None

    def start(self, run, folder):
        there = os.path.join(self.home, "runs", run)
        if not os.path.isdir(there):
            os.makedirs(os.path.dirname(there), exist_ok=True)
            shutil.rmtree(there + ".new", ignore_errors=True)
            shutil.copytree(folder, there + ".new")
            os.rename(there + ".new", there)
            with open(os.path.join(there, "log"), "w") as out:
                subprocess.Popen([sys.executable, "-B", os.path.join(there, "road.py"), "_there", there], stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=subprocess.STDOUT, start_new_session=True)

    def look(self, run):
        """END's object, "runs", "gone" (there, but no process and no END), "absent", or None when it cannot be asked."""
        there = os.path.join(self.home, "runs", run)
        if not os.path.isdir(there):
            return "absent"
        for _ in range(2):          # END may come between the two looks
            if os.path.exists(os.path.join(there, "END")):
                return read(os.path.join(there, "END"))
            try:
                with open(os.path.join(there, "pid")) as fh:
                    os.kill(int(fh.read()), 0)
                return "runs"
            except FileNotFoundError:
                if time.time() - os.path.getmtime(there) < 60:
                    return "runs"   # just started
            except (OSError, ValueError):
                pass
        return "gone"

    def bring(self, run, to):
        shutil.copytree(os.path.join(self.home, "runs", run, "back"), to)

    def log(self, run):
        """The end of what the preparation said."""
        with open(os.path.join(self.home, "runs", run, "log"), errors="replace") as fh:
            return fh.read()[-LOG_CHARS:]

    def forget(self, run):
        """The next run takes the files away: their number makes that some minutes' work for the disk, and something may be measured now."""
        there = os.path.join(self.home, "runs", run)
        with contextlib.suppress(FileNotFoundError):
            os.rename(there, f"{there}-{time.time():.0f}{AWAY}")


class There(Here):
    """A remote computer, over ssh. Every question is a short connection of its own."""

    def __init__(self, name, folder, words="the page host", sender=None):
        self.name, self.words, self.sender = name, words, sender or words
        self.home = '"$HOME"' + folder[1:] if folder.startswith("~") else folder

    def ssh(self, command, limit=120, **kw):
        try:
            p = subprocess.run([*SSH, self.name, command], timeout=limit,
                               **{"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **kw})
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, b"", f"{type(e).__name__}"
        return p.returncode, p.stdout or b"", (p.stderr or b"").decode("utf-8", "replace").strip()[-160:]

    def busy(self, ask):
        if not ask:
            return None
        with open(os.path.abspath(__file__), "rb") as fh:       # what it is asked by lies there already when it can be reached
            rc, out, err = self.ssh(f"umask 077; mkdir -p {self.home} && cat > {self.home}/free.py && "
                                    f"python3 -B {self.home}/free.py _free {shlex.quote(json.dumps(ask))}", stdin=fh)
        try:
            found = json.loads(out)
        except ValueError:
            return f"{NO_ANSWER} ({err or f'exit {rc}'})"
        if "from" in found:
            a, b = (datetime.datetime.fromtimestamp(found[k]) for k in ("from", "to"))
            return f"{found['why']} from {a:%m-%d %H:%M} to {b:%H:%M}"
        return found.get("why")

    def start(self, run, folder):
        there = f"{self.home}/runs/{run}"
        with tempfile.TemporaryFile() as fh:
            with tarfile.open(fileobj=fh, mode="w:gz") as tar:
                for n in sorted(os.listdir(folder)):
                    tar.add(os.path.join(folder, n), n)
            fh.seek(0)
            rc, _, err = self.ssh(
                f"umask 077; test -d {there} && exit 0; mkdir -p {self.home}/runs && rm -rf {there}.new && mkdir {there}.new && "
                f"tar -xzf - -C {there}.new && mv {there}.new {there} && cd {there} && "
                f'{{ {RUN_MARK}="$PWD" nohup setsid python3 -B road.py _there "$PWD" > log 2>&1 < /dev/null & }}', stdin=fh)
        if rc != 0:
            raise Held(f"the preparation did not start on {self.words} (exit {rc}: {err})")

    def look(self, run):
        there = f"{self.home}/runs/{run}"
        rc, out, _ = self.ssh(f"cd {there} 2>/dev/null || {{ echo '\"absent\"'; exit 0; }}; python3 -B road.py _look \"$PWD\"")
        try:
            return json.loads(out) if rc == 0 else None
        except ValueError:
            return None

    def bring(self, run, to):
        os.makedirs(to)
        with tempfile.TemporaryFile() as fh:
            rc, _, err = self.ssh(f"tar -czf - -C {self.home}/runs/{run}/back .", 600, stdout=fh)
            if rc != 0:
                raise Held(f"the request did not come back from {self.sender} (exit {rc}: {err})")
            fh.seek(0)
            try:
                with tarfile.open(fileobj=fh, mode="r:gz") as tar:
                    for member in tar:
                        n = member.name.removeprefix("./")
                        if member.isdir() and n in ("", "."):
                            continue
                        if not member.isfile() or not REQUEST_FILE.fullmatch(n):
                            raise Held(f"{self.sender} sent {member.name!r}, no file of a request")
                        with open(os.path.join(to, n), "xb") as out:
                            shutil.copyfileobj(tar.extractfile(member), out)
            except (tarfile.TarError, EOFError, OSError) as e:
                raise Held(f"the request came back cut off ({type(e).__name__})") from None

    def log(self, run):
        rc, out, err = self.ssh(f"tail -c {LOG_CHARS} {self.home}/runs/{run}/log")
        return out.decode("utf-8", "replace") if rc == 0 else f"the log did not come back (exit {rc}: {err})\n"

    def forget(self, run):
        self.ssh(f"mv {self.home}/runs/{run} {self.home}/runs/{run}-{time.time():.0f}{AWAY}")


# ---------------------------------------------------------------- what the lines beside may change

def at_work(text):
    """The checks that a preparation's log has begun and not ended, each with its tree: "beside: the lists are valid"."""
    begun, ended = (re.findall(form, text, re.M) for form in (
        r"^(\w+): at work: (.+)$", r"^(\w+): (?:PASS|FAIL\(.*?\)) in \d+ s(?: \([^)]*\))?: (.+)$"))
    return [f"{tree}: {step}" for tree, step in (Counter(begun) - Counter(ended)).elements()]


def reds(checks):
    """The failed steps of CHECKS -> (red by chance, red on main itself, the others). By chance: green on main and not red every time
    with the lines. On main itself: with the same cases there or more, all of them named both times (version_trigger.says_all). A step
    that is red on main too and showed another case once has a row under "unsteady" as well, with that case: it is one of the others."""
    rows = {row["step"] for row in checks.get("unsteady", []) if "cases" not in row}
    mains, chance, own, others = Counter(row["step"] for row in checks.get("on_main", [])), [], [], []
    for step in checks["failed_steps"]:
        if step in rows:
            chance.append(step)
        elif mains[step] > 0:
            mains[step] -= 1
            own.append(step)
        else:
            others.append(step)
    return chance, own, others


def together(before, now):
    """What all checks said when NOW left some of them out: these have their word from BEFORE, their last run."""
    left, out = Counter(now["left_out"]), {}
    of = lambda row: row["step"] if isinstance(row, dict) else row          # noqa: E731
    for key in ("failed_steps", "new_failures", "unfinished", "unsteady", "untold", "on_main", "not_here", "near_limit"):
        rows = [row for row in before.get(key, []) if of(row) in left] + now.get(key, [])
        if rows or key in now:
            out[key] = rows
    took = sorted([row for row in before["took"] if row[0] in left] + now["took"], key=lambda row: -row[1])
    total, failed, away = now["total"] + sum(left.values()), len(out["failed_steps"]), len(out.get("not_here", []))
    return {**{key: value for key, value in now.items() if key != "left_out"}, **out, "took": took, "total": total, "failed": failed,
            "passed": total - failed - away}


def step_lists(text):
    """{list: {step: reason}} of STEP_LISTS's text, None without one."""
    if text is None:
        return None
    out = {NEEDS_A_MAC: {}, NEEDS_POWERSHELL: {}, ALWAYS_HOLDS: {}}
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            name, step, why = (line.split("\t") + ["", ""])[:3]
            if name not in out or not step or not why.strip():
                raise Held(f"{STEP_LISTS} has a line that is no list, step and reason: {line[:120]}", person=True)
            out[name][step] = why.strip()
    return out


def names_on_github(text, steps):
    """The names that STEPS, by their titles, have in GitHub's run of the workflow TEXT."""
    names, name = set(), None
    for line in text.splitlines():
        line, new = line.strip(), line.strip().startswith("- ")
        key, _, value = line.removeprefix("- ").strip().partition(": ")
        name = None if new else name
        if key == "name":
            name = value.strip().strip("\"'")
        elif key == "run" and value.strip() in steps:
            names.add(name or f"Run {value.strip()}")
    return names


def uncovered(found, steps, lists):
    """What of the checks FOUND needs a person's word, or None. STEPS: those of the workflow, LISTS: step_lists. Each step passed, or was
    red by chance; or it is one that this computer cannot run and is on record as that; or it is red on main itself, so that the lines are not
    the cause, and none that the nights rely on."""
    chance, own, others = reds(found)
    away, relied = found.get("not_here", []), (lists or {}).get(ALWAYS_HOLDS, {})
    known = {**(lists or {}).get(NEEDS_A_MAC, {}), **(lists or {}).get(NEEDS_POWERSHELL, {})}
    why = [f"{STEP_LISTS} names what is no step of the workflow: {step}" for step in sorted({*known, *relied} - set(steps))]
    why += [f"{STEP_LISTS} is not there"] if lists is None and (own or away) else []
    why += [f"it did not run here, and is not on record as one for another computer: {step}" for step in away if step not in known]
    why += [f"red on main itself, where it always holds ({relied[step]}): {step}" for step in dict.fromkeys(own + others) if step in relied]
    if not why and not others and found["passed"] + found["failed"] + len(away) == len(steps):
        return None
    return "; ".join([f"{found['passed']} of its {len(steps)} checks ran and passed", *why])


def rows_out(text, runtime, version, platforms=None):
    """TEXT of a cells file without RUNTIME's lines beside=VERSION, and without the note above them once none is left ->
    (text, the lines taken out). Every other byte stays. PLATFORMS: only the lines of these."""
    mark = re.compile(rf"(?<!\S)beside={re.escape(version)}(?!\S)")
    from version_trigger import beside_note     # here: a copy of this file can run alone, without its neighbours
    note = beside_note(version)
    kept, gone, notes = [], [], []
    for line in text.splitlines(keepends=True):
        row = line.partition("#")[0]
        if row.split()[1:2] == [runtime] and mark.search(row) and (platforms is None or row.split()[0] in platforms):
            gone.append(line)
        elif note.match(line):
            notes.append(len(kept))
            kept.append(line)
        else:
            kept.append(line)
    others = any(mark.search(ln.partition("#")[0]) for ln in kept)      # another runtime's lines keep their note
    if gone and not others:
        kept = [ln for n, ln in enumerate(kept) if n not in notes]
    if gone and not text.endswith(("\n", "\r")) and kept:
        kept[-1] = kept[-1].rstrip("\r\n")
    return "".join(kept), gone


def of_release(name, version):
    """Whether a record or a build that names NAME is of release VERSION: llama.cpp's Snapdragon build of it says <version>-snapdragon."""
    from validate_cells import is_release       # here: a copy of this file can run alone, without its neighbours
    return is_release(name, version)


def registry_key(path, runtime):
    """The Mac keeps its llama.cpp builds apart from the phones'."""
    if path == MAC_PINS:
        from mac_program import OWN_BUILDS
        return OWN_BUILDS.get(runtime, runtime)
    return runtime


def only_beside(old, new, runtime, version, over=None):
    """Why the change from OLD to NEW ({path: text or None}) is more than lines that run VERSION beside the pin and VERSION's own
    builds; None when it is nothing else. The pins, the pinned lines and every other line are the same bytes then. OVER, of a
    request: the older releases whose lines beside the pin leave in the same change."""
    for path in sorted(old.keys() | new.keys()):
        a, b = old.get(path), new.get(path)
        if a == b:
            continue
        if a is None or b is None:
            return f"it {'adds' if a is None else 'removes'} {path}"
        if path.startswith("matrices/") and path.endswith(".cells"):
            for tag in (over or {}).get("lines", ()):
                a, _ = rows_out(a, runtime, tag, set(over["platforms"]))
            before, _ = rows_out(a, runtime, version)
            after, _ = rows_out(b, runtime, version)
            if after != before:
                return f"it changes more in {path} than lines with beside={version}"
        elif path in SWITCH_BUILDS:
            x, y = json.loads(a), json.loads(b)
            key = registry_key(path, runtime)
            for label, entry in list((y.get(key) or {}).items()):
                if (label == version or label.startswith(version + "-")) and label not in (x.get(key) or {}):
                    of = entry.get("engine_version") or entry.get("tag") or label
                    if of != version and not (of == label and of_release(of, version)):
                        return f"the entry {label} in {path} names {of}"
                    del y[key][label]
                    if path == MAC_PINS and key not in x and not y[key] and runtime in ("mlx-swift", LLAMA):
                        del y[key]
            # the text, not the object: the order of keys and the way numbers are written stay too
            if json.dumps(x) != json.dumps(y):
                return f"it changes more in {path} than the builds of {version}"
        else:
            return f"it changes {path}"
    return None


def added_builds(old, new, runtime):
    """The labels of RUNTIME's builds that NEW, a text of PINS or MAC_PINS, has and OLD has not."""
    return sorted((json.loads(new).get(runtime) or {}).keys() - (json.loads(old).get(runtime) or {}).keys())


def builds_out(text, runtime, labels, remove_key=False):
    """TEXT of PINS or MAC_PINS without these builds; every other byte stays, else None (a file in no form this script writes)."""
    doc = json.loads(text)
    for ascii_only in (False, True):
        for end in ("\n", ""):
            if json.dumps(doc, indent=2, ensure_ascii=ascii_only) + end == text:
                for label in labels:
                    doc[runtime].pop(label, None)
                if remove_key and not doc[runtime]:
                    del doc[runtime]
                return json.dumps(doc, indent=2, ensure_ascii=ascii_only) + end
    return None


# ---------------------------------------------------------------- the road

class Release:
    """One folder of logs/releases/: STATE.json, request/ (the version trigger's folder), inputs/, NUMBERS.md in request/."""

    def __init__(self, top, runtime, version, round_=1):
        self.runtime, self.version, self.round, self.release = runtime, version, round_, f"{runtime}-{version}"
        self.name = self.release + (f"-round{round_}" if round_ > 1 else "")
        self.missing = []       # the platforms that do not have the release yet (Road.entries)
        self.unmoved = ""           # why the pin's move is not written yet
        self.new = None         # the platforms this round is for, as the lists call them; None: all of them (Road.entries)
        self.folder = os.path.join(top, STATES_REL, self.name)
        self.request_dir = os.path.join(self.folder, "request")
        try:
            self.state = read(os.path.join(self.folder, "STATE.json"))
        except FileNotFoundError:
            self.state = dict(schema=1, runtime=runtime, version=version, steps={}, **({"round": round_} if round_ > 1 else {}))

    def on_phones(self):
        """Whether its request has lines for the phones: those the road follows and counts."""
        return any(p["lines"] for p in self.request["beside"]["phones"].values())

    def save(self, **changes):
        self.state.update(changes, at=time.strftime("%F %T"))
        write(os.path.join(self.folder, "STATE.json"), self.state)

    def did(self, step, **facts):
        self.state["steps"][step] = dict(at=time.strftime("%F %T"), **facts)
        self.save()
        log(f"{self.name}: {step}" + "".join(f", {k} {v}" for k, v in facts.items() if isinstance(v, (str, int)) and v != ""))

    def step(self, name):
        return self.state["steps"].get(name)

    def laid(self):
        """Whether a person put its lines, or the first of them, onto main: this script only follows those."""
        return bool(self.state.get("theirs") or (self.step("landed") or {}).get("by") == FOUND)

    def went_out(self):
        """Taken out by `drop` or for what its first nights did, on all its platforms: not replaced by a newer one, nor the pin now."""
        closed = self.state.get("closed")
        return bool(closed and (self.step("dropped") or self.state.get("out") or closed.startswith("with the first round: ")))

    @property
    def request(self):
        path = os.path.join(self.request_dir, "REQUEST.json")
        if not self.step("prepared") and not os.path.exists(path):      # taken out on a computer that never prepared it
            return dict(platforms={}, beside=dict(patch=None, twins=0, phones={}, device_steps=[]))
        return read(path)


def all_releases(top):
    """Each round of each release that has a folder here."""
    base = os.path.join(top, STATES_REL)
    out = []
    for n in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        if os.path.isfile(os.path.join(base, n, "STATE.json")):
            s = read(os.path.join(base, n, "STATE.json"))
            out.append(Release(top, s["runtime"], s["version"], s.get("round", 1)))
    return out


class Road:
    def __init__(self, top, dry=False):
        self.top, self.dry, self.notes, self.events = top, dry, [], []
        self.outs = {}          # (runtime, version): the platforms that have it, as the lists call them, None for all
        sys.path.insert(0, os.path.join(top, "scripts"))
        import dashboard_post
        import version_trigger
        self.dp, self.vt = dashboard_post, version_trigger
        self.other = dashboard_post.other.route(top)
        self.paths = self.local_paths()
        switch = os.path.join(top, "ops", "autopilot", "switch.json")
        self.sw, on = self.dp.load_switch(switch), self.dp.switches.read(switch).values     # this checkout's own file on top
        self.export_on = on["export_versions"]
        self.auto, self.auto_wrong = self.auto_for(on["beside_auto"])

    def auto_for(self, value):
        """({platform, as the lists call it: its phones, None for all} that the switch stands for, what is wrong with it). A name that
        is not known turns the whole switch off here: what was meant is not guessed."""
        if isinstance(value, bool):
            return dict.fromkeys(AUTO_NAMES.values()) if value else {}, ""
        names = []
        for name in value:
            platform, sep, phone = name.partition(":")
            names.append(AUTO_NAMES.get(platform, "?") + sep + phone)
            try:
                self.vt.named_on(self.path(self.top), names)
            except ValueError:
                return {}, (f"nothing lands by itself: beside_auto names {name!r}, which is none of {', '.join(AUTO_NAMES)}, "
                            "nor android:<a phone of the schedule>")
        return self.vt.named_on(self.path(self.top), names), ""

    # ------------------------------------------------------------ this computer

    def local_paths(self):
        try:
            doc = read(os.path.join(self.top, "ops", "local-paths.json"))
        except FileNotFoundError:
            doc = {}
        except ValueError as e:
            raise Held(f"ops/local-paths.json cannot be read ({e})", person=True) from None
        out = {k: v for k, v in doc.items() if isinstance(v, str)}
        out["checks_at_once"] = doc.get("checks_at_once", 1)
        if type(out["checks_at_once"]) is not int or not 1 <= out["checks_at_once"] <= 64:
            raise Held("checks_at_once in ops/local-paths.json is no number from 1 to 64", person=True)
        try:
            out["no_push"] = []
            for hours in doc.get("no_push", []):
                week = re.fullmatch(rf"({'|'.join(DAYS)}) (\d\d:\d\d)-(\d\d:\d\d)", hours) if isinstance(hours, str) else None
                begins, ends = (datetime.datetime.strptime(at, "%H:%M" if week else "%Y-%m-%d %H:%M") for at in (week.groups()[1:] if week else hours))
                if begins >= ends:
                    raise ValueError
                out["no_push"].append((week and DAYS.index(week[1]), begins, ends))
        except (TypeError, ValueError):
            raise Held('no_push in ops/local-paths.json is no list of "Sunday 10:00-12:00" or ["YYYY-MM-DD HH:MM", "YYYY-MM-DD HH:MM"], '
                       "the first before the second", person=True) from None
        folder = r"(?:~|/[A-Za-z0-9._-]+)(?:/[A-Za-z0-9._-]+)+"
        name, file = r"[A-Za-z0-9][A-Za-z0-9._@-]*", r"(?:/[A-Za-z0-9._-]+)+"
        road = doc.keys() & {"road_host", "road_host_dir", "road_host_quiet"}
        host = "road_host" if road else "page_host"
        if road and host not in doc:
            raise Held("road_host in ops/local-paths.json is missing", person=True)
        self.host, self.host_words = host, "the road host" if road else "the page host"
        for key, form in ((host, name), (host + "_dir", folder), (host + "_quiet", file), ("quiet_hours", file), ("quiet_mark", file), ("checks_host", name)):
            if (key in out or key in road) and (key not in out or not re.fullmatch(form, out[key]) or ".." in out[key]):
                raise Held(f"{key} in ops/local-paths.json cannot be used", person=True)
        if host in out and host + "_dir" not in out:
            raise Held(f"{host}_dir in ops/local-paths.json is missing", person=True)
        if "checks_host" in out and host not in out:
            raise Held("checks_host in ops/local-paths.json has the folders of page_host, which is missing", person=True)
        for key, usual, most in (("checks_free_gb", 0, 1024), ("checks_disk_gb", 0, 1024), ("checks_minutes", 240, 900),
                                 ("checks_host_minutes", 60, 900)):
            out[key] = doc.get(key, usual)
            if type(out[key]) is not int or not 0 <= out[key] <= most:
                raise Held(f"{key} in ops/local-paths.json is no number from 0 to {most}", person=True)
        return out

    def gap(self):
        """Wait while a timing run uses this computer: the file holds a line, and the process it names ("pid N") lives. One that
        goes on for longer than this waits is no failure of the release: it costs none of its tries."""
        path, limit = os.path.expanduser(self.paths.get("mac_timing_lock", "")), time.monotonic() + START_LIMIT_S
        while path:
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    line = fh.read(4096).strip()
            except OSError:
                return
            pid = re.search(r"\bpid[ =](\d+)\b", line)
            if not line or (pid and not self.alive(int(pid[1]))):
                return
            if time.monotonic() > limit:
                raise Waits(f"a timing run used this computer for {START_LIMIT_S // 60} minutes; the next tick asks again")
            time.sleep(2)

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True

    def git(self, *args, what="git", index=None, ok=(0,)):
        rc, out = self.dp.git(self.top, "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args, index=index, timeout=900)
        if rc not in ok:
            raise Held(f"{what} ({' '.join(out.split())[-160:]})")
        return out

    def show(self, commit, path=None):
        """The text of a file in a commit (or of a blob), None when it is not there. Line ends stay as they are."""
        route, repo = getattr(self, "other", None), self.top
        if route and not route.lost and path and path.startswith("results/raw/") and path.split("/")[2] in self.other_names():
            repo, commit = route.path, route.ref()
        p = subprocess.run(["git", "-C", repo, "cat-file", "blob", f"{commit}:{path}" if path else commit], capture_output=True, env=self.dp.git_env())
        text = p.stdout.decode("utf-8") if p.returncode == 0 else None
        if route and path in (self.dp.other.SUMMARY, "results/summary/beside-failures.csv"):
            return self.dp.other.table(self.top, path, text)
        return text

    def fetch(self):
        self.gap()
        self.git("fetch", "-q", "--no-tags", "--no-write-fetch-head", "--refmap=", "origin", f"+refs/heads/main:{OWN_REF}",
                 what="cannot fetch origin/main")
        if self.other and not self.other.lost and self.dp.other.origins(self.other.path):
            self.dp.other.git(self.other.path, "fetch", "-q", "--no-tags", "origin")
            self._other_names = self.dp.other.folders(self.top, True)
            self._rows = (None,)
        return self.dp.rev(self.top, OWN_REF)

    # ------------------------------------------------------------ read

    def named(self):
        """{runtime: the version a person named for it (`take`)}, until it has its folder."""
        path = os.path.join(self.top, NAMED_REL)
        return read(path) if os.path.exists(path) else {}

    def laid_build(self, tip, known):
        """The build of llama.cpp whose lines a person put onto main and that this checkout does not follow yet, or None: the newest one
        there, when it is newer than the pin and than what was here. It is followed beside whatever is new, and holds nothing up."""
        key = lambda version: self.vt.version_key(LLAMA, version)        # noqa: E731
        rc, out = self.dp.git(self.top, "grep", "-h", "-o", "-E", r"beside=b[0-9]+", tip, "--", "matrices")
        there = max((line.partition("=")[2] for line in out.split()), key=key, default=None) if rc == 0 else None
        before = max([self.llama_pin(tip), *(r.version for r in known.values() if r.runtime == LLAMA)], key=key)
        return there if there and key(there) > key(before) else None

    def turn(self, known, runtime, along=False):
        """The first day another version of RUNTIME may go beside the pin by itself, or None when it may today. It counts from the day
        the last one got there, whoever named it: its nights would be over before they began. One that has not got there yet keeps
        its place as long, from the day it was found. One that was taken out leaves its week to one more; when that one is taken out
        too, the next waits until the week of the first is over: what is wrong with both costs two tries, not one a night. A build that
        came along with a release of LiteRT-LM (llama_build) has a week only when ALONG. Lines that a person put onto main have none: a
        new version never waits for them."""
        there, days = {}, []
        for r in (r for r in known.values() if (along or not r.state.get("along")) and not r.laid()):
            if r.runtime == runtime and r.step("landed"):
                there.setdefault(r.version, []).append(r)
            elif r.runtime == runtime and r.step("found") and not r.state.get("closed"):
                days.append(r.step("found")["at"][:10])
        spans, week, tries = [], None, 0
        for rounds in there.values():
            at = [r.step("landed")["at"] for r in rounds]
            spans.append((min(at), max(at), all(r.went_out() for r in rounds)))
        for came, last, out in sorted(spans):
            if not week or datetime.date.fromisoformat(came[:10]) >= datetime.date.fromisoformat(week) + A_VERSION_EACH:
                week, tries = came[:10], 0
            tries += 1
        if spans and (not out or tries > 1):
            days.append(week if out else last[:10])
        first = datetime.date.fromisoformat(max(days)) + A_VERSION_EACH if days else datetime.date.min
        return first if first > now().date() else None

    def llama_build(self, found, known, tip):
        """FOUND with the build of llama.cpp the road goes on with. In this order: the one a person named (`take`), at once; while the
        last one has its week, that one; the project's newest named release, when it is newer than the pin and than what was here (or
        than one whose lines a person put onto main, laid_build: with nothing newer, that one);
        and when it has named none for a week, its newest build that is a day old. It names one every few weeks, and several builds
        come out a day. Before all but the first: a release of LiteRT-LM that was found since yesterday brings the newest build along, once,
        so that the page compares the newest of both. A named release does not wait for that one; the next newest build does."""
        builds, facts = found.pop("llama_builds", {}), found.setdefault("releases", {})
        release, about = found.pop(LLAMA, None), facts.pop(LLAMA, None) or {}
        key = lambda version: self.vt.version_key(LLAMA, version)        # noqa: E731
        mine = [r for r in known.values() if r.runtime == LLAMA and r.round == 1]
        before = max([self.llama_pin(tip), *(r.version for r in mine), *([self.laid] if self.laid else [])], key=key)
        last = max((r for r in mine if not r.state.get("closed")), key=lambda r: key(r.version), default=None)
        pick = last and (last.version, builds.get("builds", {}).get(last.version) or last.state.get("facts") or {})
        wait, wanted, newest = self.turn(known, LLAMA), self.first, builds.get("newest")
        since = str(now().date() - datetime.timedelta(days=1))
        litert = max((r.version for r in known.values() if r.runtime == "litert-lm" and not r.state.get("closed") and r.step("found")["at"][:10] >= since),
                     key=lambda version: self.vt.version_key("litert-lm", version), default=None)
        self.along = {}
        if wanted in builds.get("builds", {}):
            pick = wanted, builds["builds"][wanted]
        else:
            if wanted:
                self.notes.append(f"{LLAMA} {wanted} cannot be had yet: {builds.get('not_read', {}).get(wanted, 'the finder did not name it')}"[:200])
            if litert and newest and key(newest) > key(before) and all(r.state.get("along") != litert for r in mine):
                pick, self.along = (newest, builds["builds"][newest]), {newest: litert}
            elif release and key(release) > key(before):
                if wait:
                    self.notes.append(f"{LLAMA} {release} ({about.get('release')}) waits: one new version a week, the next from {wait}")
                else:
                    pick = release, about
            elif release and not self.turn(known, LLAMA, along=True) and about.get("published_at", "9")[:10] <= str(now().date() - A_VERSION_EACH):
                if not newest:
                    found.setdefault("not_read", {})[LLAMA] = builds.get("not_read", {}).get("the newest build", "the finder did not name it")
                elif key(newest) > key(before):
                    pick = newest, builds["builds"][newest]
        self.laid_facts = builds.get("builds", {}).get(self.laid)
        if self.laid and self.laid_facts is None:
            self.notes.append(f"the lines of {LLAMA} {self.laid} on main are not followed yet: "
                              f"{builds.get('not_read', {}).get(self.laid, 'the finder did not name it')}"[:200])
        elif self.laid and not pick:
            pick = self.laid, self.laid_facts
        if pick:
            found[LLAMA], facts[LLAMA] = pick
        return found

    def llama_pin(self, commit):
        return json.loads(self.show(commit, "environment.lock.json"))["arms"][LLAMA]["tag"]

    def upstream(self, tip, known):
        """What `version_trigger.py --upstream` reads: the newest version of each runtime that could be read now."""
        path, why = os.path.join(self.top, STATES_REL, "upstream.json"), "the finder wrote no file"
        self.first, self.laid = self.named().get(LLAMA), self.laid_build(tip, known)
        if os.path.exists(path):
            os.remove(path)         # never an old answer
        try:
            wanted = [tag for tag in dict.fromkeys((self.first, self.laid)) if tag]
            wanted += sorted({r.version for r in known.values() if r.runtime == LLAMA and r.version not in wanted and not r.state.get("closed")
                              and self.without_file(r.release, known.values())})
            p = subprocess.run([sys.executable, "-B", os.path.join(self.top, "scripts", "release_watch.py"), "--json", path,
                                "--llama-builds", *wanted], cwd=self.top, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=900)
            if p.returncode not in (0, 1):
                why = f"the finder ended with exit {p.returncode}"
        except (OSError, subprocess.TimeoutExpired) as e:
            why = type(e).__name__
        found = read(path) if os.path.exists(path) else dict(not_read={"any other runtime": why})
        found = self.llama_build(found, known, tip)
        for runtime, why in sorted(found.get("not_read", {}).items()):
            self.notes.append(f"the newest release of {runtime} is not known: {why}"[:200])
        return found

    def scan(self, tip, upstream):
        from pathlib import Path
        with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
            index = self.show(tip, "releases/index.json")
            if index is None:
                raise Held("origin/main has no releases/index.json", person=True)
            write(os.path.join(tmp, "index.json"), index)
            write(os.path.join(tmp, "upstream.json"), upstream)
            tree = self.vt.head_files(self.top, tip, Path(tmp).resolve())
            rows, _, _ = self.vt.scan(tree, os.path.join(tmp, "index.json"), os.path.join(tmp, "upstream.json"))
            self.mac_runtimes = set()
            if "mac" in self.auto:
                schedule = self.vt.read_json(tree / self.vt.pin_watch.SCHEDULE)
                for name in self.vt.mac_tables(schedule):
                    if (tree / name).is_file():
                        self.mac_runtimes.update(re.findall(r"^\s*mac\s+(\S+)", (tree / name).read_text(encoding="utf-8"), re.M))
        for runtime, row in rows.items():
            if "error" in row:
                self.notes.append(f"{runtime}: {row['error']}"[:160])
        return rows, index

    def releases(self):
        return all_releases(self.top)

    # ------------------------------------------------------------ prepare

    def places(self, rel):
        """The computers a preparation may run on, the first that is free takes it. One without checks is short, and the main host's.
        Where the checks of this release had to give way they do not begin a second time, but on the main host."""
        if self.host not in self.paths:
            return [Here(os.environ.get("BENCH_ROAD_HOME") or "~/.cache/edge-llm-bench/release-road")]
        home, own = self.paths[self.host + "_dir"] + "/road", self.paths.get("checks_host")
        first = own and not rel.state.get("theirs") and own not in rel.state.get("gave_way", [])
        main = There(self.paths[self.host], home, self.host_words)
        checks = There(own, home, "the computer for the checks", "the page host" if self.host == "page_host" else None)
        return [checks] * bool(first) + [main]

    def needs(self, rel, place):
        """What PLACE is asked before a preparation begins on it (free_here), {} for this computer and for a host that nobody keeps quiet."""
        files = {key: self.paths[name] for key, name in (("quiet", self.host + "_quiet"), ("hours", "quiet_hours"), ("mark", "quiet_mark")) if name in self.paths}
        light = bool(rel.state.get("theirs"))
        gb, disk = (0 if light else self.paths[key] for key in ("checks_free_gb", "checks_disk_gb"))
        minutes = LIGHT_MINUTES if light else self.paths["checks_minutes" if place.name == self.paths.get(self.host) else "checks_host_minutes"]
        return dict(files, minutes=minutes, gb=gb, **({"disk": disk} if disk else {})) if place.name and (files or gb or disk) else {}

    def mac_program_on_main(self, tip, runtime, version):
        """A published program or an entry on main needs no record from this computer."""
        mac = self.vt.mac_program
        if runtime in mac.OWN_BUILDS:
            entries = json.loads(self.show(tip, MAC_PINS) or "{}").get(mac.OWN_BUILDS[runtime], {})
            if entries.get(version):
                return True
        if runtime != "mlx-swift":
            try:
                mac.beside_archive(runtime, version, index=json.loads(self.show(tip, "releases/index.json")))
                return True
            except (KeyError, ValueError, TypeError):
                pass
        return False

    def programs(self, tip, runtime, version):
        """{platform: {label: entry}} of the release's programs for the machines of PROGRAM_PINS that the switch names, {} for a program
        that is on record on main. What cannot be used is a note, and that machine waits alone."""
        named, out = [], {}
        if runtime in self.mac_runtimes and runtime in self.vt.MAC_BESIDE_PROGRAMS:
            pin = self.vt.mac_versions(json.loads(self.show(tip, "environment.lock.json")))[runtime]
            if pin and not self.vt.at_least(runtime, pin, version):
                named.append("mac")
                if self.mac_program_on_main(tip, runtime, version):
                    out["mac"] = {}
        for platform in PROGRAM_PINS:
            if platform == "mac" or platform not in self.auto or runtime == "mlx-swift":
                continue
            named.append(platform)
            known = (json.loads(self.show(tip, PROGRAM_PINS[platform]) or "{}").get(runtime) or {}).items()
            if any(label == version or entry.get("tag") == version for label, entry in known):
                out[platform] = {}
        if set(named) == set(out):
            return out
        try:
            import release_programs
        except ImportError:
            return out
        def facts():        # what is wrong with the record of one machine holds that machine alone
            try:
                return release_programs.programs(self.top, runtime, version)
            except Exception as e:          # noqa: BLE001
                return dict.fromkeys(named, f"the programs of {runtime} {version} cannot be read: {type(e).__name__}: {e}")
        found = facts()
        if "linux" in named and "linux" not in {**found, **out} and "release_programs" in self.paths:      # its publisher's listing is asked
            try:
                said = subprocess.run([sys.executable, "-B", os.path.join(self.top, "scripts", "release_programs.py"), "linux", runtime, version],
                                      cwd=self.top, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                      errors="replace", timeout=180)
                found = facts() if said.returncode == 0 else {**found, "linux": said.stdout.strip()[-200:]}
            except (OSError, subprocess.TimeoutExpired) as e:
                found = {**found, "linux": f"no linux program of {runtime} {version}: {type(e).__name__}"}
        for platform in named:
            if platform in out:
                continue
            if isinstance(found.get(platform), str):
                self.notes.append(found[platform][:300])
            elif found.get(platform):
                if platform == "mac" and found[platform][version]["pinned"]["engine_version"] != pin:
                    self.notes.append(f"the Mac record of {runtime} {version} is for another pinned program")
                else:
                    out[platform] = found[platform]
            elif platform == "mac":
                self.notes.append(f"the Mac waits for a program with {runtime} {version}")
        return out

    def inputs(self, rel, index, upstream):
        """What the preparation reads besides the commit, kept: made again from the same inputs, the same commit gives the same
        patch, so a patch that differs says that main did."""
        folder = os.path.join(rel.folder, "inputs")
        if not os.path.isdir(folder):
            import hold_eta
            new = folder + ".new"
            shutil.rmtree(new, ignore_errors=True)
            os.makedirs(new)
            schedule = read(os.path.join(self.top, "ops/dashboard-v1/schedule.json"))
            logs = os.path.join(self.top, "logs", "dashboard-job")
            write(os.path.join(new, "lengths.json"), {k: {**hold_eta.history(logs, k), "by_day": self.hours_by_day(schedule, k)}
                                                       for k, d in schedule["devices"].items() if d["platform"] == "android"})
            write(os.path.join(new, "index.json"), index)
            if rel.runtime == LLAMA and upstream.get(LLAMA) != rel.version:       # a newer build goes on beside this one
                upstream = {**upstream, LLAMA: rel.version, "releases": {**upstream.get("releases", {}), LLAMA: rel.state.get("facts") or {}}}
            write(os.path.join(new, "upstream.json"), upstream)
            write(os.path.join(new, "programs.json"), {PROGRAM_PINS[p]: entries for p, entries in rel.state.get("programs", {}).items() if entries})
            write(os.path.join(new, "day.json"), time.strftime('"%F"\n'))
            last = self.last_checked()
            if last:
                shutil.copyfile(last, os.path.join(new, "last.json"))
            os.rename(new, folder)
        return folder

    def hours_by_day(self, schedule, key):
        """The hours in which this computer measures the phone by day (dashboard_job.week_hours): the request counts them as the job does."""
        path = self.local_paths().get("phone_day_hours")
        if not path:
            return []
        import dashboard_job
        try:
            return dashboard_job.week_hours(schedule, key, os.path.expanduser(path))
        except ValueError as e:
            raise Held(f"the phones' hours by day cannot be read ({e})", person=True) from None

    def last_checked(self):
        """The newest request here whose checks say how long each took, or None: the short ones run first in the next preparation."""
        found = []
        for rel in self.releases():
            path = os.path.join(rel.request_dir, "REQUEST.json")
            try:
                if any(isinstance(tree, dict) and tree.get("took") for tree in read(path)["checks"].values()):
                    found.append((os.path.getmtime(path), path))
            except (OSError, ValueError, KeyError, AttributeError, TypeError):
                continue            # none yet, or damaged: a length is a help, and never worth a preparation
        return max(found)[1] if found else None

    def scope(self, rel):
        """What REL's request is for (version_trigger.py --on), None for everything that can run it. Where the switch stands for the phones,
        their lines are a request of their own, so that nothing of another platform holds them."""
        if rel.state.get("on") or rel.state.get("theirs"):
            return rel.state.get("on") or rel.state["theirs"]
        if "android" in self.auto and rel.runtime in PHONE_RUNTIMES and (rel.new is None or "android" in rel.new):
            phones = self.auto["android"]
            return ["android"] if phones is None else [f"android:{phone}" for phone in phones]
        if rel.round > 1 and rel.new:
            return sorted(rel.new - {"mac"}) or None
        return None

    def over(self, rel, tip):
        """The older releases of REL's runtime whose lines beside the pin leave when REL's come: those this script put there."""
        key, mine = (lambda version: self.vt.version_key(rel.runtime, version)), {}      # noqa: E731
        for r in self.releases():
            if r.runtime == rel.runtime and key(r.version) < key(rel.version) and r.step("landed"):
                mine[r.version] = mine.get(r.version, True) and r.step("landed")["by"] != FOUND
        return sorted((v for v, own in mine.items() if own and self.lines_on(Release(self.top, rel.runtime, v), tip)), key=key)

    def before_lines(self, rel, tip):
        """TIP; or, when a person put REL's lines onto main before there was a request for them, TIP without those lines (without), and
        the request is for what they are for: a request made on TIP has no line to add, so no night would be followed."""
        lines = [ln for found in self.lines_on(rel, tip).values() for ln in found] if rel.round == 1 and not rel.state.get("sending") else []
        if not lines:
            if rel.state.get("theirs"):
                rel.save(theirs=None)       # they are gone again
            return tip
        from validate_cells import parse_exclude_on, parse_line
        phones = [key for key, d in json.loads(self.show(tip, "ops/dashboard-v1/schedule.json"))["devices"].items() if d["platform"] == "android"]
        names, on = set(phones), set()
        for platform, _, _, _, opts in (parse_line(ln.partition("#")[0].strip()) for ln in lines):
            on.add(platform)
            out = parse_exclude_on(opts["exclude-on"]) if platform == "android" and "exclude-on" in opts else {}
            names -= {key for key in phones if platform == "android" and out.get(key) != self.vt.NOT_NAMED}
        # NAMES: the phones that no line is for
        named = [f"android:{key}" for key in phones if key not in names] if names and "android" in on else ["android"] * ("android" in on)
        rel.save(theirs=sorted([*named, *(on - {"android"})]))
        return self.without(rel, tip)

    def without(self, rel, tip):
        """A commit on TIP that takes REL's lines out of the lists and leaves its builds: for this computer and the remote computer alone, it is
        never pushed. The commit before the lines would do as well, had the lists and the scripts not changed since then."""
        made = rel.state.get("without") or {}
        if made.get("tip") != tip:
            files = {name: rows_out(self.show(tip, name), rel.runtime, rel.version)[0] for name in self.lines_on(rel, tip)}
            with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
                made = dict(tip=tip, commit=self.changed(tip, files, f"The lists without {rel.runtime} {rel.version}, to prepare it\n", tmp))
            self.git("update-ref", ONLY_HERE + rel.release, made["commit"])
            rel.save(without=made)
        return made["commit"]

    def as_it_stands(self, rel, request):
        """REQUEST with the numbers of what a person put onto main: that is all that is followed."""
        from dashboard_plan import plan_entries
        from validate_cells import parse_exclude_on, parse_line
        tip = self.dp.rev(self.top, OWN_REF)
        there = {name: [parse_line(ln.partition("#")[0].strip()) for ln in lines] for name, lines in self.lines_on(rel, tip).items()}
        for platform, stats in request["platforms"].items():
            stats["twins"] = sum(line[0] == platform for lines in there.values() for line in lines)
        request["beside"]["twins"] = sum(map(len, there.values()))
        devices = json.loads(self.show(tip, "ops/dashboard-v1/schedule.json"))["devices"]
        for key, phone in request["beside"]["phones"].items():
            phone["lines"] = len({tuple(map(str, line)) for name in {entry["cells"] for entry in plan_entries(devices[key])} for line in there.get(name, ())
                                  if line[0] == "android" and key not in (parse_exclude_on(line[4]["exclude-on"]) if "exclude-on" in line[4] else ())})
            phone["wanted"] = []
        return request

    def first_lines(self, rel, tip):
        """The commit that brought the first of REL's lines that are on main at TIP: more of them may have come later."""
        for commit in self.git("log", "--format=%H", f"-Sbeside={rel.version}", tip, "--", "matrices").split():
            if not self.lines_on(rel, f"{commit}^"):
                return commit
        raise Held(f"no commit is found that brought the lines of {rel.version} onto main")

    def made_at(self, rel, tip):
        """The commit of main that REL is prepared at: TIP, or the one of the preparation that goes on, until its END has been read. One
        that takes longer than a tick would begin anew after every commit, and none would ever be read. Lines that a person has put
        onto main or taken out since then need another one."""
        begun = (rel.state.get("run") or {}).get("main")
        if not begun or rel.round == 1 and bool(self.lines_on(rel, begun)) != bool(self.lines_on(rel, tip)):
            return tip
        return begun

    def run(self, rel, tip, folder, approved=None, leave=()):
        """One preparation at TIP, without the checks that LEAVE names -> (END, the folder it brought back or None). One that has begun
        goes on to its end under its own name, though this checkout has got newer code since."""
        on = rel.request.get("on") if approved else self.scope(rel)
        job = dict(runtime=rel.runtime, version=rel.version, round=rel.round, base=tip, at_once=self.paths["checks_at_once"], date=read(os.path.join(folder, "day.json")),
                   on=on, over=self.over(rel, tip), approved=approved, **({"leave": leave} if leave else {}), checks=not rel.state.get("theirs"), look=rel.state.get("look", 0), url=self.git("remote", "get-url", "origin", what="the checkout has no origin").strip())
        with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
            for n in ("index.json", "upstream.json", "lengths.json", "programs.json"):
                shutil.copyfile(os.path.join(folder, n), os.path.join(tmp, n))
            last = os.path.join(rel.request_dir, "REQUEST.json") if approved else os.path.join(folder, "last.json")
            if os.path.isfile(last):
                shutil.copyfile(last, os.path.join(tmp, "last.json"))
            shutil.copyfile(os.path.abspath(__file__), os.path.join(tmp, "road.py"))
            write(os.path.join(tmp, "job.json"), job)
            made, begun = rel.state.get("without") or {}, rel.state.get("run") or {}
            run = f"{rel.name}-{tip[:12]}-{sha(b''.join(open(os.path.join(tmp, n), 'rb').read() for n in sorted(os.listdir(tmp))))[:12]}"
            if made.get("commit") == tip:       # origin does not have it
                self.git("bundle", "create", "-q", os.path.join(tmp, "base.bundle"), ONLY_HERE + rel.release, f"^{made['tip']}")
            if begun.get("main") == tip and begun["name"] != run and any(
                    place.name == begun.get("on") and place.look(begun["name"]) != "absent" for place in self.places(rel)):
                run = begun["name"]
            place = self.begin(rel, tip, run, tmp, self.places(rel))
        if (rel.state.get("run") or {}).get("name") != run:
            rel.save(run=dict(name=run, since=time.time(), on=place.name, main=made["tip"] if made.get("commit") == tip else tip), full=None)

        def was_read():
            rel.save(run={key: value for key, value in rel.state["run"].items() if key != "main"})
        limit = time.monotonic() + TICK_S
        while True:
            found = place.look(run)
            if isinstance(found, dict) and found.get("kind") == GAVE_WAY:
                place.forget(run)
                own = place.name == self.paths.get("checks_host")
                rel.save(run=None, gave_way=sorted({*rel.state.get("gave_way", []), place.name}))
                words = f"the checks gave way on {place.words}: {found['why']} ({plural(found['ended'], 'check')} had ended)"
                if not own:
                    raise Waits(f"{words}; all of them begin again when it is free")
                self.events.append(f"{words}; all of them begin again on {self.host_words}")
                return self.run(rel, tip, folder, approved, leave)
            if isinstance(found, dict):
                break
            if found == "gone":
                was_read()
                place.forget(run)
                raise Held(f"the preparation on {place.words} was cut short")
            # left running each time: the next tick finds it, or its end, there
            if any(os.path.exists(os.path.join(r.folder, WISH)) for r in self.releases()):
                raise Waits(f"the preparation goes on on {place.words}; first a person takes a release out")
            late = time.time() - rel.state["run"]["since"] > HOST_LIMIT_S
            if late or time.monotonic() > limit:
                steps = at_work(place.log(run))
                words = f": {', '.join(steps[:3])}" if steps else ""
                if late:
                    raise Held(f"no end of the preparation on {place.words} after {HOST_LIMIT_S // 3600} h, at work{words}")
                raise Waits(f"the checks go on on {place.words}, at work{words}; looked at again at the next tick")
            time.sleep(float(os.environ.get("BENCH_ROAD_POLL_S", 60)))
        if found["rc"] != 0:
            kept = os.path.join(rel.folder, "preparation.log")      # its last line is cut short in the ledger, and the next try starts afresh
            write(kept, place.log(run))
            was_read()
            place.forget(run)
            raise Held(f"the preparation failed: {found['why']}; all of it: {os.path.relpath(kept, self.top)}")
        if found["kind"] == "none":
            was_read()
            place.forget(run)
            return found, None
        self.gap()
        back = os.path.join(rel.folder, "back")
        shutil.rmtree(back, ignore_errors=True)
        place.bring(run, back)
        sums = read(os.path.join(back, "SUMS.json"))
        wrong = [n for n in sums if not os.path.isfile(os.path.join(back, n)) or digest(os.path.join(back, n)) != sums[n]]
        if wrong:
            raise Held(f"the request came back damaged: {', '.join(sorted(wrong)[:3])}")
        was_read()
        return found, back

    def prepare(self, rel, tip, index, upstream):
        t0, idle = time.monotonic(), rel.state.get("idle")
        if idle and idle.get("on") == self.scope(rel) and not self.moved(idle["base"], tip):
            raise Waits(idle["why"])        # main is as it was when nothing could run: not asked of the host again
        end, back = self.run(rel, tip, self.inputs(rel, index, upstream))
        if not back:
            shutil.rmtree(os.path.join(rel.folder, "inputs"))
            there = sum(map(len, self.lines_on(rel, self.dp.rev(self.top, OWN_REF)).values())) if rel.round == 1 else 0
            why = end["why"] + "; looked at again at the next tick"
            if not there and rel.runtime == "litert-lm":        # all that decides it is on main, the release index too
                why = end["why"] + "; looked at again when main has changed"
                rel.save(idle=dict(base=tip, why=why, on=self.scope(rel)))
            raise Waits(f"{plural(there, 'line')} on main run{'s' if there == 1 else ''} it beside the pin already, by a person" if there else why)
        self.take_in(rel, back, t0)

    def take_in(self, rel, back, t0):
        """The request that came back in the place of the one before, which is kept with its word."""
        self.vt.verify_patches(self.path(back), read(os.path.join(back, "REQUEST.json")))
        if rel.state.get("theirs"):
            write(os.path.join(back, "REQUEST.json"), self.as_it_stands(rel, read(os.path.join(back, "REQUEST.json"))))
        if os.path.isdir(rel.request_dir):
            n = 1
            while os.path.exists(f"{rel.request_dir}-{n}"):
                n += 1
            os.rename(rel.request_dir, f"{rel.request_dir}-{n}")
        os.rename(back, rel.request_dir)
        rel.state["checked"] = dict(base=rel.request["base"], look=rel.state.get("look", 0))
        self.near_limits(rel, (rel.request.get("checks") or {}).get("beside"))
        rel.did("prepared", base=rel.request["base"], minutes=round((time.monotonic() - t0) / 60), lines=rel.request["beside"]["twins"])

    @staticmethod
    def path(folder):
        from pathlib import Path
        return Path(folder)

    # ------------------------------------------------------------ word

    def allowed(self, rel):
        """Who allowed the lines beside: a person, the switch, or None."""
        word = os.path.join(rel.request_dir, "WORD.json")
        if os.path.exists(word):
            said = read(word)
            patches = self.vt.verify_patches(self.path(rel.request_dir), rel.request)
            if (not isinstance(said.get("by"), str) or not said["by"].strip()
                    or said.get("request_sha256") != digest(os.path.join(rel.request_dir, "REQUEST.json")) or said.get("patches") != patches):
                raise Held("WORD.json is not for this request: approve it again", person=True)
            return said["by"].strip()
        return SWITCH if self.auto and not self.limits(rel) else None

    def limits(self, rel):
        """Why the switch does not cover this change, or None: it needs a person's word then."""
        lines = [p for p, stats in rel.request["platforms"].items() if stats["twins"]]
        by_hand = [p for p in lines if p in self.vt.BY_HAND.get(rel.runtime, ())]
        if by_hand:
            return f"the {', '.join(by_hand)} lines need a hand before the push"
        phones = self.auto.get("android")
        others = [p for p in lines if p not in self.auto] + [
            key for key, p in rel.request["beside"]["phones"].items() if p["lines"] and phones is not None and key not in phones]
        if others:
            return f"it has lines for {', '.join(others)}, which the switch does not name"
        more = [n for n in self.patched(rel) if n not in SWITCH_BUILDS and not (n.startswith("matrices/") and n.endswith(".cells"))]
        if more:
            return f"it changes {', '.join(more)} too"
        if (rel.state.get("checked") or {}).get("look", 0) != rel.state.get("look", 0):
            return None         # they spoke against the lines: they run again before anything lands (land), and this is asked once more then
        found = self.checks_pass(rel)
        with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
            path, base = self.path(tmp) / "workflow.yml", (rel.state.get("checked") or {}).get("base") or rel.request["base"]
            path.write_text(self.show(base, WORKFLOW), encoding="utf-8")
            steps = [self.vt.title(step) for _, step in self.vt.workflow_steps(path)]
        ran, lists = (lambda step: found.get("groups", {}).get(step, [step])), step_lists(self.show(base, STEP_LISTS))
        # a step that ran by its groups: each of them has to be there, and each stands where the step stands in the lists
        return uncovered(found, [one for step in steps for one in ran(step)],
                         lists and {name: {one: why for step, why in rows.items() for one in ran(step)} for name, rows in lists.items()})

    # ------------------------------------------------------------ land

    def moved(self, base, tip):
        """The files outside results/ that differ between the two commits (another history counts as moved)."""
        if base == tip:
            return []
        if self.dp.git(self.top, "merge-base", "--is-ancestor", base, tip)[0] != 0:
            return ["(another history)"]
        return self.git("diff", "--name-only", "--no-renames", base, tip, "--", ".", ":(exclude)results",
                        what="cannot compare the commits").split("\n")[:-1]

    def near_limits(self, rel, checks):
        """A check that came close to what a check may use is named once for a release, before it holds every one of them."""
        near = checks.get("near_limit", []) if isinstance(checks, dict) else []
        if near and not rel.state.get("near_limit"):
            rel.state["near_limit"] = near
            self.told(rel, rel.request["base"], f"{plural(len(near), 'check')} came close to a limit, past which no release goes onto main: "
                      + "; ".join(f"{row['step']} ({row['used']})" for row in near))

    def checks_pass(self, rel):
        """The checks of the tree with the beside patch, at the commit it was last checked on; Held when they do not carry it."""
        request, again = rel.request, rel.state.get("checked") or {}
        if request["beside"]["validator"]["rc"] != 0:
            raise Held("the cells validator refuses the lists with the new lines", person=True)
        if not isinstance(request["checks"].get("base"), dict) or not isinstance(request["checks"].get("beside"), dict):
            raise Held("the request was made without checks", person=True)
        found = again.get("beside") or request["checks"]["beside"]
        without = again.get("without") or request["checks"]["base"]
        against = self.vt.red_checks(dict(checks=dict(base=without, beside=found)), "beside")
        if against:
            rel.save(look=rel.state.get("look", 0) + 1)         # the next try runs them again
            raise Held(f"the checks speak against the new lines: {'; '.join(against)[:250]}")
        return found

    def wishes(self):
        """The `drop` commands typed while a tick worked, done now; what cannot be pushed yet stays for the next tick."""
        for rel in self.releases():
            path = os.path.join(rel.folder, WISH)
            if not os.path.exists(path):
                continue
            wish, self.events = read(path), []
            try:
                self.drop(rel, wish["why"], "a person", wish["platform"])
            except (Waits, Held) as e:
                self.notes.append(f"{rel.name}: a person takes it out: {e}")
                continue
            self.close(rel, wish["why"], wish["platform"])
            os.remove(path)
            self.notes.append(f"{rel.name}: a person took it out: " + "; ".join(self.events or ["its lines are not in the lists"]))

    def land(self, rel, by):
        for n in range(ROUNDS):
            if any(os.path.exists(os.path.join(r.folder, WISH)) for r in self.releases() if r.release == rel.release):
                raise Waits("nothing goes onto main: a person takes it out")
            tip = self.fetch()
            if self.find_landed(rel, tip):
                return
            self.hold_landing(rel, tip)     # before an hour of checks for a push that may not be; asked again right before it
            checked = rel.state.get("checked") or dict(base=rel.request["base"], look=0)
            if self.moved(checked["base"], tip) or checked["look"] != rel.state.get("look", 0):
                self.again(rel, tip)
                by = self.allowed(rel)          # another patch than the one the word was for has none
                if not by:
                    raise self.ask(rel, "main changed the lists, so this is a new request; ")
                continue
            found = self.checks_pass(rel)
            commit = self.beside_commit(rel, tip, found)
            builds = {n: added_builds(self.show(tip, n), self.show(commit, n), registry_key(n, rel.runtime)) for n in SWITCH_BUILDS
                      if self.show(tip, n) != self.show(commit, n)}
            if self.send(rel, commit, tip, "landed", by=by, lines=rel.request["beside"]["twins"], builds=builds,
                         checks=f"{found['passed']} of {found['total']}", **({"earlier": checked["earlier"]} if checked.get("earlier") else {}),
                         not_here=found.get("not_here", []), on_main=reds(found)[1]):
                return
        raise Held(f"main moved {ROUNDS} times while the change was made ready")

    def passed_long(self, rel):
        """What every check said the last time -> (dict(without, beside), those that took AGAIN_S or longer and passed, or were red by
        chance). None of them while a check speaks against the lines: then all run again."""
        checked, made = rel.state.get("checked") or {}, rel.request["checks"]
        said = dict(without=checked.get("without") or made.get("base"), beside=checked.get("beside") or made.get("beside"))
        if not all(isinstance(side, dict) for side in said.values()) or self.vt.red_checks(
                dict(checks=dict(base=said["without"], beside=said["beside"])), "beside"):
            return said, []
        _, own, others = reds(said["beside"])
        odd = {*own, *others, *said["without"]["failed_steps"], *(step for side in said.values() for step in side.get("not_here", []))}
        return said, [step for step, seconds, _ in said["beside"].get("took", []) if seconds >= AGAIN_S and step not in odd]

    def again(self, rel, tip):
        """The patch made again at TIP from the same inputs: its checks there when it is the same, else a new request. The long checks
        that have passed do not run once more: main can move faster than they end."""
        t0, tip = time.monotonic(), self.made_at(rel, tip)
        approved, (said, leave) = rel.request["beside"]["sha256"], self.passed_long(rel)
        end, back = self.run(rel, tip, os.path.join(rel.folder, "inputs"), approved, leave)
        if not back:
            raise Waits(f"main moved, and now {end['why']}")
        if end["kind"] == "request":
            self.take_in(rel, back, t0)
            return
        checks = read(os.path.join(back, "CHECKS.json"))
        if checks["base"] != tip or checks["patch"] != approved:
            raise Held("the checks that came back are of another commit or patch")
        shutil.copyfile(os.path.join(back, "checks-beside.txt"), os.path.join(rel.folder, f"checks-beside-{tip[:9]}.txt"))
        shutil.rmtree(back)
        if left := checks["beside"].get("left_out"):
            before, of = rel.state.get("checked") or {}, {one: step for step, ones in checks["beside"].get("groups", {}).items() for one in ones}
            checks["earlier"] = dict(on=(before.get("earlier") or {}).get("on") or before.get("base") or rel.request["base"],
                                     checks=len(left), steps=sorted({of.get(name, name) for name in left}))
            checks.update({side: together(said[side], checks[side]) for side in said})
        rel.state["checked"] = dict(checks, look=rel.state.get("look", 0))
        rel.did("checked again", base=tip, minutes=round((time.monotonic() - t0) / 60))

    def begin(self, rel, tip, run, folder, places):
        """The computer that RUN is on: the one where it was found, else the first of PLACES that is free, and it begins there."""
        begun, limit = rel.state.get("run") or {}, time.monotonic() + START_LIMIT_S
        if begun.get("name") == run:            # without an answer from that one it is not begun a second time on the other
            places = [p for p in places if p.name == begun.get("on") and p.look(run) != "absent"] or places
        while True:
            why = []
            looks = [(place, place.look(run)) for place in places]
            for place, found in looks:
                if found not in ("absent", None):
                    return place
            self.gap()
            for place, found in looks:
                ask = self.needs(rel, place)
                said = place.busy(ask) if found else NO_ANSWER
                if not said:
                    write(os.path.join(folder, "free.json"), ask)
                    place.start(run, folder)
                    rel.state["run"] = None     # its time counts from now, also when one of this name was cut short before
                    log(f"{rel.name}: preparing at {tip[:9]} on {place.words} (run {run})")
                    return place
                why.append(f"{place.words}: {said}")
            if time.monotonic() > limit:
                words = f"nothing was prepared: {'; '.join(why)}"
                if all(NO_ANSWER in said for said in why):
                    raise Held(words)
                if not rel.state.get("full"):
                    rel.save(full=True, pushes=[*rel.state.get("pushes", []), dict(
                        at=time.strftime("%F %T"), commit=None, words=f"its checks wait for a computer that is free for them: {'; '.join(why)}")])
                raise Waits(words + "; looked at again at the next tick")
            time.sleep(float(os.environ.get("BENCH_ROAD_POLL_S", 60)))

    def patched(self, rel):
        """{file: (blob before, blob after)} of the beside patch at the commit its request was made at, where it gives the very tree
        that was checked."""
        request, path = rel.request, os.path.join(rel.request_dir, "beside.patch")
        if digest(path) != request["beside"]["sha256"]:
            raise Held("beside.patch is not the one in the request", person=True)
        with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
            index = os.path.join(tmp, "index")
            self.git("read-tree", request["base"], index=index, what="cannot read the request's base")
            self.git("apply", "--cached", path, index=index, what="the beside patch does not go onto its own base")
            tree = self.git("write-tree", index=index).strip()
        if tree != request["beside"]["tree"]:
            raise Held("beside.patch does not give the tree that was checked", person=True)
        out = {}
        for line in self.git("diff-tree", "-r", "--no-renames", "--no-abbrev", request["base"], tree).split("\n")[:-1]:
            facts, name = line.split("\t", 1)
            before_mode, after_mode, before, after, kind = facts[1:].split()
            if kind != "M" or before_mode != after_mode:
                raise Held(f"the beside patch does more to {name} than change its text", person=True)
            out[name] = before, after
        return out

    def beside_commit(self, rel, tip, checks):
        """The commit of the approved patch on TIP. The files the patch changes must be the ones it was made from, and come out as
        the ones that were checked, blob for blob."""
        path = os.path.join(rel.request_dir, "beside.patch")
        blobs, request = self.patched(rel), rel.request
        with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
            index = os.path.join(tmp, "index")
            self.git("read-tree", tip, index=index, what="cannot read the tree of origin/main")
            self.git("apply", "--cached", path, index=index, what="the beside patch does not go on")
            tree = self.git("write-tree", index=index).strip()
            for name, (before, after) in blobs.items():
                if (self.dp.rev(self.top, f"{tip}:{name}"), self.dp.rev(self.top, f"{tree}:{name}")) != (before, after):
                    raise Held(f"{name} is not the file the patch was made from")
            self.beside_only(rel, tip, tree, set(blobs), over=request["beside"].get("over"))
            phones = [p["display"] for k, p in request["beside"]["phones"].items() if p["lines"] and k not in self.dp.other.keys(self.top)]
            # the same sentences for every release; STATE.json lists the checks
            message = (f"Weekly lists: {rel.runtime} {rel.version} beside the pinned {request['pinned']}\n\n"
                       f"Lines: {request['beside']['twins']}. Files: {len(request['beside']['files'])}.\n"
                       + "".join(f"Phone: {phone}\n" for phone in phones)
                       + "".join(f"Out of the lists in their place: {rel.runtime} {tag}. Its lines: {n}.\n"
                                 for tag, n in request["beside"].get("over", {}).get("lines", {}).items()) +
                       f"The {rel.runtime} {rel.version} lines run in the same session as the pinned lines before them. The pins, the pinned\n"
                       "lines and their numbers do not change. This takes the lines out again:\n"
                       f"python3 scripts/release_road.py drop {rel.release}\n"
                       f"Checks on this change: {checks['passed']} passed, all: {checks['total']}.\n"
                       + (f"{rel.state['checked']['earlier']['checks']} of the longer ones ran with these lines on an earlier commit, "
                          f"{rel.state['checked']['earlier']['on'][:9]}.\n" if (rel.state.get("checked") or {}).get("earlier") else "")
                       + ("CI runs those that need another computer.\n" if checks.get("not_here") else "")
                       + ("Some are not steady, with the lines or without.\n" if reds(checks)[0] else "")
                       + ("The others fail without it too.\n" if any(reds(checks)[1:]) else ""))
            return self.commit(tip, index, message, tmp)

    def builds_to_drop(self, rel, tip, files):
        """{file: the builds that a landing of the release added and nothing on main needs}: no record names their version, no line runs
        them. Put the files without those entries into FILES. Each round has its own landing."""
        out, added, missing = {}, {}, set()
        for r in (r for r in self.releases() if r.release == rel.release):
            landed = r.step("landed") or {}
            for name, labels in (landed.get("builds") or {}).items():
                added.setdefault(name, []).extend(labels)
                if name == MAC_PINS and registry_key(name, rel.runtime) not in json.loads(self.show(landed["commit"] + "^", name)):
                    missing.add(name)
        for name, labels in added.items():
            rows = self.rows(tip, "mac" if name == MAC_PINS else None)
            if any(r["runtime"].startswith(rel.runtime) and (of_release(r["engine_version"], rel.version) or of_release(r.get("engine_stamped"), rel.version))
                   for r in rows):
                continue
            lists = self.git("ls-tree", "--name-only", tip, "matrices/").split()
            texts = [files.get(n) or self.show(tip, n) for n in lists if n.endswith(".cells")]
            text = self.show(tip, name)
            here = [platform for platform, registry in PROGRAM_PINS.items() if registry == name]     # its lines name the release alone
            key = registry_key(name, rel.runtime)
            if here and any(rows_out(t, rel.runtime, rel.version, here)[1] for t in texts if t):
                continue
            # A phone can still name engine-build=b... after the Mac's llama.cpp lines have gone.
            free = [x for x in labels if x in json.loads(text).get(key, {})
                    and (name == MAC_PINS or not any(re.search(rf"\bengine-build={re.escape(x)}(?!\S)", t) for t in texts if t))]
            if free and (after := builds_out(text, key, free, name in missing)):
                files[name] = after
                out[name] = free
        return out

    def beside_only(self, rel, old, new, expected=None, over=None):
        names = self.git("diff", "--name-only", "--no-renames", old, new, what="cannot compare the trees").split("\n")[:-1]
        if expected is not None and set(names) != expected:
            raise Held(f"the change touches {', '.join(sorted(set(names) ^ expected)[:3])} besides the patch's files", person=True)
        why = only_beside({n: self.show(old, n) for n in names}, {n: self.show(new, n) for n in names}, rel.runtime, rel.version, over)
        if why:
            raise Held(f"not only lines beside the pin: {why}", person=True)

    def changed(self, tip, files, message, tmp):
        """A commit on TIP with FILES, {name: its new text}."""
        index = os.path.join(tmp, "index")
        self.git("read-tree", tip, index=index)
        for n, (name, text) in enumerate(files.items()):
            path = os.path.join(tmp, f"file{n}")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            blob = self.git("hash-object", "-w", "--no-filters", path).strip()
            mode = self.git("ls-tree", tip, "--", name).split()[0]
            self.git("update-index", "--cacheinfo", f"{mode},{blob},{name}", index=index)
        return self.commit(tip, index, message, tmp)

    def commit(self, tip, index, message, tmp):
        path = os.path.join(tmp, "message")
        write(path, message)
        new, why = self.dp.make_index_commit(self.top, index, tip, path)
        if not new:
            raise Held(f"no commit: {why}")
        return new

    def waiting(self):
        """[(name, its patch, words about when it lands)] of the other prepared pin moves that are neither on main nor taken back."""
        folder, out = os.path.expanduser(self.paths.get("pending_moves", "")), []
        if not folder:
            return out
        try:
            names = sorted(n[:-len(".ready")] for n in os.listdir(folder) if n.endswith(".ready"))
        except OSError as e:
            raise Held(f"pending_moves cannot be read ({type(e).__name__}), so whether another move waits is unknown") from None
        for name in names:
            if any(os.path.exists(os.path.join(folder, f"{name}.{end}")) for end in ("landed", "restored")):
                continue
            facts = self.move_facts(os.path.join(folder, name + ".ready"))
            patch = os.path.expanduser(facts.get("patch", ""))
            day = facts.get("monday", "")
            if re.fullmatch(r"\d{4}-\d\d-\d\d", day) and day < time.strftime("%F"):
                raise Waits(f"held: {name} was to land by {day} and nothing says whether it did: a person puts {name}.landed or "
                            f"{name}.restored beside {name}.ready", person=True)
            out.append((name, patch, f" (it lands by {day})" if day else ""))
        return out

    def evening(self, rel, tip):
        """(the start of the evening step, when its night's last firing has its lists, the first night of lines that land then)
        while lines must not land, else None. The evening step reads the lists once, at its start, and sends the builds they
        name. The nights read them again: with a line that came in between they would name a build that is not on the phone,
        and leave the whole list out, the pinned lines too."""
        schedule = json.loads(self.show(tip, "ops/dashboard-v1/schedule.json") or "{}")
        phones = {k for k, p in rel.request["beside"]["phones"].items() if p["lines"]}
        firings = [slot["at"] for slot in schedule.get("slots", []) if slot.get("only") in phones]
        window, at = schedule.get("evening_send") or {}, now()
        if not firings or not window.get("from"):
            return None                 # nothing sends a build in the evening
        for day in (at.date() - datetime.timedelta(days=1), at.date()):
            time_of = lambda text: datetime.datetime.combine(       # noqa: E731
                day + datetime.timedelta(days=text < window["from"]), datetime.time.fromisoformat(text))
            begins, ends = time_of(window["from"]), max(map(time_of, firings)) + AFTER_FIRING
            if begins - BEFORE_EVENING <= at < ends:
                return begins, ends, time_of(min(firings)) + datetime.timedelta(days=1)
        return None

    def quiet_hours(self):
        for day, begins, ends in self.paths["no_push"]:
            if day is not None:         # every week on that day
                if now().weekday() != day:
                    continue
                begins, ends = (datetime.datetime.combine(now().date(), at.time()) for at in (begins, ends))
            if begins <= now() < ends:
                raise Waits(f"held: nothing is pushed from {begins:%m-%d %H:%M} to {ends:%m-%d %H:%M} (no_push in ops/local-paths.json); "
                            "tried again at the first tick after it")

    def hold_landing(self, rel, tip):
        """No line goes onto main between an evening step and the last firing of its night, nor in hours without a push, nor while
        a prepared move waits whose patch goes on now and does not provably do so after the lines."""
        self.quiet_hours()
        night = self.evening(rel, tip)
        if night:
            begins, ends, first = night
            raise Waits(f"held: too late for the evening step of {begins:%m-%d %H:%M}, which sends the builds of this night; with these lines "
                        f"on main the night would leave their lists out. They go onto main at the first tick from {ends:%m-%d %H:%M} on, "
                        f"and run from the night of {first:%m-%d %H:%M}")
        moves = self.waiting()
        if moves:
            with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
                lines = self.goes_on(tip, os.path.join(rel.request_dir, "beside.patch"), tmp, "lines")
            if lines and lines[0] == 0:     # else main changed these lists: the patch is made again there first
                self.hold_moves(rel, moves, tip, lines[1], "with")

    def hold_drop(self, rel, tip, commit):
        """Lines go out while a prepared move waits only when its patch provably goes on after COMMIT as it does on TIP."""
        self.quiet_hours()
        self.hold_moves(rel, self.waiting(), tip, commit, "without")

    def hold_moves(self, rel, moves, tip, tree, how):
        """Held unless the patch of each of the MOVES goes onto TREE, main WITH these lines or WITHOUT them, as it goes onto TIP. One
        that does not go onto TIP either is made again before it lands, on the main of that day: these lines make it no worse."""
        for name, patch, until in moves:
            if self.lacks(name, patch):
                raise Waits(f"held: {name} waits to go onto main{until} and {self.lacks(name, patch)}, so whether it still applies "
                            f"{how} these lines is unknown; tried again at the next tick")
            with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
                alone, after = self.goes_on(tip, patch, tmp, "alone"), self.goes_on(tree, patch, tmp, "after")
                if not alone:
                    log(f"{rel.name}: {name} waits to go onto main{until} and {STALE}")
                    continue
                if after and after[0] <= alone[0]:
                    try:        # and the two together are the move and these lines, nothing else, whichever comes first
                        self.beside_only(rel, *((after[1], alone[1]) if how == "without" else (alone[1], after[1])),
                                         over=rel.request["beside"].get("over") if how == "with" else None)
                    except Held as e:
                        log(f"{rel.name}: {name} {how} these lines: {e}")
                    else:
                        log(f"{rel.name}: the waiting move {name} still goes on {how} these lines")
                        continue
            raise Waits(f"held: {name} waits to go onto main{until} and would no longer apply {how} these lines; tried again at the next "
                        "tick, on main once it is decided")

    @staticmethod
    def lacks(name, patch):
        """What is missing of the prepared move NAME whose .ready file says PATCH, or ""."""
        return "" if os.path.isfile(patch) else "its patch was not found" if patch else f"{name}.ready has no line `patch FILE`"

    @staticmethod
    def move_facts(path):
        """A .ready file: a JSON object, or one `key value` a line."""
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        try:
            doc = json.loads(text)
            return {k: v for k, v in doc.items() if isinstance(v, str)} if isinstance(doc, dict) else {}
        except ValueError:
            return dict(ln.split(None, 1) for ln in text.splitlines() if len(ln.split(None, 1)) == 2)

    def goes_on(self, commit, patch, tmp, name):
        """How PATCH goes onto COMMIT -> (0 as it is or 1 with a three-way merge, the tree) or None."""
        for how, more in enumerate(((), ("--3way",))):
            index = os.path.join(tmp, f"{name}-{how}")
            self.git("read-tree", commit, index=index, what="cannot read the tree")
            if self.dp.git(self.top, "apply", "--cached", *more, patch, index=index)[0] == 0:
                rc, tree = self.dp.git(self.top, "write-tree", index=index)     # a conflict leaves no tree to write
                if rc == 0:
                    return how, tree.strip()
        return None

    def applies(self, patch):
        """Whether PATCH goes onto origin/main as it was last fetched."""
        with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
            tip = self.dp.rev(self.top, OWN_REF)
            return not tip or self.goes_on(tip, patch, tmp, "alone") is not None

    def send(self, rel, commit, tip, step, **facts):
        """COMMIT onto origin/main as a fast-forward -> True, or False when main moved first."""
        if step == "landed":
            self.hold_landing(rel, tip)
        else:
            self.hold_drop(rel, tip, commit)
        if self.dry or not self.sw["push_bench"]:
            raise Waits(f"would push {commit[:9]} ({step}, by {facts['by']})" + ("" if self.dry else ": push_bench is off"))
        self.gap()
        lock, holder = self.dp.take_lock(self.top, 900)     # a sitting's post pushes from this checkout too
        if not lock:
            raise Held(f"a post held this checkout for 15 minutes (pid {holder})")
        with lock:
            if step == "landed":                            # both waits can take it past the last minute of the day
                self.hold_landing(rel, tip)
            rel.save(sending=dict(commit=commit, step=step, facts=facts))
            said = self.dp.push(self.top, commit, {commit}, True, "bench")
        now = self.fetch()                                  # what counts is what is there, not what the push said
        if self.dp.git(self.top, "merge-base", "--is-ancestor", commit, now)[0] == 0:
            self.sent(rel)
            return True
        rel.save(sending=None)
        if "is not an ancestor" in said or now != tip:
            log(f"{rel.name}: main moved before the push, made ready again")
            return False
        raise Held(f"the push did not go through: {said}")

    def sent(self, rel):
        s = rel.state.pop("sending")
        facts, commit = s["facts"], s["commit"][:9]
        mains = facts.get("on_main") or []
        red = f"{plural(len(mains), 'check')} {'is' if len(mains) == 1 else 'are'} red on main itself: {'; '.join(mains)}"
        said = (f"{plural(facts['lines'], 'line')} that run{'s' if facts['lines'] == 1 else ''} it beside the pin went onto main ({commit}) by "
                f"{facts['by']}, {facts['checks']} checks passed"
                + (f" ({facts['earlier']['checks']} of the longer ones on {facts['earlier']['on'][:9]}, before main moved)" if facts.get("earlier") else "")
                + (f", {len(facts['not_here'])} cannot run on this computer: {'; '.join(facts['not_here'])}" if facts.get("not_here") else "")
                + (f"; {red}" if mains else "")
                + f"; `python3 scripts/release_road.py drop {rel.release}` takes them out"
                if s["step"] == "landed" else
                f"its {plural(facts['lines'], 'line')} beside the pin went out of the lists ({commit}): {facts['why']}")
        rel.state["pushes"] = [*rel.state.get("pushes", []), dict(at=time.strftime("%F %T"), commit=s["commit"], words=said)]
        if mains:           # a key of its own: what GitHub's run says about the lines must not take its place
            rel.state["main_red"] = dict(at=time.strftime("%F %T"), why=f"{red}. The lines of {rel.version} are not the cause and went onto main",
                                         step=f"repair on main what {os.path.relpath(rel.request_dir, self.top)}/SUMMARY.md names as red there")
        rel.did(s["step"], commit=s["commit"], **facts)
        self.events.append(said)
        # the nights read the lists of a checkout, not origin/main; a commit under which the job does not start stays out of it
        import dashboard_job
        note, saved = self.dp.fast_forward(self.top, self.dp.branch_of(self.top), True, False,
                                           first=lambda commit: dashboard_job.does_not_start(commit, ["auto"]))
        if self.other:
            self.dp.other.rebuild(self.top)
        elif saved:       # a sitting's rebuild of results/summary, as it was
            self.dp.put_back(self.top, saved)
        if self.dp.git(self.top, "merge-base", "--is-ancestor", s["commit"], "HEAD")[0] != 0:
            self.events.append("this checkout does not have it yet" + (f" ({note})" if note else "") + ", the next firing of a night takes it")

    @staticmethod
    def platforms(rel):
        """The platforms REL's request is for, None for all."""
        return {name.partition(":")[0] for name in rel.request["on"]} if rel.request.get("on") else None

    def lines_on(self, rel, commit, platforms=None):
        """{file: its lines beside the pin of this release} in a commit; PLATFORMS: only the lines of these."""
        rc, out = self.dp.git(self.top, "grep", "-l", "-F", f"beside={rel.version}", commit, "--", "matrices")
        found = {}
        for name in out.split("\n")[:-1] if rc == 0 else []:
            name = name.split(":", 1)[1]
            gone = rows_out(self.show(commit, name), rel.runtime, rel.version, platforms)[1]
            if gone:
                found[name] = gone
        return found

    def own(self, rel, tip):
        """(some, all) of the lines of a later round's request stand at TIP: the lines of the rounds before it are there too."""
        some, whole = False, True
        for name, (before, after) in self.patched(rel).items():
            old, new, now = (set(rows_out(text or "", rel.runtime, rel.version)[1])
                             for text in (self.show(before), self.show(after), self.show(tip, name)))
            some, whole = some or bool((new - old) & now), whole and new - old <= now
        return some, some and whole

    def find_landed(self, rel, tip):
        """The lines are on main already: by a push whose answer was lost, or by a person's."""
        sending = rel.state.get("sending")
        if sending:
            if self.dp.git(self.top, "merge-base", "--is-ancestor", sending["commit"], tip)[0] == 0:
                self.sent(rel)
                return True
            rel.save(sending=None)
        if not (self.lines_on(rel, tip, self.platforms(rel)) if rel.round == 1 else self.own(rel, tip)[1]):
            return False
        commit = self.first_lines(rel, tip) if rel.round == 1 else \
            self.git("log", "-1", "--format=%H", f"-Sbeside={rel.version}", tip, "--", "matrices").strip()
        builds = {n: added_builds(old, new, registry_key(n, rel.runtime)) for n in SWITCH_BUILDS
                  for old, new in [(self.show(f"{commit}^", n), self.show(commit, n))] if old and new and old != new}
        rel.did("landed", commit=commit, by=FOUND, builds=builds)
        self.events.append(f"on main since {commit[:9]}, put there by hand" + ("; no checks run, and nothing is added to it" if rel.state.get("theirs") else ""))
        return True

    # ------------------------------------------------------------ take back

    def reason(self, why, by):
        """What stands after "The reason" in the commit message."""
        return why if not self.other else BY_COMMAND if by == "a person" else by

    def drop(self, rel, why, by, platform=None):
        """The lines of the release out of the lists, in one commit; PLATFORM: the lines of this one alone."""
        only = platform and {platform}
        for _ in range(ROUNDS):
            tip = self.fetch()
            found = self.lines_on(rel, tip, only)
            if not found:
                if not rel.step("dropped") and not platform:
                    rel.did("dropped", by="found gone from main", why=why)
                return
            files = {name: rows_out(self.show(tip, name), rel.runtime, rel.version, only)[0] for name in found}
            builds = self.builds_to_drop(rel, tip, files)
            with tempfile.TemporaryDirectory(prefix=f"{NAME}-") as tmp:
                lines = sum(map(len, found.values()))
                gone = [label for labels in builds.values() for label in labels]
                commit = self.changed(tip, files, (
                    f"Weekly lists: {rel.runtime} {rel.version} " + (f"leaves the {platform} lists" if platform else "no longer runs beside the pin")
                    + f"\n\nThe reason ({rel.runtime}): {self.reason(why, by)}.\n"
                    f"Lines: {lines}. Files: {len(found)}. The pinned lines and the records do not change.\n"
                    + (f"Its builds go too, no record names them: {', '.join(gone)}.\n" if gone else "")), tmp)
            self.beside_only(rel, commit, tip, {*files})        # read backwards it is lines beside the pin again, and nothing else
            if self.send(rel, commit, tip, "dropped", by=by, why=why, lines=lines):
                return
        raise Held(f"main moved {ROUNDS} times while the lines were taken out")

    def close(self, rel, why, platform=None):
        """After a person's drop: REL is closed; with a PLATFORM each round of the release that has no line left on main is, and says
        so in `out`: the other rounds go on."""
        if not platform:
            rel.save(closed=f"taken out: {why}")
            return
        tip = self.dp.rev(self.top, OWN_REF)
        for r in self.releases():
            if r.release != rel.release or r.state.get("closed") or not r.step("landed"):
                continue
            if not (self.lines_on(r, tip, self.platforms(r)) if r.round == 1 else self.own(r, tip)[0]):
                r.save(closed=f"its {platform} lines were taken out: {why}", out=platform)

    # ------------------------------------------------------------ follow

    def other_names(self):
        if not hasattr(self, "_other_names"):
            self._other_names = self.dp.other.folders(self.top, True) if getattr(self, "other", None) else set()
        return self._other_names

    def campaigns(self, tip):
        names = self.git("ls-tree", "-d", "--name-only", tip, "results/raw/").split("\n")[:-1]
        return sorted(set(names) | {f"results/raw/{n}" for n in self.other_names()})

    def nights(self, rel, tip):
        """{phone: [(day, campaign or None, records of the release, launches of it that failed)]} since the lines landed, oldest
        first. The lists of one night are one entry, with the first one's campaign and the morning's day. Campaign None: a night whose
        list stayed out because the build could not be put on the phone. A record whose reply failed its check is a launch that failed,
        and no record."""
        phones = {k: {} for k, p in rel.request["beside"]["phones"].items() if p["lines"]}
        since = rel.step("landed")["at"][:10]
        names = [os.path.basename(n) for n in self.campaigns(tip)]
        records = {}
        for row in self.rows(tip):
            if of_release(row["engine_version"], rel.version) and f"__beside{rel.version}" in os.path.basename(row["source"]) \
                    and not (row.get("text_check") or "").startswith("FAIL"):
                records[row["campaign"]] = records.get(row["campaign"], 0) + 1
        for name in names:
            if name[:10] < since or not name.endswith("-android"):
                continue
            session = json.loads(self.show(tip, f"results/raw/{name}/SESSION.json") or "{}")
            if session.get("device_key") not in phones or session.get("phase") != "payload":
                continue
            failed = [ln for ln in (self.show(tip, f"results/raw/{name}/app-path-android/FAILURES.txt") or "").splitlines()
                      if re.search(rf"\bbeside={re.escape(rel.version)}(?!\S)", ln)]
            have = records.get(f"results/raw/{name}", 0)
            if have or failed:
                day = str(night_of(session.get("started") or name) + datetime.timedelta(days=1))
                _, first, *before = phones[session["device_key"]].get(day, (day, name, 0, 0))
                phones[session["device_key"]][day] = day, first, before[0] + have, before[1] + len(failed)
        logs = os.path.join(self.top, "logs", "dashboard-job")
        stuck = re.compile(rf"(?:not run tonight, nothing sent for it: side build |side build not on the phone for ).*"
                           rf"engines/{re.escape(rel.version)}(?![0-9.])")
        for key, seen in phones.items():
            out = set()
            for n in sorted(os.listdir(logs)) if os.path.isdir(logs) else []:
                late = n[10:] == f"-{key}-evening.log"
                if (late or n[10:] == f"-{key}.log") and n[:10] >= since:
                    with open(os.path.join(logs, n), errors="replace") as fh:
                        for ln in fh:       # what is said from noon on, or after that in the same log, belongs to the next morning's night
                            late = late or bool(re.match(r"\[(?:1[2-9]|2\d):", ln))
                            if stuck.search(ln):
                                out.add((datetime.date.fromisoformat(n[:10]) + datetime.timedelta(days=late)).isoformat())
            phones[key] = sorted([*seen.values(), *((day, None, 0, 0) for day in out)], key=lambda night: night[0])
        return phones

    def not_sent(self, rel, key, started):
        """-> [{"short": the GB that were missing}] when the evening before a night did not send the release's build for want of room."""
        path = os.path.join(self.top, "logs", "dashboard-job", f"{night_of(started)}-{key}-evening.log")
        if not os.path.exists(path):
            return []
        with open(path, errors="replace") as fh:
            said = re.findall(rf"\bbeside {re.escape(rel.version)}(?:-[\w.]+)? \([^)]*\): (?:(?!; beside ).)*?{re.escape(NO_ROOM_SAID)}"
                              r"(?: \(([\d.]+) GB too little\))?", fh.read())
        return [{"short": gb} for gb in said]

    def no_room(self, rel, tip):
        """A phone without room for what a release's lines write runs its lists without them (beside_guard.NO_ROOM). Where none of its
        lists has the room, the evening step does not send the build, and the night only says that it is not there. Neither says anything
        about the release, and neither is a night of it. After NO_ROOM_NIGHTS in a row it is said, once for each phone."""
        import beside_guard
        since, seen = rel.step("landed")["at"][:10], {}
        for name in self.campaigns(tip):
            if os.path.basename(name)[:10] < since or not name.endswith("-android"):
                continue
            session = json.loads(self.show(tip, f"{name}/SESSION.json") or "{}")
            phone = rel.request["beside"]["phones"].get(session.get("device_key"))
            if not phone or not phone["lines"] or session.get("phase") != "payload":
                continue
            out = [said for said in map(beside_guard.read_line, (self.show(tip, f"{name}/app-path-android/SKIPPED.txt") or "").splitlines())
                   if said and said["beside"] == rel.version]
            left = [said for said in out if said["cause"] == beside_guard.NO_ROOM]
            if not left and any(said["cause"] == beside_guard.NOT_THERE for said in out):
                left = self.not_sent(rel, session["device_key"], session.get("started") or os.path.basename(name))
            ran = f"beside={rel.version}" in (self.show(tip, f"{name}/app-path-android/FAILURES.txt") or "") or any(
                row["campaign"] == name and f"__beside{rel.version}" in os.path.basename(row["source"]) for row in self.rows(tip))
            if out or ran:
                night = seen.setdefault(session["device_key"], {}).setdefault(night_of(session.get("started") or os.path.basename(name)), [[], False])
                night[0] += left
                night[1] |= ran
        told = rel.state.get("no_room") or []
        for key, nights in sorted(seen.items()):
            last = [nights[day] for day in sorted(nights)[-NO_ROOM_NIGHTS:]]
            if key in told or len(last) < NO_ROOM_NIGHTS or not all(left and not ran for left, ran in last):
                continue
            told = [*told, key]
            rel.save(no_room=told)
            short = max((float(said["short"]) for said in last[-1][0] if re.fullmatch(r"\d+(\.\d+)?", said.get("short") or "")), default=None)
            self.told(rel, tip, f"{rel.version} had no room on the {rel.request['beside']['phones'][key]['display']} on {NO_ROOM_NIGHTS} nights in "
                      f"a row, so its lines wait there" + (f"; {short:g} GB are missing" if short else "") + "; the pinned lines ran")

    def follow(self, rel, tip):
        """-> why the lines must go, or None."""
        nights = self.nights(rel, tip)
        rel.save(nights=nights)
        self.no_room(rel, tip)
        shown = {k: rel.request["beside"]["phones"][k]["display"] for k in nights}
        for key, seen in nights.items():
            if sum(1 for night in seen if night[1] is None) >= NIGHTS:
                return f"the {rel.version} build was not on the {shown[key]} on {NIGHTS} nights, which kept its list from running"
        first = {key: seen[:NIGHTS] for key, seen in nights.items()}
        bad = [key for key, seen in first.items() if len(seen) == NIGHTS and not any(night[2] for night in seen)]
        if nights and len(bad) == len(nights):
            return f"{rel.version} gave no record on any phone in its first {NIGHTS} nights ({', '.join(shown[k] for k in bad)})"
        if bad:
            self.notes.append(f"{rel.name}: no record in the first {NIGHTS} nights on {', '.join(shown[k] for k in bad)}")
        return None

    def failures(self, rel, tip):
        """The lines of results/summary/beside-failures.csv about REL since its lines landed, from the admitted sessions of the places
        that REL has lines for."""
        import csv
        text = self.show(tip, "results/summary/beside-failures.csv") or ""
        mine = {p for p, stats in rel.request["platforms"].items() if stats["twins"]}
        return [r for r in csv.DictReader(text.splitlines()) if r["beside_version"] == rel.version and r["platform"] in mine
                and self.of_runtime(rel, r["runtime"]) and r["day"] >= rel.step("landed")["at"][:10] and self.admitted(tip, r["campaign"])]

    def admitted(self, tip, campaign):
        return json.loads(self.show(tip, f"{campaign}/SESSION.json") or "{}").get("admitted", True)

    @staticmethod
    def of_runtime(rel, arm):
        """Is ARM (litert-lm-cpu, executorch-mlx) one of REL's runtime?"""
        return arm == rel.runtime or arm.startswith(rel.runtime + "-")

    def elsewhere(self, rel, tip):
        """{platform: {day: (runs of the release that count, rows of it that failed)}} of the computers REL has lines for, since they
        landed, oldest first. A computer writes several campaigns a day, a Mac one for each model and task: only the day says how the
        release did there. A session in which the pinned release gave no run that counts, that was cut short, or that was not admitted
        says nothing about the release, and is not in it."""
        import beside_failures
        out = {p: {} for p, stats in rel.request["platforms"].items() if stats["twins"] and p in PLACES}
        found = {}
        for row in self.rows(tip, None) if out else []:
            if row["platform"] in out and self.of_runtime(rel, row["runtime"]) \
                    and beside_failures.beside_of(row) == rel.version and beside_failures.counts(row):
                found.setdefault((row["platform"], row["campaign"]), [0, 0])[0] += 1
        for row in self.failures(rel, tip):
            if row["platform"] in out:
                found.setdefault((row["platform"], row["campaign"]), [0, 0])[1] += 1
        for (platform, campaign), (well, bad) in sorted(found.items(), key=lambda entry: entry[0][1]):
            day = campaign.rsplit("/", 1)[-1][:10]
            if day >= rel.step("landed")["at"][:10] and self.admitted(tip, campaign):
                before = out[platform].get(day, (0, 0))
                out[platform][day] = before[0] + well, before[1] + bad
        return out

    def follow_computers(self, rel, tip):
        """The lines of a computer whose first NIGHTS days had no good run of the release, but failures of it, go out there; the other
        places keep theirs. What a person laid stays, and a person is told. A computer that says nothing at all is a person's too, once."""
        landed, failures, found = rel.step("landed"), self.failures(rel, tip), self.elsewhere(rel, tip)
        since, said = landed["at"][:10], rel.state.get("quiet") or []
        drop = {p: f"`python3 scripts/release_road.py drop {rel.release} --platform {name}`" for name, p in AUTO_NAMES.items()}
        quiet = [p for p, days in found.items() if not days and p not in said and self.lines_on(rel, tip, {p})]
        if quiet and (datetime.date.today() - datetime.date.fromisoformat(since)).days >= QUIET_DAYS:
            why = (f"{rel.version} has lines on {' and '.join(PLACES[p] for p in quiet)} since {since}, and there is neither a run nor a "
                   "failure of it there")
            rel.save(quiet=[*said, *quiet], call=dict(at=time.strftime("%F %T"), why=why, step="see whether its program is there, or "
                     + " and ".join(drop[p] for p in quiet)))
        for platform, days in found.items():
            if not self.lines_on(rel, tip, {platform}):
                continue
            if len(days) >= NIGHTS and not any(well for well, _ in days.values()):
                words = sorted({r["what"] for r in failures if r["platform"] == platform})
                why = f"{rel.version} gave no good run on {PLACES[platform]} on its first {NIGHTS} days there ({', '.join(words)})"
                if landed["by"] == FOUND:
                    raise Waits(f"{why}; a person put the lines there: {drop[platform]} takes them out", person=True)
                self.drop(rel, why, "the first nights", platform)
                self.close(rel, why, platform)
                rel.state = Release(self.top, rel.runtime, rel.version, rel.round).state       # close() wrote it, and why
                tip = self.dp.rev(self.top, OWN_REF)
        # one model that fails again and again while others of the release run is a finding about the release: its line stays
        rows = {}
        for r in failures:
            if self.lines_on(rel, tip, {r["platform"]}):
                rows.setdefault((r["device"], r["runtime"], r["model_id"], os.path.basename(r["model_file"]), r["task"]), {})[r["day"]] = r["what"]
        said = rel.state.get("findings") or []
        for key, seen in sorted(rows.items()):
            if len(seen) >= NIGHTS and " ".join(key) not in said:
                said = [*said, " ".join(key)]
                rel.save(findings=said)
                self.told(rel, tip, f"{rel.version} failed on {len(seen)} days on one row, whose line stays: {' '.join(key)} "
                          f"({', '.join(sorted(set(seen.values())))})")

    # ------------------------------------------------------------ numbers

    def rows(self, tip, platform="android"):
        """The records of the summary in a commit; platform None: of every device."""
        if getattr(self, "_rows", (None,))[0] != tip:
            import csv
            text = self.show(tip, "results/summary/device-runs.csv") or ""
            from bench_common import in_cells
            self._rows = tip, in_cells(csv.DictReader(text.splitlines(keepends=True)))
        return [r for r in self._rows[1] if platform in (None, r["platform"])]

    def of_rel(self, rel, r):
        """Is this row REL's, measured beside its pin? A phone's record has the version that its engine named; on a PC that is the
        archive's name, so a computer's row goes by its capture (beside_failures.beside_of)."""
        import beside_failures
        if r["platform"] == "ios":
            return (self.of_runtime(rel, r["runtime"]) and r["engine_version"] == rel.version
                    and beside_failures.beside_of(r) == rel.version)
        if r["platform"] == "android":
            return of_release(r["engine_version"], rel.version) and f"__beside{rel.version}" in os.path.basename(r["source"])
        return beside_failures.beside_of(r) == rel.version and self.of_runtime(rel, r["runtime"])

    def runs_beside(self, rel, tip, platform="android"):
        """The runs of the pinned line and of the line beside it from the admitted sessions -> [((device's key, device, arm, model id, file,
        task, context), session, is it the line beside?, row, may it show another build of llama.cpp than its version (run_flags.parts_words)?)]"""
        import beside_failures
        import run_flags
        from render_dashboard import ctx_key
        found, sessions = [], {}
        for campaign in {r["campaign"] for r in self.rows(tip, platform) if self.of_rel(rel, r)}:
            sessions[campaign] = json.loads(self.show(tip, f"{campaign}/SESSION.json") or "{}")
        for r in self.rows(tip, platform):
            session = sessions.get(r["campaign"])
            if not session or not session.get("admitted", True):
                continue
            if platform == "ios" and (session.get("beside") != f"{rel.runtime}={rel.version}" or not beside_failures.counts(r)):
                continue
            new = "__beside" in os.path.basename(r["source"]) or platform != "android" and bool(beside_failures.beside_of(r))
            if new and not self.of_rel(rel, r):
                continue            # a third release in the same session
            key = (session.get("device_key"), r["device"], r["runtime"], r["model_id"], os.path.basename(r["model_file"] or ""), r["task"],
                   ctx_key(r["context_tokens"]))
            found.append((key, r["campaign"], new, r, bool(run_flags.parts_words([run_flags.row_flags(r)]))))
        return found

    def pairs(self, rel, tip, platform="android"):
        """{(device's key, device, arm, model id, file, task, context): [(night, old side, new side)]}, as the page pools the runs
        (render_leaderboard.arm_row). A run that may show another build than its version stands on neither side."""
        groups, out = {}, {}
        for key, campaign, new, r, other_build in self.runs_beside(rel, tip, platform):
            if not other_build:
                groups.setdefault(key, {}).setdefault(campaign, ([], []))[new].append(r)
        for key, by_campaign in groups.items():
            for campaign, (old, new) in sorted(by_campaign.items()):
                if old and new:
                    out.setdefault(key, []).append((min(r["timestamp"] for r in old + new), self.side(old), self.side(new)))
        return out

    @staticmethod
    def side(rows):
        """{metric: dict(median, low, high, n) or None} of one version's runs in one session, as the page takes them, and the length of
        its prompt in tokens."""
        import render_leaderboard as lb
        whole, out = lb.arm_row(rows), {}
        regime = lb.headline_regime(rows[0]["platform"], rows[0]["task"], whole)
        single = [(r["cold_run"], lb.arm_row([r])) for r in rows]
        decode = [a["warm"] if regime == "warm" else a["cold_median"] for _, a in single]
        prefill = [a["prefill"] for cold, a in single
                   if not whole["prefill_regime"] or cold == ("False" if whole["prefill_regime"] == "warm" else "True")]
        for metric, values, median in (("prefill", prefill, whole["prefill"]),
                                       ("decode", decode, whole["warm" if regime == "warm" else "cold_median"])):
            values = [v for v in values if v]
            out[metric] = dict(median=median, low=min(values), high=max(values), n=len(values)) if values and median else None
        return {**out, "prompt_tokens": whole.get("prompt_tokens")}

    def iphones(self, rel, tip, devices):
        """The short lists for this engine and which iPhones already have a pair on main."""
        phones = {k: d for k, d in devices.items() if d.get("platform") == "iphone" and d.get("beside")}
        if not phones:
            return
        import iphone_beside
        ran = {key[0] for key in self.pairs(rel, tip, "ios")}
        for key, dev in phones.items():
            rows = iphone_beside.rows_in(self.show(tip, dev["beside"]["cells"]) or "", rel.runtime)
            if rows:
                yield key, dev.get("display") or key, len(rows), key in ran

    def compared(self, rel, tip):
        """{key of a phone or computer that has lines of REL's request: dict(display, lines, platform, wanted)}, the phones first. The Mac
        has a line in several lists, one for each way to measure it: it is one pair."""
        out = {k: dict(p, platform="android") for k, p in rel.request["beside"]["phones"].items() if p["lines"]}
        computers = [p for p in PLACES if (rel.request["platforms"].get(p) or {}).get("twins")]
        devices = json.loads(self.show(tip, "ops/dashboard-v1/schedule.json") or "{}").get("devices") or {}
        for key, display, lines, ran in self.iphones(rel, tip, devices):
            if ran:
                out[key] = dict(display=display, lines=lines, platform="ios")
        for platform in computers:
            lines = {" ".join(line.split()) for lines in self.lines_on(rel, tip, {platform}).values() for line in lines}
            out.update({k: dict(display=d.get("display") or k, lines=len(lines), platform=platform)
                        for k, d in devices.items() if d.get("platform") == platform and lines})
        return out

    def numbers(self, rel, tip):
        """NUMBERS.md in the request -> dict(whole: has every device its pairs, have, want, back: what is slower on two nights or more,
        again: {why: how many} of what one night cannot answer, said: [a device and what its numbers say]). The judgment is changed.py's,
        the page's own rule."""
        import changed      # here: a copy of this file can run alone, without its neighbours
        import prompt_clock
        import same_way
        near = f"within {changed.ONE_NIGHT:g} % so far"       # of a pair that has not run often enough for "no difference seen" (changed.complete)
        request, devices = rel.request, self.compared(rel, tip)
        platforms = {p["platform"] for p in devices.values()}
        pairs = {key: found for platform in platforms for key, found in self.pairs(rel, tip, platform).items()}
        aside = {k: [w["pair"] for w in p.get("wanted", [])] for k, p in devices.items()}      # no list has them: not waited for
        have = {k: sum(1 for key in pairs if key[0] == k and list(key[2:6]) not in aside[k]) for k in devices}
        want = sum(p["lines"] for p in devices.values())
        found = dict(whole=all(have[k] >= p["lines"] for k, p in devices.items()), have=sum(have.values()), want=want, back=[], again={}, said=[])
        parts, aside_runs = [], {}
        for platform in platforms:
            runs = self.runs_beside(rel, tip, platform)
            beside = {(row, campaign) for row, campaign, new, _, _ in runs if new}      # where nothing newer ran beside a row no pair is missing
            for row, campaign, _, _, other_build in runs:
                if other_build and (row, campaign) in beside:
                    key, _, arm, model, file, task, _ = row
                    of = f"{file or model}, {changed.processor(platform, arm)}, {task}"
                    aside_runs.setdefault(key, {})[of] = aside_runs.get(key, {}).get(of, 0) + 1
        for key, phone in devices.items():
            platform = phone["platform"]
            groups, table, slower, blind = dict.fromkeys(("faster", "slower", "not decided", "no difference seen", near, "cannot tell", "not judged"), 0), [], [], []
            worse = []
            for pair, sittings in sorted(((p, s) for p, s in pairs.items() if p[0] == key), key=lambda x: x[0][1:]):
                _, device, arm, model, file, task, _ = pair
                for metric in ("prefill", "decode"):
                    runs = [(at, old[metric], new[metric]) for at, old, new in sittings]
                    if not any(old or new for _, old, new in runs):
                        continue            # this runtime says nothing about it
                    where = device, changed.processor(platform, arm), changed.runtime(arm), task, metric
                    verdict = changed.verdict(runs, platform, where)      # with every limit of the place, as the page has it
                    known = verdict["known"]
                    _, old, new = runs[-1]
                    tokens = [side.get("prompt_tokens") for _, *sides in sittings for side in sides]
                    brief = metric == "prefill" and same_way.short_prompt(task, next(filter(None, reversed(tokens)), None))
                    # the newest session with enough runs is the one that the page shows
                    far = next((abs(changed.percent(o, n)) > changed.ONE_NIGHT for _, o, n in reversed(runs) if changed.tells(o, n)), False)
                    open_ = verdict["open"] and verdict["under"] is not None        # the runs are apart where one night judges nothing
                    kind = ("not judged" if brief else {1: "faster", -1: "slower"}[verdict["sign"]] if verdict["sign"] else "cannot tell" if verdict["few"] else
                            "not decided" if far or open_ else "no difference seen" if changed.complete(runs) else near)
                    groups[kind] += 1
                    note = (same_way.too_short(brief) if brief else changed.undecided_words(verdict, runs) if kind == "not decided" else
                            changed.words(verdict) if verdict["sign"] or kind != near or verdict["under"] is not None else "") or (
                                f"{verdict['nights']} nights" if verdict["nights"] > 1 else "")
                    word = note if kind == "cannot tell" else ", ".join(filter(None, (kind, note)))
                    # what one more night has to answer before a person is asked; a gain needs no second night for that
                    why = (None if brief else f"with fewer than {changed.MIN_RUNS} counted runs" if verdict["few"] else
                           f"slower on {changed.ONE_NIGHT_WORDS}" if verdict["one_night"] and verdict["sign"] < 0 else
                           "slower where one night cannot judge" if open_ and any(changed.apart(o, n) < 0 for _, o, n in runs) else
                           "slower by too little to tell on a device without history" if verdict["under"] is not None and not known
                           and any(changed.apart(o, n) < 0 for _, o, n in runs) else None)
                    if why:
                        found["again"][why] = found["again"].get(why, 0) + 1
                    if kind in ("no difference seen", near) and changed.blind(*where, nights=verdict["nights"]):
                        blind.append(f"{file or model}, {where[1]}, {task}, {metric}")
                    name, cell = f"{file or model}, {where[1]}, {task}, {metric}", lambda s: (       # noqa: E731
                        f"{s['median']:.2f} ({s['low']:.2f} to {s['high']:.2f}, {s['n']})" if s else "no counted run")
                    percent = lambda old, new: "" if not old or not new else f"{changed.percent(old, new):+.1f} %"  # noqa: E731
                    if kind == "slower":
                        worse.append(f"{name} {percent(old, new)}".strip())
                        slower.append(f"- **{name}**: " + "; ".join(
                            f"{percent(o, n)} on {changed.moment(at).astimezone():%Y-%m-%d %H:%M} ({o['median']:.2f} to {n['median']:.2f})"
                            for at, o, n in runs if o and n) + (f"; {changed.ONE_NIGHT_WORDS}" if verdict["one_night"] else ""))
                        if not verdict["one_night"]:
                            found["back"].append(f"{phone['display']}: {name}")
                    table.append(f"| {file or model} | {where[1]} | {task} | {metric} | {cell(old)} | {cell(new)} | {percent(old, new)} | {word} |")
            counted = ", ".join(f"{n} {w}" for w, n in groups.items() if n or w in ("faster", "slower"))
            more = f" and {len(worse) - 3} more" if len(worse) > 3 else ""
            found["said"] += [f"{phone['display']}: {counted}" + (f" (slower: {'; '.join(worse[:3])}{more})" if worse else "")] * bool(table)
            parts += [f"## {phone['display']}", "", counted + ".", "", *slower,
                      *([""] if slower else []),
                      *(["Here a loss of 20 % is missed more often than it is seen, because the runs of one version already lie that far apart. "
                         f"\"No difference seen\" and \"{near}\" say nothing for: {'; '.join(blind)}.", ""] if blind else []),
                      *(["Not compared, because llama.cpp loaded the CPU library of another build in them or does not say which one: "
                         + "; ".join(f"{plural(n, 'run')} of {of}" for of, n in sorted(aside_runs[key].items())) + ".", ""] if key in aside_runs else []),
                      "| Model file | On | Task | | Pinned | New | Change | |", "|---|---|---|---|---|---|---|---|", *table, ""]
        lines = [f"# {rel.runtime} {rel.version} against the pinned {request['pinned']}", "",
                 ("Nothing is slower on two nights or more" if not found["back"] else
                  f"{plural(len(found['back']), 'number')} slower on two nights or more")
                 + (f". One more night is measured before the pin is asked about: {self.one_more(found)}." if found["again"] else "."), "",
                 ("Every device has its pairs." if found["whole"] else "Not every device has its pairs yet: "
                  + ", ".join(f"{p['display']} {have[k]} of {p['lines']}" for k, p in devices.items()) + "."), "",
                 f"Both versions ran in the same session on the same device with the same file. A change is called when the runs of the two "
                 f"versions do not overlap ({changed.MIN_RUNS} or more on each side) and it is over {changed.MORE_NIGHTS:g} % on every one of two or "
                 f"more nights in one direction, or on one night so far over {changed.ONE_NIGHT:g} % and over what that place moves by itself with one "
                 f"version. The page has the same rule. A new night begins {changed.NEW_NIGHT} hours or more after the first run of the night before "
                 f"it. Two versions more than {changed.ONE_NIGHT:g} % apart that are not called are not decided. \"No difference seen\" takes "
                 f"{changed.TURNS_LEAST[1]} sessions and {changed.TURNS_LEAST[0]} pairs of runs of both versions; before that the word is \"{near}\". The speed of "
                 f"a prompt under {prompt_clock.FEWEST_TOKENS} tokens is shown and not judged. The table has the newest sitting, in tok/s: median (lowest to highest, runs).", "", *parts]
        text = "\n".join(lines).rstrip() + "\n"
        path = os.path.join(rel.request_dir, "NUMBERS.md")
        if not os.path.exists(path) or open(path, encoding="utf-8").read() != text:
            write(path, text)
        rel.save(pairs=found["have"])
        self.first_and_last(rel, tip, found)
        return found

    def first_and_last(self, rel, tip, found):
        """Two times a round's numbers are news, a line each in the morning sheet: when the first pairs are there, and when all are."""
        said, now_ = rel.state.get("compared") or [], ["first pairs"] * bool(found["have"]) + ["every pair"] * bool(found["have"] and found["whole"])
        if len(now_) > len(said):
            self.told(rel, tip, f"{rel.version} against the pinned {rel.request['pinned']}, {found['have']} of {plural(found['want'], 'pair')} measured. "
                      + "; ".join(found["said"]) + f". {os.path.relpath(rel.request_dir, self.top)}/NUMBERS.md", line=False)
            rel.save(compared=now_)

    def write_wanted(self):
        """WANTED.tsv anew, whole or not at all: the pairs without time of every release whose lines are on main."""
        tip, rows = self.dp.rev(self.top, OWN_REF), []
        for rel in self.releases():
            if rel.state.get("closed") or not rel.step("landed") or not rel.request["beside"]["patch"]:
                continue
            landed, measured = datetime.date.fromisoformat(rel.step("landed")["at"][:10]), None
            for key, phone in rel.request["beside"]["phones"].items():
                for pair in phone.get("wanted", []):
                    measured = self.pairs(rel, tip) if measured is None else measured
                    nights = [at[:10] for p, sittings in measured.items() if p[0] == key and list(p[2:6]) == pair["pair"]
                              for at, _, _ in sittings]
                    until = (datetime.date.fromisoformat(min(nights)) + datetime.timedelta(days=WANTED_DAYS[0]) if nights else
                             landed + datetime.timedelta(days=WANTED_DAYS[1]))
                    if until >= now().date():
                        rows.append((key, rel.release, until.isoformat(), pair["cells"], pair["pinned"], pair["beside"], pair["why"]))
        path = os.path.join(self.top, WANTED_REL)
        if rows:
            write(path, "".join("\t".join(row) + "\n" for row in (WANTED_HEAD, *rows)))
        elif os.path.exists(path):
            os.remove(path)

    @staticmethod
    def one_more(found):
        return ", ".join(f"{plural(n, 'number')} {why}" for why, n in found["again"].items())

    # ------------------------------------------------------------ one release, one tick

    def ask(self, rel, first=""):
        why = self.limits(rel) if self.auto else None
        first += f"{SWITCH} does not cover it, {why}; " if why else f"{self.auto_wrong}; " if self.auto_wrong else ""
        folder, hands = os.path.relpath(rel.request_dir, self.top), rel.request["beside"]["device_steps"]
        by_hand = [step.split(",", 1)[0] for step in hands if "before the push" in step]
        return Waits(f"{first}waits for a person's word: {plural(rel.request['beside']['twins'], 'line')} beside the pin (read {folder}/"
                     f"SUMMARY.md, then ./bench version-trigger approve {folder} --by NAME)"
                     + (f"; before that the {', '.join(by_hand)} step in it, by hand" if by_hand else ""), person=True)

    def ran(self, repo, commit):
        """GitHub's run of WORKFLOW for a commit that was pushed -> dict(red: [(job, step)]; silent: [(job, why it gave no answer)], the job
        "" for the whole run; idle: [(job, its number)] of those that were cancelled or ran no step, so that they can run again; mac: the
        jobs that run on a Mac; id; attempt: how many times it ran; end: how the whole of it ended). A job that was cancelled or met its
        time limit says nothing about its steps that had not begun."""
        out = dict(red=[], silent=[], idle=[], mac=[], id=0, attempt=0, end=None)
        try:
            from release_watch import ask
            runs = [r for r in ask(f"{repo}/actions/runs?event=push&head_sha={commit}")["workflow_runs"] if r["path"] == WORKFLOW]
            if not runs:
                return {**out, "silent": [("", "its run has not begun")]}
            run = max(runs, key=lambda r: r["id"])
            out.update(id=run["id"], attempt=run["run_attempt"])
            if run["status"] != "completed":
                return {**out, "silent": [("", "its run is not at its end")]}
            out["end"] = run["conclusion"]
            for job in ask(f"{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]:
                steps = [step["name"] for step in job["steps"] if step["conclusion"] == "failure"]
                out["red"] += [(job["name"], step) for step in steps]
                mac = any(label.startswith("macos") for label in job["labels"])
                if mac:
                    out["mac"].append(job["name"])
                if job["conclusion"] not in ("success", "" if mac else "skipped") and not steps:
                    # GitHub gives a job up that waited a quarter of an hour for a machine: cancelled, without a step
                    out["silent"].append((job["name"], (job["conclusion"] or "no end") if job["steps"] else NEVER))
                    if not job["steps"] or job["conclusion"] in ("cancelled", "skipped"):
                        out["idle"].append((job["name"], job["id"]))
            if not out["red"] and not out["silent"] and out["end"] != "success":        # a run that could not begin has no jobs
                out["silent"].append(("", f"it ended with {out['end']}"))
            return out
        except Exception as e:          # noqa: BLE001      no answer, or one of another shape: the lines and their nights go on
            return {**out, "red": [], "idle": [], "silent": [("", f"{type(e).__name__}: {str(e)[:200]}")]}

    def later(self, repo, commit, tip):
        """(a later commit of main, its run), or None: the first one whose run has an answer from every job or a red step, else the last
        one whose run was not cancelled. The lines are in each of them."""
        last = None
        for commit in self.git("rev-list", "--reverse", "--first-parent", f"{commit}..{tip}").split()[:20]:
            found = self.ran(repo, commit)
            if found["id"] and found["end"] != "cancelled":
                last = commit, found
                if found["red"] or not found["silent"]:
                    break
        return last

    def once_more(self, repo, *what):
        """Ask GitHub to run the failed jobs of a run again, or one job (gh run rerun) -> "", or why it did not take that."""
        if not self.sw["push_bench"]:
            return "push_bench is off"
        try:
            p = subprocess.run(["gh", "run", "rerun", *map(str, what), "--repo", repo], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            return type(e).__name__
        return "" if p.returncode == 0 else (p.stdout.strip().splitlines() or [f"exit {p.returncode}"])[-1][:120]

    def github(self, rel, tip):
        """Why GitHub's own run of the commit that brought the lines takes them out again, or None. It is read at every tick for CI_DAYS,
        until it says enough. One red step of a single run can be chance, and the other computers' steps were green here before the
        push. So the lines go out only for a step of a job that runs on a Mac, or one that could not run where the checks ran (a computer
        without PowerShell) or ran there on an earlier commit alone (AGAIN_S), that is known to be green on the commit before, and that is
        red again when GitHub runs it once more. For whatever else is red they stay and a person is told, once; without an answer they
        stay too, and the evening says so. A job that was cancelled or never began is no answer: the run of a later commit counts then,
        and what is red there is of the lines only when nothing but results came in between. Without one GitHub is asked to run that job
        again, ASKED_AGAIN times at most, once a tick and ASKED_APART; after that the lines stay, and the morning sheet says it once."""
        landed, seen = rel.step("landed"), rel.state.get("github") or {}
        if seen.get("said") == "red":
            return seen["why"]
        url = self.dp.git(self.top, "config", "--get", "remote.origin.url")[1].strip()
        repo = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
        since = now() - datetime.datetime.fromisoformat(landed["at"])
        if not repo or landed["by"] == FOUND or seen.get("said") or since > datetime.timedelta(days=CI_DAYS):
            return None
        commit, late = landed["commit"], landed["at"][:10] < f"{now():%F}" or self.evening(rel, tip) is not None
        found, read_of = self.ran(repo[1], commit), commit
        if found["idle"] or found["end"] == "cancelled":
            read_of, found = self.later(repo[1], commit, tip) or (commit, found)
        again = seen.get("again") if (seen.get("again") or {}).get("id") == found["id"] else None
        second = bool(again) and found["attempt"] > again["attempt"]        # what is read now is the answer of the second run
        own, page = f"GitHub's own run of {read_of[:9]}", f"https://github.com/{repo[1]}/actions/runs/{found['id']}"
        say = lambda steps: "; ".join(map(": ".join, steps))[:300]      # noqa: E731
        idle, asked = [job for job, _ in found["idle"]], seen.get("asked") or dict(times=0)
        due = not asked["times"] or now() - datetime.datetime.fromisoformat(asked["at"]) >= ASKED_APART
        if idle and (asked["times"] < ASKED_AGAIN or not due):          # it may not show yet that it runs again
            if due and not self.dry:
                numbers = [number for _, number in found["idle"]]           # GitHub takes one job at a time, or all of them at once
                why = self.once_more(repo[1], *(("--job", numbers[0]) if len(numbers) == 1 else (found["id"], "--failed")))
                asked = dict(times=asked["times"] + 1, at=now().strftime("%F %T"))
                rel.save(github={**seen, "asked": asked})
                self.events.append(f"{own}: no answer of {', '.join(idle)}, GitHub is asked to run that again ({asked['times']} of {ASKED_AGAIN})"
                                   + (f", and does not: {why}" if why else ""))
            return None
        if not found["red"]:
            if not found["silent"]:
                self.events.append(f"{own} is green" + (" the second time" if again else "")
                                   + (f", the first time it was red: {say(again['steps'])}" if again and again["steps"] else ""))
                rel.save(github=dict(said="green"))
            elif idle:
                if not seen.get("unrun"):
                    rel.save(github={**seen, "unrun": True})
                    self.told(rel, commit, f"{'the Mac tests' if {*idle} <= {*found['mac']} else ', '.join(idle)} of {rel.version} have not run yet: "
                                           f"GitHub was asked {ASKED_AGAIN} times; the lines stay; {page}")
            elif late and again and again["steps"]:
                self.stays(rel, commit, own, {tuple(step): "GitHub has not answered the second time" for step in again["steps"]}, page)
            elif late and not seen.get("evening"):
                rel.save(github={**seen, "evening": True})
                self.told(rel, commit, f"GitHub has not answered about {commit[:9]}, its lines stay: "
                                       f"{'; '.join(': '.join(filter(None, x)) for x in found['silent'])[:300]}")
            return None
        before = self.ran(repo[1], self.dp.rev(self.top, f"{commit}^"))
        unknown, why = {job for job, _ in before["silent"]}, {}         # {a red step: why it takes nothing out, "" when it may}
        others = read_of != commit and self.moved(commit, read_of)
        only_there = names_on_github(self.show(commit, WORKFLOW) or "",
                                     [*(landed.get("not_here") or ()), *(landed.get("earlier") or {}).get("steps", ())])
        for step in found["red"]:
            why[step] = ("red on the commit before too" if step in before["red"] else "not a Mac's job" if step[0] not in found["mac"] and step[1] not in only_there else
                         "other commits came in between" if others else
                         NO_WORD_BEFORE if {"", step[0]} & unknown else "")
        ours = [step for step in found["red"] if not why[step]]
        twice = [step for step in ours if second and list(step) in again["steps"]]
        if twice:
            # the commit names the first of the jobs alone, so that its words are the same whatever step it was
            jobs = self.show(commit, WORKFLOW) or ""
            first = min((job for job, _ in twice), key=lambda job: jobs.find(f"name: {job}") % (len(jobs) + 1))
            rel.save(github=dict(said="red", why=f"{own} is red, twice: {say(twice)}", reason=f"GitHub's own run is red: {first}"))
            return rel.state["github"]["why"]
        if ours and not again:
            if self.dry:
                return None
            again = dict(id=found["id"], attempt=found["attempt"], steps=[list(step) for step in ours], refused=self.once_more(repo[1], found["id"], "--failed"))
            rel.save(github={**seen, "again": again})
            if not again["refused"]:
                self.events.append(f"{own} is red, so GitHub runs the failed jobs once more: {say(ours)}")
                return None
        if not late and (NO_WORD_BEFORE in why.values() or ours and not second and not again["refused"]):
            return None                 # an answer may still come; until then nothing is taken out
        for step in ours:
            why[step] = ("red the second time only" if second else f"GitHub did not run it again: {again['refused']}" if again["refused"] else
                         "GitHub has not answered the second time")
        self.stays(rel, commit, own, why, page)
        if not ours and NO_WORD_BEFORE not in why.values():
            rel.state["github"]["said"] = "red, the lines stay"
            rel.save()
        return None

    def stays(self, rel, commit, own, why, page):
        """The lines stay although WHY {(job, step): its reason} is red: a person is told, once."""
        self.call(rel, commit, f"{own} is red, the lines stay: {'; '.join(f'{job}: {step} ({reason})' for (job, step), reason in why.items())[:400]}; {page}")

    def call(self, rel, commit, words):
        """WORDS about GitHub's run in the firing's line and, for a person, once in the morning sheet."""
        seen = rel.state.get("github") or {}
        if not seen.get("called"):
            self.told(rel, commit, words)
            rel.save(github={**seen, "called": True}, call=dict(at=time.strftime("%F %T"), why=words, step=(
                f"python3 scripts/release_road.py status   or   python3 scripts/release_road.py drop {rel.release}")))

    def told(self, rel, commit, words, line=True):
        """WORDS once in the morning sheet, and in the firing's line."""
        rel.state["pushes"] = [*rel.state.get("pushes", []), dict(at=time.strftime("%F %T"), commit=commit, words=words)]
        self.events += [words] * line

    def against(self, rel, tip):
        """What stands against moving the pin once the phones have their numbers -> ([a sentence], has something stood there for
        NOT_YET_DAYS?). The pin moves for every device in one commit: a computer that has no program of the release, or has never run
        it, holds the others."""
        import litert_weekly_pin        # here: a copy of this file can run alone, without its neighbours
        try:
            import release_programs
            given = {platform: found for platform, found in release_programs.programs(self.top, rel.runtime, rel.version).items() if found}
        except Exception:           # noqa: BLE001      it only names the step that is missing: what is on main says enough
            given = {}
        why = [f"it is not out for {', '.join(rel.missing)}"] if rel.missing else []
        why += litert_weekly_pin.missing_programs(lambda path: self.show(tip, path), rel.runtime, rel.version, given).values()
        devices = json.loads(self.show(tip, "ops/dashboard-v1/schedule.json") or "{}").get("devices") or {}
        for key, display, _, ran in self.iphones(rel, tip, devices):
            import iphone_app
            if not ran and (iphone_app.Shelf(key, self.top).weekly() or {}).get("number"):
                why.append(f"{display} has not measured {rel.version} yet")
        if not why and rel.unmoved:
            why = [f"its move could not be written: {rel.unmoved}"]
        since = (rel.state.get("against") or str(datetime.date.today())) if why else None
        rel.save(against=since)
        return why, bool(why) and (datetime.date.today() - datetime.date.fromisoformat(since)).days >= NOT_YET_DAYS

    def advance(self, rel, tip, rows, index, upstream, newest):
        """The next steps of one release, as far as they go -> (what comes next, in words; is it a person's?)."""
        pinned = rows.get(rel.runtime, {}).get("pinned")
        key = lambda v: self.vt.version_key(rel.runtime, v)      # noqa: E731
        if newest.get(rel.runtime) and key(newest[rel.runtime]) > key(rel.version) and self.overtaken(rel, tip, newest[rel.runtime]):
            why = f"{newest[rel.runtime]} is out" + ("; its lines beside the pin stay, a person put them there" if self.lines_on(rel, tip) else "")
            rel.save(closed=why)
            return why, False
        begun = Release(self.top, rel.runtime, rel.version).state if rel.round > 1 else {}
        first = begun.get("closed")
        if first and not begun.get("out"):      # lines that went out come back by no other door
            rel.save(closed=f"with the first round: {first}")
            return rel.state["closed"], False
        if pinned and key(pinned) >= key(rel.version):
            return f"the pin is on {pinned}", False
        if rel.step("prepared") and not rel.step("landed") and not rel.state.get("sending") and rel.request.get("on") != self.scope(rel) \
                and not os.path.exists(os.path.join(rel.request_dir, "WORD.json")):
            del rel.state["steps"]["prepared"]          # the switch, or the platforms that have the release, are others now
            shutil.rmtree(os.path.join(rel.folder, "inputs"), ignore_errors=True)
        if not rel.step("prepared"):
            self.prepare(rel, self.before_lines(rel, self.made_at(rel, tip)), index, upstream)
        if not rel.request["beside"]["patch"]:
            return f"every platform has it now, no further line runs beside the pin; {os.path.relpath(rel.request_dir, self.top)}/SUMMARY.md has the patch that moves the pin", False
        if not rel.step("landed") and not self.find_landed(rel, tip):
            by = self.allowed(rel)
            if not by:
                raise self.ask(rel)
            self.land(rel, by)
        tip = self.dp.rev(self.top, OWN_REF)
        if not (self.lines_on(rel, tip, self.platforms(rel)) if rel.round == 1 else self.own(rel, tip)[0]):
            rel.save(closed="its lines are no longer on main")
            return rel.state["closed"], False
        self.gap()
        why = self.github(rel, tip)
        if why:
            self.drop(rel, rel.state["github"]["reason"], "GitHub's own run")
            rel.save(closed=f"taken out: {why}", call=dict(at=time.strftime("%F %T"), why=why, step="repair what that step names, then "
                     f"`python3 scripts/release_road.py retry {rel.release}`"))
            return rel.state["closed"], False
        why = self.follow(rel, tip)
        if why and rel.step("landed")["by"] == FOUND:
            raise Waits(f"{why}; a person put the lines there: `python3 scripts/release_road.py drop {rel.release}` takes them out", person=True)
        if why:
            self.drop(rel, why, "the first nights")
            rel.save(closed=f"taken out: {why}")
            return rel.state["closed"], False
        self.follow_computers(rel, tip)
        tip = self.dp.rev(self.top, OWN_REF)
        if rel.state.get("closed") or not (self.lines_on(rel, tip, self.platforms(rel)) if rel.round == 1 else self.own(rel, tip)[0]):
            rel.save(closed=rel.state.get("closed") or "its lines are no longer on main")
            return rel.state["closed"], False
        landed = datetime.date.fromisoformat(rel.step("landed")["at"][:10])
        n = self.numbers(rel, tip)
        pairs = f"{n['have']} of {n['want']} pairs"
        slower = (f", {plural(len(n['back']), 'number')} slower on two nights or more" if n["back"] else ", nothing slower on two nights") if n["have"] else ""
        if not rel.on_phones():
            return f"beside the pin since {landed}, on no phone: {pairs}{slower}; {os.path.relpath(rel.request_dir, self.top)}/NUMBERS.md", False
        whole = (n["whole"] and not n["again"]) or (datetime.date.today() - landed).days >= FOLLOW_DAYS
        why, late = self.against(rel, tip) if whole else ([], False)
        if why:
            return (f"beside the pin since {landed}, {pairs}{slower}; the pin cannot move to it yet, {'; '.join(why)}"
                    + (f"; this has stood for {NOT_YET_DAYS} days or more" if late else "")
                    + f"; {os.path.relpath(rel.request_dir, self.top)}/NUMBERS.md"), late
        if whole:
            import litert_weekly_pin
            idle = litert_weekly_pin.without_a_run(lambda path: self.show(tip, path), rel.version) if rel.runtime == "litert-lm" else []
            return (f"waits for a person's word about the pin: {pairs}{slower}" + (f", {self.one_more(n)}" if n["again"] else "")
                    + "".join(f"; {words}" for words in idle) + f"; {os.path.relpath(rel.request_dir, self.top)}/NUMBERS.md"), True
        return (f"beside the pin since {landed}, {pairs} measured" + (
            f", {self.one_more(n)}: one more night before the pin is asked about" if n["again"] else "") + "; the nights go on"), False

    def overtaken(self, rel, tip, newer):
        """Whether REL is over because NEWER is out. Lines that this script put onto main leave with the commit that brings the newer
        one's (over), a platform at a time, and REL is over when none is left; until then its nights go on. Lines of a person's stay,
        and are not followed any more once the newer one has its own beside them. A release without lines is over when the newer one
        is out for all that it was for, or has lines there already."""
        names = lambda found: {line.split()[0] for lines in found.values() for line in lines}      # noqa: E731
        here, there = (names(self.lines_on(r, tip)) for r in (rel, Release(self.top, rel.runtime, newer)))
        if here:
            return here <= there and (not rel.step("landed") or rel.step("landed")["by"] == FOUND)
        if rel.step("landed"):
            return bool(there)
        out = self.outs.get((rel.runtime, newer))
        mine = ({p for p, stats in rel.request["platforms"].items() if stats["twins"]} if rel.step("prepared") else
                set(rel.state["on"]) if rel.state.get("on") else self.outs.get((rel.runtime, rel.version)))
        return out is None or (mine is not None and mine <= out) or bool(there if mine is None else there & mine)

    def one(self, rel, *args):
        """advance() and the page, with what stops them written down -> (words for the line, is it a new stop?)"""
        stop = rel.state.get("stop") or {}
        if stop.get("person"):
            return rel.state.get("told"), False         # said once
        try:
            try:
                words, person = self.advance(rel, *args)
            except Waits as e:
                words, person = str(e), e.person
            if not rel.state.get("closed") and (rel.round == 1 or rel.step("landed") and rel.on_phones()):
                words += self.on_page(rel)
            if not rel.state.get("closed") and rel.round == 1:
                words += self.no_file_words(self.without_file(rel.release, self.releases()))
            rel.save(next=words, stop=None, person=words if person else None,
                     asked=(rel.state.get("asked") or time.strftime("%F %T")) if person else None)
            return words, False
        except Held as e:
            why, person = str(e), e.person
        except Exception as e:          # noqa: BLE001 - one release must not stop the others
            traceback.print_exc()
            why, person = f"{type(e).__name__}: {e}"[:200], False
        same = steady(stop.get("why", "")) == steady(why)
        count = stop.get("count", 0) + 1 if same else 1
        person = person or count >= TRIES
        after = f"a person: then `scripts/release_road.py retry {rel.name}`" if person else "tried again at the next tick"
        rel.save(stop=dict(why=why, count=count, since=stop["since"] if same else time.strftime("%F %T"), person=person),
                 next=after, person=f"{why}; {after}" if person else None)
        return f"{why}; try {count} of {TRIES}, {after}", True

    # ------------------------------------------------------------ the page

    def page(self):
        """What the page's main has: {"repo", "commit", "day", "takes": can it take comparisons, "files": the comparisons it holds,
        "cards": [(heading, old, new, measured)] or None when its newest build has no part on new versions}; or why it is unread."""
        if not hasattr(self, "_page"):
            self._page = self.read_page()
        return self._page

    def read_page(self):
        repo, ref = self.sw["page_repo"], "refs/release-road/page"
        if not repo:
            return "no page_repo in ops/autopilot/switch.json"
        self.gap()
        rc, out = self.dp.git(repo, "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "-q", "--no-tags", "--no-write-fetch-head",
                              "--refmap=", "origin", f"+refs/heads/main:{ref}", timeout=600)
        if rc != 0:
            return "the repository of your page could not be fetched"
        built = self.dp.git(repo, "log", "-1", "--format=%h %cs", ref, "--", "dist/index.html")[1].split()
        names = self.dp.git(repo, "ls-tree", "-r", "--name-only", ref, "--", "data/versions/")[1]
        rc, text = self.dp.git(repo, "show", f"{ref}:dist/index.html")
        if rc != 0 or len(built) != 2:
            return "the repository of your page has no built page"
        part = re.search(r"<!-- versions -->(.*?)<!-- /versions -->", text, re.S)
        cards = None if not part else [
            (m[1].lower(), html.unescape(m[2]), html.unescape(m[3]), "not measured yet" not in m[4])
            for m in re.finditer(r"<h4[^>]*>([^<]+)</h4>(?:(?!<h4).)*?<b>([^<]+?) → ([^<]+?)</b>([^<]*)", part[1], re.S)]
        names = names.split("\n")[:-1]
        return dict(repo=repo, commit=built[0], day=built[1], cards=cards,
                    takes=bool(names),
                    files=[os.path.basename(n) for n in names])

    def on_page(self, rel):
        """The end of a release's line: since when the page holds it, or the first link that is missing."""
        if rel.step("shown"):
            return f"; on the page since {rel.step('shown')['at'][:10]}"
        page = self.page()
        if isinstance(page, str):
            return f"; whether the page shows it is unread: {page}"
        name = re.compile(rf"(?<![a-z.-]){re.escape(rel.runtime)}(?![a-z.-])")
        if any(name.search(card) and new == rel.version and measured for card, _, new, measured in page["cards"] or ()):
            self.told(rel, page["commit"], f"{rel.runtime} {rel.version} stands on the page since {page['day']}", line=False)
            rel.did("shown", build=page["commit"])
            return f"; on the page since {page['day']}"
        if page["cards"] is None:
            missing = "the page has no part that compares two versions yet" if not page["takes"] else "no build since the page got its part on versions"
        elif rel.step("landed") and rel.state.get("pairs"):
            missing = f"its newest build ({page['commit']}, {page['day']}) leaves the pairs of the weekly lists out"
        elif any(re.fullmatch(rf"{re.escape(rel.runtime)}-.+-{re.escape(rel.version)}\.json", n) for n in page["files"]):
            missing = f"no build since its comparison came ({page['commit']}, {page['day']})"
        elif not rel.step("landed") and not self.export_on:
            missing = "no comparison was written for it, and the switch export_versions is off"
        else:
            missing = "no finished comparison of it yet"
        return f"; not on the page yet: {missing}"

    def export(self):
        """Further version comparisons go to the page's data/versions, by a program of your own:
        `version_exporter` in ops/local-paths.json names it. It makes no
        commit when nothing changed."""
        tool, page = self.paths.get("version_exporter"), self.page() if self.export_on else None
        if not self.export_on or self.dry:
            return
        if not tool or not self.sw["push_page"] or isinstance(page, str) or not page["takes"]:
            self.notes.append("comparisons not written for the page: " + (
                "version_exporter is not in ops/local-paths.json" if not tool else "push_page is off" if not self.sw["push_page"] else
                page if isinstance(page, str) else "the page cannot take them yet"))
            return
        self.gap()
        try:
            with (tempfile.TemporaryDirectory() if self.other else contextlib.nullcontext(self.top)) as bench:
                if self.other:      # the page is made from the committed tables, not from those on this disk
                    self.dp.other.git(self.top, "clone", "-q", "--shared", "--single-branch", self.top, bench)
                p = subprocess.run([sys.executable, "-B", os.path.expanduser(tool), "--repo", page["repo"], "--bench", bench], timeout=1800,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            rc, out = p.returncode, p.stdout
        except (OSError, subprocess.TimeoutExpired) as e:
            rc, out = type(e).__name__, ""
        print(out, flush=True)
        if rc != 0:
            why = (out.strip().splitlines() or ["it said nothing"])[-1]
            self.notes.append(f"comparisons not written for the page (exit {rc}): {why[:160]}")
        del self._page

    @staticmethod
    def without_file(release, rounds):
        """{phone: the build it waits for} of RELEASE: its lines are on main, the release had no file of the kind that this phone's setting
        runs (version_trigger.py queue_twins), and none of ROUNDS is for this phone alone."""
        rounds = [r for r in rounds if r.release == release]
        asked = {name for r in rounds for name in r.state.get("on") or ()}
        return {key: build for r in rounds if r.step("landed")
                for key, build in ((r.request["platforms"].get("android") or {}).get("without_file") or {}).items() if f"android:{key}" not in asked}

    @staticmethod
    def no_file_words(late):
        """What the ledger's line says of the phones of without_file()."""
        return "".join(f"; {build.partition('-')[0]} has not run on {key}: the release has no {build}, looked for again at every start"
                       for key, build in sorted(late.items()))

    def entries(self, known, runtime, row, version, out_on, facts=None):
        """The release's entry in KNOWN, made when it is new. One that was prepared while some platforms did not have it gets a
        further one once more of them do and its own lines are on main; not when a person took the lines of one out. And lines
        that need a step by hand, which its request left out, get one. A release whose lines a person put onto main is complete as it
        stands: nothing is added to it."""
        mine = sorted((r for r in known.values() if r.release == f"{runtime}-{version}"), key=lambda r: r.round)
        rounds = [r for r in mine if not r.state.get("on") or r.state.get("index_round")]
        last = rounds[-1] if rounds else None
        had = last.request.get("out_on") if last and last.step("landed") else None

        def found(on=None):
            rel = Release(self.top, runtime, version, mine[-1].round + 1 if mine else 1)
            rel.save(**({"facts": facts} if facts else {}), **({"on": on} if on else {}))     # another build is the newest one in an hour
            rel.did("found", pinned=row["pinned"], **({"out_on": ", ".join(out_on)} if out_on else {}))
            known[rel.name] = rel
            mine.append(rel)
            return rel
        tip = self.dp.rev(self.top, OWN_REF)
        laid = not mine and self.lines_on(Release(self.top, runtime, version), tip)
        if not mine and not laid:
            newest = max((r.version for r in known.values() if r.runtime == runtime), key=lambda v: self.vt.version_key(runtime, v), default=None)
            if newest and self.vt.version_key(runtime, version) < self.vt.version_key(runtime, newest):
                return                  # an older one than was here already: nothing to compare any more
            wait = self.turn(known, runtime)
            if wait and not (runtime == LLAMA and version in (self.first, *self.along)):
                self.notes.append(f"{runtime} {version} waits: one new version a week, the next from {wait}")
                return
        taken = any(r.state.get("closed") and not r.state.get("out") or r.laid() for r in mine)
        machines = {} if taken or laid else self.programs(tip, runtime, version)
        if any(r.state.get("out") == "mac" for r in mine):
            machines.pop("mac", None)
        # MLX Swift has no phone build to prepare. Its first request already needs the Mac's program.
        mac_only = runtime == "mlx-swift" or runtime in PHONE_RUNTIMES and set(self.auto) == {"mac"}
        if mac_only and not laid and not mine and "mac" not in machines:
            return
        # every platform has it, and its request could not bring the pin's move yet: the next round has the move alone (prepare: looked
        # at again whenever main has changed)
        lacks = (last.request.get("move") or {}).get("again") if last and last.step("landed") else False
        if not mine or (not taken and (lacks or had and (out_on is None or set(out_on) - set(had)))):
            more = set(out_on or row.get("platforms", ())) - set(had or ())
            # When the Mac gets a LiteRT-LM release first or comes alone later, its round
            # also records which platforms are still waiting for the release.
            if "mac" in machines and (mac_only or "macos-arm64" in more and "android" not in more):
                rel = found(["mac"])
                rel.save(programs={"mac": machines.pop("mac")}, index_round=runtime == "litert-lm")
                rounds.append(rel)
            else:
                rounds.append(found())
            if runtime == LLAMA and version in self.along:
                rounds[-1].save(along=self.along[version])
            if self.named().get(runtime) == version:
                write(os.path.join(self.top, NAMED_REL), {k: v for k, v in self.named().items() if k != runtime})
        for platform in self.vt.BY_HAND.get(runtime, ()):
            left = any(r.step("landed") and (r.request["platforms"].get(platform) or {}).get("left") for r in rounds)
            if left and not taken and not any(platform in r.state.get("on", ()) for r in mine):
                found([platform])
        late = {} if taken else self.without_file(f"{runtime}-{version}", mine)
        there = [key for key, build in sorted(late.items())
                 if f"llama-{version}-bin-android-arm64{build[len(version):]}.tar.gz" in ((facts or {}).get("archives") or {})]
        if there:
            found([f"android:{key}" for key in there])
        for platform, entries in machines.items():
            if not any(platform in r.state.get("on", ()) or (r.step("prepared") and not r.request.get("on")
                       and (r.request["platforms"].get(platform) or {}).get("twins")) for r in mine):
                found([platform]).save(programs={platform: entries})
        word, landed = (lambda names: {self.vt.pin_watch.WEEKLY[name][0] for name in names}), [r for r in rounds if r.step("landed")]
        for rel in rounds:
            before = [r for r in landed if r.round < rel.round]
            if before or out_on:
                rel.new = word(out_on or row["platforms"]) - (word(before[-1].request.get("out_on") or ()) if before else set())
        self.outs[runtime, version] = word(out_on) if out_on else None
        for rel in mine:
            rel.missing = [platform for platform in row["platforms"] if platform not in out_on] if out_on else []
            rel.unmoved = next((r.request["move"]["reason"] for r in rounds if r.step("prepared") and r.request["move"].get("again")
                                and not any(later.step("prepared") for later in rounds if later.round > r.round)), "")

    def tick(self):
        """-> (exit code, the words of the ledger line)."""
        if self.auto_wrong:
            self.notes.append(self.auto_wrong)
        tip = self.fetch()
        self.wishes()
        tip = self.dp.rev(self.top, OWN_REF)
        known = {r.name: r for r in self.releases()}
        upstream = self.upstream(tip, known)
        rows, index = self.scan(tip, upstream)
        for runtime, row in rows.items():
            for version, out_on in sorted(self.vt.releases_of(row), key=lambda r: self.vt.version_key(runtime, r[0]), reverse=True):
                self.entries(known, runtime, row, version, out_on, (upstream.get("releases") or {}).get(runtime))
        if self.laid and self.laid_facts is not None and upstream.get(LLAMA) != self.laid and LLAMA in rows:
            self.entries(known, LLAMA, rows[LLAMA], self.laid, None, self.laid_facts)
        newest = {}
        for rel in known.values():
            v = newest.setdefault(rel.runtime, rel.version)
            if self.vt.version_key(rel.runtime, rel.version) > self.vt.version_key(rel.runtime, v):
                newest[rel.runtime] = rel.version
        if known:
            self.export()
        parts, held = [], False

        def place(rel):     # what is on main already needs no landing: it comes behind what does
            laid = rel.round == 1 and not rel.step("prepared") and bool(self.lines_on(rel, tip))
            return laid, rel.runtime, self.vt.version_key(rel.runtime, rel.version), rel.round
        for rel in sorted(known.values(), key=place):
            if rel.state.get("closed"):
                continue
            tip = self.dp.rev(self.top, OWN_REF)
            before, self.events = rel.state.get("told"), []
            words, stopped = self.one(rel, tip, rows, index, upstream, newest)
            if words.startswith("the pin is on") and rel.step("shown"):
                rel.save(closed=words)
            held |= stopped
            log(f"{rel.name}: {words}")
            # the whole words once, then only that nothing changed
            parts.append(f"{rel.name}: " + "; ".join([*self.events, words if words != before else "as before"]))
            rel.save(told=words)
        self.wishes()
        self.write_wanted()
        said = os.path.join(self.top, STATES_REL, "notes.json")
        old = read(said) if os.path.exists(said) else []
        write(said, [steady(n) for n in self.notes])
        # a release that was taken out is still newer than its pin: say that, and how it comes back
        out = [f"{rel.name}: closed, {rel.state['closed']}; `python3 scripts/release_road.py retry {rel.name}` starts again with it"
               for rel in known.values() if rel.state.get("closed") and rel.round == 1 and rel.version == newest[rel.runtime]
               and (rel.runtime == LLAMA or rel.version in [v for v, _ in self.vt.releases_of(rows.get(rel.runtime, {}))])]
        return int(held), "; ".join([*parts, *(n for n in self.notes if steady(n) not in old)]) or "; ".join(out) or "no release newer than its pin"


def ledger(top, started, t0, verdict, words, code):
    path = os.path.join(top, LEDGER_REL)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    row = (started, time.strftime("%F %T"), NAME, "", verdict, " ".join(words.split()), code, round((time.monotonic() - t0) / 60, 1), 1)
    with open(path, "a", encoding="utf-8") as fh:
        if fh.tell() == 0:
            fh.write("\t".join(LEDGER_HEAD) + "\n")
        fh.write("\t".join(map(str, row)) + "\n")


def news(top, since):
    """For the morning check: what this road pushed since SINCE ("YYYY-MM-DD HH:MM:SS") and what waits for a person now ->
    [{"device", "what", "why", "since", "next", "person", "step"}], the pushes first. It reads STATE.json files alone."""
    out, waits, base = [], [], os.path.join(top, STATES_REL)
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        path = os.path.join(base, name, "STATE.json")
        if not os.path.isfile(path):
            continue
        state = read(path)
        out += [dict(device=NAME, what=f"{name}: {p['words']}", why="", since=p["at"], next="", person=False, step="")
                for p in state.get("pushes", []) if p["at"] >= since]
        for call in (state.get("call") or {}, state.get("main_red") or {}):
            if call.get("at", "") >= since:         # once, also for lines that are out by then
                waits.append(dict(device=NAME, what=name, why=call["why"], since=call["at"], next="", person=True, step=call["step"]))
        if state.get("person") and not state.get("closed"):
            waits.append(dict(device=NAME, what=name, why=state["person"], since=(state.get("stop") or {}).get("since") or state.get("asked"),
                              next="", person=True, step=state["person"]))
    return out + waits


def waiting_files(top):
    """For the morning check: the releases that run on some phones while others have no file of theirs yet -> [{"tag", "file": the build that
    is missing, "phones": their names in the schedule, "since": the day the others' lines came onto main, "waits_since": the first such day
    of the releases in a row that had no file for these phones}], [] when none waits. A newer release closes the one before it, a week
    later at the earliest, so "since" alone never says that a phone has waited for longer. The road looks for such a file at every start,
    so nobody has to do anything. It reads the files under logs/releases alone."""
    found, out = all_releases(top), {}
    landed = sorted((rel for rel in found if rel.round == 1 and rel.step("landed")), key=lambda rel: rel.step("landed")["at"], reverse=True)
    for n, rel in enumerate(landed):
        day = rel.step("landed")["at"][:10]
        for phone, build in {} if rel.state.get("closed") else Road.without_file(rel.release, found).items():
            first = day
            for older in landed[n + 1:]:
                if older.runtime == rel.runtime:
                    if phone not in Road.without_file(older.release, found):
                        break
                    first = older.step("landed")["at"][:10]
            out.setdefault((rel.version, build, day, first), []).append(phone)
    return [dict(tag=tag, file=build, phones=sorted(phones), since=day, waits_since=first) for (tag, build, day, first), phones in sorted(out.items())]


def wanted(top, phone, day, bad=None):
    """The pairs that PHONE should measure in a free hour of DAY, the most wanted first: [{column of WANTED_HEAD: value}]. From WANTED.tsv,
    then from each WANTED-<writer>.tsv beside it: one program writes one file, whole, and this script none but its own. A line that
    begins with # says nothing. What cannot be read is left out alone, with a sentence in the list BAD, or in the log without one."""
    out, wrong, folder = [], [], os.path.join(top, STATES_REL)
    names = [n for n in os.listdir(folder) if re.fullmatch(r"WANTED(-[A-Za-z0-9_.-]+)?\.tsv", n)] if os.path.isdir(folder) else []
    for name in sorted(names, key=lambda n: (n != os.path.basename(WANTED_REL), n)):
        with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
            rows = [(n, line.rstrip("\r\n").split("\t")) for n, line in enumerate(fh, 1) if line.strip() and not line.startswith("#")]
        if not rows or tuple(rows[0][1]) != WANTED_HEAD:
            wrong.append(f"{name} has not the columns {', '.join(WANTED_HEAD)}")
            continue
        for n, row in rows[1:]:
            if len(row) != len(WANTED_HEAD) or not re.fullmatch(r"\d{4}-\d\d-\d\d", row[2]):
                wrong.append(f"{name}, line {n}: " + (f"{len(row)} columns, not {len(WANTED_HEAD)}" if len(row) != len(WANTED_HEAD) else
                                                      f"until is {row[2][:40]!r}, not a day (YYYY-MM-DD)"))
            elif row[0] == phone and row[2] >= str(day):
                out.append(dict(zip(WANTED_HEAD, row)))
    if bad is None:
        for words in wrong:
            log(words)
    else:
        bad += wrong
    return out


def landed_on(top, day):
    """The versions whose lines came into the lists on DAY and are still followed, as this computer's folders of the releases say."""
    out = set()
    for path in glob.glob(os.path.join(top, STATES_REL, "*", "STATE.json")):
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        m = re.fullmatch(r"[a-z][a-z.-]*?-(b\d+|v?\d+\.\d+\.\d+)(?:-round\d+)?", os.path.basename(os.path.dirname(path)))
        if m and not state.get("closed") and str((state["steps"].get("landed") or {}).get("at", "")).startswith(str(day)):
            out.add(m[1])
    return out


def find(top, name, road=None):
    """The release NAME; with a ROAD also one that this checkout has no folder of and main has lines of: `drop` stands in the message
    of the commit that brought them, and works on every computer."""
    m = re.fullmatch(r"([a-z][a-z.-]*?)-(b\d+|v?\d+\.\d+\.\d+)(?:-round(\d+))?", name)
    if m and road and not m[3] and not os.path.exists(os.path.join(top, STATES_REL, name)):
        rel = Release(top, m[1], m[2])
        if road.find_landed(rel, road.fetch()):
            return rel
    if not m or not os.path.isfile(os.path.join(top, STATES_REL, name, "STATE.json")):
        raise SystemExit(f"no release {name!r} under {STATES_REL}")
    return Release(top, m[1], m[2], int(m[3] or 1))


def take(top, release, again=False):
    """The next version of llama.cpp is RELEASE -> what comes of it, in words."""
    m = re.fullmatch(r"llama\.cpp-(b\d+)", release)
    if not m:
        raise SystemExit(f"{release!r}: want llama.cpp-BUILD (llama.cpp-b13642); the other runtimes are taken as they are released")
    road = Road(top)
    known = {r.name: r for r in road.releases()}
    key = lambda version: road.vt.version_key(LLAMA, version)        # noqa: E731
    pinned = road.llama_pin("HEAD")
    if key(m[1]) <= key(pinned):
        raise SystemExit(f"{release} is not newer than the pinned {pinned}")
    there = max((r.version for r in known.values() if r.runtime == LLAMA), key=key, default=None)
    if there and key(there) >= key(m[1]) and not again:
        raise SystemExit(f"{release}: {LLAMA}-{there} was there already, and an older build is not compared after a newer one")
    write(os.path.join(top, NAMED_REL), {**road.named(), LLAMA: m[1]})
    return f"{release}: the next tick takes it"


def main(argv=None):
    if argv is None and sys.argv[1:2] == ["_there"]:
        return prepare_there(os.path.abspath(sys.argv[2]))
    if argv is None and sys.argv[1:2] in (["_free"], ["_look"]):
        print(json.dumps(free_here(json.loads(sys.argv[2])) if sys.argv[1] == "_free" else look_here(sys.argv[2])))
        return 0
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT, help="the checkout whose logs/ and lists the nights use (default: this one)")
    sub = ap.add_subparsers(dest="command", required=True)
    t = sub.add_parser("tick", help="the next step of every release")
    t.add_argument("--dry-run", action="store_true", help="everything but the pushes")
    sub.add_parser("status", help="one line per release, and per prepared pin move that waits")
    d = sub.add_parser("drop", help="take a release's lines beside the pin out, in one commit")
    d.add_argument("release")
    d.add_argument("--why", default=BY_COMMAND, help="the reason, word for word in the commit message; "
                   "leave it out when the lines have to go at once (default: %(default)s)")
    d.add_argument("--platform", choices=AUTO_NAMES, help="only the lines of this one")
    d.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("retry", help="try again what waits for a person")
    r.add_argument("release")
    n = sub.add_parser("take", help="this build of llama.cpp next, not the newest one")
    n.add_argument("release", metavar="llama.cpp-BUILD")
    args = ap.parse_args(argv)
    top = os.path.realpath(args.root)
    if args.command == "status":
        road = Road(top)
        for rel in road.releases():
            done = ", ".join(f"{k} {v['at'][5:16]}" for k, v in rel.state["steps"].items())
            print(f"{rel.name}: {done}; {rel.state.get('closed') or (rel.state.get('stop') or {}).get('why') or rel.state.get('next')}")
        if not road.releases():
            print("no release is on its way")
        try:
            for name, patch, until in road.waiting():
                print(f"{name} waits to go onto main{until}" + (f": {road.lacks(name, patch)}, and no line goes in or out before it is there"
                                                                if road.lacks(name, patch) else "" if road.applies(patch) else f" and {STALE}"))
        except (Held, Waits) as e:
            print(e)
        return 0
    started, t0 = time.strftime("%F %T"), time.monotonic()
    os.makedirs(os.path.join(top, STATES_REL), exist_ok=True)
    with open(os.path.join(top, STATES_REL, ".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if args.command == "drop" and not args.dry_run and os.path.isdir(os.path.join(top, STATES_REL, args.release)):
                rel = find(top, args.release)
                write(os.path.join(rel.folder, WISH), dict(why=args.why, platform=AUTO_NAMES.get(args.platform), at=started))
                if not Road(top).sw["push_bench"]:
                    log(f"NOT taken out: {rel.release}: push_bench is off in this checkout; the first tick that finds it on takes the lines out")
                    return 1
                log(f"another tick runs: it puts no line of {rel.release} onto main any more, and takes out those that are there before it ends")
                return 0
            log("another tick runs: nothing done")
            if args.command == "tick":
                ledger(top, started, t0, "BUSY", "another tick was still at work", 0)
            return 0 if args.command == "tick" else 1
        if args.command == "take":
            print(take(top, args.release))
            return 0
        if args.command == "retry":
            rel = find(top, args.release)
            if rel.state.get("closed") and rel.runtime == LLAMA:
                take(top, rel.release, again=True)      # that build, not the newest one of today
            if rel.state.get("closed"):         # from the start: a new preparation, a new word
                n = 1
                while os.path.exists(os.path.join(rel.folder, f"before-{n}")):
                    n += 1
                old = [e for e in os.listdir(rel.folder) if not e.startswith("before-")]
                os.mkdir(os.path.join(rel.folder, f"before-{n}"))
                for e in old:
                    os.rename(os.path.join(rel.folder, e), os.path.join(rel.folder, f"before-{n}", e))
                for later in Road(top).releases() if rel.round == 1 else []:       # the first round brings what they had
                    if later.release == rel.release and later.round > 1:
                        os.rename(later.folder, os.path.join(rel.folder, f"before-{n}", later.name))
            else:
                if not rel.step("prepared"):        # an archive that was published again has another sum in today's index
                    shutil.rmtree(os.path.join(rel.folder, "inputs"), ignore_errors=True)
                rel.save(stop=None, told=None, person=None)
            print(f"{rel.name}: the next tick {'starts again with it' if rel.state.get('closed') else 'tries again'}")
            return 0
        code, words = 1, "stopped without a word"
        try:
            road = Road(top, args.dry_run)
            if args.command == "tick":
                code, words = road.tick()
            else:
                rel = find(top, args.release, road)
                platform = AUTO_NAMES.get(args.platform)
                road.drop(rel, args.why, "a person", platform)
                road.close(rel, args.why, platform)
                road.write_wanted()
                code, words = 0, f"{rel.name}: " + "; ".join([*(road.events or ["its lines are not in the lists"]), *road.notes])
        except (Waits, Held) as e:
            if args.command == "drop" and not args.dry_run:     # somebody waits for the lines to be gone: never a 0, and no tick repeats it
                why = str(e).split("; tried again at the ")[0]
                code, words = 1, f"NOT taken out: {args.release}: {why}; no tick repeats this, so the same command again when that is over"
            elif isinstance(e, Waits):
                code, words = 0, str(e)
            else:
                code, words = 1, f"{e}; tried again at the next tick" if not e.person else f"{e}; a person"
        except Exception as e:          # noqa: BLE001 - the line must come
            traceback.print_exc()
            code, words = 1, f"{type(e).__name__}: {e}"[:300]
        finally:
            ledger(top, started, t0, "HELD" if code else "OK", words, code)
    log(words)
    return code


if __name__ == "__main__":
    sys.exit(main())

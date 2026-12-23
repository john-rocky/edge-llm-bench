"""What a person sees while `./bench compare` runs on this Mac or Linux machine.

The planner, the runner and the engines print for whoever repairs them. All of it goes, whole, into compare.log in the
records' folder. This module turns the few lines a reader needs into plain words: which file is measured, how fast it
was, why a measurement is repeated, and what the checks say about the numbers. It only reads what the programs print and
the records they wrote, so a comparison is the same with it and without it (--verbose prints everything).

Every line is printed once and never redrawn, so a pipe or a file gets the same text as a terminal.
"""
import contextlib
import copy
import io
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

import bench_setup
import compare_extra
import mac_program
import model_list
from render_leaderboard import SPREAD_FLAG
import run_mac_matrix

LOG = "compare.log"
NOT_COUNTED = "none of its runs can be counted"
NAMES = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp", "mlx-swift": "MLX", "executorch": "ExecuTorch",
         "core-ai": "Core AI"}
SETS = {"w4": "4-bit weights", "w8": "8-bit weights", "w4e8": "4-bit weights and an 8-bit token embedding",
        "w4h8": "4-bit weights, an 8-bit output head and an 8-bit token embedding"}
# One run on an M4 Max (1,024 to 1,400 tokens in, 256 out) takes about half a second plus a second per GB of the file,
# read from the records of 2026-12-23: 1.0 s at 0.4 GB, 6.3 to 8.0 s at 7 GB, 6.0 to 7.7 s at 9 to 10 GB. Loading the file
# and ending the program take about 5 s per measurement.
RUN_SECONDS, RUN_SECONDS_PER_GB, LOAD_SECONDS = 0.5, 1.0, 5
TAIL = 15        # lines of the log a failure prints
STOP_SECONDS = 10     # after a stop: what has not ended by itself is killed
GIVE_UP_SECONDS = 30  # ... and what a kill does not end either is named

FIRST_LOAD = re.compile(r"=== first load of (\S+), which .*===$")
FIRST_LOAD_FAILED = re.compile(r"=== first load of (\S+) failed .*===$")
STARTED = re.compile(r"=== CELL (\S+) / (\S+) / (\S+) .*?(?:start=(\d+)( again)? )?===$")
REPEATED = re.compile(r"=== gate: (\w+) ?(.*?) — .* cooldown (\d+)s, re-run once ===$")
FINISHED = re.compile(r"=== (?:cooldown \d+s|campaign dir: .*) ===$")
FLAGGED = re.compile(r"GATE_FAIL (\S+) (\S+) (\S+) .*?(?:retry|verdict)='(\w+) ?([^']*)'")
NATIVE = re.compile(r"native-benchmark-(\d+)x(\d+)$")
WAITING = re.compile(r"waiting for a quiet machine: (.+)")
QUIET = "quiet machine again: measuring"
BUSY = re.compile(r"busy machine, measured at once: (.+)")
BUSY_START = re.compile(r"busy start: (.+)")
NOT_USED = re.compile(r"start not used: (.+)")
DIED = re.compile(r"start failed: (.+)")
WRONG_TEXT = re.compile(r"answers failed the text check: (\d+ of \d+)")
STAYED_BUSY = re.compile(r"the machine (stayed busy for .+)")
QUESTIONS = re.compile(r"=== QUESTIONS (.+) ===$")
ANSWERS = re.compile(r"answers: (.+)")
NO_ANSWERS = re.compile(r"no usable answers: (.+)")
NOT_A_RESULT = "not a result: the machine was busy"
PROGRAMS_OWN = re.compile(r"\s*$|=== |load average |\{'systemName'")  # lines of the log that say nothing to a reader when a step fails
ERROR = re.compile(r"(?:^|\W)error: *(.+)", re.I)


class Stopped(Exception):
    """Ctrl-C, a closed terminal or `kill`: the signal's number."""


def ending_signals():
    """The signals that end a run. Under nohup a closed terminal is not one of them."""
    return [number for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
            if number != signal.SIGHUP or signal.getsignal(number) != signal.SIG_IGN]


def minutes(seconds):
    count = math.ceil(seconds / 60)
    return f"{count} minute{'' if count == 1 else 's'}"


def pause(seconds):
    return minutes(seconds) if seconds >= 60 and seconds % 60 == 0 else f"{seconds} seconds"


def spent(seconds):
    return f"{round(seconds)} seconds" if seconds < 90 else minutes(seconds)


def listing(names):
    """"A", "A and B", "A, B and C"."""
    return " and ".join(part for part in (", ".join(names[:-1]), names[-1]) if part)


def shown(path):
    """The path as the reader's shell takes it: short below the working folder."""
    path = Path(path)
    return str(path.relative_to(Path.cwd())) if path.is_relative_to(Path.cwd()) else str(path)


def name_of(file):
    where = f"{Path(file['file']).name} from {file['repo']}" if file.get("file") else file["repo"]
    if "local" in file:
        where = str(file["local"])
    return where + (f", {bench_setup.megabytes(file['bytes'])}" if file.get("bytes") else "")


def file_count(files):
    """"4 model files (1,425 MB)"."""
    size = sum(file.get("bytes") or 0 for file in files)
    return f"{len(files)} model file{'' if len(files) == 1 else 's'}" + (f" ({bench_setup.megabytes(size)})" if size else "")


def this_mac():
    """"Apple M4 Max, 128 GB, macOS 27.0", or "" elsewhere."""
    if sys.platform != "darwin":
        return ""
    chip, memory, system = (bench_setup.output(command) for command in (
        ["sysctl", "-n", "machdep.cpu.brand_string"], ["sysctl", "-n", "hw.memsize"], ["sw_vers", "-productVersion"]))
    return ", ".join(part for part in (chip, memory and f"{int(memory) / 2**30:.0f} GB", system and f"macOS {system}")
                     if part)


class Measurement:
    """One row of the plan: one file on one task."""

    def __init__(self, row):
        _, self.runtime, self.model_id, self.task, *options = row.split()
        options = dict(option.split("=", 1) for option in options)
        self.reference = options.get("anchor") == "1"
        self.runs = int(options.get("runs", os.environ.get("RUNS", 4)))
        self.pause = int(options.get("cooldown", os.environ.get("BASE_COOLDOWN", model_list.MAC_COOLDOWN_SECONDS)))
        self.start = int(options["start"]) if "start" in options else None  # on Linux: which start of the engine this is
        self.again = False
        self.expected = 0
        self.launches = 1
        self.arm = run_mac_matrix.arm_of(self.runtime, options.get("backend"))
        self.first_load = compare_extra.added_seconds(self.runtime)[0] > 0

    @property
    def cell(self):
        """What the runner's own lines call it."""
        return self.runtime, self.model_id, self.task

    @property
    def key(self):
        """What its records and the report call it: ExecuTorch's name there has the delegate too."""
        return self.arm, self.model_id, self.task

    def expect(self, size):
        """The usual seconds on an M4 Max, for a file of `size` GB."""
        run, more = compare_extra.USUAL_RUN.get(self.arm, (RUN_SECONDS, RUN_SECONDS_PER_GB))
        between = compare_extra.added_seconds(self.runtime)[1]
        self.expected = LOAD_SECONDS + self.runs * (run + more * size) + (self.runs - 1) * between

    def what(self):
        native = NATIVE.match(self.task)
        name = NAMES.get(self.runtime, self.runtime)
        if self.reference:
            return ("Reference: a small model that is the same in every comparison, "
                    "to show how fast this Mac is right now")
        if native:
            return f"{name} runs its own benchmark: {int(native[1]):,} tokens in, {int(native[2]):,} out"
        if self.task.startswith("long-context-"):
            return f"{name} reads a long text and writes an answer"
        return f"{name} runs {self.task}"

    def subject(self):
        """The measurement in the middle of a sentence."""
        if self.reference:
            return "the reference"
        return (f"{NAMES.get(self.runtime, self.runtime)} on "
                + ("its own benchmark" if NATIVE.match(self.task) else
                   "the long text" if self.task.startswith("long-context-") else self.task))


def trouble(kind, value, runs):
    """Why a measurement does not stand: the runner's verdict (scripts/cell_gate.py) in words."""
    counted = max(runs - 1, 1)
    return {
        "SPREAD": f"the {counted} counted runs were {value} % apart",
        "HOT": "the Mac was already hot when a run began",
        "DEAD": f"{value} of the {runs} runs gave no speed",
        "COLLAPSE": "one run was less than half as fast as the others",
        "DEGENERATE": f"the answer repeats itself in {value} of the {runs} runs",
    }.get(kind, "the runs did not pass their check")


class Screen:
    """The reader's lines. `verbose` prints the programs' own output instead, as it is."""

    def __init__(self, verbose=False, clock=time.monotonic):
        self.verbose, self.clock = verbose, clock
        self.out = sys.stdout
        self.detail = io.StringIO()  # what the planner prints
        self.planned = False
        self.log = self.log_path = None
        self.rows, self.done, self.now, self.begun = [], 0, None, None
        self.loading = None  # the row whose model is loaded once before it is measured
        self.result = lambda _measurement: None
        self.took = self.took_expected = 0
        self.estimates = True
        self.threads = self.seconds = None  # of a Linux machine: threads per engine, roughly how long the comparison takes
        self.at_once = False                # --now
        # The measurement that runs now: it started on a busy machine; what kept the machine busy; its speeds do not fit the clock;
        # the engine ended early; how many of its answers failed the text check.
        self.busy = self.lost = self.apart = self.died = self.wrong = None
        self.repeats, self.error, self.flagged = 0, None, {}

    def say(self, text=""):
        if not self.verbose:
            print(text, file=self.out, flush=True)

    # ---------- the plan ----------

    @contextlib.contextmanager
    def planning(self):
        """What is printed inside goes to the log. When the files cannot be chosen, it is the explanation, and it is
        printed."""
        if self.verbose:
            yield
            return
        try:
            with contextlib.redirect_stdout(self.detail):
                yield
        except ValueError:
            if not self.planned:
                print(self.detail.getvalue(), end="", file=self.out, flush=True)
            raise

    def plan(self, model, set_name, files, left_out, versions, cells="", machine=None, note=None, threads=None, seconds=None,
             at_once=False, no_winner=()):
        """The first lines: the model, this machine, each runtime with its version, its CPU threads and its file, and what this
        comparison will not decide (no_winner.py)."""
        self.planned = True
        self.threads, self.seconds, self.at_once = threads, seconds, at_once
        self.rows = [Measurement(row) for row in cells.splitlines()]
        sizes = {(file["runtime"], file["model_id"]): file["bytes"] / 1e9 for file in files if file.get("bytes")}
        for row in self.rows:
            row.expect(sizes.get((row.runtime, row.model_id), 0.4))  # the reference model's size
        if machine is None:
            mac = this_mac()
            machine = f"on this Mac: {mac}" if mac else ""
        self.say(f"{model['base']} with {SETS.get(set_name, set_name)}" + (f", {machine}" if machine else ""))
        for file in files:
            runtime = file["runtime"]
            name, version = NAMES.get(runtime, runtime), versions.get(runtime) or ""
            if version:
                version = mac_program.text({runtime: version}) if runtime in mac_program.NAMES else f"{name} {version}"
            title = version if version.startswith(name) else f"{name} ({version})" if version else name
            if threads:
                title += f", {threads} threads"
            elif compare_extra.on_cpu(run_mac_matrix.arm_of(runtime, file.get("backend"))):
                title += ", on the CPU"
            self.say(f"  {title}: {name_of(file)}")
        for runtime, reason in left_out:
            self.say(f"  {NAMES.get(runtime, runtime)} is left out: {reason}")
        if note:
            self.say(f"  {note}")
        for line in no_winner:
            self.say(line)
        self.say()

    def usual(self):
        return sum(row.expected for row in self.rows) + sum(row.pause for row in self.rows[1:])

    def times(self, limit):
        """How long the measurement takes, on the Mac the estimate was read from and at most. Without a limit (Linux) it is
        a rough guess, and each measurement first waits for a quiet machine."""
        runs = max(row.runs for row in self.rows)
        if limit is None:
            starts = max(row.start for row in self.rows)
            how = (f"For its own benchmark each engine starts {starts} times, and the engines take turns." if starts > 1 else
                   "Each engine starts once for a task.")
            self.say(f"{len(self.rows)} measurements. {how}\nEach measurement runs its file {runs} times. The first run is a warm-up "
                     f"and does not count.\nOn a quiet machine this takes roughly {minutes(self.seconds)}: a guess from the size "
                     f"of the files{f' and the {self.threads} threads' if self.threads else ''}.\nBefore the first one, each "
                     "engine answers four short questions. A file that cannot answer them is not measured.")
            self.say("With --now nothing waits. When the machine is busy, the numbers are marked: "
                     f"{NOT_A_RESULT}." if self.at_once else
                     "Each measurement first waits until the machine is quiet, for up to 60 minutes.")
            return
        pauses = sorted({row.pause for row in self.rows[1:]})
        between = (f"{pause(pauses[0])}" if len(pauses) == 1 else f"{pauses[0]} to {pauses[-1]} seconds") if pauses else ""
        self.say(f"{len(self.rows)} measurements" + (f", with a pause of {between} before each new one so that the Mac "
                                                     "cools down." if between else "."))
        self.say(f"Each file runs {runs} times per measurement. The first run is a warm-up and does not count.")
        first = next((NAMES[row.runtime] for row in self.rows if row.first_load), None)
        if first:
            self.say(f"{first} loads its model once before its measurement. macOS compiles a model at its first load, which "
                     "can take minutes. That time does not count.")
        self.say(f"On a quiet Mac with an M4 Max this takes about {minutes(self.usual())}"
                 + (", without that first load" if first else "") + "; other Macs take longer. If measurements have to be "
                 f"repeated{' or the first load is slow' if first else ''}, it can take up to {minutes(limit)}.")

    def dry_run(self, limit, note, command, fetch=None, program=True, mac=True):
        """The end of --dry-run: what a measurement would take. (With --verbose, the plan as the programs read it.)
        mac=False: a Mac's comparison, planned on a computer that is not a Mac."""
        self.times(limit)
        self.say(note)
        if not mac:
            line = f"Nothing was measured. This computer is not a Mac. To measure, run this on a Mac: {command}"
            print(line, file=self.out, flush=True)  # with --verbose too: say() is silent there
            return
        if not program:
            self.say(f"There is no benchmark program here yet: run {mac_program.SETUP} before the measurement.")
        self.say("Nothing was measured." + (f" To download: {fetch}\nThen, to measure: {command}" if fetch else
                                            f" To measure: {command}"))

    # ---------- the run ----------

    def start(self, directory, limit, result):
        """Open the log with the plan in it, and say what comes. `result` reads a measurement's records."""
        self.log_path = Path(directory) / LOG
        self.log = self.log_path.open("ab")
        self.log.write(self.detail.getvalue().encode())
        self.log.flush()
        self.result, self.estimates = result, limit is not None
        if self.verbose:
            print(f"Log: {shown(self.log_path)}", file=self.out, flush=True)
        self.times(limit)
        self.say("Close heavy programs first: other work on the CPU, the GPU or in memory changes the numbers.")
        self.say(f"Everything the programs print is in {shown(self.log_path)}")
        self.say()

    def step(self, name, command, cwd):
        """Run one step of the runner with its whole output in the log -> its exit code."""
        note = f"Starting the {name}."
        self.log.write(f"{note}\n".encode())
        if self.verbose:
            print(note, file=self.out, flush=True)
        child, early = None, []

        def stop(number, _frame):
            if child is None:
                early.append(number)  # while it starts: stopped below, once there is something to stop
            else:
                raise Stopped(number)

        before = {number: signal.signal(number, stop) for number in ending_signals()}
        try:
            # A session of its own: Ctrl-C reaches this program only, which then stops the runner and the engine together.
            child = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, start_new_session=True)
            if early:
                raise Stopped(early[0])
            for line in child.stdout:
                self.write(line)
            return child.wait()
        except Stopped:
            for number in before:
                signal.signal(number, signal.SIG_IGN)
            if left := end_session(child):
                print(f"compare: {left}", file=sys.stderr)
            else:  # else the output of what is left would have no end
                for line in child.stdout:
                    self.log.write(line)
            self.log.flush()
            raise
        finally:
            if child is not None:
                child.stdout.close()
            for number, handler in before.items():
                signal.signal(number, handler)

    def write(self, line):
        self.log.write(line)
        self.log.flush()
        text = line.decode("utf-8", "replace")
        if self.verbose:
            print(text, end="", file=self.out, flush=True)
            return
        try:
            self.read(text.rstrip("\n"))
        except (ArithmeticError, AttributeError, LookupError, OSError, TypeError, ValueError) as exc:
            # The lines on the screen never stop a measurement.
            self.log.write(f"compare_screen: {exc!r}\n".encode())

    def read(self, line):
        """One line of the runner -> at most a few of the reader's."""
        if found := QUESTIONS.match(line):
            self.say(f"First   {found[1]} answers four short questions")
        elif self.now is None and (found := ANSWERS.match(line)):
            self.say(f"        {found[1]}")
        elif found := STARTED.match(line):
            self.finish()
            cell, start = found.groups()[:3], int(found[4] or 0) or None
            self.now = next((row for row in self.rows if (row.cell, row.start) == (cell, start)), None)
            if self.now is None:
                return
            loaded, self.loading = self.loading, None
            self.begun = self.clock()
            self.error = self.busy = self.lost = self.apart = self.died = self.wrong = None
            if loaded is self.now:
                self.say(f"        {self.now.what()}")
                return
            if found[5]:
                self.now = copy.copy(self.now)
                self.now.again = True
                self.repeats += 1
                self.say(f"Once more  {self.now.what()}")
                return
            self.done = self.rows.index(self.now) + 1
            self.say(f"{self.done} of {len(self.rows)}  {self.now.what()}")
        elif found := FIRST_LOAD.match(line):
            self.finish()
            self.loading = next((row for row in self.rows if row.first_load and row.model_id == found[1]), None)
            if self.loading is None:
                return
            self.begun, self.error = self.clock(), None
            self.done = self.rows.index(self.loading) + 1
            self.say(f"{self.done} of {len(self.rows)}  {NAMES[self.loading.runtime]} loads its model once. At the first "
                     "load macOS compiles it, which can take minutes and does not count.")
        elif self.loading is not None:
            if FIRST_LOAD_FAILED.match(line):
                why = f"The program said: {self.error}" if self.error else "The log has what the program said."
                self.say(f"        No speed: {NAMES[self.loading.runtime]} could not load the model. {why}")
                self.loading = None
            elif FINISHED.match(line):
                self.say(f"        Loaded after {spent(self.clock() - self.begun)}.")
            elif found := ERROR.search(line):
                self.error = found[1]
        elif self.now is None:
            return
        elif found := REPEATED.match(line):
            kind, value, wait = found[1], found[2], int(found[3])
            self.repeats += 1
            self.now.launches = 2
            self.begun += wait
            reason = trouble(kind, value, self.now.runs)
            self.say(f"        {reason[0].upper()}{reason[1:]}. Waiting {pause(wait)}, then measuring this file once more.")
        elif found := FLAGGED.match(line):
            kind, value = found[4], found[5]
            reason = trouble(kind, value, self.now.runs)
            self.flagged[self.now.key] = kind, reason
            self.say(f"        {reason[0].upper()}{reason[1:]}. That speed is not a result." if kind == "DEGENERATE" else
                     f"        The repeat was no better: {reason}. Take its speed as a rough one.")
        elif found := WAITING.match(line):
            self.say(f"        Waiting for a quiet machine: {found[1]}")
        elif line == QUIET:
            self.say("        The machine is quiet now. Measuring.")
        elif found := BUSY.match(line):
            self.busy = True
            self.say(f"        The machine is busy: {found[1]} Measured all the same (--now).")
        elif found := BUSY_START.match(line):
            self.lost = found[1]
        elif found := NOT_USED.match(line):
            self.apart = found[1]
        elif found := DIED.match(line):
            self.died = found[1]
        elif found := WRONG_TEXT.match(line):
            self.wrong = found[1]
        elif line.startswith("SKIPPED "):
            self.say("        This Mac cannot run it, so it is left out. The log has the reason.")
            self.now = None
        elif FINISHED.match(line):
            self.finish()
        elif found := ERROR.search(line):
            self.error = found[1]

    def finish(self):
        """The measurement that just ended: its speed, read from its records as the report reads it."""
        row, self.now = self.now, None
        if row is None:
            return
        self.took += max(self.clock() - self.begun, 0) / row.launches
        self.took_expected += row.expected
        if row.reference:  # a tiny model and a short chat say little about the files to compare
            self.took = self.took_expected = 0
        once_more = ("" if row.again or self.at_once else " It runs once more at the end, together with the other engine."
                     if NATIVE.match(row.task) else " It runs once more.")
        if self.died:
            self.say(f"        No speed: {self.died}.{once_more}{self.left()}")
            return
        runs, prefill, decode = self.result(row) or (0, None, None)
        if self.wrong and not decode:
            self.say(f"        No speed: {self.wrong} answers failed the text check. The report shows how the answer starts.{self.left()}")
            return
        if not decode:
            why = f"The program said: {self.error}" if self.error else "The log has what the program said."
            self.say(f"        No speed: {f'none of its {runs} runs gave one' if runs else 'the measurement did not finish'}. "
                     f"{why}{self.left()}")
            return
        speed = f"writes {decode:,.0f} tokens per second"
        if prefill and not row.reference:
            speed = f"reads {prefill:,.0f} and {speed}"
        text = f"        {speed[0].upper()}{speed[1:]}."
        if self.apart or self.lost and not self.at_once:
            text += f" Not counted: {self.apart or f'the machine was busy {self.lost}'}.{once_more}"
        elif self.busy or self.lost:
            text += f" {NOT_A_RESULT[0].upper()}{NOT_A_RESULT[1:]}."
        if runs < row.runs:
            text += f" Only {runs} of {row.runs} runs finished."
        self.say(text + self.left())

    def left(self):
        rest = self.rows[self.done:]
        if not rest or not self.took_expected or not self.estimates:
            return ""
        slower = self.took / self.took_expected  # this Mac, now, against the estimate
        first = next((f", without {NAMES[row.runtime]}'s first load" for row in rest if row.first_load), "")
        return f" About {minutes(sum(row.pause + row.expected * slower for row in rest))} left{first}."

    # ---------- the end ----------

    def closing(self):
        self.say(f"\nEverything the programs printed is in {shown(self.log_path)}")

    def failure(self, step, code):
        """What a step that failed leaves on the screen: the log's last lines, its path, and the one thing to do."""
        printed = self.log_path.read_text(encoding="utf-8", errors="replace").rpartition(f"Starting the {step}.\n")[2]
        lines = [line for line in printed.splitlines() if not PROGRAMS_OWN.match(line)][-TAIL:]
        if stayed := next(filter(None, map(STAYED_BUSY.search, reversed(lines))), None):
            return (f"No comparison: this machine {stayed[1]}\nWait until the other programs have ended, then run the command "
                    f"again. With --now it measures at once, and its numbers are marked: {NOT_A_RESULT}.\n"
                    f"The whole log: {shown(self.log_path)}")
        if wrong := next(filter(None, map(NO_ANSWERS.search, reversed(lines))), None):
            return (f"No comparison, and nothing was measured. {wrong[1]}\nThe speed of a file that does not answer as it should "
                    "says nothing. Choose another file for this engine with --file, or other bits with --set.\n"
                    f"The whole log: {shown(self.log_path)}")
        busy = next((line for line in lines if line.startswith("refusing to start:")), None)
        what = "The check before the measurement" if step == "dry run" else "The measurement"
        todo = ("Another heavy program is running on this machine. Wait until it has ended, then run the command again."
                if busy else "The disk is full. Free some space, then run the command again."
                if any("No space left on device" in line for line in lines) else f"Run the command again. If it stops here again, open an issue with the log: {bench_setup.ISSUES}")
        tail = "".join(f"  {line[:300]}\n" for line in lines)
        return f"{what} stopped (exit code {code}). The last lines of the log:\n{tail}The whole log: {shown(self.log_path)}\n{todo}"

    def stopped(self):
        if not self.log_path:
            return "Stopped. Nothing was measured."
        done = self.done - ((self.now or self.loading) is not None)
        return (f"Stopped after {done} of {len(self.rows)} measurements. A comparison cannot be continued: run the "
                f"command again to start a new one. What the programs printed so far is in {shown(self.log_path)}")


def session_members(session):
    """{number: name} of the living processes of a session. (`ps` on macOS does not name a session, so each process is
    asked.) One that has ended and only waits for its parent to ask how is not living: no signal reaches it."""
    found = {}
    for line in (bench_setup.output(["ps", "-axo", "pid=,stat=,comm="]) or "").splitlines():
        pid, state, *name = line.split(None, 2)
        with contextlib.suppress(OSError):
            if not state.startswith("Z") and os.getsid(int(pid)) == session:
                found[int(pid)] = os.path.basename("".join(name)) or "a program"
    return found


def end_session(child):
    """End everything the step started -> "", or a sentence about what is still running after GIVE_UP_SECONDS. The engine
    runs in a process group of its own under gtimeout, and it would go on measuring after the runner has gone."""
    began, number = time.monotonic(), signal.SIGTERM
    while members := {pid: name for pid, name in session_members(child.pid).items() if pid != child.pid or child.poll() is None}:
        waited = time.monotonic() - began
        if waited > GIVE_UP_SECONDS:
            return (f"Still running {waited:.0f} seconds after the stop, and a kill does not end it: "
                    + ", ".join(f"{name} (process {pid})" for pid, name in members.items())
                    + ". It can slow down the next measurement. Restarting the computer ends it.")
        if waited > STOP_SECONDS:
            number = signal.SIGKILL
        for pid in members:
            with contextlib.suppress(OSError):
                os.kill(pid, number)
        time.sleep(0.2)
    child.poll()
    return ""


# ---------- the checks, in one line before the report ----------

def comparable(rows, alike=True, under="ratio"):
    """Which of the speeds stand beside each other. On a Mac, ExecuTorch's usual files run on the CPU. alike: may the
    runtimes on one part of the machine be called faster and slower by these numbers? under: see verdict."""
    names = {row.arm: NAMES.get(row.runtime, row.runtime) for row in rows}
    others = [name for arm, name in names.items() if not compare_extra.on_cpu(arm)]
    cpu = [name for arm, name in names.items() if compare_extra.on_cpu(arm)] if others else []
    if not alike:
        return (f"Not every two of the speeds below can be compared: under each {under} stands which is faster, or why neither "
                "is called so." + (f" {cpu[0]} ran on the CPU and the others on the GPU." if cpu else ""))
    if not cpu:
        return "The speeds below can be compared with each other."
    if len(others) == 1:
        return (f"{cpu[0]} ran on the CPU and {others[0]} on the GPU, so the speeds below do not show which engine is "
                "faster.")
    return (f"The speeds of {listing(others)} below can be compared with each other. {cpu[0]} ran on the CPU and the others "
            "on the GPU, so its speed does not show which engine is faster.")


def verdict(rows, arms, problems, flagged, repeats, runs, failed, alike=True, busy=False, more=(), under="ratio"):
    """Whether every check passed and what that means for the numbers.

    rows: the plan's measurements. arms: {key: the report's own aggregate}. problems: {key: why it has no speed}.
    flagged: {key: (the runner's verdict, its words)} of what a repeat did not repair. runs: {key: runs with a record}.
    failed: the keys whose program ended with an error. alike: may the runtimes of each task that ran
    on one part of the machine be called faster and slower by these numbers (render_leaderboard.not_ranked)? busy: a
    measurement started on a busy machine (--now), so none of the speeds is a result. more: lines of the caller about what did
    not pass. under: what the lines on who is faster stand under. -> lines"""
    lines = ["The machine was busy during a measurement, so none of the speeds below is a result."] if busy else []
    lines.extend(more)
    passes = "starts" if rows and rows[0].start else "runs"  # what a spread is of
    compared = [row for row in rows if not row.reference]
    for runtime in dict.fromkeys(row.runtime for row in compared):
        why = dict.fromkeys(problems[row.key] for row in compared if row.runtime == runtime and row.key in problems)
        if not why:
            continue
        name = NAMES.get(runtime, runtime)
        whole = all(row.key in problems for row in compared if row.runtime == runtime)
        where = "" if whole else " on " + " and ".join(row.subject().split(" on ", 1)[1] for row in compared
                                                      if row.runtime == runtime and row.key in problems)
        got = [arms.get(row.key) or {} for row in compared if row.runtime == runtime and row.key in problems]
        half = next((word for word, gone, other in (("prompt", "prefill", "warm"), ("writing", "warm", "prefill"))
                     if all(arm.get(other) and not arm.get(gone) for arm in got)), "")
        if half and list(why) == [NOT_COUNTED]:     # the table shows the other speed
            lines.append(f"{name} has no {half} speed{where} below: none of its runs gave one.")
            continue
        lines.append(f"{name} has no speed{where} below: {'; '.join(why)}.")
    for row in rows:
        arm = arms.get(row.key)
        if row.reference and not runs.get(row.key):
            lines.append("The reference did not finish. The speeds below stand without it, but nothing shows whether this "
                         "Mac was as fast as usual.")
        elif row.key in flagged and row.key not in problems:
            kind, reason = flagged[row.key]
            means = ("that speed is not a result" if kind == "DEGENERATE" else
                     "this Mac was not steady, so take every speed below as a rough one" if row.reference else
                     "take that speed as a rough one")
            again = "" if kind == "DEGENERATE" else ", in the repeat too"
            lines.append(f"For {row.subject()}, {reason}{again}: {means}.")
        elif arm and arm["warm"] and arm["spread"] > SPREAD_FLAG and row.key not in problems:
            lines.append(f"For {row.subject()}, the {passes} are {arm['spread']:.0f} % apart: take that speed as a rough one.")
        if arm and arm["prefill_spread"] > SPREAD_FLAG and row.key not in problems:
            lines.append(f"For {row.subject()}, the reading speeds of the {passes} are {arm['prefill_spread']:.1f} % apart: take that "
                         f"reading speed as a rough one.{'' if row.start else ' It has no prefill ratio below.'}")
        if 0 < runs.get(row.key, 0) < row.runs:
            lines.append(f"Only {runs[row.key]} of the {row.runs} runs of {row.subject()} finished.")
        elif row.key in failed and runs.get(row.key):
            lines.append(f"The program of {row.subject()} ended with an error after its runs. All its runs are recorded; "
                         "the log has the error.")
        if arm and arm["text_fail_n"] and row.key not in problems:
            lines.append(f"{arm['text_fail_n']} of the {arm['text_checked_n']} answers of {row.subject()} failed the text "
                         "check. Those runs are not counted.")
        if arm and arm.get("warm_told") and not arm.get("every_reply") and row.key not in problems:
            subject = row.subject()
            lines.append(f"{subject[0].upper()}{subject[1:]}: {arm['warm_told']}. Its speeds are as measured but are not ranked.")
    if lines:
        return ["Not all checks passed.", *(f"  {line}" for line in lines)]
    read = {row.runtime for row in compared if row.task.startswith("long-context-")}
    answers = "every answer" if read >= {row.runtime for row in compared} else "every answer that was checked"
    single = passes == "starts" and all(arm["warm_n"] < 2 for arm in arms.values())  # nothing to agree with
    lines = [f"All checks passed: every run finished, and {answers} passed the text check." if single else
             f"All checks passed: every run finished, {answers} passed the text check, and the {passes} of each file agree "
             f"within {SPREAD_FLAG:g} %, in reading and in writing.", comparable(compared, alike, under)]
    if repeats:
        lines[1] += (" One measurement had to be repeated; only the repeat counts." if repeats == 1 else
                     f" {repeats} measurements had to be repeated; only the repeats count.")
    return lines

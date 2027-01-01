"""What a person sees while `./bench compare` runs on this Mac or Linux machine.

The planner, the runner and the engines print for whoever repairs them. All of it goes, whole, into compare.log in the
records' folder. This module turns the few lines a reader needs into plain words: which file is measured, how fast it
was, why a measurement is repeated, and what the checks say about the numbers. It only reads what the programs print and
the records they wrote, so a comparison is the same with it and without it (--verbose prints everything).

Every line is printed once and never redrawn, so a pipe or a file gets the same text as a terminal.
"""
from collections import namedtuple
import contextlib
import copy
import io
import math
import os
from pathlib import Path, PurePath
import re
import signal
import statistics
import subprocess
import sys
import time

import bench_setup
from bench_common import prompt_key
import compare_extra
import exit_codes
import mac_program
import model_list
import render_leaderboard
from render_leaderboard import SPREAD_FLAG
import run_flags
import run_mac_matrix

LOG = "compare.log"
NOT_COUNTED = "none of its runs can be counted"
NOT_ALL, MEASURED, ALL_PASSED = "Not all checks passed.", "Everything was measured.", "All checks passed."
DOING = {"prefill_tps": "reading the prompt", "decode_tps": "writing the answer"}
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
ENOUGH = re.compile(r"quiet enough for a speed: (.+)")
BUSY_START = re.compile(r"busy start: (.+)")
NOT_USED = re.compile(r"start not used: (.+)")
DIED = re.compile(r"start failed: (.+)")
WRONG_TEXT = re.compile(r"answers failed the text check: (\d+ of \d+)")
STAYED_BUSY = re.compile(r"the machine (stayed busy for .+)")
QUESTIONS = re.compile(r"=== QUESTIONS (.+) ===$")
ANSWERS = re.compile(r"answers: (.+)")
LEFT_OUT = re.compile(r"=== LEFT OUT (\S+) / (\S+) / (\S+): (.+) ===$")
NO_ANSWERS = re.compile(r"no usable answers: (.+)")
TOO_SLOW = re.compile(r"((?:LiteRT-LM did not answer|llama\.cpp gave no answer)(?: .+)? in \d+ minutes?): this machine is too slow for the file")
NOT_A_RESULT = "not a result: the machine was busy"
PROGRAMS_OWN = re.compile(r"\s*$|=== |load average |\{'systemName'")  # lines of the log that say nothing to a reader when a step fails
ERROR = re.compile(r"(?:^|\W)error: *(.+)", re.I)
RAISED = re.compile(r"^(?:\w+\.)*\w*(?:Error|Exception): (.+)")                # the last line of a Python traceback
CALL_FAILED = re.compile(r"^\w+ failed with status \w+ \(\d+\): (?:[A-Z_]+: )?")  # what LiteRT-LM's library writes before its reason
# What stopped a measurement and can be gone at a second run, with what to do first. The error of a file comes again each time.
AGAIN = ((re.compile(r"refusing to start:"), "Another heavy program is running on this machine. Wait until it has ended, then run the command again."),
         (re.compile(r"exit code -(?:9|15)\b"), "A program was ended from outside. Run the command again. If that happens each time, the machine may have too little memory "
                                                 "for the file."),
         (re.compile(r"No space left on device"), "The disk is full. Free some space, then run the command again."),
         (re.compile(r"urlopen error|HTTP Error (?:429|5\d\d)|Connection reset|Remote end closed"), "The network failed. Run the command again when it works."))


def engine_error(lines):
    """The error that ended a program, without the name of the call: "Failed to apply template: ...". "" when no line has one. Only the last line
    of a traceback is that: LiteRT-LM writes lines that begin with ERROR in every good run too."""
    found = next(filter(None, map(RAISED.search, reversed(lines))), None)
    return CALL_FAILED.sub("", found[1].strip()) if found else ""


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
    """One row of the plan: one file on one task. file: what the comparison knows of the file; only a name of its own is read (name_sides)."""

    def __init__(self, row, file=None):
        self.file = file
        _, self.runtime, self.model_id, self.task, *options = row.split()
        options = dict(option.split("=", 1) for option in options)
        self.prompt = prompt_key(options)
        self.reference = options.get("anchor") == "1"
        self.runs = int(options.get("runs", os.environ.get("RUNS", 4)))
        self.pause = int(options.get("cooldown", os.environ.get("BASE_COOLDOWN", model_list.MAC_COOLDOWN_SECONDS)))
        self.start = int(options["start"]) if "start" in options else None  # on Linux: which start of the engine this is
        self.again = False
        self.expected = 0
        self.launches = 1
        self.arm = run_mac_matrix.arm_of(self.runtime, options.get("backend"))
        self.first_load = compare_extra.added_seconds(self.runtime, self.start)[0] > 0

    @property
    def cell(self):
        """What the runner's own lines call it."""
        return self.runtime, self.model_id, self.task

    @property
    def key(self):
        """What its records and the report call it: ExecuTorch's name there has the delegate too."""
        return (self.arm, self.model_id, self.task) + self.prompt

    def expect(self, size):
        """The usual seconds on an M4 Max, for a file of `size` GB."""
        run, more = compare_extra.USUAL_RUN.get(self.arm, (RUN_SECONDS, RUN_SECONDS_PER_GB))
        between = compare_extra.added_seconds(self.runtime)[1]
        self.expected = LOAD_SECONDS + self.runs * (run + more * size) + (self.runs - 1) * between

    def what(self):
        native = NATIVE.match(self.task)
        name = with_file(NAMES.get(self.runtime, self.runtime), self.file)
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
        return "the reference" if self.reference else subject(self.runtime, self.task, self.file)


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


PLACES = {"cpu": "CPU", "gpu": "GPU", "npu": "NPU", "cuda": "CUDA"}


def called(runtime):
    """The name a reader knows, of a runtime or of ExecuTorch with its delegate (executorch-xnnpack)."""
    return NAMES.get(runtime) or NAMES.get(runtime.rpartition("-")[0], runtime)


def named(runtime):
    """That name with the processor, where the runtime's name has one: "LiteRT-LM (GPU)"."""
    place = PLACES.get(runtime.rpartition("-")[2])
    return f"{called(runtime)} ({place})" if place and runtime not in NAMES else called(runtime)


def file_names(paths):
    """A name for each of these files, as short as tells them apart: the file's own, with as many of the folders above it as it takes. Nothing
    but the paths is looked at."""
    parts = [PurePath(path).parts for path in paths]
    for depth in range(1, max(map(len, parts)) + 1):
        names = [str(PurePath(*part[-depth:])) for part in parts]
        if len(set(names)) == len(names):
            break
    return names


def name_sides(files):
    """Where a comparison has two files of one runtime, each gets a name and a number: the runtime alone does not say which one is meant."""
    for runtime in dict.fromkeys(file["runtime"] for file in files):
        same = [file for file in files if file["runtime"] == runtime]
        if len(same) > 1:
            for number, (file, name) in enumerate(zip(same, file_names([file["local"] for file in same])), 1):
                file.update(name=name, number=number)
    return files


def side(file):
    """What a comparison's own files and ids call this side of it: the runtime, with a number where it has two files (name_sides)."""
    return f"{file['runtime']}-{file['number']}" if file.get("number") else file["runtime"]


def with_file(name, file):
    """An engine's name in a sentence, with its file's where the comparison has two of them: "LiteRT-LM with new.litertlm"."""
    return f"{name} with {file['name']}" if (file or {}).get("name") else name


def column(file):
    """The same in the first column of a table."""
    return f"{file['runtime']}, {file['name']}" if file.get("name") else file["runtime"]


def too_few(starts, needed):
    """Why there is no order yet, and how many more starts it takes: the one text for every device. starts: {the engine: how many count}."""
    more = [f"{needed - count} more of {name}" for name, count in starts.items() if count < needed]
    return f"too few starts. An order needs {needed} of each engine that count: {listing(more)}"


def on_task(task):
    return "its own benchmark" if NATIVE.match(task) else "the long text" if task.startswith("long-context-") else task


task_words = on_task


def subject(runtime, task, file=None):
    """A runtime's number on a task, in the middle of a sentence."""
    return f"{with_file(named(runtime), file)} on {on_task(task)}"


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
        self.repeats, self.error, self.ended = 0, None, 0     # ended: the exit code of the program that measures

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
             at_once=False, no_winner=(), forms=()):
        """The first lines: the model, this machine, each runtime with its version, its CPU threads and its file, and what this
        comparison will not decide (no_winner.py). forms: a sentence for each runtime that has a faster public form than the one
        measured here (compare.slower_forms)."""
        self.planned = True
        self.threads, self.seconds, self.at_once = threads, seconds, at_once
        known = {(file["runtime"], file.get("model_id")): file for file in files}
        self.rows = [Measurement(row, known.get(tuple(row.split()[1:3]))) for row in cells.splitlines()]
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
        for line in forms:
            print(line)      # in the plan as the programs read it, too (--verbose)
            self.say(f"  {line}")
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
            what = "file" if any((row.file or {}).get("name") for row in self.rows) else "engine"
            how = (f"For its own benchmark each {what} starts {starts} times, and the {what}s take turns." if starts > 1 else
                   f"Each {what} starts once for a task.")
            self.say(f"{len(self.rows)} measurements. {how}\nEach measurement runs its file {runs} times. The first run is a warm-up "
                     f"and does not count.\nOn a quiet machine this takes roughly {minutes(self.seconds)}: a guess from the size "
                     f"of the files{f' and the {self.threads} threads' if self.threads else ''}.\nBefore the first one, each "
                     f"{what} answers four short questions. A file that cannot answer them is not measured.")
            self.say("With --now nothing waits. When the machine is busy, the numbers are marked: "
                     f"{NOT_A_RESULT}." if self.at_once else
                     "Each measurement first waits until the machine is quiet, for up to 60 minutes.")
            return
        pauses = sorted({row.pause for row in self.rows[1:]})
        between = (f"{pause(pauses[0])}" if len(pauses) == 1 else f"{pauses[0]} to {pauses[-1]} seconds") if pauses else ""
        self.say(f"{len(self.rows)} measurements" + (f", with a pause of {between} before each new one so that the Mac "
                                                     "cools down." if between else "."))
        starts = max(row.start or 1 for row in self.rows)
        self.say(f"Each file starts {starts} times per task, in turns." if starts > 1 else "Each file starts once per task.")
        self.say(f"Each start has {runs} runs. Only runs 2 to {runs} count toward the speed.")
        first = next((NAMES[row.runtime] for row in self.rows if row.first_load), None)
        if first:
            self.say(f"{first} loads its model once before its first measurement. macOS compiles a model at its first load, which "
                     "can take minutes. That time does not count.")
        self.say(f"On a quiet Mac with an M4 Max this takes about {minutes(self.usual())}"
                 + (", without that first load" if first else "") + f". Allow up to {minutes(limit)} on a slower Mac.")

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
        elif found := LEFT_OUT.match(line):
            row = next(row for row in self.rows if row.cell == found.groups()[:3])
            self.rows = [other for other in self.rows if other.cell != row.cell]
            self.say(f"Left out  {row.what()}\n        {found[4][0].upper()}{found[4][1:]}. The other {len(self.rows)} measurements run.")
        elif found := STARTED.match(line):
            self.finish()
            cell, start = found.groups()[:3], int(found[4] or 0) or None
            if start is None and (number := re.search(r" round=(\d+)", line)) and any(row.cell == cell and row.start for row in self.rows):
                start = int(number[1])
            self.now = next((row for row in self.rows if (row.cell, row.start) == (cell, start)
                             and bool(row.prompt) == ("native-prompt=text" in line)), None)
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
        elif found := WAITING.match(line):
            self.say(f"        Waiting for a quiet machine: {found[1]}")
        elif line == QUIET:
            self.say("        The machine is quiet now. Measuring.")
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
            self.say(f"        {reason[0].upper()}{reason[1:]}. Read its speed only together with that." if kind == "DEGENERATE" else
                     f"        The repeat was no better: {reason}. Take its speed as a rough one.")
        elif found := ENOUGH.match(line):
            self.say(f"        Measuring, though {found[1]}")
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

    def report(self, lines, tables):
        """What `verdict` says, the tables, where the log is, and last_line. `tables` prints them -> Checks. -> the exit code"""
        self.say()
        if lines:
            print(*lines, sep="\n", file=self.out, flush=True)      # with --verbose too: the exit code follows from it
        with contextlib.redirect_stdout(self.out):
            checks = tables()
        if self.ended and not (checks.wrong or checks.text_failed):
            print(f"\nThe program that measures ended with exit code {self.ended} after every number was there. The log has the reason.",
                  file=self.out)
        print(ending(checks, self.log_path), file=self.out, flush=True)
        return exit_code(checks)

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
        if slow := next(filter(None, map(TOO_SLOW.search, reversed(lines))), None):
            return (f"No comparison: {slow[1]}. This computer is too slow for the file, or other programs keep it busy.\nClose the other "
                    "programs and run the command again. If nothing else was running, choose a smaller model: ./bench compare --list\n"
                    f"The whole log: {shown(self.log_path)}")
        what = "The check before the measurement" if step == "dry run" else "The measurement"
        said = engine_error(lines)
        todo = next((words for why, words in AGAIN if any(map(why.search, [*lines, f"exit code {code}"]))), "")
        if not todo:
            todo = (f"The last error in it: {said}\nIf that is about a model file, a second run ends the same way: take another file with --file, "
                    f"or other bits with --set. If not, open" if said else "Open") + f" an issue with the log: {bench_setup.ISSUES}"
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
        return "Within one table, the speeds can be compared with each other."
    if len(others) == 1:
        return (f"{cpu[0]} ran on the CPU and {others[0]} on the GPU, so the speeds below do not show which engine is "
                "faster.")
    return (f"The speeds of {listing(others)} below can be compared with each other. {cpu[0]} ran on the CPU and the others "
            "on the GPU, so its speed does not show which engine is faster.")


EARLIER = " on the same build in "     # in the words of a number that is far from an earlier one (compare.doubts)
# What a comparison that ran to its end leaves to say, as phrases. wrong: a number is missing or must not be used. rough: a speed whose
# runs, or starts, lie too far apart. notes: what changes no number. device: what has to be quiet for a better one. found: what the
# comparison found, in whole sentences. text_failed: text check failures that concern one task each.
Checks = namedtuple("Checks", "wrong rough notes device found text_failed", defaults=((), "computer", (), ()))


def exit_code(checks):
    """The one rule for the exit code of a comparison that ran to its end, on every device, measured now or read again with --report:
    2 when a number is missing or must not be used, else 0. A rough speed is no such number, nor is one that is in no order."""
    return exit_codes.NO_ANSWER if checks.wrong or checks.text_failed else exit_codes.DONE


def percent(apart):
    """A spread above SPREAD_FLAG with as many decimals as show that it is: 5.04, not 5.0."""
    return next((text for text in (f"{apart:.1f}", f"{apart:.2f}") if float(text) > SPREAD_FLAG), f"{apart:.3f}")


def rough_speeds(arm, passes="runs", regime="warm"):
    """{the kind of speed: why it is only a rough one}, of an arm_row result; "unsteady" in it: what else the runner's check found, in
    the repeat too. Such a number stands with its mark (marked), and how many times another it is, is said as a range (times_as_fast)."""
    decode, spread = ("warm", "spread") if regime == "warm" else ("cold_median", "cold_spread")
    return {metric: f"its {passes} lie {percent(arm[apart])} % apart" if arm[apart] > SPREAD_FLAG else arm["unsteady"]
            for metric, speed, apart in (("prefill_tps", "prefill", "prefill_spread"), ("decode_tps", decode, spread))
            if arm.get(speed) and (arm[apart] > SPREAD_FLAG or arm.get("unsteady"))}


def marked(text, metric, rough, late=()):
    """A number of a table, with its mark when it is a rough one or in no order (late_speeds)."""
    marks = [word for word, those in (("rough", rough), ("not ranked", late)) if metric in those]
    return f"{text} ({', '.join(marks)})" if marks else text


def times_as_fast(one, other, rough, digits=2):
    """How many times the speed of `one` is that of `other`, each as (its number, [the lowest, the highest, ...] of its runs or starts):
    "1.20", or, when one of the two is rough, from its slowest against the other's fastest to its fastest against the slowest:
    "1.03 to 1.60"."""
    (mine, (low, high, *_)), (its, (least, most, *_)) = one, other
    return f"{low / most:.{digits}f} to {high / least:.{digits}f}" if rough else f"{mine / its:.{digits}f}"


def rough_phrase(subject, rough):
    """The rough speeds of one file on one task: "llama.cpp on the long text, reading the prompt and writing the answer, its runs lie 9.1 %
    and 7.0 % apart"."""
    first, *more = dict.fromkeys(rough.values())
    if more and first.endswith(" apart") and more[0].endswith(" apart"):
        first, more = f"{first.removesuffix(' apart')} and {more[0].rpartition(' lie ')[2]}", []
    return f"{subject}, {' and '.join(DOING[metric] for metric in rough)}, {' and '.join([first, *more])}"


def reply_lines(runtime, task, arm, regime="warm", file=None, text_failure_reported=False):
    """(what the checks of the replies say against a number, what they only remark). The number stays in the table with its note."""
    wrong, told = [], arm.get(f"{regime}_told")
    if arm["text_fail_n"] and not text_failure_reported:
        wrong.append(f"{arm['text_fail_n']} of the {arm['text_checked_n']} answers of {subject(runtime, task, file)} failed the text check. "
                     "Those runs are not counted.")
    if not told or arm.get("every_reply"):
        return wrong, []
    line = f"{with_file(named(runtime), file)}: {told}. Its speeds are as measured but are not ranked."
    # an answer in other words than the question can be a good one: its number may be used, and it is in no order
    faulty = any(said in told for flag, said in run_flags.SAID.items() if flag != run_flags.OTHER_WORDS)
    return (wrong + [line], []) if faulty else (wrong, [line])


def doubt_lines(cell, words, file=None):
    """(what makes a number false by its own records, what only sets it apart from an earlier one), from compare.doubts: the first of each,
    in the words of the last line. Such a number stays in the table and is in no order."""
    of = subject(cell[0], cell[2], file)
    told = [f"{of[:1].upper()}{of[1:]}: {line.removeprefix(' '.join(cell)).strip(' :.')}." for line in words]
    moved = [EARLIER in line for line in words]
    return ([f"{line} That speed is not a result." for line, late in zip(told, moved) if not late][:1],
            [f"{line} It is in no order." for line, late in zip(told, moved) if late][:1])


LATE = 1 / 4     # of the time that a speed stands for: so much may its runs take longer before the speed must not be used at all


def late_speeds(task, arm):
    """{the kind of speed: (s that the runs took beyond the engine's own times, by how many % the speed would be lower if all of that were its
    own)}, for the speeds of a long text that do not fit the time of their runs by a little: at most LATE. They stand, in no order. The
    benchmark has no text, no chat template and no stream around it, so its times have to add up (clock_lines)."""
    unfit, _ = render_leaderboard._second_clock(task, tuple(arm["records"]))
    if not unfit or task.startswith(render_leaderboard.PROTOCOL_TASK_PREFIX):
        return {}
    runs = list(render_leaderboard._call_times(task, tuple(arm["records"])))
    found = {}
    for metric in (metric for metric in DOING if metric in unfit):
        shares = [None if rest is None else rest / (prompt if metric == "prefill_tps" else reply) for _, prompt, reply, rest in runs]
        if any(share is None or not 0 <= share <= LATE for share in shares):
            return {}
        found[metric] = statistics.median(rest for *_, rest in runs), 100 * (1 - 1 / (1 + max(shares)))
    return found


def clock_lines(runtime, task, arm, file=None):
    """What the clock of the program around an engine says against its speeds: (what makes one no result, what only keeps it out of every
    order). Both are empty when they fit, and when no record has that clock."""
    unfit, _ = render_leaderboard._second_clock(task, tuple(arm["records"]))
    if late := late_speeds(task, arm):
        seconds, several = next(iter(late.values()))[0], len(late) > 1
        by = " and ".join(f"at {DOING[metric]} by up to {math.ceil(percent)} %" for metric, (_, percent) in late.items())
        return [], [f"{subject(runtime, task, file)}: its runs took {seconds:.1f} s longer than its speeds account for. {'They' if several else 'Its speed'} can be "
                    f"lower than shown, {by}, so {'they are' if several else 'it is'} in no order. This does not touch the other numbers."]
    doing = [words for metric, words in DOING.items() if metric in unfit]
    return [f"{subject(runtime, task, file)}: its speed at {' and at '.join(doing)} does not fit the time its runs took, so it is not a result."
            ] if doing else [], []


def short_runs(name, planned, finished, counted=None):
    """One reason a measurement fell short. On a Mac or iPhone the plan includes one warm-up."""
    if 0 < finished < planned:
        return f"Only {finished} of the {planned} runs of {name} finished."
    if counted is not None and counted < planned - 1:
        return f"Only {counted} of the {planned - 1} runs that count for {name} gave a speed."


def checked(rows, arms, problems, runs, failed=(), flagged={}, busy=False, more=(), passes="runs", check_runs=True, text_failed=()):
    """-> Checks. rows: the plan's measurements. arms: {key: the report's own aggregate}. problems: {key: why it has no speed}. runs:
    {key: runs with a record}. failed: the keys whose program ended with an error. flagged: {key: (the
    kind, the words)} of what the runner's check found in the repeat too. busy: a measurement started on a busy machine (--now), so none of the speeds is a result. more: lines of the caller
    about what is missing. passes: what a spread is of."""
    wrong = ["The machine was busy during a measurement, so none of the speeds below is a result. Close the other programs, then "
             "measure again without --now."] if busy else []
    wrong.extend(more)
    rough, notes = [], []
    compared = [row for row in rows if not row.reference]
    for runtime, model_id in dict.fromkeys((row.runtime, row.model_id) for row in compared):
        mine = [row for row in compared if (row.runtime, row.model_id) == (runtime, model_id)]
        lost = [row for row in mine if row.key in problems]
        why = dict.fromkeys(problems[row.key] for row in lost)
        if not why:
            continue
        name = with_file(named(runtime), mine[0].file)
        where = "" if lost == mine else " on " + " and ".join(on_task(row.task) for row in lost)
        got = [arms.get(row.key) or {} for row in lost]
        half = next((word for word, gone, other in (("prompt", "prefill", "warm"), ("writing", "warm", "prefill"))
                     if all(arm.get(other) and not arm.get(gone) for arm in got)), "")
        if half and list(why) == [NOT_COUNTED]:     # the table shows the other speed
            wrong.append(f"{name} has no {half} speed{where} below: none of its runs gave one.")
            continue
        wrong.append(f"{name} has no speed{where} below: {'; '.join(why)}.")
    for row in rows:
        arm = arms.get(row.key) if row.key not in problems else None
        if row.reference and not runs.get(row.key):
            wrong.append("The reference did not finish. The speeds below stand without it, but nothing shows whether this "
                         "Mac was as fast as usual.")
        elif row.reference and row.key in flagged and flagged[row.key][0] != "DEGENERATE":     # what it answers says nothing about the Mac
            notes.append(f"This Mac was not steady: for the reference, {flagged[row.key][1]}, in the repeat too.")
        counted = arm["warm_n"] if arm and passes == "runs" and row.key not in text_failed else None
        if (row.reference or check_runs) and (short := short_runs(row.subject(), row.runs, runs.get(row.key, 0), counted)):
            wrong.append(short)
        elif row.key in failed and runs.get(row.key):
            notes.append(f"The program of {row.subject()} ended with an error " +
                         ("after its runs. All its runs are recorded; the log has the error." if check_runs else
                          "in one of its starts; the log has the error."))
        if arm:
            if unlike := rough_speeds(arm, passes):
                rough.append(rough_phrase(row.subject(), unlike))
            told, remarks = reply_lines(row.runtime, row.task, arm, file=row.file, text_failure_reported=row.key in text_failed)
            notes.extend(remarks)
            kind, why = flagged.get(row.key, ("", ""))
            if kind == "DEAD":
                told = [*told, f"For {row.subject()}, {why}, in the repeat too: that speed is not a result."]
            elif kind == "DEGENERATE" and not told and not arm.get("every_reply"):     # where every runtime repeats itself the model does it
                told = [f"For {row.subject()}, {why}: read its speed only together with that."]
            unfit, late = clock_lines(row.runtime, row.task, arm, row.file)
            wrong.extend([*told, *unfit])
            notes.extend(late)
    return Checks(list(dict.fromkeys(wrong)), rough, list(dict.fromkeys(notes)))     # a reply says the same of both tasks


def rough_line(rough):
    """The speeds that are only rough ones, in one sentence without its end."""
    one = len(rough) == 1 and " and " not in rough[0]
    return f"{'One speed is' if one else 'These speeds are'} rough: {'; '.join(rough)}" if rough else ""


def last_line(checks):
    """The end of a comparison in one line, the same when it was measured and when --report reads it again: whether the numbers can be used,
    and then what they say."""
    return " ".join([warning(checks) or ALL_PASSED, *(() if checks.wrong or checks.notes else checks.found)])


def warning(checks):
    """What a reader has to know before the numbers are used; "" when every one can be used and none is rough."""
    rough = rough_line(checks.rough)
    if checks.wrong or checks.text_failed:
        said = [NOT_ALL, *checks.wrong, *checks.text_failed, *checks.notes, *([f"{rough}."] if rough else [])]
    elif rough or checks.notes:
        said = [MEASURED, *checks.notes, *([f"{rough}; run it again when the {checks.device} is quiet."] if rough else [])]
    else:
        return ""
    return " ".join(said).replace(" below", "")  # it stands under the tables


def ending(checks, log):
    """What stands under the tables of a comparison, measured now or read again: where its log is, if it has one, and last_line."""
    said = [f"\nEverything the programs printed is in {shown(log)}"] if log.is_file() else []
    return "\n".join([*said, last_line(checks)])


def verdict(rows, checks, repeats=0, alike=True, under="ratio", passes="runs", single=False):
    """What was found, before the report, and what it means for the numbers. alike: may the runtimes of each task that ran
    on one part of the machine be called faster and slower by these numbers (render_leaderboard.not_ranked)? under: what the lines on
    who is faster stand under. single: each engine started once, so there is nothing to agree with. -> lines"""
    compared = [row for row in rows if not row.reference]
    if checks.wrong or checks.text_failed:
        rough = rough_line(checks.rough)
        lines = [NOT_ALL, *(f"  {line}" for line in (*checks.wrong, *checks.text_failed, *checks.notes, *([f"{rough}."] if rough else [])))]
        if not checks.wrong:
            lines.append(comparable(compared, alike=False, under=under))
        return lines
    read = {row.runtime for row in compared if row.task.startswith("long-context-")}
    answers = "every answer" if read >= {row.runtime for row in compared} else "every answer that was checked"
    lines = [warning(checks) or (
        f"All checks passed: every run finished, and {answers} passed the text check." if single else
        f"All checks passed: every run finished, {answers} passed the text check, and the {passes} of each file agree "
        f"within {SPREAD_FLAG:g} %, in reading and in writing."), comparable(compared, alike, under)]
    if repeats:
        lines[1] += (" One measurement had to be repeated; only the repeat counts." if repeats == 1 else
                     f" {repeats} measurements had to be repeated; only the repeats count.")
    return lines

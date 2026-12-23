"""What a person sees while `./bench compare` runs on this Mac or Linux machine.

The planner, the runner and the engines print for whoever repairs them. All of it goes, whole, into compare.log in the
records' folder. This module turns the few lines a reader needs into plain words: which file is measured, how fast it
was, why a measurement is repeated, and what the checks say about the numbers. It only reads what the programs print and
the records they wrote, so a comparison is the same with it and without it (--verbose prints everything).

Every line is printed once and never redrawn, so a pipe or a file gets the same text as a terminal.
"""
import contextlib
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
import mac_program
import model_list
from render_leaderboard import SPREAD_FLAG

LOG = "compare.log"
NAMES = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp", "mlx-swift": "MLX"}
SETS = {"w4": "4-bit weights", "w8": "8-bit weights", "w4e8": "4-bit weights and an 8-bit token embedding",
        "w4h8": "4-bit weights, an 8-bit output head and an 8-bit token embedding"}
# One run on an M4 Max (1,024 to 1,400 tokens in, 256 out) takes about half a second plus a second per GB of the file,
# read from the records of 2026-12-23: 1.0 s at 0.4 GB, 6.3 to 8.0 s at 7 GB, 6.0 to 7.7 s at 9 to 10 GB. Loading the file
# and ending the program take about 5 s per measurement.
RUN_SECONDS, RUN_SECONDS_PER_GB, LOAD_SECONDS = 0.5, 1.0, 5
TAIL = 15        # lines of the log a failure prints
STOP_SECONDS = 10

STARTED = re.compile(r"=== CELL (\S+) / (\S+) / (\S+) .*===$")
REPEATED = re.compile(r"=== gate: (\w+) ?(.*?) — .* cooldown (\d+)s, re-run once ===$")
FINISHED = re.compile(r"=== (?:cooldown \d+s|campaign dir: .*) ===$")
FLAGGED = re.compile(r"GATE_FAIL (\S+) (\S+) (\S+) .*?(?:retry|verdict)='(\w+) ?([^']*)'")
NATIVE = re.compile(r"native-benchmark-(\d+)x(\d+)$")
WAITING = re.compile(r"waiting for a quiet machine: (.+)")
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
        self.expected = 0
        self.launches = 1

    @property
    def key(self):
        return self.runtime, self.model_id, self.task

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
        self.result = lambda _measurement: None
        self.took = self.took_expected = 0
        self.estimates = True
        self.repeats, self.error, self.flagged = 0, None, {}

    def say(self, text=""):
        if not self.verbose:
            print(text, file=self.out, flush=True)

    # ---------- the plan ----------

    @contextlib.contextmanager
    def planning(self):
        """What is printed inside goes to the log and to --dry-run's lower part. When the files cannot be chosen, it is
        the explanation, and it is printed."""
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

    def plan(self, model, set_name, files, left_out, versions, cells="", machine=None):
        """The first lines: the model, this machine, each runtime with its version and its file."""
        self.planned = True
        self.rows = [Measurement(row) for row in cells.splitlines()]
        sizes = {(file["runtime"], file["model_id"]): file["bytes"] / 1e9 for file in files if file.get("bytes")}
        for row in self.rows:
            size = sizes.get((row.runtime, row.model_id), 0.4)  # the reference model's size
            row.expected = LOAD_SECONDS + row.runs * (RUN_SECONDS + RUN_SECONDS_PER_GB * size)
        if machine is None:
            mac = this_mac()
            machine = f"on this Mac: {mac}" if mac else ""
        self.say(f"{model['base']} with {SETS.get(set_name, set_name)}" + (f", {machine}" if machine else ""))
        for file in files:
            runtime = file["runtime"]
            version = mac_program.text({runtime: versions[runtime]}) if versions.get(runtime) else ""
            name = NAMES.get(runtime, runtime)
            title = version if version.startswith(name) else f"{name} ({version})" if version else name
            self.say(f"  {title}: {name_of(file)}")
        for runtime, reason in left_out:
            self.say(f"  {NAMES.get(runtime, runtime)} is left out: {reason}")
        self.say()

    def usual(self):
        return sum(row.expected for row in self.rows) + sum(row.pause for row in self.rows[1:])

    def times(self, limit):
        """How long the measurement takes, on the Mac the estimate was read from and at most. Without a limit (Linux)
        nobody knows: each measurement first waits for a quiet machine."""
        runs = max(row.runs for row in self.rows)
        if limit is None:
            self.say(f"{len(self.rows)} measurements. Each file runs {runs} times per measurement. The first run is a warm-up "
                     "and does not count.\nEach measurement waits until the machine is quiet. The one before it still counts as "
                     "load for a few minutes.")
            return
        pauses = sorted({row.pause for row in self.rows[1:]})
        between = (f"{pause(pauses[0])}" if len(pauses) == 1 else f"{pauses[0]} to {pauses[-1]} seconds") if pauses else ""
        self.say(f"{len(self.rows)} measurements" + (f", with a pause of {between} before each new one so that the Mac "
                                                     "cools down." if between else "."))
        self.say(f"Each file runs {runs} times per measurement. The first run is a warm-up and does not count.")
        self.say(f"On a quiet Mac with an M4 Max this takes about {minutes(self.usual())}; other Macs take longer. "
                 f"If measurements have to be repeated, it can take up to {minutes(limit)}.")

    def dry_run(self, limit, disk, command, program):
        """The end of --dry-run: what a measurement would take, then the plan as the programs read it."""
        self.times(limit)
        if disk:
            self.say(disk)
        if not program:
            self.say(f"There is no benchmark program here yet: run {mac_program.SETUP} before the measurement.")
        self.say(f"Nothing was measured. To measure: {command}")
        self.say(f"\nThe plan, as the programs read it:\n{self.detail.getvalue().rstrip()}")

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
            end_session(child)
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
        if found := STARTED.match(line):
            self.finish()
            key = found.groups()
            self.now = next((row for row in self.rows if row.key == key), None)
            if self.now is None:
                return
            self.begun, self.error = self.clock(), None
            self.done = self.rows.index(self.now) + 1
            self.say(f"{self.done} of {len(self.rows)}  {self.now.what()}")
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
        runs, prefill, decode = self.result(row) or (0, None, None)
        if not decode:
            why = f"The program said: {self.error}" if self.error else "The log has what the program said."
            self.say(f"        No speed: {f'none of its {runs} runs gave one' if runs else 'the measurement did not finish'}. "
                     f"{why}{self.left()}")
            return
        speed = f"writes {decode:,.0f} tokens per second"
        if prefill and not row.reference:
            speed = f"reads {prefill:,.0f} and {speed}"
        text = f"        {speed[0].upper()}{speed[1:]}."
        if runs < row.runs:
            text += f" Only {runs} of {row.runs} runs finished."
        self.say(text + self.left())

    def left(self):
        rest = self.rows[self.done:]
        if not rest or not self.took_expected or not self.estimates:
            return ""
        slower = self.took / self.took_expected  # this Mac, now, against the estimate
        return f" About {minutes(sum(row.pause + row.expected * slower for row in rest))} left."

    # ---------- the end ----------

    def closing(self):
        self.say(f"\nEverything the programs printed is in {shown(self.log_path)}")

    def failure(self, step, code):
        """What a step that failed leaves on the screen: the log's last lines, its path, and the one thing to do."""
        lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-TAIL:]
        busy = next((line for line in lines if line.startswith("refusing to start:") or "stayed busy" in line), None)
        what = "The check before the measurement" if step == "dry run" else "The measurement"
        todo = ("Another heavy program is running on this machine. Wait until it has ended, then run the command again."
                if busy else f"Run the command again. If it stops here again, open an issue with the log: {bench_setup.ISSUES}")
        tail = "".join(f"  {line[:300]}\n" for line in lines)
        return f"{what} stopped (exit code {code}). The last lines of the log:\n{tail}The whole log: {shown(self.log_path)}\n{todo}"

    def stopped(self):
        if not self.log_path:
            return "Stopped. Nothing was measured."
        done = self.done - (self.now is not None)
        return (f"Stopped after {done} of {len(self.rows)} measurements. A comparison cannot be continued: run the "
                f"command again to start a new one. What the programs printed so far is in {shown(self.log_path)}")


def session_members(session):
    """The living processes of a session. (`ps` on macOS does not name a session, so each process is asked.)"""
    found = []
    for pid in (bench_setup.output(["ps", "-axo", "pid="]) or "").split():
        with contextlib.suppress(OSError):
            if os.getsid(int(pid)) == session:
                found.append(int(pid))
    return found


def end_session(child):
    """End everything the step started. The engine runs in a process group of its own under gtimeout, and it would go on
    measuring after the runner has gone."""
    deadline = time.monotonic() + STOP_SECONDS
    number = signal.SIGTERM
    while members := [pid for pid in session_members(child.pid) if pid != child.pid or child.poll() is None]:
        if time.monotonic() > deadline:
            number = signal.SIGKILL
        for pid in members:
            with contextlib.suppress(OSError):
                os.kill(pid, number)
        time.sleep(0.2)


# ---------- the checks, in one line before the report ----------

def verdict(rows, arms, problems, flagged, repeats, runs, failed):
    """Whether every check passed and what that means for the numbers.

    rows: the plan's measurements. arms: {key: the report's own aggregate}. problems: {key: why it has no speed}.
    flagged: {key: (the runner's verdict, its words)} of what a repeat did not repair. runs: {key: runs with a record}.
    failed: the keys whose program ended with an error. -> lines"""
    lines = []
    compared = [row for row in rows if not row.reference]
    for runtime in dict.fromkeys(row.runtime for row in compared):
        why = dict.fromkeys(problems[row.key] for row in compared if row.runtime == runtime and row.key in problems)
        if not why:
            continue
        name = NAMES.get(runtime, runtime)
        whole = all(row.key in problems for row in compared if row.runtime == runtime)
        where = "" if whole else " on " + " and ".join(row.subject().split(" on ", 1)[1] for row in compared
                                                      if row.runtime == runtime and row.key in problems)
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
            lines.append(f"For {row.subject()}, the runs are {arm['spread']:.0f} % apart: take that speed as a rough one.")
        if arm and arm["prefill_spread"] > SPREAD_FLAG and row.key not in problems:
            lines.append(f"For {row.subject()}, the reading speeds of the runs are {arm['prefill_spread']:.1f} % apart: take that "
                         "reading speed as a rough one. It has no prefill ratio below.")
        if 0 < runs.get(row.key, 0) < row.runs:
            lines.append(f"Only {runs[row.key]} of the {row.runs} runs of {row.subject()} finished.")
        elif row.key in failed and runs.get(row.key):
            lines.append(f"The program of {row.subject()} ended with an error after its runs. All its runs are recorded; "
                         "the log has the error.")
        if arm and arm["text_fail_n"] and row.key not in problems:
            lines.append(f"{arm['text_fail_n']} of the {arm['text_checked_n']} answers of {row.subject()} failed the text "
                         "check. Those runs are not counted.")
    if lines:
        return ["Not all checks passed.", *(f"  {line}" for line in lines)]
    read = {row.runtime for row in compared if row.task.startswith("long-context-")}
    answers = "every answer" if read >= {row.runtime for row in compared} else "every answer that was checked"
    lines = [f"All checks passed: every run finished, {answers} passed the text check, and the runs of each file agree "
             f"within {SPREAD_FLAG:g} %, in reading and in writing.", "The speeds below can be compared with each other."]
    if repeats:
        lines[1] += (" One measurement had to be repeated; only the repeat counts." if repeats == 1 else
                     f" {repeats} measurements had to be repeated; only the repeats count.")
    return lines

#!/usr/bin/env python3
"""A Windows PC's week of the dashboard job, measured by the PC alone (docs/dashboard-recurring-job-v1.md).

scripts/dashboard_job.py calls firing() for a device of platform windows: by its own weekly firing
(`auto --only <key>`, the slots with a weekday) or by hand (`dashboard_job.py <key>`). One firing:

1. finishes a week an earlier firing left (this host went away while the PC measured): its records are fetched first;
2. reads what of the week is pending: the parts of schedule.json without an admitted session since Monday, else the rows
   an earlier session this week left out;
3. takes the shared PC's hold file on this host and waits until nothing else of this host uses the PC;
4. sends one folder to the PC and starts windows/run_week.ps1 there, which decides by itself whether the PC is free and
   quiet, measures the lists, repeats a disturbed run and leaves no mark behind;
5. waits through one SSH session, fetches the folder once and gives the hold back;
6. writes the records of each complete row, including successful earlier attempts, and SESSION.json, which names the other
   rows with the reason (gate_deferred: the week stays open for them), then the ledger line, then the post step.

On the evening before a slot (files_at of schedule.json, `--evening-send`) evening() checks the files and disk space. On the
evening before a release morning the PC is not asked: the morning's hours are booked when a release waits for them.

The PC goes on when this host goes away. The next firing, or the shared one that night (leftover), does the rest.

The PC's own settings stand in a JSON file outside the repo, named by the key windows_host of
ops/local-paths.json: {"<device key>": {
  "ssh": the SSH host, "root": the working folder on it, "models": its model folder,
  "label": this bench's name in its marks, "busy_file" and "active_dir": where users of the PC say so (optional),
  "wsl_distro" and "wsl_mark": a Linux on it in which other programs compute, and the file it heeds (optional),
  "wsl_drop_cache": true when that Linux may be told, idle, to give the memory of the files it read back (optional),
  "vk_devices": GGML_VK_VISIBLE_DEVICES of the Vulkan rows (optional),
  "hold": the hold file on this host that keeps its other jobs off the PC (optional),
  "booked": a command (a list of words) that gets two local times, FROM and UNTIL (YYYY-MM-DDTHH:MM), and exits 0 when nobody has
            booked the PC between them, 1 when somebody has, the last line it prints saying who. Without it the PC is
            measured on its weekdays only (release_morning.py). When only the count has booked the PC, print its label alone.
  "book": a command (a list of words) that enters a release morning or an answer count in the PC's timetable: it gets
          booked, FROM, UNTIL and the releases or the count's unique label, then free, FROM and UNTIL at the end (optional)
  "in_use": a command (a list of words) that exits 0 when nothing else of this host uses the PC, 1 when something does,
            the last line it prints saying what (optional),
  "answers": {all optional: "kit": the PC's clone containing scripts (default <root>\\answers-kit),
              "view": a local view.json on this host instead of the cached public page,
              "python" and "env": the PC's Python command and environment variables for counts,
              "wsl_python" and "wsl_env": the same for Linux on the PC}}}
"""
import collections
import contextlib
import dataclasses
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dashboard_job as dj  # noqa: E402
import hide_windows_account  # noqa: E402
import list_copy  # noqa: E402
import release_morning  # noqa: E402
import repeat_moved  # noqa: E402
import run_windows_matrix as rwm  # noqa: E402
import windows_ssh_executor as ex  # noqa: E402

ROOT = pathlib.Path(dj.ROOT)
MODEL_FILES = ROOT / "windows" / "model-files.json"
SCRIPTS = ("run_week.ps1", "run_job.ps1")
HOLD_NAME = "edge-llm-bench weekly Windows run"
THREADS_SCHEMA = "windows-cpu-threads.v1"
START_WITHIN = 60       # minutes after the firing in which the PC may still become free (schedule.json start_within_minutes)
LEAST = 20              # minutes a list needs to be worth a start
TAIL = 10               # minutes before release_by from which no run starts: the last one ends and the folder is fetched
FETCH = 3               # the same when every row's time is known: no run starts that would not end by then
AFTER_LONG_GPU = 90     # seconds between a long run on a GPU and the next one on the processor (run_job.ps1 -AfterLongGpuSeconds)
LOW_CLOCK = 0.92        # a run on the processor under this share of the highest clock of its row ran at a low one
ON_PROCESSOR = ("litert-lm-cpu_", "llama.cpp_")     # what the file name of such a row begins with
BESIDE_ENGINE = 15      # seconds a launch takes besides its engine and its pause: the look for a quiet PC, the reads around it
GRACE = 45              # minutes after release_by this host goes on asking a PC that does not answer
LAST_WORD = 5           # minutes after that for one more session, which closes a week whose processes are all gone
ASK_AGAIN = 60          # seconds between two reads of the hold and of in_use
EVENING_HOURS = 2       # that the PC may take for the files of the next slot, the evening before
RETRIES = 2             # firings after the first that try again for the same cause; then a person looks
RUN_TIMEOUT = 600       # seconds after which the PC ends a launch
# passes of a short chat in one process, for both engines: the middle of passes 2 to 4 is the launch's number, the fifth is in
# none and shows whether the launch was still getting faster (bench_common.launch_rows)
TEXT_PASSES = 5


# a list of the 1,024 / 256 task alone also makes a run again beside which other programs worked (run_job.ps1 says when)
def repeat_beside_others(plan):
    return ["-RepeatBesideOthers"] if plan.rows and all(row.native for row in plan.rows) else []


def low_clocks(plan, logs):
    """How many of the runs on the processor had a low clock: the mean over the processors of what Windows gives as a share of the
    base clock, held against the highest one of the same row and part. A run without that read is not counted."""
    clocks = collections.defaultdict(list)
    for row in plan.rows:
        if row.stem.startswith(ON_PROCESSOR):
            for k in range(1, row.runs + 1):
                for _, name in row.run_logs(k):
                    read = (read_json(logs / f"{name}.json").get("hostCpu") or {}).get("performancePercent") or {}
                    each = [share for cpu, share in read.items() if cpu != "_Total" and share]
                    if each:
                        clocks[re.sub(r"^([^-]+)-\d+-", r"\1-", name.rsplit("_run", 1)[0])].append(sum(each) / len(each))
    return sum(clock < LOW_CLOCK * max(row) for row in clocks.values() for clock in row)


# what every list runs with (windows/run_job.ps1); a part of schedule.json may set its own "between_runs_seconds"
OPTIONS = ["-Undisturbed", "-PurgeEngineCaches", "-QuietWaitMinutes", "5", "-WindowsWaitMinutes", "45", "-AfterLongGpuSeconds", str(AFTER_LONG_GPU)]
WEEK = {"markMaxAgeMinutes": 120, "minFreeMemoryGiB": 12, "memoryFloorGiB": 4, "othersCoresLimit": 4, "minFreeCommitGiB": 16, "minFreeDiskGiB": 45, "wslBusyPercent": 5, "quietCpuPercent": 25,
        "quietGpuMiB": 800, "pollSeconds": 30, "settleSeconds": 20, "renewMinutes": 10, "maxDownloadMBps": 0}


class Over(Exception):
    """The time to wait for the PC is over, and its session still says nothing but that it is there."""


class End(Exception):
    """This firing ends here: the exit code, the words for the ledger, and the cause it is counted under ("": none)."""

    def __init__(self, code, words, cause=""):
        super().__init__(words)
        self.code, self.words, self.cause = code, words, cause


def read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            value = json.load(fh)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_json(path, value):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def host_facts(key):
    path = dj.local_path("windows_host")
    facts = read_json(path).get(key) if path else None
    if not isinstance(facts, dict):
        raise End(dj.EXIT_CONFIG, f"ops/local-paths.json windows_host names no file with an entry {key}: nothing ran. A person "
                  "writes it (the head of scripts/windows_week.py says what it holds)", "config")
    lacks = [k for k in ("ssh", "root", "models", "label") if not facts.get(k)]
    if lacks:
        raise End(dj.EXIT_CONFIG, f"{path}: {key} lacks {', '.join(lacks)}: nothing ran. A person writes it", "config")
    return facts


def model_files():
    return read_json(MODEL_FILES).get("files") or []


def model_file(model_id, name):
    return next((f for f in model_files() if f["repo"].lower() == model_id.lower() and f["file"] == name), None)


def files_of(row):
    """{name: its entry in windows/model-files.json, None without one} of the files a row needs: its model's and, with
    drafter-file=, its helper model's."""
    _, _, mid, _, opts = rwm.validate_cells.parse_line(row)
    need = {opts.get("file") or mid: model_file(mid, opts.get("file", ""))}
    if opts.get("drafter-file"):
        helper = rwm.validate_cells.windows_gguf(mid, opts)[2]
        need[helper["file"]] = model_file(helper["repo"], helper["file"])
    return need


def planned_files(row):
    """The entries of a planned row's files, its helper model's after its own."""
    return [model_file(row.model_id, row.file_opt)] + ([model_file(row.drafter_repo, row.drafter_file)] if row.drafter_file else [])


def lacks_release(row, llama_tag):
    """Why windows/engine-pins.json cannot serve this row's release, "" when it can: a beside= release it does not have, or a
    llama.cpp entry that does not name the llama-server a text row runs."""
    _, rt, _, task, opts = rwm.validate_cells.parse_line(row)
    beside = opts.get("beside")
    if opts.get("engine") == "package":
        pin = rwm.windows_package.pinned(beside or "", pins_path=rwm.PINS_PATH)
        if not rwm.windows_package.ready(pin, pin.get("label"), opts):
            return f"windows/engine-pins.json has no package for {beside or 'the pin'} and {opts.get('file')}"
        return ""
    if rt == "litert-lm":
        return "" if not beside or beside in rwm.load_litert_pins() else f"windows/engine-pins.json has no {rt} {beside}"
    want = (beside or llama_tag, rwm.LLAMA_FLAVOR.get(opts.get("backend", "")))
    pin = next((p for p in rwm.load_pins().values() if (p.get("tag"), p.get("flavor")) == want), None)
    if beside and pin is None:
        return f"windows/engine-pins.json has no {rt} {beside}"
    if pin and not rwm.native_counts(task) and not pin.get("llama_server_files"):
        return f"windows/engine-pins.json names no llama-server of {want[0]}"
    return ""


def kept_as(row, passes=TEXT_PASSES):
    """Each release keeps its time. A server launch also names its pass count."""
    return row.stem + (rwm.pass_stamp(row, row.passes or passes) if row.server else "")


def timing_entry(row, history):
    """The row's own time, another release's or another file's, in that order."""
    own = kept_as(row)
    if own in history:
        return history[own], "own"

    def pinned(name):
        return re.sub(r"__beside.+?(?=__|\+|$)", "", name)

    def same_model(name):
        if row.server and not name.endswith(tuple(rwm.PASS_STAMP.values())):
            return False
        arm, _, rest = name.partition("_")
        model, task, suffix = rest.rpartition("_" + row.task)
        return (arm == row.arm and task and (not suffix or suffix.startswith(("__", "+"))) and
                rwm.bench_common.logical_model(model.replace("_", "/", 1)) == rwm.bench_common.logical_model(row.model_id))

    for matches, source in ((lambda name: pinned(name) == pinned(own), "another release"), (same_model, "another file")):
        entry = max((v for name, v in history.items() if matches(name)), key=lambda v: v["longest"], default=None)
        if entry:
            return entry, source
    return None, ""


def releases_of(rows):
    """{runtime: [releases]} these rows measure: the pin of each and what stands beside it, those with a program on record."""
    pins, found = read_json(rwm.PINS_PATH).get("windows_pins") or {}, {}
    for row in rows:
        _, rt, _, _, opts = rwm.validate_cells.parse_line(row)
        tag = opts.get("beside") or pins.get("litert-lm-package" if opts.get("engine") == "package" else rt)
        if not tag or "exclude" in opts:
            continue
        beside = row if opts.get("beside") else rwm.validate_cells.twin_of(row, {"beside": tag})
        if not lacks_release(beside, pins.get("llama.cpp")):
            found.setdefault(rt, set()).add(tag)
    return {rt: sorted(tags) for rt, tags in found.items()}


def by_release(rows):
    """[{row: (runtime, release)}]: the rows that differ in nothing but the release they run, together."""
    pins, groups = read_json(rwm.PINS_PATH).get("windows_pins") or {}, {}
    ignore = rwm.validate_cells.PAIR_MARKS | {"runs"}
    for row in rows:
        _, rt, mid, task, opts = rwm.validate_cells.parse_line(row)
        same = (rt, mid, task, *sorted((k, v) for k, v in opts.items() if k not in ignore))
        groups.setdefault(same, {})[row] = rt, opts.get("beside") or pins.get("litert-lm-package" if opts.get("engine") == "package" else rt)
    return list(groups.values())


def release_rows(rows, releases):
    """The rows that run one of these {(runtime, release)}, each with the rows of the same model, task and backend beside it."""
    take = {row for group in by_release(rows) if releases.intersection(group.values()) for row in group}
    return [row for row in rows if row in take]


def with_pairs(left, rows):
    """The open rows of a list, each with the other releases of its row, whole ones too: two releases are compared by launches that ran
    in turn, so one of them alone would be a number with nothing to hold it against. An open row whose release has no program here
    takes none along: it would be left out again, and the others measured for nothing."""
    tag = (read_json(rwm.PINS_PATH).get("windows_pins") or {}).get("llama.cpp")
    can = {row for row in left if not lacks_release(row, tag)}
    take = {row for group in by_release(rows) if len(set(group.values())) > 1 and can.intersection(group) for row in group}
    return [row for row in rows if row in take or row in left] + [row for row in left if row not in rows]


def of_models(row, names):
    """Whether a row's model is one of these: "gemma-4-E2B-it" is in its LiteRT-LM and in its GGUF repository."""
    name = rwm.validate_cells.parse_line(row)[2].split("/")[-1]
    return any(name == n or name.startswith(n + "-") for n in names)


def rows_sent(run):
    """(the rows of a list that go to the PC, {row: why} of those its session leaves to the weekday)."""
    rows = windows_rows(ROOT / run["cells"])
    if "only" not in run:
        return rows, {}
    return [r for r in rows if r in run["only"]], {r: "a release's first morning leaves it to the weekday" for r in rows if r in run["later"]}


def windows_rows(path):
    """The windows rows of a cells file as they stand in it, without comments."""
    lines = [ln.split("#", 1)[0].strip() for ln in pathlib.Path(path).read_text(encoding="utf-8").splitlines()]
    return [ln for ln in lines if ln.startswith("windows ")]


def cpu_threads(path):
    """The optional file that says other CPU threads for one run than the rows do -> ({engine: {option: number}}, what the log says):

      {"schema": "windows-cpu-threads.v1", "litert-lm": 8, "llama.cpp": {"prompt": 16, "reply": 8}}

    An engine that is not in it keeps its rows' numbers. Missing, empty or not of this form: nothing of it is used and the run
    goes on with the rows' numbers."""
    as_rows = "CPU threads: the rows' own numbers"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}, f"{as_rows} (no {path.name})"
    except (OSError, UnicodeDecodeError) as exc:
        return {}, f"{as_rows}: {path.name} is not used, it cannot be read ({type(exc).__name__})"

    def number(value, what):
        if type(value) is not int or not 1 <= value <= rwm.validate_cells.WINDOWS_CPU_THREADS:
            raise ValueError(f"{what} is {dj.one_line(json.dumps(value), 40)}, not a whole number from 1 to {rwm.validate_cells.WINDOWS_CPU_THREADS}")
        return value

    try:
        if not text.strip():
            raise ValueError("it is empty")
        got = json.loads(text)
        if not isinstance(got, dict) or got.get("schema") != THREADS_SCHEMA:
            raise ValueError(f"its schema is not {THREADS_SCHEMA}")
        unknown = sorted(set(got) - {"schema", "litert-lm", "llama.cpp"})
        if unknown:
            raise ValueError(f"it names {', '.join(unknown)}")
        out = {}
        if "litert-lm" in got:
            out["litert-lm"] = {"threads": number(got["litert-lm"], "litert-lm")}
        if "llama.cpp" in got:
            two = got["llama.cpp"]
            if not isinstance(two, dict) or set(two) != {"prompt", "reply"}:
                raise ValueError("llama.cpp needs prompt and reply, and nothing else")
            out["llama.cpp"] = {"threads": number(two["reply"], "llama.cpp's reply"), "threads-prompt": number(two["prompt"], "llama.cpp's prompt")}
    except (ValueError, RecursionError) as exc:
        return {}, f"{as_rows}: {path.name} is not used, {dj.one_line(str(exc), 160)}"
    if not out:
        return {}, f"{as_rows} ({path.name} names no engine)"
    said = [f"LiteRT-LM {out['litert-lm']['threads']}" if "litert-lm" in out else "LiteRT-LM as in its rows",
            f"llama.cpp {out['llama.cpp']['threads-prompt']} for the prompt and {out['llama.cpp']['threads']} for the reply"
            if "llama.cpp" in out else "llama.cpp as in its rows"]
    return out, f"CPU threads: {', '.join(said)}, for this run ({path.name})"


def with_threads(row, numbers):
    """A row of a list with the numbers of its engine in place of its own; a row that names none stays as it is."""
    _, rt, _, _, opts = rwm.validate_cells.parse_line(row)
    if "threads" not in opts or rt not in numbers:
        return row
    return " ".join(without_threads(row) + [f"{k}={v}" for k, v in numbers[rt].items()])


def without_threads(row):
    """A row's words without its thread numbers: the same row of the list, whatever file said other ones for one run."""
    return [w for w in row.split() if not w.startswith(("threads=", "threads-prompt="))]


def utc(at):
    return at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def count(n, what):
    return f"{n} {what}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------- the hold on this host

def hold_text(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except OSError:
        return None


def take_hold(path, until):
    """The hold file with our text -> the text, or None when a file is there already (never written over)."""
    path = pathlib.Path(path).expanduser()
    text = f"{HOLD_NAME} (pid {os.getpid()}) until={until:%Y-%m-%dT%H:%M}\n"
    # Written beside it first: a cut file here would belong to nobody, and every later start would find the PC taken.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = pathlib.Path(folder) / "hold"
        fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            os.link(staged, path)
        except FileExistsError:
            return None
    return text


def give_hold(path, text):
    """Removes the hold file when it still holds our text -> whether it did."""
    path = pathlib.Path(path).expanduser()
    if not text or hold_text(path) != text:
        return False
    path.unlink(missing_ok=True)
    dj.log(f"hold given back: {path.name}")
    return True


# ---------------------------------------------------------------- one device's week

def passes_of(row, text=TEXT_PASSES):
    """A row can name its pass count. Older timings count a fixed set of llama-bench repeats as one."""
    if row.passes:
        return row.passes
    if not row.native:
        return text
    words = rwm.lab_args(row, "m", None) if row.runtime == "litert-lm" else []
    return next((int(w.partition("=")[2]) for w in words if w.startswith("--num_iterations=")), 1)


class Week:
    def __init__(self, schedule, key, dev, args):
        self.schedule, self.key, self.dev, self.args = schedule, key, dev, args
        self.by_hand = args is not None and args.device != "auto"
        self.t0, self.started_at = time.time(), datetime.datetime.now()
        self.day, self.started = f"{self.started_at:%F}", f"{self.started_at:%F %T}"
        self.log_dir = pathlib.Path(dj.LOG_DIR)
        self.state_path = self.log_dir / f"{key}-week.json"
        self.tries_path = self.log_dir / f"{key}-tries.json"
        self.seconds_path = self.log_dir / f"{key}-seconds.json"   # what each row took the last time it was whole
        self.threads_path = self.log_dir / f"{key}-cpu-threads.json"    # optional, for one run (cpu_threads)
        self.said = False       # whether this firing has its ledger line
        self.new = None         # the release morning this firing takes (release_morning.Morning)
        self.rebuild = True     # the summary in this checkout; the post makes its own under its lock
        self.on_wake = None     # an evening the PC could not be asked to stop while it slept
        self.files_wait = 150   # seconds in all, including a second ask when the PC wakes

    # ------------------------------------------------------------ words

    def next_words(self):
        if self.args is not None and self.args.cells:
            return "the same command again takes what is left"
        at = dj.next_firing(dj.slot_times(self.schedule, self.key), datetime.datetime.now().astimezone())
        return f"the next try by itself {at:%a %m-%d %H:%M}" if at else f"no slot of its own: ./bench dashboard-job {self.key}"

    def line(self, code, words, campaign="", verdict=None):
        verdict = verdict or dj.VERDICT_NAME.get(code, str(code))
        # the look at the files the evening before measures nothing: under these words no reader of the ledger takes it for a sitting
        words = f"evening step: {words}" if getattr(self.args, "evening_send", False) else words
        dj.ledger({"started": self.started, "ended": time.strftime("%F %T"), "device": self.key, "campaign": campaign,
                   "verdict": verdict, "reason": dj.one_line(words, 600), "exit": code,
                   "minutes": round((time.time() - self.t0) / 60, 1), "attempt": 1})
        dj.log(f"=== {verdict}: {words}")
        self.said = True

    def end(self, why):
        """The ledger line of a firing that ended with End: what happens next, and after RETRIES more firings for one cause
        that a person looks, said once."""
        if self.new and why.cause:      # a new release never costs the week one of its tries
            code, verdict, words = self.new.missed(why.words, why.code)
            self.line(code, words, verdict=verdict)
            return code
        words, tries = why.words, read_json(self.tries_path)
        if why.cause:
            n = (tries.get("count", 0) if tries.get("cause") == why.cause else 0) + 1
            tries = {"cause": why.cause, "count": n, "since": tries.get("since") if n > 1 else time.strftime("%F")}
            write_json(self.tries_path, tries)
            if n > RETRIES:
                words += f"; {n} firings in a row since {tries['since']} ended so: a person " + (
                    f"gives the PC a free window; {self.next_words()}" if why.cause == "in use" else
                    f"looks, then ./bench dashboard-job {self.key} (no further try by itself)")
            elif "a person" not in words.lower():
                words += f"; {self.next_words()}"
        self.line(why.code, words)
        return why.code

    # ------------------------------------------------------------ what is pending

    def runs_pending(self, date, now=None):
        """[{"tag", "cells", "carries"}]: the lists the week of `now` still has to run, in order; the rows left out go last, as one list.
        A list by hand (--cells with --suffix): what earlier runs of the same two words have not measured."""
        if self.args.cells:
            rows = windows_rows(ROOT / self.args.cells)
            left = with_pairs(self.left_of(rows), rows)
            run = {"tag": "", "cells": self.args.cells, "carries": [], "pause": self.pause_of(rows), "list": {"cells": self.list_by_hand(), "rows": rows}}
            if left != rows:
                run.update(cells=self.rows_file(left, f"rerun-{date}-{self.key}-{self.args.suffix}.cells"), carries=left)
            return [run] if left else []
        monday = dj.week_start(now or datetime.datetime.now().astimezone())
        cells, parts = dj.load_session_cells(), dj.device_parts(self.dev)
        sessions = dj.device_sessions({"devices": {self.key: self.dev}}, dj.load_rows(), dj.load_admission())[self.key]
        _, todo, _ = dj.week_state(self.schedule, self.dev, sessions, cells, monday, {})
        want = [self.args.part] if self.args.part else todo
        if any(" beside=" in row for p in parts for row in windows_rows(ROOT / p["cells"])):
            # a week with a release beside the pinned one: the part schedule.json names for it goes first
            parts = sorted(parts, key=lambda p: not p.get("first_with_release"))
        elif self.dev.get("parts_take_turns") and monday.toordinal() // 7 % 2 == 0:
            # the lists fill the slot, and what the time does not hold is missing from the last one: every second week that is
            # another one. Weeks since a fixed Monday, not the calendar's numbers: 53 and 1 are both odd
            parts = parts[::-1]
        out = [{"tag": p["tag"], "cells": p["cells"], "carries": [], "pause": p.get("between_runs_seconds")}
               for p in parts if p["tag"] in want]
        rows = [] if self.args.part else dj.week_rerun(sessions, cells, monday, dj.load_session_gate(), dev=self.dev)
        rows = with_pairs(rows, [row for p in parts for row in windows_rows(ROOT / p["cells"])])
        if rows:
            out.append({"tag": dj.RERUN_TAG, "cells": self.rows_file(rows, f"rerun-{date}-{self.key}.cells"), "carries": rows,
                        "pause": self.pause_of(rows)})
        return out

    def morning(self, now):
        """What new releases wait for on this PC (release_morning.Morning), None with the switch off and for a list by hand."""
        if not (self.dev.get("release_mornings") or {}).get("on") or self.args.cells or self.args.part:
            return None
        named = {p["cells"]: releases_of(windows_rows(ROOT / p["cells"])) for p in dj.device_parts(self.dev)}
        return release_morning.Morning(self.schedule, self.key, self.dev, named, now.astimezone())

    def release_runs(self, due, pending, now):
        """runs_pending's form: the lists that name a new release, whole, the part schedule.json puts first in front, then what
        else is pending. A row that a session of this week left out and that stands in such a list is taken with it."""
        sessions = dj.device_sessions({"devices": {self.key: self.dev}}, dj.load_rows(), dj.load_admission())[self.key]
        left = dj.week_rerun(sessions, dj.load_session_cells(), dj.week_start(now.astimezone()), dj.load_session_gate(), dev=self.dev)
        runs = []
        for p in sorted(dj.device_parts(self.dev), key=lambda p: not p.get("first_with_release")):
            if p["cells"] in due:
                rows = set(windows_rows(ROOT / p["cells"]))
                runs.append({"tag": p["tag"], "cells": p["cells"], "carries": [r for r in left if r in rows], "pause": p.get("between_runs_seconds")})
        taken = {row for run in runs for row in windows_rows(ROOT / run["cells"])}
        return runs + [r for r in pending if r["cells"] not in due and not (r["tag"] == dj.RERUN_TAG and taken.issuperset(r["carries"]))]

    def first_morning(self, here, pending):
        """runs_pending's form for a release morning (section 23). Both lists whole with a release beside the pinned engine take
        longer than the PC's hours, so a morning runs what shows the release's effect: in each list its rows and the pinned ones
        beside them, for the models of release_mornings.models (for all when it runs none of those). The other rows of a list are the
        weekday's: all of them when the week still lacks the list (`pending`), else only the release's."""
        sessions = dj.device_sessions({"devices": {self.key: self.dev}}, dj.load_rows(), dj.load_admission())[self.key]
        left = dj.week_rerun(sessions, dj.load_session_cells(), dj.week_start(here.now), dj.load_session_gate(), dev=self.dev)
        models, lacking, runs = self.dev["release_mornings"].get("models") or [], {r["cells"] for r in pending}, []
        for p in sorted(dj.device_parts(self.dev), key=lambda p: not p.get("first_with_release")):
            rows = windows_rows(ROOT / p["cells"])
            mine = release_rows(rows, {(rt, tag) for rt, tags in here.due.get(p["cells"], {}).items() for tag in tags if tag in here.asks.get(rt, ())})
            only = [r for r in mine if of_models(r, models)] or mine
            if only:
                runs.append({"tag": p["tag"], "cells": p["cells"], "carries": [r for r in left if r in only], "pause": p.get("between_runs_seconds"),
                             "only": only, "later": [r for r in (rows if p["cells"] in lacking else mine) if r not in only]})
        return runs

    def once_more(self, here, runs, date, minutes):
        """`runs`, and behind them as one list what a second session decides (release_morning.again_rows), without the pairs that stand in
        `runs` anyway. When all of it takes longer than `minutes`, the rows that moved least are left out, each with what is measured for it
        alone; one is always taken."""
        there = {row for run in runs for row in rows_sent(run)[0]}
        moved = [d for d in here.moved if not there.issuperset(line.split("#", 1)[0].strip() for line in (d.old, d.new))]
        groups = release_morning.again_rows(moved, [row for p in dj.device_parts(self.dev) for row in windows_rows(ROOT / p["cells"])])
        left = []
        while groups:
            rows, again = [row for _, group in groups for row in group], {}
            for d, _ in groups:
                tags = again.setdefault(d.new.split()[1], [])
                tags += [d.release] * (d.release not in tags)
            run = {"tag": repeat_moved.KIND, "cells": self.rows_file(rows, f"repeat-{date}-{self.key}.cells"), "carries": [],
                   "pause": self.pause_of(rows), "again": again}
            if len(groups) == 1 or sum(self.minutes([*runs, run]) or [0]) <= minutes:
                if left:
                    dj.log(f"no time for all that moved, left to the weekday's list: {', '.join(left[::-1])}")
                return [*runs, run]
            left.append(groups.pop()[0].name)
        return runs

    def not_free(self, facts, now, until):
        """Why a release morning does not begin: the PC is held at its start, or booked before it would end; "" when it is free."""
        text = hold_text(pathlib.Path(facts["hold"]).expanduser()) if facts.get("hold") else None
        return f"held: {dj.one_line(text or '(empty)', 120)}" if text is not None else self.taken(facts, now, until)

    def taken(self, facts, now, until):
        """Who has booked the PC between these times, or why that is not known; "" when nobody has."""
        if not facts.get("booked"):
            return "whether it is booked is not known: the file windows_host names has no command \"booked\" for it"
        rc, out = dj.sh([*map(os.path.expanduser, facts["booked"]), f"{now:%FT%H:%M}", f"{until:%FT%H:%M}"], timeout=60)
        said = dj.one_line((out.strip().splitlines() or ["(no word)"])[-1], 160)
        return "" if rc == 0 else f"booked: {said}" if rc == 1 else f"whether it is booked could not be read ({said})"

    def back_by(self, start):
        """When a firing that starts at `start` gives the PC back."""
        return dj.release_deadline(self.dev, start, getattr(self.args, "release_by", None)) or start + datetime.timedelta(hours=4)

    def waits_for_a_person(self):
        tries = read_json(self.tries_path)
        if self.by_hand or tries.get("count", 0) <= RETRIES or tries.get("cause") == "in use":
            return ""
        return f"waits for a person since {tries['since']} (the line of that week says why): ./bench dashboard-job {self.key}"

    def book(self, facts, start, until, morning):
        """The hours of a release morning into the PC's timetable -> what the line says about it."""
        why = release_morning.book(self.key, facts.get("book"), start, until, morning)
        words = f"{start:%a %m-%d %H:%M} to {until:%H:%M} for {morning}"
        dj.log(f"not entered in the timetable ({why}): {words}" if why else f"in the timetable: {words}")
        return f"{words} could not be booked ({why})" if why else f"booked: {words}"

    def morning_ahead(self, at):
        """The evening before the release morning of `at` -> the words of its line. The PC is not asked."""
        here, start = self.morning(at), at.replace(tzinfo=None)
        why = self.waits_for_a_person() or here.why_not()
        if why:
            return f"nothing to book for {at:%a %m-%d %H:%M}: {why}"
        facts, until = host_facts(self.key), self.back_by(start)
        why = self.taken(facts, start, until)
        return (f"not booked for {here}: the PC is not free {at:%a %m-%d} from {start:%H:%M} to {until:%H:%M} ({why})" if why
                else self.book(facts, start, until, here))

    def unbook(self, now):
        """The hours of a release morning go out of the timetable once it has begun and no list of ours is on the PC any more."""
        if release_morning.booked(self.key) and not self.state_path.exists():
            try:
                release_morning.free(self.key, host_facts(self.key).get("book"), now)
            except End as why:
                dj.log(f"the hours stay in the timetable: {why.words}")

    def rows_file(self, rows, name):
        path = self.log_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# generated by scripts/windows_week.py: rows of the lists for one session\n" + "\n".join(rows) + "\n",
                        encoding="utf-8")
        return os.path.relpath(path, ROOT)

    def list_by_hand(self):
        """--cells as a record names it: a file from outside the checkout by its name alone."""
        inside = os.path.relpath(ROOT / self.args.cells, ROOT)
        return os.path.basename(inside) if inside.split(os.sep)[0] == ".." else inside

    def left_of(self, rows):
        """The rows of a list by hand that no earlier session of the same --cells and --suffix has records of."""
        done = set()
        if self.args.suffix:
            for path in (ROOT / "results" / "raw").glob(f"*-dashboard-v1-{self.key}-{self.args.suffix.strip('-')}*/SESSION.json"):
                s = read_json(path)
                if (s.get("list") or {}).get("cells") == self.list_by_hand() and s.get("device_key") == self.key:
                    out = [without_threads(d["row"]) for d in s["gate_deferred"]]
                    done |= {row for row in s["carries"] or s["list"]["rows"] if without_threads(row) not in out}
        return [row for row in rows if row not in done]

    def pause_of(self, rows):
        """The pause between launches that schedule.json gives the lists with these rows' tasks (the longest), None for none."""
        tasks = lambda some: {rwm.validate_cells.parse_line(row)[3] for row in some}
        want = tasks(rows)
        return max((p["between_runs_seconds"] for p in dj.device_parts(self.dev)
                    if p.get("between_runs_seconds") and want & tasks(windows_rows(ROOT / p["cells"]))), default=None)

    # ------------------------------------------------------------ what a row takes

    def takes(self, row, pause):
        """(seconds of a launch on average, of its longest one), pause and reads included, or None without an estimate."""
        was, _ = timing_entry(row, read_json(self.seconds_path))
        return self.launch_time(row, pause, was) if was else None

    @staticmethod
    def launch_time(row, pause, was):
        more = (pause or 30) + BESIDE_ENGINE
        # measured with fewer passes a launch than it makes now: as much longer, the load too, so rather too long than too
        # short. An entry without the number is of launches with two, LiteRT-LM's until it was kept here
        longer = max(1, passes_of(row) / was.get("passes", 2))
        return was["seconds"] / was["launches"] * longer + more, was["longest"] * longer + more

    def estimates(self, rows, pause):
        """Allow every launch of a pair the slower average and the longer peak."""
        history = read_json(self.seconds_path)
        groups = {}
        for row in rows:
            was, source = timing_entry(row, history)
            if not was:
                continue
            seconds, longest = self.launch_time(row, pause, was)
            avg, peak, previous = groups.get(row.cell, (0, 0, ""))
            groups[row.cell] = max(avg, seconds), max(peak, longest), source if seconds > avg else previous
        return groups

    def minutes(self, runs, *, report=False):
        """The minutes each row of these lists takes, or None when a row has no estimate."""
        out, borrowed = [], collections.Counter()
        for run in runs:
            path = ROOT / run["cells"]
            if "only" in run:
                path = self.log_dir / f"release-morning-{self.key}.cells"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("\n".join(run["only"]) + "\n", encoding="utf-8")
            before = True       # the row before this one is on the processor
            rows = rwm.load_rows([path])
            estimates = self.estimates(rows, run.get("pause"))
            for row in rows:
                got = estimates.get(row.cell)
                if got is None:
                    return None
                here = row.stem.startswith(ON_PROCESSOR)
                wait = AFTER_LONG_GPU if here and not before else 0
                out.append((got[0] * sum(len(row.run_logs(k)) for k in range(1, row.runs + 1)) + wait) / 60)
                if got[2] != "own":
                    borrowed[got[2]] += out[-1] - wait / 60
                before = here
        if report:
            detail = "".join(f", {value:.1f} min estimated from {source}" for source, value in borrowed.items())
            dj.log(f"{count(len(out), 'row')}, about {sum(out):.0f} min{detail}")
        return out

    def learn(self, plan, whole, logs):
        """What each whole row took, for the next time."""
        was = read_json(self.seconds_path)
        for row in whole:
            took = [read_json(logs / f"{name}.json").get("elapsedSeconds") for k in range(1, row.runs + 1) for _, name in row.run_logs(k)]
            if all(isinstance(s, (int, float)) for s in took):
                was[kept_as(row, plan.passes)] = {"launches": len(took), "seconds": round(sum(took), 1), "longest": round(max(took), 1),
                                                  **({"passes": passes_of(row, plan.passes)} if passes_of(row, plan.passes) > 1 else {})}
        write_json(self.seconds_path, was)

    # ------------------------------------------------------------ the folder the PC gets

    def environment(self, facts):
        """What scripts/windows_ssh_executor.py reads of the PC."""
        os.environ.update({"BENCH_WINDOWS_SSH_HOST": facts["ssh"], "BENCH_WINDOWS_ROOT": facts["root"],
                           "BENCH_WINDOWS_MODEL_DIR": facts["models"], "BENCH_WINDOWS_RUN_TIMEOUT_SECONDS": str(RUN_TIMEOUT),
                           "BENCH_WINDOWS_VK_DEVICES": str(facts.get("vk_devices", ""))})

    def plan_of(self, cells, state):
        """The plan of a list as sent: from the week's own copy of its rows and the tags the week was sent with."""
        rows = rwm.load_rows([cells])
        specs = []
        for row in rows:
            specs += [f"{row.runtime}:{row.model_id}={f['file']}:{f['bytes']}" for f in planned_files(row)]
        return rwm.plan_job([cells], state["id"], rwm.load_pins(), rwm.parse_model_specs(specs), run_timeout_s=RUN_TIMEOUT,
                            llama_tag=state["llama_tag"], package_label=state.get("package_label", ""), private_weights=True,
                            passes=state.get("text_passes", rwm.TEXT_PASSES))

    def compose(self, state, facts, start_by, stop_at):
        """The week's folder on this host (LOG_DIR/<key>-weeks/<id>), as the PC gets it."""
        folder = self.folder(state)
        folder.mkdir(parents=True)
        engines, models, parts = {}, {}, []
        pins, litert = rwm.load_pins(), rwm.load_litert_pins()
        threads, words = cpu_threads(self.threads_path)
        dj.log(words)
        for run in state["runs"]:
            rows, run["refused"] = rows_sent(run)
            keep = []
            for row in rows:
                _, rt, mid, _, opts = rwm.validate_cells.parse_line(row)
                release, lacks = opts.get("beside") or state["litert_label"], lacks_release(row, state["llama_tag"])
                missing = [name for name, entry in files_of(row).items() if not entry]
                if not missing and not lacks:
                    if rt == "litert-lm" and opts.get("backend") == "npu" and not ex.openvino_dir(release):
                        run["refused"][row] = (f"the NPU row of LiteRT-LM {release} needs the OpenVINO runtime its dispatch library was "
                                               "built for, and windows/engine-pins.json names none (openvino_dir)")
                    else:
                        keep.append(with_threads(row, threads))
                        state["threads_used"] = state.get("threads_used") or keep[-1] != row or bool(threads) and " threads=" in row
                elif lacks:
                    run["refused"][row] = lacks
                else:
                    run["refused"][row] = f"windows/model-files.json has no entry for {' and '.join(missing)}"
            run["releases"] = releases_of(keep)
            job_dir = folder / "jobs" / run["invocation"]
            job_dir.mkdir(parents=True)
            sent = job_dir / "rows.cells"
            sent.write_text("\n".join(keep) + "\n", encoding="utf-8")
            if not keep:
                continue
            plan = self.plan_of(sent, state)
            by_id = {row.row_id: row for row in plan.rows}
            estimates = self.estimates(plan.rows, run.get("pause"))
            for launch in plan.job["launches"]:
                row = by_id[launch["id"].split("-")[0]]
                launch["group"] = " ".join(map(str, row.cell))
                got = estimates.get(row.cell)
                if got:
                    launch.update(seconds=round(got[0], 1), longest=round(got[1], 1))
            ex.write_job(plan, job_dir, state["litert_label"])
            for row in plan.rows:
                for f in planned_files(row):
                    org, repo, *path = f["repo"].split("/")
                    remote = "/".join([*path, f["file"]])
                    models[f["file"]] = {"name": f["file"], "bytes": f["bytes"], "sha256": f["sha256"],
                                         "url": f"https://huggingface.co/{org}/{repo}/resolve/{f['revision']}/{remote}"}
                if row.package:
                    pin = plan.packages[row.beside]
                    tool = pin["folder"] + ("\\pyreal" if row.adapter else "")
                    if tool not in engines:
                        scripts = rwm.windows_package.WORKER_FILES
                        engines[tool] = dict(tool=tool, dir=pin["folder"], files=rwm.windows_package.files(pin),
                                             scripts=[p.name for p in scripts], zips=[],
                                             pythonHome=rwm.windows_package.PYTHON_HOME,
                                             wheel=dict(name=pin["artifact"], url=pin["url"], bytes=pin["size"], sha256=pin["sha256"]))
                        for script in scripts:
                            shutil.copy2(script, folder)
                    continue
                entry = engines.setdefault(row.tool, {"tool": row.tool, "dir": row.tool, "files": {}, "zips": []})
                if row.runtime == "litert-lm":
                    label = row.beside or state["litert_label"]
                    pin = litert.get(label)
                    if pin is None:
                        raise End(dj.EXIT_CONFIG, f"windows/engine-pins.json has no litert-lm entry {label}: "
                                  "nothing ran. A person builds that release on the PC (windows/build_litert_lm.ps1) and adds "
                                  "the entry it prints", "config")
                    entry["dir"] = f"litert-{label}"
                    entry["files"] = {**(pin.get("dll_files") or {}),
                                      rwm.LITERT_EXE: pin.get("litert_lm_advanced_main_windows_sha256") or pin.get("sha256")}
                else:
                    pin = pins[plan.labels[row.tool]]
                    entry["files"].update(rwm.llama_bench_files(pin) if row.native else rwm.llama_server_files(pin))
                    entry["zips"] = [{"url": z["url"], "bytes": z["size"], "sha256": z["sha256"]} for z in rwm.pin_assets(pin)]
            limits = {**WEEK, **(facts.get("week") or {})}
            options = OPTIONS + ["-MinFreeMemoryGiB", str(limits["minFreeMemoryGiB"]), "-MemoryFloorGiB", str(limits["memoryFloorGiB"]),
                                 "-OthersCoresLimit", str(limits["othersCoresLimit"])]
            options += ["-BetweenRunsSeconds", str(run["pause"])] if run.get("pause") else []
            options += repeat_beside_others(plan)
            if plan.job.get("cpuWeights"):
                options += ["-MinFreeDiskGiB", str(limits["minFreeDiskGiB"])]
            parts.append({"tag": run["tag"] or "list", "invocation": run["invocation"], "options": options,
                          "weightBytes": sum(w["bytes"] for w in plan.job.get("cpuWeights", []))})
        if not parts:
            raise End(dj.EXIT_CONFIG, "windows/model-files.json has no entry for any row of the list: nothing ran. A person adds "
                      "them", "config")
        for name in SCRIPTS:
            shutil.copy2(ROOT / "windows" / name, folder / name)
        write_json(folder / "week.json", {
            **WEEK, **(facts.get("week") or {}), "label": facts["label"],
            "engineDir": facts["root"] + "\\engines", "modelDir": facts["models"], "deviceModel": self.dev["identifier"],
            "litertDir": f"litert-{state['litert_label']}", "startBy": utc(start_by), "stopAt": utc(stop_at),
            "releaseAt": utc(datetime.datetime.fromisoformat(state["release"])) if state.get("release") else utc(stop_at),
            "busyFile": facts.get("busy_file") or "", "activeDir": facts.get("active_dir") or "",
            "wslDistro": facts.get("wsl_distro") or "", "wslMark": facts.get("wsl_mark") or "",
            "wslDropCache": bool(facts.get("wsl_drop_cache")), "filesOnly": bool(state.get("files")),
            "parts": parts, "engines": list(engines.values()), "models": list(models.values())})
        return folder

    def folder(self, state):
        return self.log_dir / f"{self.key}-weeks" / state["id"]

    def remote(self, state):
        return f"{ex.root()}\\week-{state['id']}"

    # ------------------------------------------------------------ this host's side of the shared PC

    def check_sender(self, state):
        if state.get("files") and read_json(self.state_path).get("id") != state["id"]:
            raise End(dj.EXIT_BUSY, "another firing took over the evening check")

    @contextlib.contextmanager
    def evening_wait(self, state):
        """A sleeping sender must not keep the morning out. Only the current owner may change the note."""
        if not state.get("files"):
            yield
            return
        dj._unlock(f".job.lock.{self.key}")
        try:
            yield
        finally:
            while dj.device_lock(self.key):
                self.check_sender(state)
                time.sleep(1)
            self.check_sender(state)

    def wait_turn(self, facts, state, start_by):
        """The hold file taken (state["hold"]) and nothing else of this host on the PC, or End."""
        hold, command, said = facts.get("hold"), facts.get("in_use"), ""
        while True:
            why = ""
            if hold and not state.get("hold"):
                state["hold"] = take_hold(hold, datetime.datetime.fromisoformat(state["release"]))
                if state["hold"]:
                    self.save(state)
                    dj.log(f"hold taken: {state['hold'].strip()}")
                else:
                    why = f"held: {dj.one_line(hold_text(pathlib.Path(hold).expanduser()) or '(empty)', 120)}"
            if not why and command:
                with self.evening_wait(state):
                    rc, out = dj.sh([os.path.expanduser(w) for w in command], timeout=60)
                if rc != 0:
                    why = f"in use: {dj.one_line((out.strip().splitlines() or ['(no word)'])[-1], 160)}" + (
                        "" if rc == 1 else f" (the in_use command exited {rc})")
            if not why:
                return
            if why != said:
                dj.log(f"waiting for the PC until {start_by:%H:%M}: {why}")
                said = why
            if datetime.datetime.now() >= start_by:
                raise End(dj.EXIT_BUSY, f"the PC was not free until {start_by:%H:%M} ({why}): nothing was sent", "in use")
            with self.evening_wait(state):
                time.sleep(ASK_AGAIN)

    def send(self, folder, state, start_by):
        """The week's folder on the PC, tried until start_by: a PC that sleeps, starts again or is off the network for a moment
        costs minutes of the slot and not the slot."""
        remote, why = self.remote(state), ""
        while True:
            try:
                self.check_sender(state)
                if why:     # what a broken copy left there would take this one in as a folder of its own
                    ex.ssh(f"if (Test-Path -LiteralPath '{remote}') {{ Remove-Item -LiteralPath '{remote}' -Recurse -Force }}")
                    self.check_sender(state)
                return ex.scp_up(folder, remote)
            except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
                if datetime.datetime.now() >= start_by:
                    raise
                # one absent PC says the same to scp and to ssh, behind another beginning
                if why.rpartition(" exit ")[2] != (why := dj.one_line(exc, 160)).rpartition(" exit ")[2]:
                    dj.log(f"the PC does not take the week's folder ({why}): asked again until {start_by:%H:%M}")
                time.sleep(ASK_AGAIN)

    # ------------------------------------------------------------ the PC

    def attend(self, state, until, recover=False):
        """The week on the PC until its job.done -> that text, or None when the PC gives no answer until `until` (aware or
        not: this host's clock). Only the sender may start the week. A new session closes it if it died there,
        so a session that is still open at `until` is followed by one more, for a week that lost its guard too."""
        remote = self.remote(state)
        first = (f"& powershell.exe -NoProfile -ExecutionPolicy Bypass -File '{remote}\\run_week.ps1' -WeekDir '{remote}' "
                 "-Do start; if ($LASTEXITCODE -ne 0) { throw 'run_week.ps1 -Do start failed' }")
        if recover:
            # A detached driver can still be on its way to its first log line.
            first = f"""
$ErrorActionPreference = "Stop"
function Test-WeekStarted {{
    return (Test-Path -LiteralPath '{remote}\\job.log') -or (Test-Path -LiteralPath '{remote}\\job.done') -or
           (Test-Path -LiteralPath '{remote}\\model-sha256.json')
}}
if (!(Test-WeekStarted)) {{
    if (Test-Path -LiteralPath '{remote}') {{
        [IO.File]::WriteAllText('{remote}\\stop.txt', '')
    }}
    if (!(Test-WeekStarted)) {{
        'JOBDONE NOTFREE the upload never started'
        exit 0
    }}
}}
""" + first
        seen, last, deadline = [], False, until

        def stream(command):
            self.check_sender(state)
            if seen and datetime.datetime.now() >= deadline:
                raise Over
            for line in ex.ssh_stream(command):
                self.check_sender(state)
                if datetime.datetime.now() >= deadline:
                    raise Over
                if line.split(" ")[0] in ("STARTED", "RUNNING", "CLOSED"):
                    seen.append(line)
                    dj.log(f"the PC: {line}")
                yield line
        while True:
            left = (until - datetime.datetime.now()).total_seconds()
            # a week that never started there is given up after the executor's own limit
            limit = max(left, 60) if seen else min(max(left, 60), ex.UNREACHABLE_LIMIT_SECONDS)
            try:
                return ex.wait_job(remote, stream=stream, before=first, limit=limit)
            except Over:
                if last:
                    return None
                dj.log("the PC: no end of the week by now; asked once more")
                # A late heartbeat and closing the old session can take the whole allowance.
                last = True
                deadline = datetime.datetime.now() + datetime.timedelta(minutes=LAST_WORD)
            except RuntimeError as exc:
                dj.log(f"the PC: {exc}")
                if not seen or datetime.datetime.now() >= until:
                    return None

    def fetch(self, state, to):
        ex.scp_down(self.remote(state), to, timeout=30 if state.get("files") else 1800)
        got = to / f"week-{state['id']}"
        changed, paths, left = hide_windows_account.clean_folder(got)
        dj.log(f"fetched; the account name in {paths} path(s) of {changed} log file(s) is USER here")
        for path, n in left:
            dj.log(f"WARN {path.relative_to(got)}: the account name stands {n} time(s) outside a path of its folder; read it "
                   "before the file goes anywhere")
        return got

    # ------------------------------------------------------------ the records

    def record(self, state, run, got):
        """One list's campaign from the fetched folder -> its SESSION.json payload (campaign ""  = the list never started)."""
        logs = got / "logs" / run["invocation"]
        if not logs.is_dir():
            return None
        cells = self.folder(state) / "jobs" / run["invocation"] / "rows.cells"
        texts, plan = windows_rows(cells), self.plan_of(cells, state)
        done = (logs / "job.done").read_text(encoding="utf-8").strip() if (logs / "job.done").is_file() else "no job.done"
        # A list ended at release cannot write its own reasons for the launches still missing.
        cut = (done == "no job.done" and (got / "job.done").is_file()
               and (got / "job.done").read_text(encoding="utf-8-sig").strip() == "STOPPED the PC is due back")
        left = read_json(logs / "left-out.json")
        out = {x["name"]: x["why"] for x in left.get("runs") or []}
        candidates, reasons, moved = [], {}, 0
        for row in plan.rows:
            why = ""
            for k in range(1, row.runs + 1):
                for _, name in row.run_logs(k):
                    meta = read_json(logs / f"{name}.json")
                    moved += len(meta.get("repeated") or [])
                    if not why and not meta:
                        why = out.get(name) or ("the time was up" if cut else f"run {k} did not run ({dj.one_line(done, 120)})")
                    if not why and (failure := rwm.launch_failure(row, meta)):
                        why = f"run {k} {failure}"
            if why:
                reasons[row.index] = why
            else:
                candidates.append(row)

        # Parse in the temporary download. Only whole rows go into the campaign.
        stage = got / "records" / run["invocation"]
        shutil.copytree(logs, stage / "host-logs" / run["invocation"])
        if (got / "job.log").is_file():
            shutil.copy2(got / "job.log", stage / "host-logs" / "week.log")
        clean = total = low = 0
        whole, complete = [], set()
        if candidates:
            clean, total = rwm.write_records(dataclasses.replace(plan, rows=candidates), stage, run["invocation"],
                                             litert_label=state["litert_label"], harness=ex.HARNESS, complete=complete,
                                             stamp=rwm.WEEK_STAMP, model_shas=read_json(got / "model-sha256.json"))
        for row in candidates:
            missing = next((k for k in range(1, row.runs + 1) for _, name in row.run_logs(k) if name not in complete), None)
            records = stage / f"{row.stem}.jsonl"
            if missing or not records.is_file():
                why = f"run {missing} gave no usable numbers" if missing else "no run gave a number after building the cache"
                reasons[row.index] = why
                records.unlink(missing_ok=True)
                for path in (stage / "decoded").glob(f"{row.stem}_run*.decoded.txt"):
                    path.unlink()
            else:
                whole.append(row)
        deferred = [{"cell": row.stem, "verdict": reasons[row.index], "row": texts[row.index], "retry": True}
                    for row in plan.rows if row.index in reasons]
        deferred += [{"cell": row.split(" file=")[0], "verdict": why, "row": row} for row, why in run["refused"].items()]
        campaign = ROOT / run["campaign"]
        shutil.rmtree(campaign, ignore_errors=True)     # a fetch this host did not finish; a campaign is new (free_campaign)
        shutil.move(stage, campaign)
        if whole:
            low = low_clocks(dataclasses.replace(plan, rows=whole), logs)
            self.learn(plan, whole, logs)
        dj.log(f"{run['campaign']}: {len(whole)} of {count(len(plan.rows) + len(run['refused']), 'row')} whole, {clean} of "
               f"{count(total, 'run')} clean, {count(moved, 'disturbed run')} made again")
        for d in deferred:
            dj.log(f"  left out: {d['cell']}: {d['verdict']}")
        return {"campaign": run["campaign"], "phase": "payload", "cells": list_copy.lay(run["cells"], run["campaign"], str(ROOT)),
                "device_key": self.key,
                "device_display": self.dev["display"], "device_identifier": self.dev["identifier"], "platform": "windows",
                "attempt": 1, "started": state["started"], "ended": time.strftime("%F %T"), "admitted": bool(whole),
                "verdict": "COMPLETED" if whole else "DEVICE", "anchor": None, "runner_exit": 0,
                "reason": f"{len(whole)} rows whole" if whole else f"no row is whole ({dj.one_line(done, 120)})",
                "cells_expected": len(plan.rows) + len(run["refused"]), "cells_with_records": len(whole),
                **({"cpu_weights": left["weights"]} if set(reasons.values()).intersection(left.get("weights", {}).get("refused", {}).values()) else {}),
                "gate_deferred": deferred, "carries": run["carries"], "repeated_runs": moved, "releases": run.get("releases"),
                **({"low_clock_runs": low} if low else {}),
                **({"release_morning": state["release_morning"]} if state.get("release_morning") else {}),
                **({"trial": True} if state.get("trial") else {}),
                **({"release_again": run["again"]} if run.get("again") else {}),
                **({"list": run["list"]} if run.get("list") else {})}

    def stop_files(self, state):
        """Ask a running week to stop. Never start an upload."""
        files = state.get("files")
        if files and not self.files_wait:
            return ""
        remote = self.remote(state).replace("'", "''")
        command = f"""
$done = '{remote}\\job.done'
if (!(Test-Path -LiteralPath $done) -and (Test-Path -LiteralPath '{remote}')) {{
    [IO.File]::WriteAllText('{remote}\\stop.txt', '')
    if (!(Test-Path -LiteralPath '{remote}\\job.log')) {{ exit 0 }}
    for ($i = 0; $i -lt {120 if files else 0} -and !(Test-Path -LiteralPath $done); $i++) {{ Start-Sleep -Seconds 1 }}
}}
if (Test-Path -LiteralPath $done) {{ Get-Content -LiteralPath $done -Raw -Encoding UTF8 }}
"""
        if files:
            self.on_wake = None
        start = time.monotonic()
        try:
            return ex.ssh(ex.encoded(command), timeout=self.files_wait if files else 30).stdout.strip()
        except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
            dj.log(f"no answer to the stop request: {dj.one_line(exc, 160)}")
            if files:
                self.on_wake = state
            return ""
        finally:
            if files:
                self.files_wait = max(0, self.files_wait - (time.monotonic() - start))

    def close_left(self, state, until):
        """close() for a week an earlier firing left; one that never reached the PC whole is only forgotten."""
        if state.get("sent"):
            if state.get("files"):
                # The slot checks its own files. No records depend on this folder.
                facts = host_facts(self.key)
                self.environment(facts)
                done = self.stop_files(state)
                self.drop(state, facts)
                dj.log("evening check: " + (done or "no answer, the lists look again"))
                return dj.EXIT_OK
            return self.close(state, until, recover=True)
        self.drop(state, host_facts(self.key))
        dj.log(f"the week {state['id']} never reached the PC: forgotten")
        return dj.EXIT_OK

    def close(self, state, until, recover=False):
        """A week that was sent: until it is over on the PC, its folder fetched, the hold back, the records, the ledger lines, the
        post -> the exit code."""
        facts = host_facts(self.key)
        self.environment(facts)
        # A silent SSH session cannot keep the hold. Older lists also stop on stop.txt.
        def release():
            give_hold(facts.get("hold") or "", state.get("hold"))
            self.stop_files(state)

        timer = None
        if not state.get("files") and state.get("release"):
            left = (datetime.datetime.fromisoformat(state["release"]) - datetime.datetime.now()).total_seconds()
            if left <= 0:
                give_hold(facts.get("hold") or "", state.get("hold"))
                if recover:
                    self.stop_files(state)
            else:
                timer = threading.Timer(left, release)
                timer.daemon = True
                timer.start()
        try:
            with self.evening_wait(state):
                done = self.attend(state, until, recover)
        finally:
            if timer:
                timer.cancel()
                timer.join()  # A callback already giving the hold back must finish first.
        if done is None:
            if datetime.datetime.now() >= datetime.datetime.fromisoformat(state["release"]):
                give_hold(facts.get("hold") or "", state.get("hold"))   # its time is over, whatever the PC does
            raise End(dj.EXIT_DEVICE, f"the PC gave no answer until {datetime.datetime.now():%H:%M}; the week {state['id']} ends there "
                      "by itself, and its records are fetched at the next firing, the nightly one included", "no answer")
        if done.startswith("NOTFREE"):
            self.drop(state, facts)
            raise End(dj.EXIT_BUSY, f"the PC was not free ({dj.one_line(done.partition(' ')[2], 200)}): nothing ran, no mark is left",
                      "in use")
        with tempfile.TemporaryDirectory(prefix="winweek-") as tmp:
            give_hold(facts.get("hold") or "", state.get("hold"))
            try:
                got = self.fetch(state, pathlib.Path(tmp))
            except (subprocess.SubprocessError, OSError) as exc:
                if state.get("files"):
                    self.drop(state, facts)
                    raise End(dj.EXIT_DEVICE, "the evening's folder was not fetched; the lists look again") from exc
                raise End(dj.EXIT_DEVICE, f"the week {state['id']} is over on the PC and was not fetched ({dj.one_line(exc, 160)}); "
                          "the next firing fetches it, the nightly one included", "no answer")
            if state.get("files"):
                self.drop(state, facts)
                return self.files_line(state, got, done)
            sessions = [(run, self.record(state, run, got)) for run in state["runs"]]
        dirs = []
        for run, session in sessions:
            if session:
                dj.write_session(run["campaign"], session)
                if session["admitted"]:
                    dirs.append(run["campaign"])
        if dirs:
            self.tries_path.unlink(missing_ok=True)
        owed, extra = dj.owed_words(dj.owed_posts(self.key)), dj.post_args(self.args, dirs) if self.args else ()
        if dj.note_posts(self.key, [(dirs, extra)]) is False:
            raise End(dj.EXIT_DEVICE, "could not save the post, keeping the week for retry")
        self.drop(state, facts)
        gate = dj.phone_gate_env(self.dev, self.args, after_release=True) if self.args else {}   # a timing on this Mac goes first
        if self.args is not None and self.args.cells and dj.NO_POST:
            dj.log("the summary is not rebuilt: a list by hand without the post leaves that to whoever commits its folders")
        elif self.rebuild:
            with dj.host_stage("summary rebuild", env=gate, logger=dj.log):
                rc, out = dj.sh([dj.PY, str(ROOT / "scripts" / "build_summary.py")], timeout=1800)
            dj.log(f"build_summary exit {rc}" + ("" if rc == 0 else f": {dj.one_line(out[-400:])}"))
        code = dj.EXIT_OK if dirs else dj.EXIT_DEVICE
        self.lines(sessions, done, code, owed)
        dj.post_owed(self.key, dirs, extra, gate=gate)
        return code

    def files_line(self, state, got, done):
        """The ledger line of an evening's look -> the exit code: every file as registered, or which are not and what that costs."""
        lacks = read_json(got / "not-ready.json")
        if "models" not in lacks:
            raise End(dj.EXIT_DEVICE, f"the files were not read; the PC: {dj.one_line(done, 200)}")
        refused = {text: why for run in state["runs"] for text, why in run["refused"].items()}     # never asked of the PC
        rows = [pair for run in state["runs"] for pair in zip(windows_rows(ROOT / run["cells"]), rwm.load_rows([ROOT / run["cells"]]))]
        def tool(row):
            if not row.package:
                return row.tool
            pin = rwm.windows_package.pinned(row.beside or state.get("package_label", ""), pins_path=rwm.PINS_PATH)
            return pin["folder"] + ("\\pyreal" if row.adapter else "")
        asked = {text: (tool(row), {f["file"] for f in planned_files(row)}) for text, row in rows if text not in refused}
        lost = len(refused) + sum(tool in lacks["tools"] or not names.isdisjoint(lacks["models"]) for tool, names in asked.values())
        why = [f"{name} ({dj.one_line(text, 160)})" for part in ("tools", "models") for name, text in lacks[part].items()]
        why += sorted(set(refused.values()))
        log = (got / "job.log").read_text(encoding="utf-8", errors="replace") if (got / "job.log").is_file() else ""
        fetched = re.findall(r"^\[[^\]]*\] (\S+): fetched\s*$", log, re.MULTILINE)
        words = f"the files for {state['files']}: "
        words += f"{len(why)} cannot be had, {lost} of {count(len(rows), 'row')} would be left out: {'; '.join(why)}" if why else (
            f"{count(len(set().union(*(names for _, names in asked.values()))), 'model file')} and {count(len({tool for tool, _ in asked.values()}), 'engine')} "
            "on the PC as registered")
        disk = lacks.get("disk", {})
        short = disk.get("short", 0) / 2**30
        if short > 0:
            size = f"{short:.1f}" if short >= 0.1 else "<0.1"
            room = f"{size} GiB short on {disk['drive']}"
            if disk["rows"]:
                room += f", these rows would lack room for CPU weights: {', '.join(disk['rows'])}"
            words = f"{room}; {words}"
        code = dj.EXIT_DEVICE if why or short > 0 else dj.EXIT_OK
        self.line(code, words + (f"; fetched: {', '.join(fetched)}" if fetched else ""))
        return code

    def lines(self, sessions, done, code, owed=""):
        """One ledger line per list that ran, or End when none gave a record."""
        after = ("" if done == "OK" else f"; the PC: {dj.one_line(done, 200)}") + owed
        late = [run["tag"] or run["cells"] for run, s in sessions if s is None]
        if code != dj.EXIT_OK:
            whys = sorted({d["verdict"] for _, s in sessions if s for d in s["gate_deferred"]})
            raise End(code, "no row gave a record: " + ("; ".join(whys[:3]) or "no list started") + after, "failed")
        for run, s in sessions:
            if s is None:
                continue
            words = f"{s['cells_with_records']} of {count(s['cells_expected'], 'row')}"
            if s["repeated_runs"]:
                words += f", {count(s['repeated_runs'], 'disturbed run')} made again"
            if s.get("low_clock_runs"):
                words += f", {count(s['low_clock_runs'], 'run')} on the processor at a low clock"
            if s["gate_deferred"]:
                other = s["gate_deferred"]
                if room := s.get("cpu_weights"):
                    other = [d for d in other if d["verdict"] not in room["refused"].values()]
                    n = len(s["gate_deferred"]) - len(other)
                    words += (f"; {count(n, 'row')} without room for their CPU weights: "
                              f"{room['wanted'] / 2**30:.1f} GiB wanted, {room['available'] / 2**30:.1f} there")
                if other:
                    whys = sorted({d["verdict"] for d in other})
                    words += f"; {len(other)} left out ({'; '.join(whys[:3])})"
                words += f": {self.next_words()}"
            if late:
                words += f"; {', '.join(late)} did not start, the time was up: {self.next_words()}"
            self.line(dj.EXIT_OK if s["admitted"] else dj.EXIT_DEVICE, words + after, os.path.basename(run["campaign"]))

    def save(self, state):
        write_json(self.state_path, state)

    def drop(self, state, facts):
        give_hold(facts.get("hold") or "", state.get("hold"))
        self.state_path.unlink(missing_ok=True)

    # ------------------------------------------------------------ one firing

    def free_campaign(self, date, tag):
        stem = "-".join(x for x in (f"{date}-dashboard-v1-{self.key}", tag, (self.args.suffix or "").strip("-")) if x)
        n = 1
        while (ROOT / dj.campaign_rel(stem + (f"-r{n}" if n > 1 else ""), "windows")).exists():
            n += 1
        return dj.campaign_rel(stem + (f"-r{n}" if n > 1 else ""), "windows")

    def new_state(self, runs, date, release):
        pins = read_json(rwm.PINS_PATH).get("windows_pins") or {}
        week_id = f"{self.started_at:%Y%m%d-%H%M%S}" + ("-files" if getattr(self.args, "evening_send", False) else "")
        for n, run in enumerate(runs, 1):
            run.update(campaign=self.free_campaign(date, run["tag"]), invocation=f"{week_id}-{n}")
        return {"id": week_id, **({"release_morning": self.new.asks} if self.new else {}), **({"trial": True} if dj.TRIAL else {}),
                "started": self.started, "release": release.isoformat(timespec="seconds"), "runs": runs,
                "litert_label": pins.get("litert-lm", ""), "llama_tag": os.environ.get("BENCH_WIN_LLAMA_TAG") or pins.get("llama.cpp"),
                "package_label": pins.get("litert-lm-package", ""), "text_passes": TEXT_PASSES}

    def run(self):
        left = read_json(self.state_path)
        if left:
            dj.log(f"a week an earlier firing left: {left['id']}")
            try:
                until = None if left.get("files") else max(
                    datetime.datetime.fromisoformat(left["release"]) + datetime.timedelta(minutes=GRACE),
                    datetime.datetime.now() + datetime.timedelta(minutes=GRACE / 4))
                self.close_left(left, until)
            except End as why:
                if self.state_path.exists():
                    raise   # it is still over there, and so is whatever holds the PC
                self.line(why.code, why.words)
        now = datetime.datetime.now()
        blocked, only = self.waits_for_a_person(), getattr(self.args, "release_morning", False)
        if blocked and not only:
            raise End(dj.EXIT_DEVICE, blocked)
        date, here = self.day, self.morning(now)
        if only and not here:
            raise release_morning.Nothing("the release mornings of this machine are off (ops/dashboard-v1/schedule.json)")
        pending = self.runs_pending(date)
        runs = [] if only else pending
        if only or (here and (here.asks or here.again) and not (runs or self.by_hand or here.left_over)):
            why = blocked or here.why_not()
            if why:
                raise release_morning.Nothing(why)
            self.new = here
        if here and here.due:
            runs = self.first_morning(here, pending) if self.new else self.release_runs(here.due, runs, now)     # on a weekday too
        release = self.back_by(self.started_at)
        if here:
            runs = self.once_more(here, runs, date, (release - now).total_seconds() / 60 - FETCH)
        if not runs:
            raise End(dj.EXIT_OK, "nothing pending this week: every row has its records" if not self.args.cells else
                      f"nothing pending: every row of {self.args.cells} has its records under --suffix {self.args.suffix}")
        busy = self.not_free(host_facts(self.key), now, release) if self.new else ""
        if busy:
            raise End(dj.EXIT_BUSY, f"the PC was not free from {now:%H:%M} to {release:%H:%M} ({busy}): nothing was sent", "in use")
        minutes = self.minutes(runs, report=True)
        stop_at = release - datetime.timedelta(minutes=FETCH if minutes else TAIL)
        start_by = min(self.started_at + datetime.timedelta(minutes=self.dev.get("start_within_minutes", START_WITHIN)),
                       stop_at - datetime.timedelta(minutes=min(minutes) + 2 if minutes else LEAST))
        slots = dj.slot_times(self.schedule, self.key)
        if self.new and start_by <= now:
            raise release_morning.Nothing(f"no list fits between {now:%H:%M} and {release:%H:%M}, when the PC goes back")
        if start_by <= now or (not self.by_hand and not self.new and slots and self.late(now, slots)):
            raise End(dj.EXIT_OK, f"too late to start at {now:%H:%M}, the PC goes back at {release:%H:%M}: nothing ran; "
                      f"{self.next_words()}")
        if self.new and not getattr(self.args, "dry_run", False):
            self.new.take()
            self.book(host_facts(self.key), now, release, self.new)
        return self.measure(runs, date, release, start_by, stop_at)

    def evening(self):
        """The evening before a slot: the PC reads the engines and model files of the slot's lists and fetches what it lacks, so that
        the slot's hours are for measuring. Nothing is measured, and a file that cannot be had costs nothing yet: the slot looks
        again. -> the exit code"""
        if read_json(self.state_path):
            raise End(dj.EXIT_BUSY, "a week an earlier firing left is not closed yet: the files were not looked at")
        now = datetime.datetime.now()
        at = dj.next_firing(dj.slot_times(self.schedule, self.key), now.astimezone())
        morning = None if self.args.cells else dj.next_firing(dj.release_mornings(self.schedule, self.key), now.astimezone())
        if morning and not (at and at < morning):
            raise End(dj.EXIT_OK, self.morning_ahead(morning))
        runs = self.runs_pending(f"{at:%F}" if at else self.day, at)
        if not runs:
            raise End(dj.EXIT_OK, "the next slot has nothing to run: no file was looked at")
        until = now + datetime.timedelta(hours=EVENING_HOURS)
        start_by = now + datetime.timedelta(minutes=self.dev.get("start_within_minutes", START_WITHIN))
        return self.measure(runs, self.day, until, start_by, until,
                            files=self.args.cells or f"{at:%a %m-%d %H:%M}")

    def measure(self, runs, date, release, start_by, stop_at, files=""):
        """These lists (runs_pending's form) on the PC, from its hold to the records -> the exit code. What to run is the
        caller's: nothing here asks what the week still lacks. files: only the lists' files are looked at, for this slot or list."""
        facts = host_facts(self.key)
        self.environment(facts)
        state = {**self.new_state(runs, date, release), **({"files": files} if files else {})}
        try:
            folder = self.compose(state, facts, start_by, stop_at)
            if files:
                self.save(state)
            self.wait_turn(facts, state, datetime.datetime.now() if self.new else start_by)
            self.save(state)
            with self.evening_wait(state):
                self.send(folder, state, start_by)
            if self.on_wake and self.files_wait:
                self.stop_files(self.on_wake)
            state["sent"] = True    # from here the PC may run a week of ours: the next firing asks it
            if state.get("threads_used") and not files:     # it was for this one run, and lies with it from now on
                self.threads_path.replace(folder / "cpu-threads.json")
            self.save(state)
        except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
            raise End(dj.EXIT_DEVICE, f"the PC did not take the week's folder ({dj.one_line(exc, 160)}): nothing ran there",
                      "no answer") from exc
        finally:
            if not state.get("sent") and (not files or read_json(self.state_path).get("id") == state["id"]):
                self.drop(state, facts)
        return self.close(state, release + datetime.timedelta(minutes=GRACE))

    @staticmethod
    def late(now, slots):
        """Whether this firing starts more than START_WITHIN after its slot (the host slept through it)."""
        now = now.astimezone()
        last = max(dj.next_firing([t], now) - datetime.timedelta(days=7) for t in slots)
        return now - last > datetime.timedelta(minutes=START_WITHIN)


def show(week):
    """--dry-run: what this firing would do, without a word to the PC."""
    left = read_json(week.state_path)
    if left:
        print(f"a week an earlier firing left, to be fetched first: {left['id']}")
    now, only = datetime.datetime.now(), getattr(week.args, "release_morning", False)
    here = week.morning(now)
    if here and (here.due or here.moved):
        said = [f"not measured yet: {cells}: {release_morning.names(new)}" for cells, new in here.due.items()]
        print("; ".join(said + [f"to be decided by another session: {d.name} ({d.why})" for d in here.moved])
              + (f"; no morning now: {here.why_not()}" if here.why_not() else ""))
    pending = week.runs_pending(week.day)
    runs = pending if not only else week.first_morning(here, pending) if here else []
    if here:
        runs = week.once_more(here, runs, week.day, (week.back_by(now) - now).total_seconds() / 60 - FETCH)
    for run in runs:
        rows, later = rows_sent(run)
        lacks = [r for r in rows if not all(files_of(r).values())]
        print(f"{run['tag'] or 'list'}: {count(len(rows), 'row')} of {run['cells']}" + (f", {len(later)} left to the weekday" if later else "")
              + (f"; not in windows/model-files.json: {len(lacks)}" if lacks else ""))
    if any(" threads=" in row for run in runs for row in windows_rows(ROOT / run["cells"])):
        print(cpu_threads(week.threads_path)[1])
    print("nothing pending this week" if not runs else f"slots: {', '.join(dj.slot_times(week.schedule, week.key)) or 'none'}")
    return dj.EXIT_OK


def firing(schedule, key, dev, args):
    """One firing of the machine's week -> the exit code; every one leaves a ledger line, a dry run none."""
    dj.NO_POST, dj.TRIAL = args.no_post, getattr(args, "trial", False)
    week = Week(schedule, key, dev, args)
    if args.dry_run:
        return show(week)
    dj.open_log(key, week.day)
    other = dj.device_lock(key)
    evening = getattr(args, "evening_send", False)
    if other and not evening and (left := read_json(week.state_path)).get("files"):
        if left.get("sent"):
            week.environment(host_facts(key))
            week.stop_files(left)
        end = time.monotonic() + week.files_wait
        other = dj.device_lock(key)
        while other and (seconds := end - time.monotonic()) > 0:
            time.sleep(min(1, seconds))
            other = dj.device_lock(key)
        week.files_wait = max(0, end - time.monotonic())
    if other:
        week.line(dj.EXIT_BUSY, f"another firing is at work on it (pid {other}): this one did nothing")
        return dj.EXIT_BUSY
    dj.log(f"=== {key} ({dev['display']}), " + ("by hand" if week.by_hand else "the evening before" if evening else "its weekly firing"))
    try:
        with dj.stoppable():
            return week.evening() if evening else week.run()
    except release_morning.Nothing as why:
        owed = dj.owed_posts(key)
        week.line(dj.EXIT_OK, str(why) + dj.owed_words(owed), verdict=dj.NOTHING)
        if owed:
            dj.post_owed(key, gate={} if args.no_post else dj.phone_gate_env(dev, args, after_release=True))
        return dj.EXIT_OK
    except End as why:
        if evening:             # no try of the week's: the slot looks at the files again
            week.line(why.code, why.words)
            return why.code
        owed = dj.owed_posts(key)
        why.words += dj.owed_words(owed)
        code = week.end(why)
        if owed:
            dj.post_owed(key, gate={} if args.no_post else dj.phone_gate_env(dev, args, after_release=True))
        return code
    except dj.Stopped:
        week.line(dj.EXIT_ABORTED, "this process was ended; a week that is on the PC goes on there by itself, and the next firing "
                  "fetches its records, the nightly one included")
        raise
    except Exception as exc:  # noqa: BLE001  the ledger says it, and the log how
        dj.log(f"{type(exc).__name__}: {exc}")
        import traceback
        dj.log(traceback.format_exc())
        return week.end(End(dj.EXIT_DEVICE, f"{type(exc).__name__}: {dj.one_line(exc, 200)}; {dj.LOG_DIR} has the log", "failed"))
    finally:
        if not evening:
            week.unbook(datetime.datetime.now())
        dj._unlock(f".job.lock.{key}")


def leftover(schedule, args):
    """The shared nightly firing closes unfinished weeks. A separate count can use the free hours."""
    for key, dev in (schedule.get("devices") or {}).items():
        if dev.get("platform") != "windows":
            continue
        week = Week(schedule, key, dev, args)
        week.rebuild = False    # this process is no sitting: a post may be at the same files
        left = read_json(week.state_path)
        if not left and (dj.NO_POST or not any(o["tries"] < dj.POST_TRIES for o in dj.owed_posts(key))):
            continue
        if dj.device_lock(key):
            continue
        left = read_json(week.state_path)
        if left.get("files") and left.get("release") and datetime.datetime.now() < datetime.datetime.fromisoformat(left["release"]):
            dj._unlock(f".job.lock.{key}")
            continue
        # A post can outlive the firing that held the device lock.
        post_lock = f".post.lock.{key}"
        if not dj.NO_POST and dj._try_lock(post_lock) is not None:
            dj._unlock(f".job.lock.{key}")
            continue
        try:
            dj.open_log(key, week.day)
            if left:
                dj.log(f"=== {key}: the nightly firing closes the week {left['id']}")
                week.close_left(left, datetime.datetime.now() + datetime.timedelta(minutes=2))
            else:
                dj.post_owed(key, gate=dj.phone_gate_env(dev, args, after_release=True))
        except End as why:
            week.line(why.code, why.words)
        except Exception as exc:  # noqa: BLE001  never the shared firing's end
            week.line(dj.EXIT_DEVICE, f"{type(exc).__name__}: {dj.one_line(exc, 200)}")
        finally:
            if not dj.NO_POST:
                dj._unlock(post_lock)
            dj._unlock(f".job.lock.{key}")
            dj.open_log("auto")

    # The clock can leave this count running. It yields to the next hold, even over a lost link.
    counts = schedule.get("devices", {}).get("winpc", {}).get("answers", {})
    auto = counts.get("auto") is True
    post = counts.get("post") is True and not dj.NO_POST
    if (auto or post) and not dj.TRIAL and not args.dry_run:
        command = [sys.executable, "-B", str(ROOT / "scripts/windows_count.py"),
                   "--schedule", str(pathlib.Path(args.schedule).absolute())]
        # A later edit to the schedule can turn a switch off for this call, never on.
        if not auto:
            command.append("--no-auto")
        if not post:
            command.append("--no-post")
        with (pathlib.Path(dj.LOG_DIR) / "windows-count.log").open("a") as log:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)

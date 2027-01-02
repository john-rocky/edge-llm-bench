#!/usr/bin/env python3
"""Cut a scheduled Mac week at its file operations. Run with --table FILE for two models."""
import builtins
from collections import Counter
from copy import deepcopy
import contextlib
import csv
import datetime
import fcntl
from functools import cache
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from unittest.mock import patch

import test_this_mac as fixture

import bench_common
import build_summary
import cell_gate
from history_page import history
from store import Folder
# history.py also imports these by their script names.
import asked
import render_dashboard
import render_leaderboard
import session_check
import this_mac
import week

DAY = 86400
KINDS = ("before", "after", "empty")
CUT = 99
ROOT = fixture.HERE.parents[1]
loader = importlib.machinery.SourceFileLoader("hard_stop_bench", str(ROOT / "bench"))
bench = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bench)


@cache
def checkout_json(path):
    return load_checkout_json(path)


load_checkout_json = bench_common._load_json


def warm_reports():
    # These tables are immutable checkout inputs. The Mac's reports still read this case's results.
    render_dashboard._left_out()
    asked.checked()
    asked.counted()
    checkout_json(bench_common.ARTIFACT_BYTES_JSON)
    checkout_json(bench_common.BANDWIDTH_JSON)


class Writes:
    """Watch the durable fixture tree. The transcript and the receiver are on another disk."""

    def __init__(self, tree, cut, record, *, results_only=False):
        self.tree, self.cut, self.record = str(tree) + os.sep, cut, record
        self.scope = self.tree + ("results" + os.sep if results_only else "")
        self.step, self.last, self.names, self.fds = 0, None, set(), {}
        self.open_file = builtins.open

    def path(self, path, fd=None):
        if isinstance(path, int):
            return self.fds.get(path)
        if fd is not None:
            # shutil.rmtree uses directory descriptors when supported.
            return None
        name = os.path.abspath(os.fsdecode(path))
        return name if name.startswith(self.scope) or (self.scope != self.tree and name == self.scope[:-1]) else None

    def stop(self, kind):
        lost = []
        if kind == "empty":
            for name in sorted(self.names):
                if os.path.isfile(name) and not os.path.islink(name):
                    with self.open_file(name, "wb"):
                        pass
                    lost.append(name[len(self.tree):])
        self.record.write(json.dumps({"lost": lost}) + "\n")
        self.record.flush()
        os._exit(CUT)

    def at(self, operation, name, call, *, writes=False, other=None):
        if name is None:
            return call()
        self.step += 1
        if self.cut is None:
            self.record.write(json.dumps([operation, name[len(self.tree):]]) + "\n")
        if self.cut == (self.step, "before"):
            self.stop("before")
        answer = call()
        if writes and self.last != name:
            self.last, self.names = name, {name}
        if operation in ("link", "rename"):
            if name in self.names:
                if operation == "rename":
                    self.names.discard(name)
                if other:
                    self.names.add(other)
            elif other in self.names:
                self.names.discard(other)
        elif operation == "remove":
            self.names.discard(name)
        if self.cut and self.cut[0] == self.step:
            self.stop(self.cut[1])
        return answer

    def open(self, original):
        def watched(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None,
                    closefd=True, opener=None):
            name = self.path(file) if any(c in mode for c in "wax+") else None
            if name is None:
                return original(file, mode, buffering, encoding, errors, newline, closefd, opener)
            binary = mode.replace("t", "").replace("b", "") + "b"
            call = lambda: original(file, binary, 0, closefd=closefd, opener=opener)
            create = "w" in mode or "x" in mode or not os.path.exists(name)
            raw = self.at("create", name, call, writes=True) if create else call()
            stream = Stream(self, raw, name, "append" if "a" in mode else "write")
            if buffering == 0:
                return stream
            buffer = io.BufferedRandom if "+" in mode else io.BufferedWriter
            stream = buffer(stream, buffering if buffering > 1 else io.DEFAULT_BUFFER_SIZE)
            return stream if "b" in mode else io.TextIOWrapper(stream, encoding, errors, newline, buffering == 1)
        return watched

    def os_open(self, original):
        def watched(path, flags, *args, **kwargs):
            name = self.path(path, kwargs.get("dir_fd"))
            call = lambda: original(path, flags, *args, **kwargs)
            if name and flags & (os.O_CREAT | os.O_TRUNC):
                fd = self.at("create", name, call, writes=True)
                self.fds[fd] = name
                return fd
            return call()
        return watched

    def os_close(self, original):
        def watched(fd):
            return self.at("close", self.fds.pop(fd, None), lambda: original(fd))
        return watched

    def entry(self, operation, original):
        def watched(path, *args, **kwargs):
            name = self.path(path, kwargs.get("dir_fd"))
            call = lambda: original(path, *args, **kwargs)
            other = self.path(args[0], kwargs.get("dst_dir_fd")) if operation in ("link", "rename", "symlink") else None
            if operation == "mkdir" and name and (os.path.lexists(name) or not os.path.isdir(os.path.dirname(name))):
                return call()  # mkdir that will raise changes nothing
            if operation == "link" and other and os.path.lexists(other):
                return call()
            if operation in ("remove", "rename") and name and not os.path.lexists(name):
                return call()
            return self.at(operation, other if operation == "symlink" else name, call, other=other)
        return watched

    def synced(self, original):
        def watched(fd, *args):
            answer = original(fd, *args)
            identity = os.fstat(fd)
            if any(os.path.exists(name) and os.path.samestat(identity, os.stat(name)) for name in self.names):
                self.last, self.names = None, set()
            return answer
        return watched

    def watch(self, stack):
        for module in (builtins, io):
            stack.enter_context(patch.object(module, "open", self.open(module.open)))
        stack.enter_context(patch.object(os, "open", self.os_open(os.open)))
        stack.enter_context(patch.object(os, "close", self.os_close(os.close)))
        stack.enter_context(patch.object(os, "fsync", self.synced(os.fsync)))
        for name, operation in (("mkdir", "mkdir"), ("unlink", "remove"), ("remove", "remove"),
                                ("rmdir", "remove"), ("rename", "rename"), ("replace", "rename"),
                                ("link", "link"), ("symlink", "symlink")):
            stack.enter_context(patch.object(os, name, self.entry(operation, getattr(os, name))))
        # Let the same removal calls expose their full paths.
        stack.enter_context(patch.object(shutil, "_use_fd_functions", False))


class Stream(io.RawIOBase):
    def __init__(self, writes, stream, name, operation):
        self.writes, self.stream, self.name, self.operation = writes, stream, name, operation

    def fileno(self):
        return self.stream.fileno()

    def readable(self):
        return self.stream.readable()

    def writable(self):
        return self.stream.writable()

    def seekable(self):
        return self.stream.seekable()

    def seek(self, offset, whence=0):
        return self.stream.seek(offset, whence)

    def tell(self):
        return self.stream.tell()

    def readinto(self, target):
        return self.stream.readinto(target)

    def write(self, data):
        return self.writes.at(self.operation, self.name, lambda: self.stream.write(data), writes=True)

    def truncate(self, *args):
        return self.writes.at("truncate", self.name, lambda: self.stream.truncate(*args), writes=True)

    def close(self):
        if not self.stream.closed:
            super().close()
            self.writes.at("close", self.name, self.stream.close)


ENDED = ("complete", "skipped", "failed")


class Rehearsal(fixture.CommandTest):
    """Use the existing models, settings and clock. The engine is the existing stand-in."""

    def prepare(self, models, *, quick=False):
        self.setUp()
        rows = fixture.CELLS.splitlines()
        self.quick = quick
        self.pause = lambda: None
        self.rows = rows[1:2] if quick else rows[1:4] if models == 1 else rows[1:]
        cells = self.rows if quick else [rows[0], *self.rows]
        self.cells.write_text("\n".join(cells) + "\n")
        if quick:
            self.plan_input = this_mac.read_list(self.cells)
            self.list_check = week.release.validate_file(self.cells)
            self.release_index = week.release.own_index()
        self.results = self.top / "results"
        # This is the receiving side of the tell command. It survives the Mac going off.
        self.remote = self.top.parent / (self.top.name + "-receiver")
        self.addCleanup(self.remote.unlink, missing_ok=True)
        self.write(tell="" if quick else self.tell, new_models=False, new_releases=False)
        self.start = datetime.datetime.now().replace(hour=1, minute=0, second=10, microsecond=0).timestamp()
        self.launches = self.top.parent / (self.top.name + "-launches")
        self.addCleanup(self.launches.unlink, missing_ok=True)
        self.external_open = builtins.open
        program = fixture.PROGRAM.replace("time.gmtime()", 'time.gmtime(float(os.environ["REHEARSAL_TIME"]))')
        program = program.replace('"systemName": "macOS",', '"systemName": "macOS", "systemVersion": "26.2 (25C56)",')
        # Give the next week a different speed so its comparison appears in the short text.
        program = program.replace('"decodeTokensPerSecond": speeds[i]',
                                  '"decodeTokensPerSecond": speeds[i] * float(os.environ["REHEARSAL_SPEED"])')
        self.engine = compile(program, "stand-in engine", "exec")

    def reset(self):
        """Start the next case with the same inputs and an empty week."""
        for folder in (self.results, self.top / "work", self.fake):
            if folder.exists():
                shutil.rmtree(folder)
        self.fake.mkdir()
        self.remote.unlink(missing_ok=True)
        self.launches.unlink(missing_ok=True)

    def launch(self, argv, **kwargs):
        """Use the real runner's caller. Replace the shell and engine with the tiny engine from the Mac tests."""
        cells = Path(argv[-1])
        env = {**kwargs["env"], "REHEARSAL_TIME": str(self.mac.now),
               "REHEARSAL_SPEED": "0.75" if self.mac.now >= self.start + 7 * DAY else "1"}
        _, runtime, ref, task, *options = cells.read_text().split()
        catalog = json.loads(Path(env["BENCH_EXTRA_CATALOG"]).read_text())
        model = next(entry["id"] for entry in catalog[runtime]
                     if entry["id"] == ref or "/".join(filter(None, (entry["hfRepoId"], entry["primaryFile"]))) == ref)
        if "anchor=1" not in options:
            self.pause()
            with self.external_open(self.launches, "a") as out:
                print(cells.read_text().strip(), file=out)
        # One expected failure gives tell a stable message. In week two it gives a number.
        if self.mac.now < self.start + 7 * DAY and runtime == "llama.cpp" and "Qwen3.5" in ref:
            return Finished()
        out = Path(env["BENCH_OUT_DIR"]) / (runtime + "_" + model.replace("/", "_") + "_" + task + ".jsonl")
        with patch.dict(os.environ, env), patch.object(sys, "argv",
                ["yardstick", "one-shot", "--runtime", runtime, "--model-id", model, "--task", task,
                 "--output", str(out), "--runs", next((x[5:] for x in options if x.startswith("runs=")), "4")]):
            exec(self.engine, {"__name__": "__main__"})
        self.mac.pass_time(20)
        return Finished()

    def run_command(self, argv, **kwargs):
        name = Path(argv[1]).name
        commands = {"build_summary.py": build_summary.main, "session_check.py": session_check.main,
                    "cell_gate.py": cell_gate.main, "bench": history.main}
        if str(self.top / "tell.sh") in argv:
            with self.external_open(self.remote, "a") as out:
                print(json.dumps(Path(argv[-1]).read_text()), file=out)
            return subprocess.CompletedProcess(argv, 0)
        if name not in commands:
            return self.real_run(argv, **kwargs)
        if self.quick and name in ("build_summary.py", "bench"):
            self.small_report(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="")
        out = io.StringIO() if kwargs.get("capture_output") or kwargs.get("stdout") == subprocess.PIPE else kwargs.get("stdout")
        with contextlib.redirect_stdout(out if out is not None else sys.stdout), contextlib.redirect_stderr(out if out is not None else sys.stderr):
            try:
                code = commands[name](argv[2:]) or 0
            except SystemExit as exc:
                code = exc.code
        return subprocess.CompletedProcess(argv, code, stdout=out.getvalue() if isinstance(out, io.StringIO) else None)

    def small_outputs(self, stack):
        """Stand in for the host, report checker and cache in the one-core test."""
        def stage(root, files):
            with this_mac.compare.staging(root) as folder:
                for file in files:
                    name = this_mac.run_mac_matrix.artifact_path(folder, file)
                    name.parent.mkdir(parents=True, exist_ok=True)
                    os.link(self.cells, name)

        for change in (patch.object(this_mac, "read_list", lambda *_: deepcopy(self.plan_input)),
                       patch.object(week.release, "validate_file", lambda _: self.list_check),
                       patch.object(week.release, "index_for", lambda _: self.release_index),
                       patch.object(this_mac.run_mac_matrix, "screen_campaign", lambda *_: None),
                       patch.object(this_mac.compare, "stage_models", stage),
                       patch.object(this_mac.Session, "gate", lambda *_: "OK")):
            stack.enter_context(change)

    def small_report(self, argv):
        """Keep the one-core test small. The two-model table uses the real reports."""
        results = self.results
        if argv[1].endswith("build_summary.py"):
            outputs = {"summary/device-runs.csv": "runtime\n"}
        elif argv[2] == "page":
            outputs = {"page/index.html": "<html><title>This Mac</title></html>\n"}
        else:
            outputs = {"page/digest.txt": "No changed cells.\n", "page/changes.json": json.dumps(
                {name: [] for name in ("cells", "not_counted", "open", "still", "moved", "other_files", "slower_again", "back", "back_alone", "failed_runs")})}
        for name, content in outputs.items():
            dest = results / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content)

    def run_night(self, day, cut, record, arguments, log, trace):
        code = 98
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            try:
                self.mac.now = self.start + day * DAY
                sha, checker, device = checkout_labels()
                writer = Writes(self.top, cut, trace, results_only=self.quick)
                self.real_run, popen = subprocess.run, subprocess.Popen
                with contextlib.ExitStack() as stack:
                    for change in (patch.object(week.Folder, "now", lambda _: self.mac.now),
                                   patch.object(week.cloud, "POLL_S", 0.02),
                                   patch.object(bench_common, "_load_json", lambda path: checkout_json(path)
                                                if str(path).startswith(str(ROOT) + os.sep) else load_checkout_json(path)),
                                   patch.object(render_leaderboard, "SUMMARY", self.top / "no-public-records"),
                                   patch.object(this_mac, "bench_commit", lambda *_: sha),
                                   patch.object(this_mac, "describe", lambda: {**device, "macos": "26.2"}),
                                   patch.object(week.session, "bench_age", lambda *_: ""),
                                   patch.object(os, "fsync", lambda _: None),
                                   patch.object(session_check, "checker_version", lambda: checker),
                                   patch.object(history, "Progress", lambda: contextlib.nullcontext(lambda *_: None)),
                                   patch.object(os, "execv", lambda exe, args: sys.exit(week.main(args[2:]))),
                                   patch.object(sys, "argv", [*week.schedule.command(self.file), *arguments]),
                                   patch.dict(os.environ, {this_mac.SCHEDULED: "1"}),
                                   patch.object(subprocess, "run", self.run_command),
                                   patch.object(subprocess, "Popen", lambda a, **kw: self.launch(a, **kw)
                                                if len(a) > 1 and str(a[1]).endswith("/bench_matrix_mac.sh") else popen(a, **kw))):
                        stack.enter_context(change)
                    if hasattr(fcntl, "F_FULLFSYNC"):
                        full_sync, control = fcntl.F_FULLFSYNC, fcntl.fcntl
                        stack.enter_context(patch.object(fcntl, "fcntl", lambda fd, op, *a:
                            0 if op == full_sync else control(fd, op, *a)))
                    if self.quick:
                        self.small_outputs(stack)
                    if cut or record:
                        writer.watch(stack)
                    code = week.main(sys.argv[2:]) if self.quick else bench.main()
            except SystemExit as exc:
                code = exc.code
            except BaseException:
                traceback.print_exc()
        return code or 0

    @contextlib.contextmanager
    def start_night(self, day, cut=None, record=False, arguments=()):
        with tempfile.TemporaryFile(mode="w+") as log, tempfile.TemporaryFile(mode="w+") as trace:
            pid = os.fork()
            if pid == 0:
                code = self.run_night(day, cut, record, arguments, log, trace)
                log.flush()
                trace.flush()
                os._exit(code or 0)
            try:
                yield pid, log, trace
            finally:
                with contextlib.suppress(ChildProcessError):
                    if not os.waitpid(pid, os.WNOHANG)[0]:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)

    def night(self, day, cut=None, record=False, arguments=()):
        if self.quick and cut is None:
            # Only the cuts need a child. Give each ordinary start a fresh stand-in clock.
            log, trace = io.StringIO(), io.StringIO()
            signals = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)}
            with patch.object(self, "mac", deepcopy(self.mac)):
                try:
                    code = self.run_night(day, cut, record, arguments, log, trace)
                finally:
                    for number, handler in signals.items():
                        signal.signal(number, handler)
            return code, log.getvalue(), [json.loads(line) for line in trace.getvalue().splitlines()]
        with self.start_night(day, cut, record, arguments) as child:
            return finish(child)

    @property
    def complete(self):
        """The code of a complete week. The full table has a row that never gives a number: the week says so and ends with 1."""
        return 0 if self.quick else 1

    def closed(self):
        ends = list(self.results.glob("state/*/end.json"))
        return bool(ends) and all(loaded(p) for p in ends) and all(
            loaded(p.with_name("end.json")) for p in self.results.glob("state/*/claim.json"))

    def finished_rows(self):
        return {row for path in self.results.glob("raw/*/SESSION.json") if (doc := loaded(path))
                for job in doc["jobs"] if job["state"] in ENDED for row in job["rows"]}

    def settlements(self):
        numbers, reasons, broken = Counter(), set(), []
        for path in self.results.glob("raw/*/SESSION.json"):
            doc = loaded(path)
            if not doc:
                broken.append("unreadable session")
                continue
            if not doc["ended"]:
                broken.append("open session")
            for job in doc["jobs"]:
                if job["state"] not in ENDED:
                    if job["captures"] or job["launches"]:
                        broken.append("unfinished model still has records")
                    continue
                captures = iter(job["captures"])
                for launch in job["launches"]:
                    if launch["state"] == "measured" or launch.get("gate", "").startswith("SHORT"):
                        name = next(captures)
                        capture = path.parent / name
                        if launch["state"] == "measured":
                            if capture.exists() and capture.stat().st_size and this_mac.whole(capture):
                                numbers[launch["row"]] += 1
                            else:
                                broken.append("damaged row counted")
                reasons.update(launch["row"] for launch in job["launches"] if launch.get("reason"))
        return numbers, reasons, broken

    def received(self):
        return [json.loads(line) for line in self.remote.read_text().splitlines()] if self.remote.exists() else []

    def count_launches(self):
        return Counter(self.launches.read_text().splitlines()) if self.launches.exists() else Counter()

    def trial(self, step, operation, path, kind):
        code, cut_log, trace = self.night(0, (step, kind))
        if code != CUT:
            raise AssertionError((step, operation, path, kind, code, cut_log[-3000:]))
        fast = self.count_launches()
        settled = self.finished_rows()
        received = Counter(self.received())
        receipts = {doc["text"] for path in self.results.glob("state/*/tell/*.sent.json") if loaded(path)
                    and (doc := loaded(path.with_name(path.name.removesuffix(".sent.json") + ".json")))}
        notes, logs, errors = [], [], []
        for day in (1, 2):
            code, log, _ = self.night(day)
            notes.append(night_words(code, log))
            logs.append(log)
            if code == self.complete and not has_traceback(log) and self.closed():
                break
        if code != self.complete or has_traceback("\n".join(logs)) or not self.closed():
            errors.append("week did not close cleanly")
        now = self.count_launches()
        if any(now[row] > fast[row] for row in settled):
            errors.append("ended model measured again")
        numbers, reasons, broken = self.settlements()
        errors.extend(dict.fromkeys(broken))
        if set(self.rows) - (set(numbers) | reasons) or any(n != 1 for n in numbers.values()):
            errors.append("rows missing or repeated")
        lost = trace[0]["lost"]
        if any(Counter(self.received())[text] > received[text] for text in receipts):
            errors.append("message sent twice")
        if not self.quick and not errors:
            text = self.results / "page/digest.txt"
            if not text.is_file() or "the launch wrote no record and gave no reason" not in text.read_text():
                errors.append("short text lost the row's final reason")
        following = ""
        # The full table checks the following week at every cut.
        if not self.quick or any(name.endswith(".jsonl") for name in lost):
            previous = set(self.results.glob("state/*/end.json"))
            code, log, _ = self.night(9)
            following = night_words(code, log)
            page = self.results / "page/index.html"
            if code != self.complete or has_traceback(log) or not self.closed() or not page.exists():
                errors.append("following week failed")
            if not set(self.results.glob("state/*/end.json")) - previous:
                errors.append("following week did not begin")
            after = loaded(self.results / "page/changes.json")
            digest = self.results / "page/digest.txt"
            if not after or not digest.exists() or not digest.stat().st_size:
                errors.append("following week has no comparison")
            elif not self.quick and not any(
                    change.get("before") and change.get("now")
                    for name in ("cells", "open", "still") for change in after.get(name, [])):
                errors.append("following week has no earlier numbers")
        important = [name for name in lost if re.search(r"/(?:claim|end|device-this-mac|SESSION|\d+|[^/]+\.sent)\.json$", name)]
        if important and not all(any(Path(name).name in line and ("set aside" in line or "damaged" in line)
                                     for line in "\n".join(logs).splitlines()) for name in important):
            errors.append("no damage line")
        nights = notes + [""] * (2 - len(notes))
        return (step, operation, stable(path), kind, ", ".join(map(stable, lost)), *nights, following,
                "stuck" if errors else "ok", "; ".join(errors))


def finish(child):
    pid, log, trace = child
    _, status = os.waitpid(pid, 0)
    log.seek(0)
    trace.seek(0)
    return os.waitstatus_to_exitcode(status), log.read(), [json.loads(line) for line in trace]


def wait_for(path):
    until = time.monotonic() + 120
    while not path.exists():
        if time.monotonic() > until:
            raise AssertionError(f"did not write {path.name}")
        time.sleep(0.01)


class Finished:
    stdin = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def wait(self, _=None):
        return 0


for name in dir(fixture.CommandTest):
    if name.startswith("test_"):
        setattr(Rehearsal, name, None)


def loaded(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def has_traceback(log):
    return "Traceback (most recent call last)" in log


def stable(path):
    path = re.sub(r"(?<=\.json)\.[0-9a-f]{32}\.part$", ".OWN.part", path)
    return re.sub(r"(\.[a-z0-9_]{8})(?=/|$)", ".TEMP", path)


def night_words(code, log):
    line = next((line for line in reversed(log.splitlines()) if line.startswith("cloud-week:")), "")
    if has_traceback(log):
        last = log.strip().splitlines()[-1]
        return f"{code} traceback {last}"
    return f"{code} {line.split(';', 1)[0].removeprefix('cloud-week: ')}"


@cache
def checkout_labels():
    return this_mac.bench_commit(), session_check.checker_version(), this_mac.describe()


def one(models, *, quick=False):
    checkout_labels()
    test = Rehearsal()
    test.prepare(models, quick=quick)
    return test


def steps(models, *, quick=False):
    if not quick:
        warm_reports()
    with contextlib.ExitStack() as stack:
        test = one(models, quick=quick)
        stack.callback(test.doCleanups)
        code, log, trace = test.night(0, record=True)
        if code != test.complete or has_traceback(log) or not test.closed():
            raise AssertionError(log[-6000:])
        return trace


def trials(models, trace, worker=0, workers=1, *, quick=False):
    test = one(models, quick=quick)
    try:
        for step, (operation, path) in enumerate(trace, 1):
            for k, kind in enumerate(KINDS):
                if (step * len(KINDS) + k) % workers != worker:
                    continue
                test.reset()
                yield test.trial(step, operation, path, kind)
    finally:
        test.doCleanups()


class HardStopTest(unittest.TestCase):
    def test_every_step_of_one_model(self):
        for row in trials(1, steps(1, quick=True), quick=True):
            with self.subTest(step=row[:4]):
                self.assertEqual(row[-2], "ok", row)

    def test_state_bytes_are_flushed_before_the_name_appears(self):
        with tempfile.TemporaryDirectory() as root:
            name = Path(root) / "claim.json"
            original = os.fsync

            def check(fd):
                self.assertFalse(name.exists())
                part, = name.parent.glob("claim.json.*.part")
                self.assertEqual(part.read_bytes(), b'{"ok": true}\n')
                original(fd)

            with patch.object(os, "fsync", side_effect=check) as synced:
                self.assertTrue(Folder(root).create(name.name, b'{"ok": true}\n'))
            synced.assert_called_once()
            self.assertEqual(name.read_bytes(), b'{"ok": true}\n')

    def test_a_lease_with_an_unfinished_file_still_expires(self):
        with tempfile.TemporaryDirectory() as root:
            store = Folder(root)
            now = store.now()
            first = week.cloud.Lease(store, "0001", "first")
            self.assertTrue(first.take())
            path = Path(root) / first.folder
            (path / "00002.json.999.part").touch()
            self.assertEqual(len(store.list(first.folder)), 1)
            with patch.object(store, "now", lambda: now + week.cloud.LEASE_S + 1):
                self.assertTrue(week.cloud.Lease(store, "0001", "next").take())
            self.assertTrue((path / "00002.json").is_file())

    def test_an_empty_lease_is_held_for_fifteen_minutes(self):
        with tempfile.TemporaryDirectory() as root:
            log = []
            store = Folder(root, log.append)
            first = week.cloud.Lease(store, "0001", "first")
            self.assertTrue(first.take())
            path = Path(root) / first.folder / "00001.json"
            path.write_bytes(b"")
            last_write = path.stat().st_mtime
            second = week.cloud.Lease(store, "0001", "second")
            with patch.object(store, "now", lambda: last_write + week.cloud.LEASE_S - 1):
                self.assertFalse(second.take())
                self.assertEqual(log, [])
            with patch.object(store, "now", lambda: last_write + week.cloud.LEASE_S + 1):
                self.assertTrue(second.take())
                self.assertFalse(week.cloud.Lease(store, "0001", "third").take())
            self.assertEqual(len(log), 1)
            self.assertTrue(path.with_suffix(".json.damaged").is_file())

    def test_an_empty_claim_is_closed_and_the_sessions_stay(self):
        mac = one(1, quick=True)
        self.addCleanup(mac.doCleanups)
        self.assertEqual(mac.night(0)[0], 0)
        claim, = mac.results.glob("state/*/claim.json")
        end = claim.with_name("end.json")
        end.rename(end.with_suffix(".json.old"))
        claim.write_bytes(b"")
        old, = mac.results.glob("raw/*/SESSION.json")
        session = old.read_bytes()
        code, log, _ = mac.night(1)
        self.assertEqual(code, 0, log)
        self.assertIn("run 0002", log)
        self.assertIn("claim.json: unreadable document, set aside", log)
        self.assertTrue(claim.with_suffix(".json.damaged").is_file())
        self.assertEqual(loaded(end)["reason"], "the run's claim was unreadable")
        self.assertEqual(old.read_bytes(), session)
        self.assertTrue(mac.closed())

    def test_a_damaged_session_does_not_break_the_next_week(self):
        mac = one(1, quick=True)
        self.addCleanup(mac.doCleanups)
        self.assertEqual(mac.night(0)[0], 0)
        session, = mac.results.glob("raw/*/SESSION.json")
        session.write_bytes(b"")
        code, log, _ = mac.night(9)
        self.assertEqual(code, 0, log)
        self.assertIn("SESSION.json: unreadable session, set aside", log)
        self.assertTrue(session.with_suffix(".json.damaged").is_file())
        self.assertEqual(list(session.parent.glob("*.jsonl")), [])
        self.assertTrue((mac.results / "page/index.html").is_file())

    def test_damaged_device_and_end_notes_are_written_again(self):
        mac = one(1, quick=True)
        self.addCleanup(mac.doCleanups)
        self.assertEqual(mac.night(0)[0], 0)
        notes = [mac.results / "state/0001" / name for name in ("device-this-mac.json", "end.json")]
        for note in notes:
            note.write_bytes(b"")
        code, log, _ = mac.night(1)
        self.assertEqual(code, 0, log)
        self.assertEqual(mac.launches.read_text().splitlines(), mac.rows)
        for note in notes:
            self.assertIn(f"{note.name}: unreadable document, set aside", log)
            self.assertTrue(loaded(note))

    def test_a_cut_model_restarts_with_all_its_rows(self):
        mac = one(1)
        self.addCleanup(mac.doCleanups)
        warm_reports()
        writes = [step for step, (op, path) in enumerate(steps(1), 1) if op == "write" and path.endswith("/row.cells")]
        self.assertEqual(len(writes), 4)  # the fourth: the row without a number is launched once more at the end of the night
        code, logs, _ = mac.night(0, (writes[2], "after"))
        self.assertEqual(code, CUT, logs)
        code, logs, _ = mac.night(1)
        self.assertEqual(code, mac.complete, logs)
        self.assertEqual(mac.count_launches()[mac.rows[0]], 2)
        self.assertEqual(mac.settlements()[0][mac.rows[0]], 1)
        self.assertIn("the launch wrote no record and gave no reason", (mac.results / "page/digest.txt").read_text())

    def test_stop_while_the_mac_is_measuring(self):
        mac = one(1, quick=True)
        self.addCleanup(mac.doCleanups)
        measuring, go = mac.top / "measuring", mac.top / "go"

        def pause():
            measuring.touch()
            wait_for(go)

        mac.pause = pause
        with mac.start_night(0) as runner:
            wait_for(measuring)
            with mac.start_night(0, arguments=("--stop",)) as stopper:
                wait_for(mac.results / "state/0001/stop.json")
                go.touch()
                code, log, _ = finish(runner)
                self.assertEqual(code, 0, log)
                self.assertIn("run 0001: stopped", log)
                code, log, _ = finish(stopper)
                self.assertEqual(code, 0, log)
                self.assertIn("run 0001: stopped", log)
        self.assertTrue(loaded(mac.results / "state/0001/end.json")["stopped"])

    def test_a_damaged_receipt_allows_one_more_send(self):
        with tempfile.TemporaryDirectory() as root:
            top = Path(root)
            logs, texts = [], []
            store = Folder(root, logs.append)
            message = top / "message.txt"
            message.write_text("a row gave no number\n")
            settings = {"tell": "receiver", "results": root}

            def receive(_settings, _key, path, _file):
                texts.append(Path(path).read_text())
                return ""

            with patch.object(week, "call", receive):
                self.assertTrue(week.tell(settings, logs.append, store, "0001", "this-mac", message))
                receipt, = top.glob("state/*/tell/*.sent.json")
                receipt.write_bytes(b"")
                later = store.now() + 2 * week.CALL_S + 1
                with patch.object(store, "now", lambda: later):
                    self.assertTrue(week.tell_again(settings, logs.append, store, {"0001": {}}))
                    self.assertTrue(week.tell_again(settings, logs.append, store, {"0001": {}}))
            self.assertTrue(any("sent.json: unreadable document, set aside" in line for line in logs))
            self.assertEqual(texts, [message.read_text()] * 2)



def table(file):
    from concurrent.futures import ThreadPoolExecutor

    def worker(n):
        rows = []
        with subprocess.Popen([sys.executable, __file__, "--worker", str(n)], stdout=subprocess.PIPE, text=True) as child:
            for line in child.stdout:
                rows.append(json.loads(line))
                if len(rows) % 20 == 0:
                    print(f"worker {n + 1}: {len(rows)} cuts", file=sys.stderr, flush=True)
        if child.returncode:
            raise RuntimeError(f"worker {n + 1} ended with code {child.returncode}")
        return rows

    with ThreadPoolExecutor(max_workers=12) as pool:
        rows = sorted(row for group in pool.map(worker, range(12)) for row in group)
    with open(file, "w", newline="") as out:
        report = csv.writer(out, delimiter="\t", lineterminator="\n")
        report.writerow(("step", "operation", "file", "cut", "lost", "next night", "second night", "next week", "status", "findings"))
        report.writerows(rows)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        for row in trials(2, steps(2), int(sys.argv[2]), 12):
            print(json.dumps(row), flush=True)
    elif sys.argv[1:2] == ["--table"]:
        table(sys.argv[2])
    else:
        unittest.main()

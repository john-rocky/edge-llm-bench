#!/usr/bin/env python3
"""line_keeper — a dashboard sitting's place in its phone's waiting line (queue_cli.py), kept at the bench rank.

  python3 scripts/line_keeper.py <queue_cli.py> <hold> <script> <minutes> <until> --job PID [--poll S] [--report S]

dashboard_job.py (line_join, docs/dashboard-recurring-job-v1.md §13) starts it for a phone's own firing, with env
QUIET_CLASS=bench unless the job carries a QUIET_LANE of its own. queue_cli.py ranks a waiting entry by its keeper's
process, the owner pid its `wait` is given, read from that process's start environment; this process is that owner,
so the entry waits at the bench rank of the machine's priority table, and the job's own processes keep the environment
they were started with.

It only waits. The hold has one owner from its first byte to its release, the job (--job, this process's parent):
when the entry's turn comes this process creates the hold in the job's name, writes the job record into it
(phone_line.job_record), says so and ends. No keeper runs during a sitting, so none can be lost under one.

In order:
- joins: one change of the line, under its lock: an entry of the same script whose keeper waits (phone_line.
  keeper_waits) belongs to another run of this job on the phone, and this one stops (`LIVE`, exit 6, that entry
  untouched); any other entry of the same script is stale (a keeper killed hard) and leaves; this one's own entry goes to the end;
- queue_cli.wait(<hold>, <script>, <own pid>): the line's own rule (the rank, then arrival, `front` moves, a dead
  keeper's hold) decides when it is this entry's turn. The hold is never created at or after `until` (epoch seconds:
  the latest start the job can use), whatever the time was when the wait began;
- prints `HOLD <json>` once the hold names the job, exit 0. From that line on the hold is the job's to give back;
- prints `AHEAD <json>` every --report seconds while it waits (the holder and the waiting entries served before it),
  and `TIMEOUT <json>`, exit 3, when `until` comes before its turn;
- exit 4 when the job is gone or closes this process's stdin, 5 on TERM / INT / HUP.
On every way out its own entry leaves the line (the one that names this pid, never another keeper's), and on every way
out but HOLD a hold it created goes back. A signal that comes while the hold is being created or handed over is acted
on when that is done, so none of it is left half made. A keeper killed with SIGKILL leaves an entry with no keeper
waiting: it blocks no one (queue_cli.py) and goes at the next join; a hold it had created names the job, which gives it
back (line_join).
"""
import contextlib
import importlib.util
import json
import os
import signal
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phone_line  # noqa: E402

SUPERVISOR = "edge-llm-bench dashboard"


class Stop(Exception):
    """A way out while waiting: the job gone (code 4) or a signal (code 5)."""

    def __init__(self, code, why):
        super().__init__(why)
        self.code = code


class Guard:
    """The signals as exceptions in the main thread: at once, or, inside whole(), when that block is over."""

    def __init__(self):
        self.stop, self.depth = None, 0
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, self._on)

    def _on(self, signum, _frame):
        self.stop = self.stop or Stop(5, f"signal {signum}")
        if not self.depth:
            raise self.stop

    @contextlib.contextmanager
    def whole(self):
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1
            if not self.depth and self.stop is not None:
                raise self.stop

    def ignore(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)


def load_queue_cli(path):
    spec = importlib.util.spec_from_file_location("queue_cli", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Line:
    """This keeper's entry in the line of `hold`: `script`'s, with this pid as its waiter and its owner."""

    def __init__(self, qc, hold, script):
        self.qc, self.hold, self.script, self.me = qc, hold, script, os.getpid()

    def _of_script(self, e):
        return isinstance(e, dict) and e.get("script") == self.script

    def join(self, minutes):
        """Put this keeper's entry at the end of the line -> False when another keeper of `script` waits there."""
        with self.qc.locked(self.hold):
            q = self.qc.load(self.hold)
            try:
                written = os.stat(self.qc.qpath(self.hold)).st_mtime
            except OSError:
                written = None
            if any(self._of_script(e) and phone_line.keeper_waits(e, self.hold, written) for e in q):
                return False
            q = [e for e in q if not self._of_script(e)]
            q.append({"script": self.script, "supervisor": SUPERVISOR, "minutes": minutes,
                      "enqueued": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "waiter": self.me, "ranked": self.me, "owner": self.me})
            self.qc.save(self.hold, q)
        return True

    def leave(self):
        """Take this keeper's entry out of the line: the one that names this pid (a later keeper of the same script may
        have an entry there by now)."""
        with self.qc.locked(self.hold):
            q = self.qc.load(self.hold)
            keep = [e for e in q if not (self._of_script(e) and self.me in (e.get("owner"), e.get("waiter")))]
            if len(keep) != len(q):
                self.qc.save(self.hold, keep)

    def ahead(self):
        """{holder, ahead, order} as the line serves this entry now: the holder (script, pid, started,
        expected_release), the waiting entries served before it, and how the line orders them. Read only: queue_cli.wait
        clears the entry's mark when its time is up, so the entry is read as waiting whatever the file says."""
        q = [dict(e, waiter=self.me, ranked=self.me, owner=self.me) if self._of_script(e) else e
             for e in self.qc.load(self.hold)]
        h = self.qc.holder(self.hold)
        s = self.qc.stale(h)
        served, how, info = self.qc.order(q, h if not (s and s[0]) else None)
        mine = next((i for i, e in enumerate(served) if self._of_script(e)), len(served))
        out = {"order": how, "ahead": [
            {"script": e.get("script"), "supervisor": e.get("supervisor"), "minutes": e.get("minutes"),
             "enqueued": e.get("enqueued"), "rank": (info.get(e.get("script")) or [None])[0]}
            for e in served[:mine]]}
        if isinstance(h, dict):
            out["holder"] = {k: h.get(k) for k in ("script", "pid", "started", "expected_release")
                             if h.get(k) is not None}
            if s:
                out["holder"]["stale"] = s[1]
        return out


def main(argv):
    if len(argv) < 6 or "--job" not in argv:
        raise SystemExit(__doc__)
    qcli, hold, script = argv[1], os.path.abspath(argv[2]), argv[3]
    minutes, until = int(float(argv[4])), float(argv[5])

    def option(name, default):
        return type(default)(argv[argv.index(name) + 1]) if name in argv else default
    job, poll, report = option("--job", 0), option("--poll", 2.0), option("--report", 300.0)
    qc = load_queue_cli(qcli)
    qc.device_hold.HOLD = hold
    guard, line = Guard(), Line(qc, hold, script)
    out, lock = sys.stdout, threading.Lock()   # the job reads this keeper's words here
    state = {"eof": False, "waiting": True, "taken": False, "said": False}

    def say(word, payload):
        with lock:
            out.write(f"{word} {json.dumps(payload, sort_keys=True)}\n")
            out.flush()

    def read_stdin():
        # the descriptor itself, not sys.stdin: a thread blocked in the buffered reader aborts the interpreter's end
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        state["eof"] = True
    threading.Thread(target=read_stdin, daemon=True).start()

    def job_gone():
        return state["eof"] or os.getppid() != job

    def watch():
        """While waiting: the job gone = the wait in the main thread interrupted; every `report` s, the line ahead."""
        last = time.time()
        while state["waiting"] and guard.stop is None:
            if job_gone():
                guard.stop = Stop(4, "the job is gone or closed the keeper's input while it waited")
                os.kill(os.getpid(), signal.SIGINT)
                return
            if time.time() - last >= report:
                last = time.time()
                try:
                    say("AHEAD", line.ahead())
                except Exception as e:  # noqa: BLE001 — a report never stops the wait
                    say("AHEAD", {"unreadable": f"{type(e).__name__}: {e}"})
            time.sleep(0.5)

    real_acquire = qc.device_hold.acquire

    def acquire(name, force=False, pid=None, device=None):
        """device_hold.acquire as queue_cli.wait calls it at this entry's turn, with the job as the owner; refused (the
        wait goes on and finds its time up) from `until` on, or when the job is gone."""
        with guard.whole():
            if time.time() >= until or job_gone():
                raise SystemExit("past the latest start, or the job is gone")
            real_acquire(name, pid=job)
            state["taken"] = True
            record = phone_line.job_record(job)
            if record:
                phone_line.update_hold(hold, job, {"job": record})
        return hold
    qc.device_hold.acquire = acquire

    code = 1
    try:
        with guard.whole():
            joined = line.join(minutes)
        if not joined:
            say("LIVE", {"script": script})
            return 6
        threading.Thread(target=watch, daemon=True).start()
        with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet):
            # the wait's own stdout lines go nowhere, its stderr to the job log
            rc = qc.wait(hold, script, str(os.getpid()), max(until - time.time(), 0.0), poll)
        state["waiting"] = False
        if rc == 3:
            say("TIMEOUT", line.ahead())
            return 3
        if rc != 0 or not phone_line.names_pid(hold, job):
            say("LOST", {"rc": rc})
            return 1
        with guard.whole():
            if job_gone():
                raise Stop(4, "the job is gone at its turn")
            say("HOLD", {"path": hold})
            state["said"] = True
        return 0
    except Stop as e:
        code = 0 if state["said"] else e.code
        print(f"line_keeper: {e}", file=sys.stderr)
        return code
    finally:
        state["waiting"] = False
        guard.ignore()
        if state["taken"] and not state["said"]:
            with contextlib.redirect_stdout(sys.stderr):   # what device_hold prints: to the job log, not to the pipe
                try:
                    qc.device_hold.release(pid=job)
                except Exception as e:  # noqa: BLE001
                    print(f"line_keeper: release failed: {type(e).__name__}: {e}", file=sys.stderr)
        try:
            line.leave()
        except Exception as e:  # noqa: BLE001
            print(f"line_keeper: leaving the line failed ({code}): {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

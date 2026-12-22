#!/usr/bin/env python3
"""phone_line — the facts about a phone's hold and its waiting line that more than one process of a sitting reads.

A phone is shared through two files beside each other (docs/dashboard-recurring-job-v1.md §12, §13): the hold, one JSON
object that names the pid that has the phone, and the line, `<hold>.queue`, the keepers that wait for it. The dashboard
job (scripts/dashboard_job.py) owns the hold of its sitting from the first byte to the release; its line keeper
(scripts/line_keeper.py) only waits in the line and creates the hold in the job's name. Both answer the same questions
here, so each question has one answer:

- keeper_waits(): is a line entry's keeper alive and waiting;
- names_pid(): does a hold name this pid;
- update_hold(): write keys into a hold, only while it names this pid, in the file that was read (never a new file: a
  hold another lane has taken meanwhile is not touched);
- job_record(): the `job` record a hold carries, from which the lanes' hold tool (device_hold.dead_hold) tells whether
  anything of a sitting that died still runs;
- Run: a command that uses the phone, in a session of its own, which starts only once its process group is in the hold
  and of which nothing is left when the run is over.
"""
import json
import os
import signal
import subprocess
import time

KEEPER_NAME = "line_keeper.py"


# ---------------------------------------------------------------- processes

def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (ValueError, TypeError, OSError):
        return False
    return True


def same_pid(a, b):
    try:
        return int(a) == int(b)
    except (TypeError, ValueError):
        return False


def _ps(*args):
    try:
        # another process's arguments need not be valid UTF-8
        p = subprocess.run(["ps", *args], capture_output=True, text=True, errors="replace", timeout=30,
                           env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout if p.returncode == 0 else ""


def _started(words):
    """The epoch second of ps's lstart (its five words), None when they are not one."""
    try:
        return time.mktime(time.strptime(" ".join(words), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def pid_facts(pid):
    """(start time in epoch seconds, command line) of the live process `pid`, from ps; None for what ps cannot
    say."""
    words = _ps("-o", "lstart=,command=", "-p", str(pid)).split(None, 5)
    started = _started(words[:5]) if len(words) >= 5 else None
    return started, (words[5].strip() if started is not None and len(words) > 5 else None)


def session_pids(leader):
    """{pid: process group} of what still runs of the session `leader` started (its own process group, and every group
    a child of it opened: a nested `timeout` opens one), zombies left out."""
    out = {}
    for ln in _ps("-A", "-o", "pid=,pgid=,stat=").splitlines():
        f = ln.split()
        if len(f) < 3 or f[2].startswith("Z") or not f[0].isdigit() or not f[1].isdigit():
            continue
        pid, group = int(f[0]), int(f[1])
        if group != leader:
            try:
                if os.getsid(pid) != leader:
                    continue
            except OSError:
                continue
        out[pid] = group
    return out


# ---------------------------------------------------------------- the line

def waits_here(command, hold, entry, owner, waiter=None):
    """Whether a process's command line is the keeper of this line entry: the `queue_cli.py wait <hold> <script>
    <owner pid>` (the hold's file name, the entry's script and its owner pid all in it), or a dashboard own firing's
    `line_keeper.py <queue_cli.py> <hold> <script> ...` (§13), which waits in-process and is its own owner. A command
    ps cannot read is no keeper known to wait (a reused pid must not stop the phone for good)."""
    if not command:
        return False
    words = command.split()
    script = entry.get("script")
    if not isinstance(script, str) or not script:
        return False
    for n, w in enumerate(words):
        name = os.path.basename(w)
        if name == "queue_cli.py":
            rest = words[n + 1:]
            return (rest[:1] == ["wait"] and any(os.path.basename(x) == os.path.basename(hold) for x in rest[1:2])
                    and script in " ".join(rest[2:]) and (owner is None or str(owner) in rest[2:]))
        if name == KEEPER_NAME:
            rest = words[n + 1:]
            return (any(os.path.basename(x) == os.path.basename(hold) for x in rest[1:2])
                    and script in " ".join(rest[2:]) and (owner is None or same_pid(owner, waiter)))
    return False


def entry_pid(v):
    """A pid field of a line entry as an int, None when it is not one."""
    if isinstance(v, str) and v.isdigit():
        v = int(v)
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def keeper_waits(entry, hold, written=None):
    """The pid of the keeper that waits for this line entry, or None. Not a keeper: no waiter, a waiter or an owner that
    is gone, a waiter pid that started after the line's last write (`written`), or one whose command line is not this
    entry's keeper (waits_here): a reused pid."""
    if not isinstance(entry, dict):
        return None
    waiter, owner = entry_pid(entry.get("waiter")), entry_pid(entry.get("owner"))
    if waiter is None or not pid_alive(waiter) or (owner is not None and not pid_alive(owner)):
        return None
    started, command = pid_facts(waiter)
    if written is not None and started is not None and started > written + 1:
        return None
    return waiter if waits_here(command, hold, entry, owner, waiter=waiter) else None


# ---------------------------------------------------------------- the hold

def read_hold(path):
    """None = no hold; {} = a hold no pid can be read from (an unowned legacy hold); dict = an owned hold (the sibling
    lanes' device_hold.py format: {pid, script, device, started, job})."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read().strip()
        data = json.loads(text) if text else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def names_pid(path, pid):
    """Whether the hold at `path` names `pid`."""
    return same_pid((read_hold(path) or {}).get("pid"), pid)


def update_hold(path, pid, fields, drop=()):
    """Write `fields` into the hold at `path` while it names `pid` -> True when written. Its own keys stay first and in
    their order (those in `drop` leave unless `fields` has them), on one line as hold_cli.py writes it; a hold that is
    gone, is not a JSON object or names another pid is left as it is.

    The write goes into the very file that was read, in one write (padded with spaces to the old length): between the
    read and the write the hold may have been removed and taken by another lane, whose hold is another file at the same
    path. Replacing the path (a temp file and os.replace) would put this sitting's hold back over theirs."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        old = os.pread(fd, 1 << 20, 0)
        try:
            cur = json.loads(old.decode("utf-8", "replace").strip() or "null")
        except ValueError:
            return False
        if not isinstance(cur, dict) or not same_pid(cur.get("pid"), pid):
            return False
        new = {k: v for k, v in cur.items() if k not in drop}
        new.update(fields)
        data = json.dumps(new).encode().ljust(len(old))
        if os.pwrite(fd, data, 0) != len(data):
            return False
        # still the file at the path, and still ours: a write into a hold that was taken away is no hold
        try:
            here, there = os.fstat(fd), os.stat(path)
        except OSError:
            return False
        return (here.st_dev, here.st_ino) == (there.st_dev, there.st_ino)
    except OSError:
        return False
    finally:
        os.close(fd)


def remove_own(path, pid):
    """Remove the hold at `path` while it names `pid` (what `hold_cli.py release` does, for when that tool cannot be
    run) -> True when no hold of `pid` is left there."""
    if names_pid(path, pid):
        try:
            os.remove(path)
        except OSError:
            pass
    return not names_pid(path, pid)


def job_record(pid, groups=()):
    """The `job` record of a hold that names the job `pid`: device_hold.dead_hold takes the hold of a dead owner for the
    next keeper only when no recorded ancestor lives and no orphan is left in the recorded process groups. The job is its
    own only "ancestor" (with its start time: a reused pid is another process), and the groups are its own and those of
    the runs it has started on the phone. None when ps cannot be read: the hold then stays until a person looks."""
    started, _ = pid_facts(pid)
    if started is None:
        return None
    try:
        own = os.getpgid(int(pid))
    except (OSError, ValueError):
        return None
    return {"groups": sorted({own} | {int(g) for g in groups}), "ancestors": [[int(pid), int(started)]]}


# ---------------------------------------------------------------- a run on the phone

class Run:
    """A command that uses the phone. It starts in a session of its own, held at a gate: a shell that reads one line
    before it becomes the command. The caller writes the run's process group into the hold, then go(): a job that dies
    before that leaves a gate that reads the end of its input and exits, so no command ever runs on a phone whose hold
    does not say so. Its groups are read from the process table (groups()), and stop() ends all of it. (adb's own server,
    when a command of it is the first to need one, opens a session of its own and is not of the run.)"""

    GATE = 'read -r go || exit 125; exec "$@" </dev/null'

    def __init__(self, cmd, **popen):
        self.p = subprocess.Popen(["/bin/sh", "-c", self.GATE, "sh", *cmd], stdin=subprocess.PIPE,
                                  start_new_session=True, **popen)
        self.leader = self.p.pid

    def go(self):
        try:
            os.write(self.p.stdin.fileno(), b"go\n")
        except OSError:
            pass    # the gate is gone: wait() says how it ended
        self.close_gate()

    def close_gate(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass

    def groups(self):
        """The process groups of what runs of it now, its own first group always among them."""
        return {self.leader} | set(session_pids(self.leader).values())

    def left(self):
        """The pids of it that still run."""
        self.p.poll()   # reaped, or it stays in the table
        return sorted(session_pids(self.leader))

    def stop(self, grace=10.0, wait=30.0):
        """End what still runs of it: TERM, KILL after `grace` seconds, and wait up to `wait` more -> the pids that
        still run (none, but for a process the kernel cannot end)."""
        self.close_gate()
        for sig, seconds in ((signal.SIGTERM, grace), (signal.SIGKILL, wait)):
            end, sent = time.monotonic() + seconds, set()
            while True:
                self.p.poll()   # reaped, or it stays in the table
                left = session_pids(self.leader)
                if not left:
                    return []
                if time.monotonic() >= end:
                    break
                for group in sorted(set(left.values()) - (sent if sig == signal.SIGTERM else set())):
                    sent.add(group)   # TERM once per group, a group opened meanwhile included; KILL until it is over
                    try:
                        os.killpg(group, sig)
                    except OSError:
                        pass
                time.sleep(0.1)
        return sorted(left)

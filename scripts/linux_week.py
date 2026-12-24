#!/usr/bin/env python3
"""linux_week — the Linux CPU column measures its week: one firing, from the host's queue to the commit.

  ./bench dashboard-job auto --only linux-cpu    # its firing, at its weekday slots of ops/dashboard-v1/schedule.json
  ./bench dashboard-job linux-cpu --dry-run      # what a firing would do; nothing is sent, entered or written
  python3 scripts/linux_week.py --rehearse       # the whole way with the smallest model, not alone on the host: no result

A firing sends this checkout's commit to the host, enters two rows into the host's queue (the fetch of the model files,
then the measurement, alone on the machine: scripts/run_linux_week.py), waits, brings the folder home, checks every
file against the folder's own manifest, judges it and hands it to scripts/dashboard_post.py like any other sitting.
The host works without this machine: a firing that dies leaves logs/dashboard-job/linux-week.json, and the next one goes
on from there.

The device entry of ops/dashboard-v1/schedule.json holds the column: the CPU model it stands for (identifier), the list, the
limits. Two private keys of ops/local-paths.json name the machine:
  linux_host    the ssh name of the host. Neither it nor its address reaches a record.
  linux_queue   the command that speaks to the host's queue:
                  <cmd> enter NAME --minutes N --memory GIB --disk GIB [--alone] [--after NAME] -- COMMAND
                  <cmd> state NAME       prints waiting, running, done, failed or gone
                  <cmd> withdraw NAME    exit 0 when the row no longer waits and never ran

Every firing leaves one line in logs/dashboard-job/ledger.tsv (device linux-cpu). A failure is tried again at the next
slot, at most twice for the same cause; then the line says what a person has to do. Exit codes are dashboard_job.py's.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time

import dashboard_job as job

ROOT = Path(job.ROOT)
KEY = "linux-cpu"
SCHEDULE = ROOT / "ops/dashboard-v1/schedule.json"
HOST_FOLDER = "bench-linux"         # in the account's home on the host
KIT = ("android", "devices", "environment.lock.json", "matrices", "models", "ops", "prompts", "scripts")
MANIFEST, SCHEMA = "MANIFEST.json", "linux-week.v1"
SPEEDS = {"promptTokensPerSecond": "prefill", "decodeTokensPerSecond": "decode"}
TRIES = 3                           # firings that may fail for one cause before a person has to look
POLL_S = 300                        # this machine times other devices meanwhile: few looks, each a file read
LAST_LAUNCH = 10                    # minutes: longer than the longest launch of the list


class Failed(Exception):
    """A firing that ends without a result: the cause (counted over firings), the exit code, the words."""

    def __init__(self, cause, code, words, keep=False):
        super().__init__(words)
        self.cause, self.code, self.keep = cause, code, keep   # keep: the next firing goes on with the same rows


def now():
    return datetime.datetime.now().astimezone()


def monday(day):
    return (day.date() - datetime.timedelta(days=day.weekday())).isoformat()


# ---------------------------------------------------------------- the host and its queue
class Host:
    def __init__(self, name):
        self.name = name

    def argv(self, command):
        return [*shlex.split(os.environ.get("BENCH_LINUX_SSH", "ssh")), "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", self.name, command]

    def run(self, command, stdin=subprocess.DEVNULL, timeout=600):
        done = subprocess.run(self.argv(command), stdin=stdin, capture_output=True, timeout=timeout)
        if done.returncode:
            raise OSError(f"ssh exit {done.returncode}: {job.one_line(done.stderr.decode(errors='replace'), 200)}")
        return done.stdout

    def send_kit(self, commit):
        """The commit's files under their final name only when they are all there -> the folder, from the home."""
        kit = f"{HOST_FOLDER}/kit-{commit[:12]}"
        if self.run(f"test -d {kit} && echo there || true").strip() == b"there":
            return kit
        archive = subprocess.Popen(["git", "-C", str(ROOT), "archive", commit, "--", *KIT], stdout=subprocess.PIPE)
        try:
            self.run(f"set -e; mkdir -p {HOST_FOLDER}/out; rm -rf {kit}.part; mkdir {kit}.part; "
                     f"tar -x -C {kit}.part; mv {kit}.part {kit}", stdin=archive.stdout)
        finally:
            archive.stdout.close()
            sent = archive.wait()
        if sent:
            raise OSError(f"git archive exit {sent}")
        return kit

    def bring(self, campaign, target):
        """The campaign's folder on the host -> target/<campaign>."""
        fetch = subprocess.Popen(self.argv(f"tar -C {HOST_FOLDER}/out -cf - {shlex.quote(campaign)}"),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with tarfile.open(fileobj=fetch.stdout, mode="r|") as archive:
                archive.extractall(target, filter="data")
        except tarfile.TarError as exc:
            raise OSError(f"the folder did not arrive whole ({exc})") from exc
        finally:
            fetch.stdout.close()
            with fetch.stderr:
                said = fetch.stderr.read().decode(errors="replace")
            code = fetch.wait()
        if code:
            raise OSError(f"ssh exit {code}: {job.one_line(said, 200)}")

    def private_words(self):
        """The host's ssh name and address, as ssh resolves them."""
        try:
            done = subprocess.run([*shlex.split(os.environ.get("BENCH_LINUX_SSH", "ssh")), "-G", self.name],
                                  capture_output=True, text=True, timeout=30)
            found = re.findall(r"^hostname (\S+)$", done.stdout, re.M)
        except (OSError, subprocess.SubprocessError):
            found = []
        return {self.name, *found}


class Queue:
    def __init__(self, command):
        self.command = shlex.split(os.path.expanduser(command))

    def call(self, *words):
        done = subprocess.run([*self.command, *words], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=600)
        return done.returncode, done.stdout.strip(), job.one_line(done.stderr or done.stdout, 200)

    def enter(self, name, command, limits, alone=False, after=None):
        code, _, said = self.call("enter", name, "--minutes", str(limits["minutes"]), "--memory", str(limits["memory_gib"]),
                                  "--disk", str(limits["disk_gib"]), *(["--alone"] if alone else []),
                                  *(["--after", after] if after else []), "--", command)
        if code:
            raise OSError(f"the queue did not take {name}: {said}")

    def state(self, name):
        """None when the queue cannot be read now."""
        try:
            code, word, _ = self.call("state", name)
        except (OSError, subprocess.SubprocessError):
            return None
        return word if code == 0 and word in ("waiting", "running", "done", "failed", "gone") else None

    def withdraw(self, name):
        try:
            return self.call("withdraw", name)[0] == 0
        except (OSError, subprocess.SubprocessError):
            return False


# ---------------------------------------------------------------- what came home
def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_folder(folder, campaign, private):
    """The manifest of a folder that is whole and names no host; ValueError otherwise."""
    try:
        manifest = json.loads((folder / MANIFEST).read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"no readable {MANIFEST}: the list did not get to its end") from exc
    if manifest.get("schema") != SCHEMA or manifest.get("campaign") != campaign:
        raise ValueError(f"{MANIFEST} is of {manifest.get('campaign')} ({manifest.get('schema')})")
    have = {str(p.relative_to(folder)): p for p in folder.rglob("*") if p.is_file() and p.name != MANIFEST}
    wrong = sorted(set(have) ^ set(manifest["files"])) or sorted(
        name for name, path in have.items() if sha256(path) != manifest["files"][name])
    if wrong:
        raise ValueError(f"{len(wrong)} files are not what {MANIFEST} names (first: {wrong[0]})")
    for name, path in have.items():
        text = path.read_text(errors="replace")
        if any(re.search(r"(?<![\w.])" + re.escape(word) + r"(?!\w)", text) for word in private):
            raise ValueError(f"{name} names the host")
    return manifest


def admitted(raw):
    """[(campaign, SESSION.json, HOST.json)] of the column's admitted lists, the oldest first."""
    found = []
    for path in sorted(raw.glob(f"*-dashboard-v1-{KEY}-*-linux/SESSION.json")):
        try:
            session, host = json.loads(path.read_text()), json.loads(path.with_name("HOST.json").read_text())
        except (OSError, ValueError):
            continue
        if session.get("admitted") is True:
            found.append((path.parent.name, session, host))
    return found


def previous_anchors(raw):
    """{(arm, model, pinned tag): (warm speeds at the start, campaign)} of the newest admitted list with that anchor."""
    found = {}
    for campaign, _, host in admitted(raw):
        for a in host["anchors"]:
            found[a["runtime"], a["model"], pinned_tag(host, a["runtime"])] = (a["start"], campaign)
    return found


def pinned_tag(host, arm):
    runtime = "litert-lm" if arm.startswith("litert-lm") else arm
    return host["engines"][runtime][0]["tag"], host.get("harnessStamp")


def judge(manifest, host, entry, before):
    """(admitted, reason, the sentence about the list's own anchor rows)."""
    if manifest["state"] == "stopped":
        return False, f"the list stopped: {manifest['reason']}", ""
    if manifest["state"] != "complete":
        return False, f"a {manifest['state']} run, not the list", ""
    if host["cpu"] != entry["identifier"]:
        return False, f"measured on {host['cpu']}, the column's CPU is {entry['identifier']}", ""
    if not host["anchors"]:
        return False, "no anchor row has a number: the machine's speed is not shown to have held", ""
    said, off = [], []
    for a in host["anchors"]:
        name = f"{a['runtime']} {a['model'].split('/')[-1]}"
        if not a["ratio"]:
            off.append(f"{name} did not run again at the end ({a.get('why', 'no reason given')})")
            continue
        said.append(f"{name} " + " ".join(f"{word} {a['ratio'][key]:.3f}" for key, word in SPEEDS.items()))
        off += [f"{name} {word} at its end {a['ratio'][key]:.3f} of its start" for key, word in SPEEDS.items()
                if abs(a["ratio"][key] - 1) * 100 > entry["drift_pct"]]
        old, where = before.get((a["runtime"], a["model"], pinned_tag(host, a["runtime"])), (None, None))
        for key, word in SPEEDS.items():
            if old and abs(a["start"][key] / old[key] - 1) * 100 > entry["session_pct"]:
                off.append(f"{name} {word} {a['start'][key] / old[key]:.3f} of {where} on the same release")
    sentence = (f"at most {host['othersLimitCores']} cores of other work beside any run; the first rows again at the end, "
                "of their start: " + ", ".join(said) if said else "")
    return not off, "; ".join(off) or "ok", sentence


# ---------------------------------------------------------------- one firing
class Firing:
    def __init__(self, schedule, entry, paths, args):
        self.args, self.schedule, self.entry, self.at = args, schedule, entry, now()
        self.rehearse = getattr(args, "rehearse", False)
        lacks = [name for name in ("linux_host", "linux_queue") if not paths.get(name)]
        if lacks:
            raise Failed("config", job.EXIT_CONFIG, f"ops/local-paths.json has no {' and no '.join(lacks)}")
        self.host, self.queue = Host(paths["linux_host"]), Queue(paths["linux_queue"])
        self.cells = entry["parts"][0]["cells"]
        self.renamed = ""       # what the line says when the slot's name was taken
        self.raw = ROOT / "results/raw"
        self.logs = Path(job.LOG_DIR)
        self.note = self.logs / ("linux-week-rehearsal.json" if self.rehearse else "linux-week.json")
        try:
            self.state = json.loads(self.note.read_text())
        except (OSError, ValueError):
            self.state = {}

    def save(self, **changes):
        self.state.update(changes)
        self.logs.mkdir(parents=True, exist_ok=True)
        part = self.note.with_name(self.note.name + ".part")
        part.write_text(json.dumps(self.state, indent=1) + "\n")
        os.replace(part, self.note)

    def done_this_week(self):
        """The admitted list of this week, or None."""
        return next((name for name, session, _ in reversed(admitted(self.raw))
                     if session["started"][:10] >= monday(self.at)), None)

    def commands(self, kit, campaign):
        common = [f"cd $HOME/{kit} && python3 -B scripts/run_linux_week.py", shlex.quote(self.cells),
                  "--campaign", campaign, "--out", f"$HOME/{HOST_FOLDER}/out", *(["--rehearsal"] if self.rehearse else [])]
        # The last launch starts LAST_LAUNCH minutes before the machine is given back.
        return (" ".join([*common, "--fetch-only"]),
                " ".join([*common, "--minutes", str(self.entry["measure"]["minutes"] - LAST_LAUNCH),
                          *(() if self.rehearse else ("--cpu", shlex.quote(self.entry["identifier"])))]))

    def name(self):
        """The campaign's name. A firing of the schedule bears its slot's time, not the minute it began at: the queue can keep the
        machine free for its rows only when their names are known before the day."""
        named = lambda at: (f"{at.date().isoformat()}-dashboard-v1-{KEY}-" + ("rehearsal-" if self.rehearse else "") + f"{at:%H%M}-linux")
        clock = named(self.at)
        if self.rehearse or getattr(self.args, "device", None) != "auto":
            return clock
        slots = [job.next_firing([t], self.at) - datetime.timedelta(days=7) for t in job.slot_times(self.schedule, KEY)]
        slot = max(slots, default=self.at)
        planned = named(slot)
        if slot.date() != self.at.date() or planned == clock:     # begun on another day: that day's hours are over
            return clock
        rows = {name: self.queue.state(name) for name in (f"bench-{planned}", f"bench-{planned}-fetch")}
        taken = [f"the folder {planned}"] * any((top / planned).exists() for top in (self.raw, self.logs / "linux-not-admitted"))
        taken += [f"the row {name}" for name, state in rows.items() if state not in ("gone", None)]
        if not taken:
            return planned
        self.renamed = f"; its slot's name was taken ({', '.join(taken)}), so this list is {clock}, a name that was not known beforehand"
        return clock

    def begin(self):
        """Send the commit and enter the two rows. A row entered alone by a failure here is taken back."""
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                                check=True).stdout.strip()
        campaign = self.name()
        names = dict(fetch=f"bench-{campaign}-fetch", measure=f"bench-{campaign}")
        fetch, measure = self.commands(f"{HOST_FOLDER}/kit-{commit[:12]}", campaign)
        if self.args.dry_run:
            job.log(f"would send {commit[:12]} and enter:\n  {names['fetch']}: {fetch}\n  {names['measure']} "
                    f"({'beside others' if self.rehearse else 'alone'}): {measure}")
            return False
        try:
            self.host.send_kit(commit)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Failed("machine", job.EXIT_DEVICE, f"the machine did not take the code ({exc}); nothing is entered") from exc
        self.save(campaign=campaign, names=names, commit=commit, week=monday(self.at))
        try:
            self.queue.enter(names["fetch"], fetch, self.entry["fetch"])
            self.queue.enter(names["measure"], measure, self.entry["measure"], alone=not self.rehearse,
                             after=names["fetch"])
        except (OSError, subprocess.SubprocessError) as exc:
            self.queue.withdraw(names["fetch"])
            raise Failed("queue", job.EXIT_BUSY, f"{exc}; nothing is left entered") from exc
        job.log(f"sent {commit[:12]}, entered {names['fetch']} and {names['measure']}")
        return True

    def wait(self):
        """Until the measurement ends. Limits: the wait for the machine, then the length the list may take."""
        names, begun, running, unread, last = self.state["names"], time.monotonic(), None, 0, ""
        while True:
            state = self.queue.state(names["measure"])
            if state not in (last, None):
                job.log(f"{names['measure']}: {state}")
                last = state
            unread = unread + 1 if state is None else 0
            if state in ("done", "failed"):
                return state
            if state == "gone":
                raise Failed("queue", job.EXIT_BUSY, "the queue no longer holds the measurement's row and it never ended")
            if state == "waiting" and self.queue.state(names["fetch"]) in ("failed", "gone"):
                self.queue.withdraw(names["measure"])
                raise Failed("download", job.EXIT_DEVICE, "the model files or the engines could not be fetched; the machine "
                             "was not taken")
            if state == "running" and running is None:
                running = time.monotonic()
            clock = time.monotonic()
            if running is None and clock - begun > self.entry["wait_minutes"] * 60:
                # A row that starts between the two reads is not withdrawn: it runs, and is waited for.
                if self.queue.withdraw(names["measure"]):
                    self.queue.withdraw(names["fetch"])
                    raise Failed("queue", job.EXIT_BUSY, f"the queue did not give the machine within "
                                 f"{self.entry['wait_minutes']} minutes; the rows are withdrawn")
                if clock - begun > 2 * self.entry["wait_minutes"] * 60:
                    raise Failed("queue", job.EXIT_BUSY, "the row neither starts nor lets itself be withdrawn", keep=True)
            if running is not None and clock - running > (self.entry["measure"]["minutes"] + 30) * 60:
                raise Failed("machine", job.EXIT_TIMEOUT, "the measurement did not end in its time: the machine may be "
                             "gone; the next firing looks for the folder first", keep=True)
            if unread and unread % 12 == 0:
                job.log(f"the queue could not be read {unread} times in a row")
            time.sleep(POLL_S)

    def collect(self, ended):
        """The folder at home, whole and judged -> (session, folder), still outside results/raw."""
        campaign = self.state["campaign"]
        room = self.logs / "linux-incoming"
        shutil.rmtree(room, ignore_errors=True)
        room.mkdir(parents=True)
        problem = None
        for pause in (0, 60, 300):
            time.sleep(pause)
            try:
                self.host.bring(campaign, room)
                break
            except (OSError, subprocess.SubprocessError) as exc:
                problem = exc
                shutil.rmtree(room / campaign, ignore_errors=True)
        else:
            if ended == "failed":
                raise Failed("measurement", job.EXIT_DEVICE, f"the measurement ended with an error before its folder was there "
                             f"({problem}); its log is the queue row's {self.state['names']['measure']}")
            raise Failed("machine", job.EXIT_DEVICE, f"the machine does not hand out the folder ({problem}); the next "
                         "firing asks again", keep=True)
        folder = room / campaign
        try:
            manifest = check_folder(folder, campaign, self.host.private_words())
        except ValueError as exc:
            raise Failed("measurement", job.EXIT_DEVICE, f"the folder is not a result: {exc}; it stays in "
                         f"{folder.relative_to(ROOT)}") from exc
        host = json.loads((folder / "HOST.json").read_text())
        admitted, reason, sentence = judge(manifest, host, self.entry, previous_anchors(self.raw))
        session = dict(
            schema="dashboard-job-session.v1", job="dashboard-v1", campaign=f"results/raw/{campaign}", phase="payload",
            cells=self.cells, device_key=KEY,
            device_display=self.entry["display"], device_identifier=self.entry["identifier"], platform="linux",
            attempt=1, started=local(host["started"]), ended=local(host["ended"]), admitted=admitted,
            verdict="ABORTED" if manifest["state"] == "stopped" else "COMPLETED", reason=reason, anchor=None,
            own_anchor=sentence or None, runner_exit=0 if ended == "done" else 3,
            cells_expected=manifest["cells_expected"], cells_with_records=manifest["cells_with_records"],
            new_release_cells=manifest["new_release_cells"], new_release_failures=host["newReleaseFailures"],
            harness_stamp=host.get("harnessStamp"), system_build=host.get("systemBuild"))
        (folder / "SESSION.json").write_text(json.dumps(session, indent=1) + "\n")
        return session, folder

    def close(self, session, folder):
        """The words of the line, with the folder where it belongs: under results/raw when it is admitted."""
        campaign = folder.name
        counts = f"{session['cells_with_records']} of {session['cells_expected']} rows"
        if session["new_release_cells"] or session["new_release_failures"]:
            counts += (f", and {session['new_release_cells']} of a new release beside them"
                       + (f" ({len(session['new_release_failures'])} failed there)" if session["new_release_failures"] else ""))
        if self.rehearse:
            return f"rehearsal: {counts}; judged: {session['reason']}; the folder: {folder.relative_to(ROOT)}"
        if not session["admitted"]:
            kept = self.logs / "linux-not-admitted" / campaign
            kept.parent.mkdir(exist_ok=True)
            os.rename(folder, kept)
            cause = "alone" if session["verdict"] == "ABORTED" else "drift"
            raise Failed(cause, job.EXIT_ABORTED, f"no numbers: {session['reason']}; the folder is kept in "
                         f"{kept.relative_to(ROOT)}")
        os.rename(folder, self.raw / campaign)
        return f"ok: {counts}; {session['own_anchor']}"

    def run(self):
        """-> (words, campaign folder from the checkout's root or "")."""
        old = self.state.get("campaign")
        going = old and self.queue.state(self.state["names"]["measure"]) in ("waiting", "running", "done", None)
        if not self.rehearse and not going:
            done = self.done_this_week()
            if done:
                return f"nothing due: this week's list is {done}", ""
        blocked = [c for c, n in (self.state.get("failures") or {}).items() if n >= TRIES]
        if blocked and not self.rehearse:
            raise Failed(None, job.EXIT_CONFIG, f"not tried: waits for a person since {self.state.get('since')} "
                         f"({', '.join(blocked)})")
        if self.args.dry_run:
            if going:
                job.log(f"would go on with {old}")
            else:
                self.begin()
            return "dry run", ""
        if not going:
            self.begin()
        else:
            job.log(f"going on with {old}, entered by an earlier firing")
        session, folder = self.collect(self.wait())
        words = self.close(session, folder)
        self.save(campaign=None, names=None, failures={}, since=None)
        return words, "" if self.rehearse else f"results/raw/{folder.name}"

    def failed(self, exc):
        """The words of a firing that failed: what stopped, what is left, what comes next."""
        if exc.cause is None or self.args.dry_run or self.rehearse:
            return str(exc)
        failures = dict(self.state.get("failures") or {})
        failures[exc.cause] = failures.get(exc.cause, 0) + 1
        kept = {} if exc.keep else dict(campaign=None, names=None)
        if failures[exc.cause] < TRIES:
            self.save(failures=failures, **kept)
            slot = job.next_firing(job.slot_times(self.schedule, KEY), self.at)
            return f"{exc}; next try {f'{slot:%a %F %H:%M}' if slot else 'by hand (the schedule has no slot for it)'}"
        self.save(failures=failures, since=self.at.date().isoformat(), **kept)
        return (f"{exc}; failed {TRIES} times for the same cause: a person looks at it, then deletes "
                f"{self.note.relative_to(ROOT)} to start again")


def local(stamp):
    return datetime.datetime.fromisoformat(stamp).astimezone().strftime("%F %T")


def firing(schedule, key, entry, args):
    """One firing of the column (dashboard_job.HOST_RUNNERS) -> its exit code."""
    if key != KEY:
        raise SystemExit(f"{key}: this module runs {KEY}")
    if not args.dry_run:
        job.open_log(KEY)
    started, clock = now(), time.monotonic()
    code, campaign, one = job.EXIT_OK, "", None
    other = None if args.dry_run else job.device_lock(KEY)
    try:
        if other:
            raise Failed(None, job.EXIT_BUSY, f"another firing is at work (pid {other})")
        try:
            paths = json.loads(Path(job.LOCAL_PATHS).read_text())
        except (OSError, ValueError):
            paths = {}
        one = Firing(schedule, entry, paths, args)
        words, campaign = one.run()
    except Failed as exc:
        code = exc.code
        words = one.failed(exc) if one else str(exc)
    except Exception as exc:  # noqa: BLE001 - every firing leaves its line
        code = job.EXIT_CONFIG
        words = f"{type(exc).__name__}: {exc}"
        words = one.failed(Failed("fault", code, words, keep=True)) if one else words
    verdict = job.VERDICT_NAME[code]
    if not args.dry_run and not getattr(args, "rehearse", False):
        job.ledger(dict(started=f"{started:%F %T}", ended=time.strftime("%F %T"), device=KEY, campaign=campaign,
                        verdict=verdict, reason=job.one_line(words), exit=code,
                        minutes=round((time.monotonic() - clock) / 60, 1), attempt=1))
    job.log(f"=== done: {verdict} ({words}) exit {code}")
    if campaign:
        job.NO_POST = args.no_post
        job.post_sitting(code, [campaign], args.dry_run)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rehearse", action="store_true", required=True,
                        help="a list for the ledger is ./bench dashboard-job auto --only linux-cpu")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv, argparse.Namespace(no_post=True))
    schedule = json.loads(SCHEDULE.read_text())
    return firing(schedule, KEY, schedule["devices"][KEY], args)


if __name__ == "__main__":
    sys.exit(main())

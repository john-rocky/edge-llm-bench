#!/usr/bin/env python3
"""linux_week — the Linux CPU column measures its week: one firing, from the host's queue to the commit.

  ./bench dashboard-job auto --only linux-cpu    # its firing, at its weekday slots of ops/dashboard-v1/schedule.json
  ./bench dashboard-job auto --only linux-cpu --release-morning   # on another weekday, when a new release waits for it
  ./bench dashboard-job linux-cpu --dry-run      # what a firing would do; nothing is sent, entered or written
  python3 scripts/linux_week.py --rehearse       # the whole way with the smallest model, not alone on the host: no result

A firing sends this checkout's commit to the host, enters two rows into the host's queue (the fetch of the model files,
then the measurement, alone on the machine: scripts/run_linux_week.py), waits, brings the folder home, checks every
file against the folder's own manifest, judges it and hands it to scripts/dashboard_post.py like any other sitting.
The host works without this machine: a firing that dies leaves logs/dashboard-job/linux-week.json, and the next one goes
on from there.

With "answers": {"hours": 8, "max_gb": 4, "free_mornings": true} a third row counts answers after the week's list.
The next look brings home completed counts. With free_mornings on, the clock also enters a count by itself when no
release or list needs the morning. Counts share the machine and give way to measurements. Replies stay on the host
in ~/bench-linux/answers until someone deletes the work files or a change of settings starts them again.

The device entry of ops/dashboard-v1/schedule.json holds the column: the CPU model it stands for (identifier), the list, the
limits. Private keys of ops/local-paths.json name the machine:
  linux_host    the ssh name of the host. Neither it nor its address reaches a record.
  linux_queue   the command that speaks to the host's queue:
                  <cmd> enter NAME --minutes N --memory GIB --disk GIB [--alone] [--after NAME] -- COMMAND
                  <cmd> state NAME       prints waiting, running, done, failed or gone
                  <cmd> withdraw NAME    exit 0 when the row no longer waits and never ran
                  <cmd> free FROM UNTIL  exit 0 when nobody has the machine now or has booked it from FROM to UNTIL (local,
                                         YYYY-MM-DDTHH:MM), 1 when somebody has: the line it prints says who
  linux_clear   a command on the host that keeps its other work off the machine (optional). Inside the hours of the entry's
                clear_hours the fetch's row begins with <cmd> MINUTES, the time that is left of them, and the measurement's
                row ends with <cmd> stop. Outside them it is not called. An exit other than 0 says that somebody else has
                the machine. Either way a release morning measures nothing then; the weekday's list runs as it does without
                the command, never calls <cmd> stop, and its line in the ledger says so.
                Without it no release morning begins (scripts/release_morning.py)

The two rows' names are known beforehand, bench-<date>-dashboard-v1-linux-cpu-<slot, HHMM>-linux and the same with -fetch:
a timed firing takes its slot's time, whenever it really begins; one by hand, and one that finds the name taken, the clock's.

A list in which a row has no number is posted, and measured a second time at the week's next slot. Every firing leaves
one line in logs/dashboard-job/ledger.tsv (device linux-cpu). A failure is tried again at the next slot, at most twice
for the same cause; then the line says what a person has to do. Exit codes are dashboard_job.py's.
"""
import argparse
import datetime
from fnmatch import fnmatchcase
import hashlib
import json
import math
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
import gone_runs
import release_morning
from validate_cells import parse_line

ROOT = Path(job.ROOT)
KEY = "linux-cpu"
SCHEDULE = ROOT / "ops/dashboard-v1/schedule.json"
HOST_FOLDER = "bench-linux"         # in the account's home on the host
KIT = ("android", "devices", "environment.lock.json", "matrices", "models", "ops", "prompts", "scripts")
ANSWER_INPUTS = ("methodology", "evaldata/gsm8k_test.jsonl", "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift",
                 "results/summary/device-runs.csv", "results/answer-check", "results/school-maths")
MANIFEST, SCHEMA = "MANIFEST.json", "linux-week.v1"
SPEEDS = {"promptTokensPerSecond": "prefill", "decodeTokensPerSecond": "decode"}
TRIES = 3                           # firings that may fail for one cause before a person has to look
POLL_S = 300                        # this machine times other devices meanwhile: few looks, each a file read
LAST_LAUNCH = 10                    # minutes: longer than the longest launch of the list
UNREAD_LOOKS = 3       # firings that try to read a finished count before the next one is started without it
CLEAR_ROOM = 30        # minutes of clear_hours beside the measurement: for the first row and the queue
UNCLEARED = "the machine was not cleared for this list"   # night_report.uncleared looks for it
ANSWER_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-dashboard-v1-linux-cpu-(?:[0-9]{4}-linux|free-[0-9]{12})-answers")
ANSWER_KIT = re.compile(r"bench-linux/kit-[0-9a-f]{12}-answers")


class Failed(Exception):
    """A firing that ends without a result: the cause (counted over firings), the exit code, the words."""

    def __init__(self, cause, code, words, keep=False):
        super().__init__(words)
        self.cause, self.code, self.keep = cause, code, keep   # keep: the next firing goes on with the same rows
        self.verdict = None     # the ledger's word when it is not the code's


def now():
    return datetime.datetime.now().astimezone()


def named_releases(cells):
    """{runtime: [releases]} the list as it stands would measure: the pin of its rows and each release beside them, those with
    a Linux file on record."""
    read = lambda name: json.loads((ROOT / name).read_text())
    pins, files, found = read("android/engine-pins.json")["android_pins"], read("ops/linux-engines.json"), {}
    for line in (ROOT / cells).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            platform, runtime, _, _, opts = parse_line(line)
            tag = opts.get("beside") or pins.get(runtime)
            if platform == "linux" and "exclude" not in opts and tag in files.get(runtime, {}):
                found.setdefault(runtime, set()).add(tag)
    return {runtime: sorted(tags) for runtime, tags in found.items()}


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

    def send_kit(self, commit, answers=False):
        """The commit's files under their final name only when they are all there -> the folder, from the home."""
        kit = f"{HOST_FOLDER}/kit-{commit[:12]}" + ("-answers" if answers else "")
        files = KIT + ANSWER_INPUTS if answers else KIT
        if self.run(f"test -d {kit} && echo there || true").strip() == b"there":
            return kit
        git = ["git", "-C", str(ROOT)]
        count = len(subprocess.run([*git, "ls-tree", "-r", "--name-only", commit, "--", *files], capture_output=True, text=True,
                                   check=True).stdout.splitlines())
        archive = subprocess.Popen([*git, "archive", commit, "--", *files], stdout=subprocess.PIPE)
        try:
            self.run(f"set -e; mkdir -p {HOST_FOLDER}/out; rm -rf {kit}.part; mkdir {kit}.part; "
                     f"tar -x -C {kit}.part; "     # a stream cut between two files ends well for tar
                     f"n=$(find {kit}.part ! -type d | wc -l); test $n = {count} || {{ echo $n of {count} files came >&2; exit 1; }}; "
                     f"mv {kit}.part {kit}", stdin=archive.stdout)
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

    def call(self, *words, timeout=600):
        done = subprocess.run([*self.command, *words], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout)
        return done.returncode, done.stdout.strip(), job.one_line(done.stderr or done.stdout, 200)

    def enter(self, name, command, limits, alone=False, after=None):
        code, _, said = self.call("enter", name, "--minutes", str(limits["minutes"]), "--memory", str(limits["memory_gib"]),
                                  "--disk", str(limits["disk_gib"]), *(["--alone"] if alone else []),
                                  *(["--after", after] if after else []), "--", command)
        if code:
            raise OSError(f"the queue did not take {name}: {said}")

    def state(self, name, timeout=600):
        """None when the queue cannot be read now."""
        try:
            code, word, _ = self.call("state", name, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return None
        return word if code == 0 and word in ("waiting", "running", "done", "failed", "gone") else None

    def withdraw(self, name, timeout=600):
        try:
            return self.call("withdraw", name, timeout=timeout)[0] == 0
        except (OSError, subprocess.SubprocessError):
            return False


# ---------------------------------------------------------------- what came home
def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def names_host(text, private):
    return any(re.search(r"(?<![\w.])" + re.escape(word) + r"(?!\w)", text) for word in private)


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
        if names_host(text, private):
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
    """What two weeks must share to be compared: the pinned release and the way of measuring."""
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
    sentence = (f"at most {host['othersLimitCores']} cores of other work on average beside the prefill and the decode of any "
                "run; the first rows again at the end, "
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
        self.host, self.queue, self.clear = Host(paths["linux_host"]), Queue(paths["linux_queue"]), paths.get("linux_clear")
        self.cells = entry["parts"][0]["cells"]
        self.answer_notes, self.counts = [], False
        settings = entry.get("answers")
        self.free_mornings = isinstance(settings, dict) and settings.get("free_mornings") is True
        self.free = False
        self.renamed = ""       # what the line says when the slot's name was taken
        self.uncleared = ""     # what it says when the list ran although linux_clear did not keep the machine clear for it
        self.until = None       # the end of the clear_hours this list begins in
        self.new = None         # the release morning this firing takes (release_morning.Morning)
        self.again, self.pairs = None, []   # a list of nothing but what moved: its releases, and its rows as run_linux_week's --again
        self.waits = {}                     # the releases of the list that do not run then
        self.raw = ROOT / "results/raw"
        self.logs = Path(job.LOG_DIR)
        self.note = self.logs / ("linux-week-rehearsal.json" if self.rehearse else "linux-week.json")
        try:
            self.state = json.loads(self.note.read_text())
        except FileNotFoundError:
            self.state = {}
        except (OSError, ValueError):
            self.state = {}
            self.free_mornings = False   # we cannot tell which rows are still at work

    def save(self, **changes):
        self.state.update(changes)
        self.logs.mkdir(parents=True, exist_ok=True)
        part = self.note.with_name(self.note.name + ".part")
        part.write_text(json.dumps(self.state, indent=1) + "\n")
        os.replace(part, self.note)

    def done_this_week(self):
        """This week's admitted list when each of its rows has a number, or, unless a person calls, its second one; else None."""
        lists = self.lists_this_week()
        whole = [name for name, session in lists if session.get("records_missing") or session["cells_with_records"] >= session["cells_expected"]]
        return whole[-1] if whole else lists[-1][0] if len(lists) > 1 and self.args.device == "auto" else None

    def lists_this_week(self):
        first = monday(self.at)
        lists = {name: session for name, session, _ in admitted(self.raw) if session["started"][:10] >= first}
        pattern = f"*-dashboard-v1-{KEY}-*-linux"
        trees, missing = gone_runs.folders(ROOT), object()
        for name, tree in trees.items():
            if fnmatchcase(name, pattern) and not (self.raw / name).is_dir():
                session = gone_runs.read(ROOT, [tree])[tree]
                if (session.get("admitted") is True and session["started"][:10] >= first
                        and gone_runs.json_in(ROOT, tree, "HOST.json", missing) is not missing):
                    lists[name] = session
        for row in job.load_rows(str(ROOT / "results/summary/device-runs.csv")):
            camp, name = row["campaign"], os.path.basename(row["campaign"])
            if (row["platform"] == "linux" and row["device"] == self.entry["identifier"] and fnmatchcase(name, pattern)
                    and name[:10] >= first and not gone_runs.answered(trees.get(name)) and not gone_runs.is_here(ROOT, camp)):
                # The summary cannot say how many rows the list owed. Treat it as complete to avoid a duplicate run.
                lists[name] = {"admitted": True, "started": name[:10], "records_missing": True}
        return sorted((name, s) for name, s in lists.items() if not s.get("release_again"))

    def take_back(self):
        """Withdraw both rows -> the names of those that wait or run all the same, and what the line says about it."""
        until = self.state.get("clear_until")       # once the hours are over, a hold on the machine is somebody else's
        cleared = self.clear and until and now() < datetime.datetime.fromisoformat(until) and self.queue.state(self.state["names"]["fetch"]) == "done"
        left = [name for name in self.state["names"].values()
                if not self.queue.withdraw(name) and self.queue.state(name) in ("waiting", "running", None)]
        count = self.state["campaign"] + "-answers"
        if "answers" in self.entry and count in self.state.get("answers", {}) and not left:
            self.queue.withdraw("bench-" + count)
        if cleared and not left:        # the end of the second row would have said it
            try:
                self.host.run(f"[ -e {self.mark(self.state['campaign'])} ] || {self.clear} stop")
            except (OSError, subprocess.SubprocessError) as exc:
                job.log(f"WARN the machine's other work waits until its time is over: {exc}")
        return left, (f"not taken back: {', '.join(left)}; the next firing goes on with what it did" if left
                      else "nothing is left entered")

    def commands(self, kit, campaign):
        common = [f"cd $HOME/{kit} && python3 -B scripts/run_linux_week.py", shlex.quote(self.cells),
                  "--campaign", campaign, "--out", f"$HOME/{HOST_FOLDER}/out", *(["--rehearsal"] if self.rehearse else []),
                  *(["--again", shlex.quote(",".join(self.pairs))] if self.pairs else [])]
        # The last launch starts LAST_LAUNCH minutes before the machine is given back.
        fetch = " ".join([*common, "--fetch-only"])
        measure = " ".join([*common, "--minutes", str(self.entry["measure"]["minutes"] - LAST_LAUNCH),
                            *(() if self.rehearse else ("--cpu", shlex.quote(self.entry["identifier"])))])
        if self.until:
            mark = self.mark(campaign)      # there = refused: the machine is somebody else's, and so is what a stop would end
            # A row can end after the hours, when the firing that would have withdrawn it died: the hold is no longer this list's then.
            # 4 = another list is at work there, which gives the machine back when it has ended.
            over = (f"{{ code=$?; if [ $code = 4 ] || [ -e {mark} ]; then :; elif [ $(date +%s) -ge {int(self.until.timestamp())} ]; then "
                    f"echo its hours were over before it ended > {mark}; else {self.clear} stop; fi; (exit $code); }}")
            # Counted when the row begins: one that waited in the queue asks for less, and for nothing when the list no longer fits.
            ask = (f"{{ m=$(( ({int(self.until.timestamp())} - $(date +%s)) / 60 )); {{ [ $m -ge {self.entry['measure']['minutes']} ] || "
                   f"{{ echo its hours are over; false; }}; }} && {self.clear} $m; }}")
            first = f"{ask} && " if self.new else (f"if {ask} > {mark}.part 2>&1; then rm -f {mark} {mark}.part; "
                                                   f"else echo \"exit $?\" >> {mark}.part; mv {mark}.part {mark}; fi; ")
            return f"{first}{{ {fetch} || {over}; }}", f"{measure}; {over}"
        return fetch, measure

    def clear_end(self):
        """The end of the clear_hours that hold now, when the measurement and CLEAR_ROOM still fit into them; else None."""
        for hours in (self.entry.get("clear_hours") or []) if self.clear and not self.rehearse else []:
            if bool(hours.get("release_morning")) != bool(self.new) or hours.get("weekday") not in (None, job.WEEKDAYS[self.at.weekday()]):
                continue
            begin, end = (self.at.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0) for t in (hours["from"], hours["until"]))
            if begin <= self.at <= end - datetime.timedelta(minutes=self.entry["measure"]["minutes"] + CLEAR_ROOM) and not (
                    hours.get("unfinished") and self.done_this_week()):
                return end
        return None

    def mark(self, campaign):
        """The file on the host that holds what linux_clear said when it did not clear the machine for this list."""
        return f"$HOME/{HOST_FOLDER}/out/{campaign}.uncleared"

    def refused(self):
        """Whether linux_clear did not keep the machine clear for this list; the line says it then."""
        said = "outside the hours of the schedule" if self.state.get("clear_outside") else ""
        if self.state.get("clear_until") and not self.uncleared:
            mark = self.mark(self.state["campaign"])
            try:
                said = self.host.run(f"[ ! -e {mark} ] || cat {mark}").decode(errors="replace")
            except (OSError, subprocess.SubprocessError) as exc:
                job.log(f"WARN whether the machine was cleared could not be read: {exc}")
        if said:
            self.uncleared = f"{UNCLEARED} ({job.one_line(re.sub('[()]', '', said), 120)})"
        return bool(self.uncleared)

    def name(self):
        """The campaign's name. A firing of the schedule bears its slot's time, not the minute it began at: the queue can keep the
        machine free for its rows only when their names are known before the day."""
        named = lambda at: (f"{at.date().isoformat()}-dashboard-v1-{KEY}-" + ("rehearsal-" if self.rehearse else "") + f"{at:%H%M}-linux")
        clock = named(self.at)
        if self.rehearse or getattr(self.args, "device", None) != "auto":
            return clock
        slots = [job.next_firing([t], self.at) - datetime.timedelta(days=7)
                 for t in job.slot_times(self.schedule, KEY) + job.release_mornings(self.schedule, KEY)]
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

    def commit(self):
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def begin(self):
        """Send the commit and enter the two rows. A row entered alone by a failure here is taken back."""
        commit = self.commit()
        campaign = self.name()
        names = dict(fetch=f"bench-{campaign}-fetch", measure=f"bench-{campaign}")
        self.until = self.clear_end()
        counts = "answers" in self.entry and not (self.new or self.again or self.rehearse or job.TRIAL)
        kit = f"{HOST_FOLDER}/kit-{commit[:12]}" + ("-answers" if counts else "")
        if self.args.dry_run:
            fetch, measure = self.commands(kit, campaign)
            job.log(f"would send {commit[:12]} and enter:\n  {names['fetch']}: {fetch}\n  {names['measure']} "
                    f"({'beside others' if self.rehearse else 'alone'}): {measure}")
            if counts:
                job.log(f"  {names['measure']}-answers (beside others, after the measurement): {self.entry['answers']}")
            return False
        if not self.new:
            self.give_way()
        try:
            with job.host_stage("send the code", env=job.phone_gate_env(self.entry, self.args, after_release=True), logger=job.log):
                if counts:
                    try:
                        self.host.send_kit(commit, answers=True)
                    except (OSError, subprocess.SubprocessError) as exc:
                        self.answer_notes.append(f"could not send the files for counting ({exc})")
                        counts = False
                if not counts:
                    kit = self.host.send_kit(commit)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Failed("machine", job.EXIT_DEVICE, f"the machine did not take the code ({exc}); nothing is entered") from exc
        fetch, measure = self.commands(kit, campaign)
        try:
            releases = named_releases(self.cells)
        except (OSError, ValueError, KeyError):     # not known: that costs the list nothing
            releases = None
        if releases and self.again:     # a release without a session yet, which waits for its weekday, does not run with what moved
            releases = {runtime: [t for t in tags if t not in self.waits.get(runtime, ())] for runtime, tags in releases.items()}
        self.save(campaign=campaign, names=names, commit=commit, week=monday(self.at), releases=releases,
                  clear_until=self.until and self.until.isoformat(), clear_outside=bool(self.clear and not self.rehearse and not self.until),
                  release_morning=self.new.asks if self.new else None, release_again=self.again, trial=job.TRIAL or None)
        try:
            self.queue.enter(names["fetch"], fetch, self.entry["fetch"])
            self.queue.enter(names["measure"], measure, self.entry["measure"], alone=not self.rehearse,
                             after=names["fetch"])
        except (OSError, subprocess.SubprocessError) as exc:
            # A row can enter although its call failed, and even later: the names stay, and the next firing asks for them.
            raise Failed("queue", job.EXIT_BUSY, f"{exc}; {self.take_back()[1]}", keep=True) from exc
        if self.new:
            self.new.take()
        elif counts:
            try:
                self.enter_answers(kit, campaign, names["measure"])
            except Exception as exc:
                self.answer_notes.append(f"could not start the count ({exc})")
        job.log(f"sent {commit[:12]}, entered {names['fetch']} and {names['measure']}")
        return True

    @staticmethod
    def answer_command(kit, name):
        if not ANSWER_NAME.fullmatch(name) or not ANSWER_KIT.fullmatch(kit):
            raise ValueError("unexpected count folder")
        return f"cd $HOME/{kit} && exec python3 -B scripts/linux_answers.py $HOME/{HOST_FOLDER}/out/{name}"

    def enter_answers(self, kit, campaign, measure=None):
        """One shared row, after the measurement when there is one."""
        settings = self.entry["answers"]
        hours, gb = settings["hours"], settings["max_gb"]
        if not all(type(n) in (float, int) and 0 < n < float("inf") for n in (hours, gb)):
            raise ValueError("hours and max_gb must be positive numbers")
        name = campaign + "-answers"
        command = self.answer_command(kit, name)
        if self.free_mornings:
            slot = job.next_firing(job.slot_times(self.schedule, KEY) + job.release_mornings(self.schedule, KEY), self.at)
            if slot:
                command += f" --until {int(slot.timestamp()) - 60}"
        self.save(answers={**self.state.get("answers", {}), name: kit})
        limits = dict(self.entry["measure"], minutes=math.ceil(hours * 60))
        # Leave time to write the manifest before the queue stops the row.
        count_hours = max(hours - 0.25, hours / 2)
        self.queue.enter("bench-" + name, f"{command} --hours {count_hours} --max-gb {gb}", limits, after=measure)

    def free_count(self):
        if self.state.get("answers") and not self.args.dry_run:
            return
        rows = list((self.state.get("names") or {}).values())
        if self.args.dry_run:
            rows.extend("bench-" + name for name in self.state.get("answers", {}))
        for row in rows:
            if self.queue.state(row) not in ("done", "failed", "gone"):
                self.answer_notes.append(f"no count while {row} may still run")
                return
        campaign = f"{self.at:%F}-dashboard-v1-{KEY}-free-{self.at:%H%M%S%f}"
        hours = self.entry["answers"]["hours"]
        if self.args.dry_run:
            self.answer_notes.append(f"would enter bench-{campaign}-answers beside others for up to {hours} hours")
            return
        with job.host_stage("send the code", env=job.phone_gate_env(self.entry, self.args, after_release=True), logger=job.log):
            kit = self.host.send_kit(self.commit(), answers=True)
        self.enter_answers(kit, campaign)
        self.answer_notes.append(f"counting for up to {hours} hours")

    def give_way(self):
        """A list may come by hand before the next slot. Withdraw a waiting count and stop one that started."""
        if not self.free_mornings or self.args.dry_run or self.rehearse or job.TRIAL:
            return
        for name in self.state.get("answers", {}):
            row = "bench-" + name
            if not ANSWER_NAME.fullmatch(name):
                continue
            state = self.queue.state(row, timeout=10)
            if state in ("done", "failed", "gone") or state == "waiting" and self.queue.withdraw(row, timeout=10):
                continue
            folder = f"{HOST_FOLDER}/out/{name}"
            try:
                self.host.run(f"mkdir -p {folder} && touch {folder}/stop", timeout=15)
                self.save(gave_way=[*self.state.get("gave_way", []), name])
                if self.new:    # free asks about this very minute
                    for _ in range(5):
                        if self.queue.state(row, timeout=5) != "running":
                            break
                        time.sleep(1)
            except (OSError, subprocess.SubprocessError) as exc:
                self.answer_notes.append(f"could not stop {name} ({exc})")

    def collect_answers(self):
        """Look once, including at a firing with no speeds due. Keep unfinished rows for the next firing."""
        pending = dict(self.state.get("answers", {}))
        for name, kit in list(pending.items()):
            state = self.queue.state("bench-" + name)
            if state not in ("done", "failed", "gone"):
                self.answer_notes.append(f"{name} still pending")
                continue
            whole = True
            try:
                # The queue can forget a finished row, or call one failed that had written its manifest. What it saved is there.
                report = json.loads(self.host.run(self.answer_command(kit, name) + " --read", timeout=60))
                if report is None:
                    words = "failed" if state == "failed" else f"{state} without a manifest"
                    self.answer_notes.append(f"{name} " + ("gave way to a measurement" if name in self.state.get("gave_way", []) else words))
                elif report["campaign"] != name:
                    raise ValueError("wrong folder")
                else:
                    whole = self.take_counts(report)
            except Exception as exc:
                # Its replies stay on the host, and the next count starts from them.
                unread = self.state.get("unread_answers", {})
                looks = unread.get(name, 0) + 1
                self.answer_notes.append(f"could not read {name} ({exc})" + ("; not tried again" if looks >= UNREAD_LOOKS else ""))
                if looks < UNREAD_LOOKS:
                    self.save(unread_answers={**unread, name: looks})
                    continue
                whole = False
            self.state.get("unread_answers", {}).pop(name, None)
            if name in self.state.get("gave_way", []):
                self.state["gave_way"].remove(name)
            del pending[name]
            if whole and self.free_mornings and ANSWER_NAME.fullmatch(name) and ANSWER_KIT.fullmatch(kit):
                self.state.setdefault("finished_answers", {})[name] = kit
            self.save(answers=pending)

    def clean_answers(self):
        """Only rows the queue has finished and we have read. A list can use the same kit as its count."""
        finished = self.state.get("finished_answers")
        if not finished or self.state.get("campaign") or self.state.get("names"):
            return
        pending = self.state.get("answers", {})
        remove = [f"{HOST_FOLDER}/out/{name}" for name in finished if ANSWER_NAME.fullmatch(name) and name not in pending]
        remove += [kit for kit in set(finished.values()) - set(pending.values()) if ANSWER_KIT.fullmatch(kit)]
        if remove:
            self.host.run(f"test ! -L {HOST_FOLDER} && test ! -L {HOST_FOLDER}/out && rm -rf -- " + " ".join(remove), timeout=60)
        self.save(finished_answers={})

    def take_counts(self, report):
        """Accept each file on its own. Never replace a count that is already here. -> whether nothing stayed on the host."""
        import school_maths as maths

        self.answer_notes.extend(report["notes"])
        if not report["files"]:
            return True
        known = maths.known_files(ROOT)
        private = self.host.private_words()
        paths = []
        for name, digest in report["files"].items():
            try:
                if not maths.COUNT_PATH.fullmatch(name):
                    raise ValueError("unexpected path")
                line = report["records"].get(name)
                if not isinstance(line, str):
                    raise ValueError("did not pass on the host")
                data = line.encode()
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("missing or changed")
                record = maths.checked(data, known)
                if record["date"] != name.split("/")[0] or names_host(line, private):
                    raise ValueError("wrong date or private name")
                rel = "results/school-maths/" + name
                target = ROOT / rel
                if target.resolve() != target or target.is_symlink():
                    raise ValueError("unexpected link")
                if target.exists():
                    if target.read_bytes() != data:
                        raise ValueError("name already in use")
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with maths.atomic_write(target, "wb") as out:
                        out.write(data)
                paths.append(rel)
            except (ValueError, TypeError, OSError) as exc:
                self.answer_notes.append(f"{name} stayed on the host ({exc})")
        if paths:
            job.note_posts(KEY, [(paths, ["--answers"])])
            self.answer_notes.append("brought home one count" if len(paths) == 1 else f"brought home {len(paths)} counts")
            self.counts = True
        return len(paths) == len(report["files"])

    def ask(self, here, blocked):
        """This morning for a new release: release_morning.Nothing when none is due or this is not its hour, Failed when
        the machine is not free for as long as the list may take."""
        why = blocked or here.why_not()
        if why:
            self.free = not (blocked or here.due or here.again)
            raise release_morning.Nothing(why)
        if not self.clear:
            raise release_morning.Nothing("not switched on: nothing clears the machine (ops/local-paths.json has no linux_clear)")
        self.new = here
        until = self.clear_end()
        if not until:
            raise release_morning.Nothing("the machine may not be cleared for a release morning at this hour (clear_hours of "
                                          "ops/dashboard-v1/schedule.json)")
        self.give_way()
        try:
            code, _, said = self.queue.call("free", f"{self.at:%FT%H:%M}", f"{until:%FT%H:%M}")
        except (OSError, subprocess.SubprocessError) as exc:
            code, said = 2, str(exc)
        if code:
            raise Failed("in use", job.EXIT_BUSY, (f"the machine is not free until {until:%H:%M} ({said})" if code == 1 else
                                                   f"whether the machine is free until {until:%H:%M} could not be read ({said})")
                         + "; nothing was entered")

    def may_wait(self):
        """Minutes from now that the measurement's row may wait for the machine: on a release morning no longer than its hours allow, and
        in clear_hours only until the measurement just fits into them."""
        release = self.new or self.state.get("release_morning") or self.state.get("release_again")
        wait = (release and self.entry["release_mornings"].get("wait_minutes")) or self.entry["wait_minutes"]
        if self.state.get("clear_until") and not self.uncleared:
            left = (datetime.datetime.fromisoformat(self.state["clear_until"]) - now()).total_seconds() / 60 - self.entry["measure"]["minutes"]
            if release or left >= CLEAR_ROOM:       # a weekday's row that an earlier firing left may run after the hours, as without the command
                wait = max(0, min(wait, int(left)))
        return wait

    def wait(self):
        """Until the measurement ends. Limits: the wait for the machine, then the length the list may take."""
        names, begun, running, unread, last = self.state["names"], time.monotonic(), None, 0, ""
        limit = self.may_wait()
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
                left, words = self.take_back()
                raise Failed("download", job.EXIT_DEVICE, "the model files or the engines could not be fetched" + (", or the machine was not cleared" * bool(self.clear and self.new)) + "; the machine "
                             f"was not taken; {words}", keep=bool(left))
            if state == "running" and running is None:
                running = time.monotonic()
            clock = time.monotonic()
            if running is None and clock - begun > limit * 60 and not self.uncleared and self.refused():
                limit = self.may_wait()
            if running is None and clock - begun > limit * 60:
                # A row that starts between the two reads is not withdrawn: it runs, and is waited for.
                if self.queue.withdraw(names["measure"]):
                    left, words = self.take_back()
                    raise Failed("queue", job.EXIT_BUSY, f"the queue did not give the machine within "
                                 f"{limit} minutes; {words}", keep=bool(left))
                if clock - begun > 2 * max(limit, 15) * 60:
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
            harness_stamp=host.get("harnessStamp"), system_build=host.get("systemBuild"), releases=self.state.get("releases"),
            **{what: self.state[what] for what in ("release_morning", "release_again", "trial") if self.state.get(what)})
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
            shutil.rmtree(kept, ignore_errors=True)   # the same folder, of a firing that ended before it said so
            os.rename(folder, kept)
            cause = "alone" if session["verdict"] == "ABORTED" else "drift"
            raise Failed(cause, job.EXIT_ABORTED, f"no numbers: {session['reason']}; the folder is kept in "
                         f"{kept.relative_to(ROOT)}")
        missing = session["cells_expected"] - session["cells_with_records"]
        if missing > 0:
            failures = folder / "FAILURES.txt"
            first = failures.read_text().splitlines()[0].removeprefix("FAIL ") if failures.exists() else "no reason is written"
            slot = None if self.lists_this_week() else job.next_firing(job.slot_times(self.schedule, KEY), self.at)
            again = slot and monday(slot) == monday(self.at)
            counts += (f"; {missing} without a number ({job.one_line(first, 160)}" + (f"; and {missing - 1} more" if missing > 1 else "")
                       + "): " + (f"the list is measured again {slot:%a %F %H:%M}" if again else "they stay so this week"))
        job.note_posts(KEY, [([f"results/raw/{campaign}"], [])])
        os.rename(folder, self.raw / campaign)
        return f"ok: {counts}; {session['own_anchor']}"

    def run(self):
        """-> (words, campaign folder from the checkout's root or "")."""
        old = self.state.get("campaign")
        if old and (self.raw / old).is_dir():   # an earlier firing ended between bringing this list home and saying so
            old = None
            if not self.args.dry_run:
                self.save(campaign=None, names=None, failures={}, since=None)
        there = old and self.queue.state(self.state["names"]["measure"])
        going = old and there in ("waiting", "running", "done", None)
        blocked = [c for c, n in (self.state.get("failures") or {}).items() if n >= TRIES]
        blocked = blocked and f"not tried: waits for a person since {self.state.get('since')} ({', '.join(blocked)})"
        only, by_hand = getattr(self.args, "release_morning", False), getattr(self.args, "device", None) != "auto"
        here = None
        if not self.rehearse and (self.entry.get("release_mornings") or {}).get("on"):
            here = release_morning.Morning(self.schedule, KEY, self.entry, {self.cells: named_releases(self.cells)}, self.at)
        if only and not here:
            raise release_morning.Nothing("the release mornings of this machine are off (ops/dashboard-v1/schedule.json)")
        if going and (self.state.get("release_morning") or self.state.get("release_again")):
            self.new = here
        elif going and only and there != "done":
            raise release_morning.Nothing(f"{old}, a list of the weekday, is still in the queue: the weekday's next firing goes on with it")
        elif not going and not self.rehearse:
            done = self.done_this_week()
            wants = here and (here.due or here.again)
            if only or (done and wants and not by_hand):
                self.ask(here, blocked)
            elif done and not wants:
                self.free = not blocked
                return f"nothing due: this week's list is {done}", ""
            if here and here.again and not here.asks and (self.new or done and not here.due):
                lines = [line.split("#", 1)[0].strip() for line in (ROOT / self.cells).read_text().splitlines()]
                rows = [parse_line(row) for _, group in release_morning.again_rows(here.moved, filter(None, lines)) for row in group]
                self.again, self.waits = here.again, here.due.get(self.cells, {})
                self.pairs = [":".join(filter(None, (*row[1:4], row[4].get("beside")))) for row in rows]
        if blocked and not self.rehearse:
            raise Failed(None, job.EXIT_CONFIG, blocked)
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
        try:
            ended = self.wait()
        finally:
            self.refused()
        session, folder = self.collect(ended)
        words = self.close(session, folder)
        if self.new:
            words += f"; on a release morning ({release_morning.said(self.state.get('release_morning'), self.state.get('release_again'))})"
        self.save(campaign=None, names=None, failures={}, since=None)
        return words, "" if self.rehearse else f"results/raw/{folder.name}"

    def failed(self, exc):
        """The words of a firing that failed: what stopped, what is left, what comes next."""
        if exc.cause is None or self.args.dry_run or self.rehearse:
            return str(exc)
        failures = dict(self.state.get("failures") or {})
        failures[exc.cause] = failures.get(exc.cause, 0) + 1
        kept = {} if exc.keep else dict(campaign=None, names=None)
        if self.new:    # a new release never costs the week one of its tries
            self.save(**kept)
            exc.code, exc.verdict, words = self.new.missed(str(exc), exc.code)
            return words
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
    real = not args.dry_run and not getattr(args, "rehearse", False)
    if not args.dry_run:
        job.open_log(KEY)
    job.NO_POST, job.TRIAL = args.no_post, getattr(args, "trial", False)
    started, clock = now(), time.monotonic()
    code, campaign, one, verdict = job.EXIT_OK, "", None, None
    other = None if args.dry_run else job.device_lock(KEY)
    owed = job.owed_posts(KEY) if real and not other else []   # one at work is still at its own post
    try:
        if other:
            raise Failed(None, job.EXIT_BUSY, f"another firing is at work (pid {other})")
        try:
            paths = json.loads(Path(job.LOCAL_PATHS).read_text())
        except (OSError, ValueError):
            paths = {}
        one = Firing(schedule, entry, paths, args)
        words, campaign = one.run()
    except release_morning.Nothing as exc:
        verdict, words = job.NOTHING, str(exc)
    except Failed as exc:
        words = one.failed(exc) if one else str(exc)
        code, verdict = exc.code, exc.verdict
    except Exception as exc:  # noqa: BLE001 - every firing leaves its line
        fault = Failed("fault", job.EXIT_CONFIG, f"{type(exc).__name__}: {exc}", keep=True)
        words = one.failed(fault) if one else str(fault)
        code, verdict = fault.code, fault.verdict
    if real and one and "answers" in entry:
        try:
            one.collect_answers()
        except Exception as exc:
            one.free = False
            one.answer_notes.append(f"could not bring home the counts ({exc})")
        if one.free_mornings:
            try:
                one.clean_answers()
            except Exception as exc:
                one.answer_notes.append(f"could not remove the old count folders ({exc})")
    post = real and (campaign or owed or one and one.counts)
    if one and one.free and one.free_mornings and args.device == "auto" and not job.TRIAL and code == job.EXIT_OK:
        try:
            if post:   # the new kit comes from HEAD and should know the counts that just came home
                post = False
                job.post_owed(KEY, gate={} if args.no_post else job.phone_gate_env(entry, args, after_release=True))
            one.free_count()
        except Exception as exc:
            one.answer_notes.append(f"could not start the count ({exc})")
    if one and one.answer_notes:
        words += "; " + "; ".join(one.answer_notes)
    if one and one.uncleared:   # behind a number, before a reason: the end of a line is what the morning report shows
        words = f"{words}; {one.uncleared}" if code == job.EXIT_OK else f"{one.uncleared}; {words}"
    verdict, words = verdict or job.VERDICT_NAME[code], words + (one.renamed if one else "") + job.owed_words(owed)
    if real:
        job.ledger(dict(started=f"{started:%F %T}", ended=time.strftime("%F %T"), device=KEY, campaign=campaign,
                        verdict=verdict, reason=job.one_line(words, len(words) if one and one.answer_notes else 400), exit=code,
                        minutes=round((time.monotonic() - clock) / 60, 1), attempt=1))
    job.log(f"=== done: {verdict} ({words}) exit {code}")
    if post:
        job.post_owed(KEY, [campaign] if campaign else [],
                      gate={} if args.no_post else job.phone_gate_env(entry, args, after_release=True))
    return code


def leftover(schedule, args):
    """The shared nightly firing has nothing to do here: what a firing left is taken up at the column's next own slot
    (Firing.run), and the phones' night does not wait for it."""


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

"""Where a walk's sessions come from: records on disk (replay), one cloud phone (ddp:<id>) or an attached phone
(adb:<key of ops/dashboard-v1/schedule.json>). On a phone every session is one run of android/ddp/turns_unit.sh: all its
builds on one unit, in turns, with the row's own command, model file and prompt.
"""
import argparse
import copy
import datetime
import glob
import itertools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time

from . import builds, judge, launches
from .walk import Halt, Needs

ROOT = launches.ROOT
WRAPPER = os.path.join(ROOT, "android", "ddp", "turns_unit.sh")
DEVICE_ROOT, DEVICE_OUT = "/data/local/tmp/llmbench/turns", "/data/local/tmp/llmbench/turns-out"
FILES_PER_JOB = 50
START_S = 900       # on top of the launches: pushes, sha256 of the model, the pull
COOL_S = 45
SPARE_S = 600       # and a session gets this much more before the service ends it
AROUND_MIN = 3      # pushing and pulling files, beside a job's own time limit (cloud_week/cloud.py, MARGIN_MIN)
MAX_DOLLARS = 20.0  # what a search on a cloud phone may cost when nobody says more
CAPWAIT_S = 120     # an attached phone: the wait before a launch for its clock ceilings
ANSWER_S = 120      # an attached phone answers a question within this time


def in_one_state(session, arms, nth, metric):
    """The session with only the launches of one state of the engine's caches counted, the state all the builds have
    most launches in; None when there is none with two launches of each."""
    count = {}
    for x in session["launches"]:
        # a launch that wrote the caches is one more with the caches built
        if x["arm"] in arms and x["kind"] in "mw" and launches.value(x, metric, nth) is not None:
            count.setdefault(x["state"].get("cache"), {}).setdefault(x["arm"], []).append(x)
    full = {k: min(len(v[a]) for a in arms) for k, v in count.items() if k in ("built", "loaded") and all(a in v for a in arms)}
    if not full or max(full.values()) < 2:
        return None
    keep = max(full, key=full.get)
    out = copy.deepcopy(session)
    for x in out["launches"]:
        if x["kind"] in "mw":  # o = in another state: kept in the record, not counted
            x["kind"] = "m" if x["state"].get("cache") == keep else "o"
    out["id"] += f", launches with the caches {keep}"
    return out


class Replay:
    """Sessions already on disk: folders of turn sessions (NN-<kind>-<build>.txt) or campaign folders of the bench.
    names = {name in the records: build label, or {"label", "note"}}, for records that name a build in another way; the
    note says what the build is when it is a stand-in, and is repeated in the result."""
    replay, billed = True, False

    def __init__(self, folders, case, names=None, base=None):
        self.name, self.base, self.case = "replay", base or os.path.commonpath([os.path.abspath(f) for f in folders]), case
        self.found, self.notes, self.skip = [], {}, set()  # skip = sessions that may not answer the present question
        campaigns = []
        for folder in folders:
            got = launches.turn_sessions(folder, case["backend"])
            self.found += got
            campaigns += [] if got else [folder]
        # together: the bench can keep the builds of one hold in a campaign each
        self.found += launches.campaign_sessions(campaigns, case["backend"], case.get("model"), case.get("task")) if campaigns else []
        for old, new in (names or {}).items():
            label = new["label"] if isinstance(new, dict) else new
            if isinstance(new, dict) and new.get("note"):
                self.notes[label] = new["note"]
            for s in self.found:
                for x in s["launches"]:
                    x["arm"] = label if x["arm"] == old else x["arm"]

    def candidates(self, labels, fresh):
        out = []
        for s in self.found:
            if s["id"] in self.skip:
                continue
            use = in_one_state(s, labels, self.case["pass"], self.case["metric"]) if fresh else s
            if not use:
                continue
            order = [x["arm"] if x["kind"] == "m" and launches.value(x, self.case["metric"], self.case["pass"]) else None for x in use["launches"]]
            if all(judge.in_turns(order, a, b) for i, a in enumerate(labels) for b in labels[i + 1:]):
                out.append((sum(order.count(a) for a in labels), use))
        return [s for _, s in sorted(out, key=lambda p: -p[0])]

    def rounds(self, builds_, asked, out):
        return asked

    def has(self, labels):
        return bool(self.candidates(labels, False))

    def stand_in(self, s):
        label = builds.label_of(s)
        known = any(x["arm"] == label for f in self.found for x in f["launches"])
        return {"result": "on record" if known else "not built", "note": self.notes.get(label)}

    def sessions(self, question, arms, order, fresh, again, out):
        labels = [a["label"] for a in arms]
        got = self.candidates(labels, fresh)
        if again >= len(got):
            if self.skip:
                raise Needs(question, labels, "the records hold no second session of it")
            late = [s["id"] for s in self.found if set(labels) <= {x["arm"] for x in launches.measured(s)}]
            raise Needs(question, labels, "the records hold none" + (f" ({', '.join(late)} holds them, not in turns or not in one "
                                                                       "state)" if late and not got else " that is left" if got else ""))
        return [got[again]] + got[:again] + got[again + 1:]


# ---------------------------------------------------------------- phones

def engine_files(arm, bin_dir):
    """The files of one build, checked: a published archive is fetched into bin_dir when it is not there."""
    folder = arm.get("folder") or builds.fetch(arm, bin_dir)
    return folder, builds.checked_files(folder)


class Row:
    """The cells row a phone session runs, as android/ddp/run_ddp.py plans it: command, model file, prompt."""

    def __init__(self, cells_text, device, plan):
        self.text, self.device, self.plan_of = cells_text, device, plan
        self.cool = int((re.findall(r" cooldown=(\d+)", cells_text) or [COOL_S])[0])
        self.job = None

    def read(self):
        if self.job is None:
            p = self.plan_of(self.text, self.device)
            if len(p["jobs"]) != 1:
                raise Halt("usage", f"the route plans {len(p['jobs'])} jobs for the row (skips: {[r for _, r, _ in p['skips']]})")
            self.job, self.entry = p["jobs"][0], p["device"]
            if self.job["binname"] != builds.TOOL:
                raise Halt("usage", f"the row runs {self.job['binname']}, a walk builds {builds.TOOL}")
        return self.job

    def command(self):
        job = self.read()
        command = job["command"].replace(f"./{builds.TOOL}", f"@DIR@/{builds.TOOL}").replace(job["modelDevice"], "@MODEL@")
        if "@DIR@" not in command or "@MODEL@" not in command:
            raise Halt("usage", f"the row's command has another form than expected: {job['command']}")
        return command

    def push(self):
        return [f for f in self.read()["push"] if f["kind"] in ("model", "prompt")]


    def fetch(self, need):
        """Before a session: a model file this computer does not hold is downloaded, the very one that was measured. A plan does without.
        need: "local" for an attached phone, "sha256" for the lab, whose bucket may have the file by that name already."""
        if all(f[need] for f in self.push()):
            return
        import run_ddp
        model, opts = self.job["cell"]["model_id"], self.job["cell"]["opts"]
        print(f"  {model} {opts['file']} is not on this computer: downloading it", flush=True)
        try:
            run_ddp.model_file(model, opts["file"], False, opts.get("revision"))
        except SystemExit as exc:
            raise Halt("usage", str(exc))
        self.job = None
        if not all(f[need] for f in self.push()):
            raise Halt("usage", f"{model} {opts['file']} was downloaded, and the plan still does not find it")


def legs_of(order):
    """The launches of a session: every build writes its caches once, then the measured ones in turns."""
    first = []
    for label in order:
        if label not in first:
            first.append(label)
    return [f"w:{a}" for a in first] + [f"m:{a}" for a in order]


LAUNCH_S = 900      # one launch at most


def unit_budget(legs, leg, capwait):
    """Seconds after which a session's script starts no launch any more."""
    return len(legs) * (leg + capwait) + 600


def unit_args(row, order, fresh, capwait, leg):
    legs = legs_of(order)
    job = row.read()
    return legs, [f"--output_dir={DEVICE_OUT}", f"--legs={','.join(legs)}", f"--root={DEVICE_ROOT}", f"--model={job['modelDevice']}",
                  f"--cool={row.cool}", f"--timeout={min(LAUNCH_S, 6 * leg)}", f"--budget={unit_budget(legs, leg, capwait)}",
                  f"--mask={job['mask'] or 'none'}", f"--capwait={capwait}", f"--fresh={int(fresh)}", f"--command={row.command()}"]


class Phone:
    replay, base, billed = False, None, False

    def rounds(self, builds_, asked, out):
        """How many rounds a session of so many builds gets when the walk asks for this many."""
        return asked

    def has(self, labels):
        return True

    def stand_in(self, s):
        return None

    def within_reach(self, arm):
        """A published build that can be put on a phone: its folder is here or its archive can be fetched."""
        return bool(arm.get("folder") or arm.get("archive"))

    def leg(self, out=None):
        """Seconds of one launch with its rest: a quarter more than the longest of this walk's own sessions (they lie beside
        out), before the first one what the row took in the records of these versions."""
        seen = []
        for s in launches.turn_sessions(os.path.dirname(out), self.case["backend"]) if out else ():
            at = [x["start"] for x in s["launches"]]
            seen += [b - a for a, b in zip(at, at[1:]) if a and b and b > a]
        return round(1.25 * max(seen)) + 10 if seen else round(self.row.read()["estimate"]["elapsedSeconds"]) + self.row.cool + 10

    def session_of(self, out):
        got = launches.turn_sessions(out, self.case["backend"])
        if len(got) != 1:
            raise Halt("route", f"{out}: {len(got)} sessions came back, not one")
        if not launches.measured(got[0]):
            raise Halt("route", f"{out}: no measured launch came back (progress.txt says why)")
        return got


def cloud_money():
    """(what a minute of a cloud phone costs now, the function that reads from a report how many were billed): the cloud week holds both."""
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cloud_week")
    if folder not in sys.path:
        sys.path.append(folder)
    import cloud
    import settings
    return settings.price_of({"dollars_per_minute": None}, time.time()), cloud.billed_minutes


def ended_in_error(ddp):
    """Whether the service ended the session of this folder in an error: it measured nothing and never will."""
    try:
        with open(os.path.join(ddp, "operation-1.json"), encoding="utf-8") as fh:
            answer = json.load(fh)
    except (OSError, ValueError):
        return False
    return isinstance(answer, dict) and bool(answer.get("done") and answer.get("error"))


class Ddp(Phone):
    """One job on one unit of the cloud phone pool, through android/ddp/run_ddp.py's own upload, session and pull."""
    billed = True

    def __init__(self, device, case, row, bin_dir, project=None, bucket=None, endpoint=None, session_timeout=10800, max_dollars=MAX_DOLLARS):
        import run_ddp
        self.d, self.device, self.case, self.row, self.bin_dir = run_ddp, device, case, row, bin_dir
        self.name, self.project, self.bucket = f"ddp:{device}", project, bucket
        self.max_dollars, (self.price, self.billed_minutes) = max_dollars, cloud_money()
        self.endpoint, self.limit = endpoint or "https://devicerun.googleapis.com/v1alpha", session_timeout

    def rounds(self, builds_, asked, out):
        """As many as one job can hold, two at least: a walk that needs more launches takes them in another session."""
        each = self.leg(out) + self.row.entry["cpucapWait"]
        fit = int(((self.d.JOB_TIMEOUT_CAP - START_S) / each - builds_) // (2 * builds_))
        return min(asked, max(fit, 2))

    def longest(self, launches_, leg):
        """Seconds after which the service ends a session of so many launches, whatever hangs there."""
        return min(self.d.JOB_TIMEOUT_CAP, launches_ * (leg + self.row.entry["cpucapWait"]) + START_S + SPARE_S)

    def worst(self, job):
        """Dollars: the most that a session of this one job can cost."""
        return (job["executionTimeout"] / 60 + AROUND_MIN) * self.price

    def spent(self, out):
        """Dollars of this search's sessions, those that ended in an error too: the minutes that the platform billed. Where no report tells
        them, a session counts with the most it could cost."""
        def read(*path):
            try:
                with open(os.path.join(*path), encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                return {}
        total = 0.0
        for made in glob.glob(os.path.join(glob.escape(os.path.dirname(out)), "*", "ddp*", "operation-create-1.json")):
            folder = os.path.dirname(made)
            minutes = self.billed_minutes(read(folder, "session-1.json").get("sessionReport") or {})
            try:
                action = read(folder, "request-1.json")["sessionConfig"]["jobConfigs"][0]["action"]["androidNativeBinary"]
                limit = int(action["executionTimeout"].rstrip("s"))
            except (KeyError, IndexError, ValueError):
                limit = self.d.JOB_TIMEOUT_CAP
            total += minutes * self.price or self.worst({"executionTimeout": limit})
        return total

    def afford(self, job, question, out):
        """Before a session is started: it must fit under the limit even if it runs until the service ends it. The words name no higher
        limit: how much a search may cost is not for this tool to propose."""
        spent, most = self.spent(out), self.worst(job)
        if spent + most > self.max_dollars + 1e-9:
            raise Halt("dollars", f"{spent:.2f} dollars spent, and the next session can take it to {spent + most:.2f}, past the limit of {self.max_dollars:g} "
                                  "(--max-dollars). Nothing more is started. A person decides whether this search may cost more; with the limit they "
                                  f"set, the same command goes on from here. The next question is: {question}")

    def item(self, path, sha, device, kind, folder):
        name = os.path.basename(path)
        return {"kind": kind, "local": path, "name": name, "bytes": os.path.getsize(path) if os.path.isfile(path) else None,
                "sha256": sha, "device": device, "object": f"{self.d.INPUTS}/{folder}/{sha}/{name}"}

    def plan(self, arms, order, fresh, name, files, out=None):
        """The request of one session. files = {label: (folder, {file: sha256})}."""
        push = list(self.row.push())
        for a in arms:
            folder, have = files[a["label"]]
            push += [self.item(os.path.join(folder, f), sha, f"{DEVICE_ROOT}/{a['label']}/{f}", "engine", "engines/litert-lm/turns")
                     for f, sha in sorted(have.items())]
        if len(push) > FILES_PER_JOB:
            raise Halt("route", f"{len(push)} files for one job, the service takes {FILES_PER_JOB}")
        wrapper = self.item(WRAPPER, builds.sha256_file(WRAPPER), "", "wrapper", "wrapper")
        leg = self.leg(out)
        legs, argv = unit_args(self.row, order, fresh, self.row.entry["cpucapWait"], leg)
        seconds = len(legs) * (leg + self.row.entry["cpucapWait"]) + START_S
        job = {"index": 1, "displayName": self.d.display_name(name), "deviceId": self.device, "wrapper": wrapper, "push": push, "args": argv,
               "executionTimeout": self.longest(len(legs), leg),
               "labels": {"harness": "edge-llm-bench", "campaign": self.d.label_value(name)}}
        if seconds > self.d.JOB_TIMEOUT_CAP:
            raise Halt("route", f"{len(legs)} launches take about {seconds // 60} minutes, a job may take {self.d.JOB_TIMEOUT_CAP // 60}")
        return {"jobs": [job], "minutes": round((len(legs) * leg + 300) / 60), "launches": len(legs)}

    def sessions(self, question, arms, order, fresh, again, out):
        d = self.d
        args = argparse.Namespace(endpoint=self.endpoint, project=self.project or os.environ.get("BENCH_DDP_PROJECT") or d.active_gcloud_project(),
                                  bucket=self.bucket or os.environ.get("BENCH_DDP_BUCKET"), poll_seconds=60)
        if not args.project:
            raise Halt("usage", "no Cloud project: --project, BENCH_DDP_PROJECT or `gcloud config set project <id>`")
        args.bucket = (args.bucket or f"gs://{args.project}-devicerun").rstrip("/")
        self.row.fetch("sha256")
        name = f"{self.case['name']}-{os.path.basename(out)}"
        ddp = os.path.join(out, "ddp")
        if ended_in_error(ddp):  # nothing to take up: what is left of it goes aside, and this start asks for a new one
            os.rename(ddp, next(p for p in (f"{ddp}-error-{n}" for n in itertools.count(1)) if not os.path.exists(p)))
        started = os.path.join(ddp, "operation-create-1.json")
        saved, d.OUTPUT_DIR = d.OUTPUT_DIR, DEVICE_OUT
        try:
            p = self.plan(arms, order, fresh, name, {a["label"]: engine_files(a, self.bin_dir) for a in arms}, out)
            s = {"index": 1, "displayName": name, "jobs": p["jobs"], "request": d.request_body(d.display_name(name), p["jobs"], args.bucket)}
            operation = None
            if os.path.isfile(started):  # a session that was started before this process broke off runs on in the cloud
                with open(started, encoding="utf-8") as fh:
                    operation = json.load(fh)["name"].replace(d.PROJECT_PLACEHOLDER, args.project)  # stored without its name
            else:
                self.afford(p["jobs"][0], question, out)
                os.makedirs(ddp, exist_ok=True)
                d.store(os.path.join(ddp, "request-1.json"), s["request"], args)
                d.write_json(os.path.join(ddp, "builds.json"), {a["label"]: {k: a.get(k) for k in ("commit", "spec", "clang", "ndk")} for a in arms})
                d.ensure_uploaded({"jobs": p["jobs"], "sessions": [s]}, args.bucket)
            d.run_session(s, out, args, operation=operation)
        except SystemExit as exc:
            raise Halt("route", str(exc) + ("; it measured nothing, and the same command asks for a new session" if ended_in_error(ddp) else ""))
        finally:
            d.OUTPUT_DIR = saved
        return self.session_of(out)


class Ends:
    """While an attached phone measures for this process: a TERM and a closed terminal end it the way Ctrl-C does, by an
    exception, so that the phone is seen to first (`with`: nothing interrupts that)."""

    def __init__(self):
        names = ("SIGINT", "SIGTERM", "SIGHUP") if threading.current_thread() is threading.main_thread() else ()
        self.was = {s: signal.getsignal(s) for s in (getattr(signal, n, None) for n in names) if s}
        for s, handler in self.was.items():
            if handler == signal.SIG_DFL:
                signal.signal(s, self.end)

    @staticmethod
    def end(number, _frame):
        raise SystemExit(128 + number)

    def __enter__(self):
        for s in self.was:
            signal.signal(s, signal.SIG_IGN)

    def __exit__(self, *_):
        for s, handler in self.was.items():
            signal.signal(s, handler)


class Adb(Phone):
    """An attached phone, under the hold every driver of this bench takes. The unit script runs on in the phone when the
    cable drops or this process is killed, and the next call picks its files up. When this process ends a session itself
    (its time is over, an error, Ctrl-C, a TERM), the script is stopped before the phone goes back: between two launches
    nobody else can see that the phone is measuring."""

    def __init__(self, key, case, row, bin_dir, release_by=None):
        import dashboard_job
        import device_ids
        self.j, self.key, self.case, self.row, self.bin_dir, self.release_by = dashboard_job, key, case, row, bin_dir, release_by
        self.name = f"adb:{key}"
        with open(dashboard_job.SCHEDULE, encoding="utf-8") as fh:
            self.schedule = json.load(fh)
        device_ids.merge(self.schedule["devices"])
        self.dev = self.schedule["devices"].get(key)
        if not self.dev or self.dev.get("platform") != "android":
            raise Halt("usage", f"--route adb:{key}: not an Android device of ops/dashboard-v1/schedule.json")
        dashboard_job.register_devices(self.schedule)

    def adb(self, *argv, timeout=None, check=True):
        try:
            r = subprocess.run(["adb", "-s", self.dev["serial"], *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               timeout=timeout or ANSWER_S)
        except subprocess.TimeoutExpired:
            if check:
                raise Halt("route", f"adb {' '.join(argv[:2])}: no answer in {timeout or ANSWER_S} s")
            return ""   # no answer yet
        if check and r.returncode:
            raise Halt("route", f"adb {' '.join(argv[:2])}: {(r.stderr or r.stdout).strip()[-200:]}")
        return r.stdout

    def put(self, local, device):
        want = builds.sha256_file(local)
        if want not in self.adb("shell", f"sha256sum {shlex.quote(device)} 2>/dev/null || true", timeout=300):
            self.adb("shell", f"mkdir -p {shlex.quote(os.path.dirname(device))}")
            self.adb("push", local, device, timeout=1800)
            if want not in self.adb("shell", f"sha256sum {shlex.quote(device)}", timeout=300):
                raise Halt("route", f"{device}: not the bytes pushed")

    def running(self):
        """{pid: command} of what runs on the phone out of a session's folders; None when the phone does not say."""
        said = self.adb("shell", "{ ps -A -o PID,ARGS || ps -A -o pid,args; } 2>/dev/null && echo asked", check=False).splitlines()
        if not said or said[-1].strip() != "asked":
            return None
        rows = [line.split(None, 1) for line in said[:-1]]
        return {r[0]: r[1] for r in rows if len(r) == 2 and r[0].isdigit() and (DEVICE_ROOT in r[1] or DEVICE_OUT in r[1])}

    def settle(self, until):
        """Stop what still runs of a session on the phone -> True when the phone has said that nothing does. As long as it
        does not say so the caller waits here and the phone stays held, at most to `until`."""
        told, sig = False, "TERM"
        while True:
            left = self.running()
            if left == {}:
                return True
            if left:
                # the script before its engine, or it starts the next launch
                pids = sorted(left, key=lambda p: os.path.basename(WRAPPER) not in left[p])
                print(f"  stopping the session's script on {self.key} ({sig} {' '.join(pids)})", flush=True)
                self.adb("shell", f"kill -{sig} {' '.join(pids)}", check=False)
                sig = "KILL"
            elif not told:
                told = True
                print(f"  {self.key} does not answer, and a session may still be measuring on it: it stays held until it answers and the "
                      f"session is stopped, or until {time.strftime('%H:%M', time.localtime(until))}, when the session has ended by itself",
                      flush=True)
            if time.time() > until:
                print(f"  {self.key} " + (f"still runs {' '.join(left)} of the session" if left else "never answered: the session was not "
                                          "stopped, its own time is over"), flush=True)
                return False
            time.sleep(2 if left else 20)

    def cable_lock(self):
        """The one-driver-a-phone lock of android/bench/run_campaign.py, on a computer without a hold program (hold_cli of the schedule)."""
        import fcntl    # not on Windows, where this module is still read
        path = os.path.join(os.environ.get("BENCH_LOCK_DIR") or "/tmp", f"edge-llm-bench-android-{self.dev['serial']}.lock")
        lock = open(path, "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise Halt("route", f"another driver is on phone {self.key}")
        print(f"  no other command of this bench can use the phone meanwhile ({path})", flush=True)
        return lock

    def own_end(self, legs, leg):
        """When a session that starts now has ended by its own budget, whatever happens to this process."""
        return time.time() + unit_budget(legs, leg, CAPWAIT_S) + CAPWAIT_S + LAUNCH_S + self.row.cool + 60

    def sessions(self, question, arms, order, fresh, again, out):
        missing = self.j.missing_id(self.dev)
        if missing:
            raise Halt("usage", missing)
        self.row.fetch("local")
        leg = self.leg(out)
        legs, argv = unit_args(self.row, order, fresh, CAPWAIT_S, leg)
        token = f"{self.case['name']}-{os.path.basename(out)}"
        end = datetime.datetime.now() + datetime.timedelta(seconds=len(legs) * leg + START_S)
        back = self.j.release_deadline(self.dev, datetime.datetime.now(), self.release_by)
        if back and end > back:
            raise Halt("route", f"the session would end about {end:%H:%M}, after the phone's release_by {back:%H:%M}")
        hold, lock, at_work, ends = None, None, False, Ends()
        try:
            self.j.check_holds(self.dev, False)
            hold = self.j.hold_acquire(self.schedule, self.dev)
            if not hold:
                lock = self.cable_lock()
            mine = self.adb("shell", f"cat {DEVICE_OUT}/token 2>/dev/null || true").strip() == token
            if not mine:
                # the script of a search that was killed measures on after its hold is gone
                at_work, own_end = True, time.time() + 60       # until the phone has said that nothing runs
                if not self.settle(own_end):
                    raise Halt("route", f"an earlier session still runs on {self.key} and cannot be stopped")
                at_work = False
                self.adb("shell", f"rm -rf {DEVICE_ROOT} {DEVICE_OUT}; mkdir -p {DEVICE_ROOT} {DEVICE_OUT}")
                for f in self.row.push():
                    self.put(f["local"], f["device"])
                for a in arms:
                    folder, have = engine_files(a, self.bin_dir)
                    for f in have:
                        self.put(os.path.join(folder, f), f"{DEVICE_ROOT}/{a['label']}/{f}")
                self.put(WRAPPER, f"{DEVICE_OUT}/turns_unit.sh")
            at_work, own_end = True, self.own_end(legs, leg)
            if not mine:
                self.adb("shell", f"echo {token} > {DEVICE_OUT}/token; nohup sh {DEVICE_OUT}/turns_unit.sh "
                                  f"{' '.join(shlex.quote(x) for x in argv)} > /dev/null 2>&1 < /dev/null &")
            limit = time.time() + len(legs) * (leg + CAPWAIT_S) + START_S
            while not re.search(r"^\d+ (end|not started)", self.adb("shell", f"cat {DEVICE_OUT}/progress.txt 2>/dev/null || true", check=False), re.M):
                if time.time() > limit:
                    raise Halt("timeout", f"the session on {self.key} did not end in time; its files stay on the phone")
                time.sleep(20)
            at_work = False
            os.makedirs(out, exist_ok=True)
            self.adb("pull", f"{DEVICE_OUT}/.", out, timeout=600)
            self.adb("shell", f"rm -rf {DEVICE_ROOT} {DEVICE_OUT}")
        except (self.j.Busy, self.j.NotReady) as exc:
            raise Halt("route", str(exc))
        finally:
            with ends:
                if at_work and self.settle(own_end):
                    self.adb("shell", f"rm -f {DEVICE_OUT}/token", check=False)     # stopped: nothing to pick up
                if hold:
                    self.j.hold_release(hold)
                if lock:
                    lock.close()
        return self.session_of(out)


class Nothing(Phone):
    """A dry run: it answers no question, so the walk stops at the first one that has no answer on record."""

    def __init__(self, name):
        self.name = name

    def stand_in(self, s):
        return {"result": "not built"}

    def sessions(self, question, arms, order, fresh, again, out):
        raise Needs(question, [a["label"] for a in arms])


# ---------------------------------------------------------------- the builds of a search

class Host:
    """The build host behind Walk.own: start, wait, copy here."""

    def __init__(self, linux, into, limit=7200, poll=30, say=print):
        self.linux, self.into, self.limit, self.poll, self.say = linux, into, limit, poll, say

    def make(self, s):
        if self.linux is None:
            raise Halt("usage", "this step needs a build: name the machine for it (--build-host, --build-work, --build-ndk)")
        t0 = time.time()
        self.linux.start(s)
        while True:
            state = self.linux.state(s)
            if state:
                break
            if time.time() - t0 > self.limit:
                raise Halt("timeout", f"{builds.label_of(s)}: no end after {self.limit // 60} minutes; it runs on, start the walk again later")
            time.sleep(self.poll)
        code, tail = state[0], builds.nobody(state[1])      # it goes into the record
        if code == 2:       # the folder or the call, not the commit
            self.linux.forget(s)
            raise Halt("usage", f"{builds.label_of(s)}: " + next((x for x in tail.splitlines() if x.startswith("ERROR")), tail.strip()[-300:]))
        took = round(time.time() - t0)
        if code:
            why = {3: "the commit does not come out cleanly"}.get(code, f"the build ended with {code}")
            return {"result": "failed", "why": why, "tail": tail[-1500:], "seconds": took}
        folder = self.linux.bring(s, self.into)
        f = builds.own_facts(s, folder)
        return {"result": "built", "folder": folder, "clang": f["clang"], "ndk": f["ndk"], "tool": f["tool"], "libs": f["libs"], "seconds": took}

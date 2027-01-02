#!/usr/bin/env python3
"""Offline tests of how a firing of the weekly job begins (dashboard_job.begin_on_main): on origin/main, or as it is and saying so.

  python3 scripts/dashboard_job_forward_selftest.py

The real command runs in a small checkout of its own whose origin is a bare repository here; no phone, no network."""
import contextlib
import csv
import datetime
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest import mock

import dashboard_job
import night_plan
import dashboard_post

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("scripts", "android/bench", "android/ddp", "android/scripts", "ops", "matrices", "devices", "methodology", "prompts/text")
FILES = ("android/engine-pins.json", "android/phone-settings.json", "environment.lock.json", ".gitignore", "bench")
EVENING = ("auto", "--only", "s26", "--evening-send")
CELLS_REL = "matrices/dashboard-text-v1.cells"
MARK = '\nif __name__ == "__main__":\n    FROM_COMMAND_LINE = True\n'


RUN = dict(schemaVersion=1, runtime="litert-lm-cpu", engineVersion="v1", model=dict(id="a/model", quantization="int4"), task="chat",
           timestamp="2026-12-24T00:00:00Z", device=dict(modelIdentifier="x", systemName="Android"), metrics=dict(decodeTokensPerSecond=1.0))


def run(*command, cwd, env=None):
    p = subprocess.run([str(c) for c in command], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True)
    return p.returncode, p.stdout


def git(where, *args):
    rc, out = run("git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@localhost", *args, cwd=where)
    assert rc == 0, (args, out)
    return out.strip()


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(where):
    rc, out = run(sys.executable, "-B", "scripts/build_summary.py", cwd=where)
    assert rc == 0, out


LAST = 900      # seconds: what has not come by then does not come; a busy computer takes minutes for what a quiet one does in seconds


def measured(where, name):
    """A sitting's run, a newer release that failed beside it, a quality report and a verdict
    NAME, and the files built from all that lies there, as ./bench matrix leaves them."""
    put(where / f"results/raw/{name}/app-path-android/run1.json", json.dumps(dict(RUN, id=name, task=f"chat-{name}")))
    put(where / f"results/raw/{name}/app-path-android/FAILURES.txt", f"litert-lm-cpu a/model chat-{name} beside=v2 rc=139\n")
    put(where / f"results/quality/{name}.json", json.dumps(dict(mode=name, results=[], n=1, ok=1)))
    put(where / f"results/regression-reports/{name}/verdicts.json", json.dumps(dict(verdicts=[dict(cell=name)])))
    build(where)


def built(where):
    return {path: (where / path).read_text(encoding="utf-8") for path in dashboard_post.BUILT}


class World:
    def __init__(self, temp, name):
        base = temp / name
        root = base / "root"
        for folder in FOLDERS:
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__", "local-paths.json", "switch.local.json"))
        for file in FILES:
            shutil.copy(ROOT / file, root / file)
        # no evening window: the evening step ends at once, after its beginning
        text = (root / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8")
        schedule = json.loads(text)
        schedule["evening_send"] = None
        (root / "ops/dashboard-v1/schedule.json").write_text(json.dumps(schedule, indent=1) + "\n", encoding="utf-8")
        # the firings of one minute are there after a second here
        job = (root / "scripts/dashboard_job.py").read_text(encoding="utf-8")
        assert job.count("\nENTERING_S = 10 ") == 1 and job.count(MARK) == 1
        (root / "scripts/dashboard_job.py").write_text(job.replace("\nENTERING_S = 10 ", "\nENTERING_S = 2 "), encoding="utf-8")
        git(base, "init", "-q", "-b", "main", str(root))
        build(root)
        git(root, "add", "-A")
        git(root, "commit", "-qm", "Tree")
        self.origin, self.top, self.other = base / "origin.git", base / "top", base / "other"
        git(base, "clone", "-q", "--bare", str(root), str(self.origin))
        for clone in (self.top, self.other):
            git(base, "clone", "-q", str(self.origin), str(clone))
        self.env = {k: v for k, v in os.environ.items() if k not in ("BENCH_JOB_BEGUN_ON", "DASHBOARD_POST_FF_BRANCHES")}
        self.env["EDGE_LLM_BENCH_DEVICE_IDS"] = str(base / "no-ids.json")   # a firing of these tests reaches no phone of this computer
        put(self.top / ".git/info/exclude", "/ops/autopilot/switch.local.json\n")
        self.push_bench(True)

    def push_bench(self, on):
        """The switch of this checkout: the committed file, and the checkout's own beside it, which wins where the job reads it."""
        put(self.top / "ops/autopilot/switch.local.json", json.dumps(dict(push_bench=on)))
        if not on:
            put(self.top / "ops/autopilot/switch.json", '{"push_bench": false}')

    def push(self, words="NEW CODE"):
        """Somebody pushes a line for the lists and a change of the job's own code."""
        job = self.other / "scripts/dashboard_job.py"
        job.write_text(job.read_text(encoding="utf-8").replace(MARK, f'{MARK}    print("{words}")\n'), encoding="utf-8")
        with open(self.other / "matrices/dashboard-text-v1.cells", "a", encoding="utf-8") as fh:
            fh.write(f"# {words}\n")
        return self.land(words)

    def land(self, words):
        git(self.other, "commit", "-qam", words)
        git(self.other, "push", "-q", "origin", "HEAD:main")
        return git(self.other, "rev-parse", "HEAD")

    def launch(self, *args, **env):
        """As launchd starts a firing: a login shell and ./bench, which stays until the job ends. Its pid had an older ./bench, which was killed."""
        return subprocess.Popen(["bash", "-lc", 'cd "$1" && shift && mkdir -p logs/dashboard-job && : > "logs/dashboard-job/.ended.$$" && '
                                 'exec ./bench dashboard-job "$@"', "firing", str(self.top), *args], env=dict(self.env, **env),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def start(self, *args, new_session=False, **env):
        return subprocess.Popen([sys.executable, "-B", "scripts/dashboard_job.py", *(args or EVENING)], cwd=self.top, env=dict(self.env, **env),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                start_new_session=new_session)

    def fire(self, *args, **env):
        p = self.start(*args, **env)
        return p.communicate(timeout=LAST)[0], p.returncode

    @property
    def head(self):
        return git(self.top, "rev-parse", "HEAD")

    def ledger(self):
        path = self.top / "logs/dashboard-job/ledger.tsv"
        return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t")) if path.exists() else []

    def entries(self):
        return sorted((self.top / "logs/dashboard-job").glob(".job.lock.entering.*"))

    def free(self, name):
        with open(self.top / "logs/dashboard-job" / name, "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
        return True

    def posted(self, name, *more):
        measured(self.other, name)
        git(self.other, "add", "results", *more)
        tip = self.push(f"CODE WITH {name}")
        assert set(git(self.other, "diff", "--name-only", "HEAD~1", "--", "results/summary").splitlines()) == set(dashboard_post.BUILT)
        return tip

    def holds(self, *names):
        """Both sides' runs are in the files, which are what the builder makes of what lies here."""
        now = built(self.top)
        assert all(name in now[path] for name in names for path in dashboard_post.BUILT if not path.endswith("README.md")), now
        build(self.top)
        return built(self.top) == now


def there(ready):
    end = time.monotonic() + LAST
    while not ready():
        assert time.monotonic() < end
        time.sleep(0.05)


def after_the_evening(temp, case):
    """The firings after an evening step stay on its commit: no phone has the builds that a newer one names."""
    w = World(temp, "evening")
    now, folder = datetime.datetime.now(), w.top / "logs/dashboard-job"
    schedule = json.loads((w.other / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))
    schedule["evening_send"] = {"from": f"{now - datetime.timedelta(minutes=2):%H:%M}", "until": f"{now + datetime.timedelta(hours=3):%H:%M}"}
    for slot in schedule["slots"]:      # one that begins about now would be over before the evening step counts the firings to come
        at = datetime.datetime.combine(now, datetime.datetime.strptime(slot["at"][-5:], "%H:%M").time())
        if abs((at - now + datetime.timedelta(hours=12)) % datetime.timedelta(days=1) - datetime.timedelta(hours=12)) < datetime.timedelta(minutes=15):
            slot["at"] = slot["at"][:-5] + f"{at + datetime.timedelta(minutes=30):%H:%M}"
    put(w.other / "ops/dashboard-v1/schedule.json", json.dumps(schedule, indent=1) + "\n")
    tip = w.land("An evening window")
    night = ("auto", "--only", "s26", "--once", "--no-retake")
    fire = lambda *args: w.fire(*args, PATH="/usr/bin:/bin")        # noqa: E731 - no adb: nothing is plugged in here
    note = lambda phone: json.loads((folder / f"night-plan-{phone}.json").read_text(encoding="utf-8"))      # noqa: E731
    fire()
    mine, pins = note("s26"), git(w.top, "log", "-1", "--format=%H", "--", *dashboard_job.PIN_FILES)
    assert w.head == tip == mine["commit"] and mine["pins"]["commit"] == pins and len(mine["firings"]) == 2, mine
    assert datetime.datetime.fromisoformat(mine["pins"]["on_main_at"]).tzinfo and mine["until"][:10] > mine["at"][:10], mine
    case("the evening step notes its commit, the version pins and the firings that follow it")
    out, rc = fire(*night)
    assert w.head == tip and "which the phones were made ready for" in out and "made ready" not in w.ledger()[-1]["reason"], (out, w.ledger()[-1])
    case("with nothing newer on main a firing of the night has nothing to say")
    file = w.other / "android/engine-pins.json"
    file.write_text(file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    newer = w.push("CODE AFTER THE EVENING")
    out, rc = fire(*night)
    said = w.ledger()[-1]["reason"]
    assert w.head == tip and "CODE AFTER THE EVENING" not in out and "stayed behind" not in said, (out, said)
    assert said.endswith(f"; this firing runs on {tip[:8]}, which the phones were made ready for at {mine['at'][11:16]}; what is newer on "
                         "origin/main (the version pins too) counts from the next evening step on"), said
    case("a pin that moves after the evening step waits for the next one: the night's firing stays and says so")
    out, rc = fire("auto", "--only", "pixel8a", "--evening-send")
    assert w.head == tip and (note("pixel8a")["commit"], note("pixel8a")["pins"]) == (tip, mine["pins"]), note("pixel8a")
    assert "stays behind origin/main" not in out and "this firing runs on " + tip[:8] in out, out
    fire()
    assert w.head == tip and note("s26")["pins"] == mine["pins"]
    case("so does the evening step of a second phone, and a second one of the first: they run from one checkout")

    # what a cut night left here
    for name, value in (("user.name", "t"), ("user.email", "t@localhost")):
        git(w.top, "config", name, value)
    measured(w.top, "run-of-the-night")
    git(w.top, "add", "results/raw", "results/summary")
    words = ("results 2026-12-24 a phone; text check 1/1; cpu-capped counted 0/1; FAILURES: none; "
             "results/summary rebuilt from the git index (1 -> 2 lines)")
    git(w.top, "commit", "-qm", words)
    # this host's wait tool, as phone_host_gate.py calls it: it tells a short question that somebody measures, and a wait ends the measurement
    left, got, tools = w.head, [], temp / "wait-tools"
    measures = tools / "somebody-measures"
    put(tools / "quiet_wait.py", "import os, sys\nbusy = os.path.join(os.path.dirname(__file__), 'somebody-measures')\n"
        "if os.path.exists(busy):\n    if '--max-wait 1 ' in ' '.join(sys.argv):\n        sys.exit(75)\n    os.remove(busy)\n")
    put(tools / "bands", "slot 0-24 0-60\n")
    for goes_on, busy, net in ((True, False, 0), (True, False, 1), (True, True, 0), (False, True, 1)):
        did = []
        if busy:
            put(measures, "")
        with mock.patch.multiple(dashboard_job, ROOT=str(w.top), LOG_DIR=str(folder), NO_POST=False,
                                 sh=lambda cmd, **kw: did.append((cmd[2:3] + cmd[5:], measures.exists())) or (0, "sent")), \
                mock.patch.object(dashboard_post, "fetch_main", lambda top, timeout: did.append(timeout) or (net, "")), \
                mock.patch.dict(os.environ, BENCH_QUIET_TOOLS=str(tools), QUIET_RANKS=str(tools / "bands")), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            dashboard_job.send_left(goes_on)
        got.append((did, "at the end of this firing" in said.getvalue()))
    assert got == [([60, (["--left", "--goes-on"], False)], False), ([60], True), ([], True), ([(["--left"], False)], False)], got
    case("without a network, or beside a measurement on this host, a firing's beginning leaves what waits here to its end")
    fire(*night)
    main = lambda: git(w.origin, "rev-parse", "main")       # noqa: E731
    assert w.head == left and git(w.origin, "rev-parse", "main~1") == newer and "run-of-the-night" in git(w.origin, "show", "main:results/summary/device-runs.csv")
    case("a firing sends the results that an earlier one left here, and stays on its commit")
    with mock.patch.multiple(dashboard_job, ROOT=str(w.top), LOG_DIR=str(folder)), mock.patch.dict(os.environ):
        os.environ.pop(dashboard_job.ON_MAIN_ENV, None)
        assert dashboard_job.pins_taken() == mine["pins"]
        still, table = dashboard_job.staying(note("s26")), dashboard_post.renew_lines.TABLES[0]
        put(w.top / table, "counted anew in the morning\n")
        git(w.top, "add", table)
        git(w.top, "commit", "-qm", "Tables")
        assert "this firing runs on" in still and dashboard_job.staying(note("s26")) == still, dashboard_job.staying(note("s26"))
        git(w.top, "commit", "-qm", "Pins by hand", "--allow-empty")
        put(w.top / "android/engine-pins.json", file.read_text(encoding="utf-8"))
        git(w.top, "commit", "-qam", "Pins by hand")
        assert dashboard_job.pins_taken() is None       # not the evening step's any more
        assert "the checkout is no longer on" in dashboard_job.staying(note("s26"))
        git(w.top, "reset", "-q", "--hard", left)
        for phone in ("s26", "pixel8a"):
            put(folder / f"night-plan-{phone}.json", json.dumps(dict(note(phone), until=note(phone)["at"])))
        assert dashboard_job.pins_taken() is None
        os.environ[dashboard_job.ON_MAIN_ENV] = "2026-12-24T02:00:00+09:00"
        assert dashboard_job.pins_taken() == {"commit": pins, "on_main_at": "2026-12-24T02:00:00+09:00"}
        written = []
        with mock.patch.object(dashboard_job, "sitting_of", lambda *a: dashboard_job.write_session("results/raw/run-of-the-night", {}) or (0, "", None, [])), \
                mock.patch.object(dashboard_job, "owe_post", lambda *a: written.append(json.loads(
                    (w.top / "results/raw/run-of-the-night/SESSION.json").read_text(encoding="utf-8")))), contextlib.redirect_stdout(io.StringIO()):
            dashboard_job.attempt({}, "m4max", {"platform": "mac"}, 1, SimpleNamespace(dry_run=False))
            dashboard_job.PINS_TAKEN[0] = None
            with mock.patch.multiple(dashboard_job, ledger=lambda row: None, leave_post=lambda *a: None, ddp_sitting=lambda *a:
                                     dashboard_job.write_session("results/raw/run-of-the-night", {}) or (0, "", None, [])):
                dashboard_job.ddp_slot({}, "s26-ddp", {"platform": "ddp"}, SimpleNamespace(dry_run=False))
        assert len(written) == 2 and all(x["pins"] == {"commit": pins, "on_main_at": "2026-12-24T02:00:00+09:00"} for x in written), written
        (w.top / "results/raw/run-of-the-night/SESSION.json").unlink()
    case("a sitting writes down the pins it began with: the evening step's, else its firing's own, and none that the files here do not have")
    out, rc = fire()
    assert w.head == main() and "CODE AFTER THE EVENING" in out and note("s26")["commit"] == w.head, out
    assert git(w.top, "log", "--format=%s", f"{newer}..HEAD").count("results 2026-12-24") == 1 and "stayed behind" not in w.ledger()[-1]["reason"]
    case("the next evening step takes what is new, and the results of the night stand on main once")
    measured(w.top, "run-of-the-next-night")
    git(w.top, "add", "results/raw", "results/summary")
    git(w.top, "commit", "-qm", words.replace("12-24", "12-25"))
    git(w.other, "pull", "-q", "--ff-only", "origin", "main")
    job, left = w.other / "scripts/dashboard_job.py", w.head
    job.write_text(job.read_text(encoding="utf-8").replace("\nimport argparse\n", "\nimport argparse_that_is_gone\n"), encoding="utf-8")
    bad = w.land("A commit that does not start")
    (folder / "night-plan-s26.json").unlink()
    fire()
    assert w.head == left and git(w.origin, "rev-parse", "main~1") == bad and "does not start here" in w.ledger()[-1]["reason"], w.ledger()[-1]
    mine = note("s26")
    assert mine["commit"] == left and mine["pins"]["commit"] == git(w.top, "log", "-1", "--format=%H", "--", *dashboard_job.PIN_FILES), mine
    assert datetime.datetime.fromisoformat(mine["pins"]["on_main_at"]).replace(tzinfo=None).isoformat() == mine["at"], mine
    case("what waits goes out onto a commit that does not start, the checkout does not go there, and the pins noted are its own")

    def by_day(*moment):
        """The firings that the evening step of this moment notes for a phone with hours on Saturday and Sunday, and for one without."""
        with mock.patch.multiple(dashboard_job, ROOT=str(w.top), LOG_DIR=str(folder), day_hours=hours), contextlib.redirect_stdout(io.StringIO()):
            for phone in ("s26", "pixel8a"):
                dashboard_job.note_evening(schedule, phone, datetime.datetime(*moment))
        at = lambda phone: [t[5:16] for t in note(phone)["firings"] if t[11:16] in ("09:00", "15:00", "20:29")]     # noqa: E731
        return at("s26"), at("pixel8a")
    schedule["evening_send"], unread = {"from": "20:30", "until": "01:50"}, mock.Mock(side_effect=ValueError("hours.json: no list"))
    hours = lambda schedule: {"s26": [{"days": ["sat", "sun"], "at": ["09:00", "15:00"], "until": "20:00", "wait_minutes": 30}]}   # noqa: E731
    got = [by_day(2026, 12, 25, 20, 30), by_day(2026, 12, 27, 20, 30), by_day(2026, 12, 27, 14, 0)]
    hours = unread
    got.append(by_day(2026, 12, 25, 20, 30)[0])
    assert got == [(["12-26T09:00", "12-26T15:00"], []), ([], []), (["12-27T15:00"], []), ["12-26T20:29"]], got
    case("an evening step notes the phone's firings by day too, and hours that cannot be read keep the checkout until the next one")

    with mock.patch.object(dashboard_job, "LOG_DIR", str(folder)):
        hour = datetime.timedelta(hours=1)
        night_plan.write(str(folder), "pixel8a", left, None, [now - hour], now + hour, now - 9 * hour)
        (folder / "night-plan-s26.json").unlink()
        assert dashboard_job.stays_on("s26") is None and dashboard_job.stays_on()["key"] == "pixel8a", night_plan.notes(str(folder))
    case("an evening step takes what is new when the firings of the other phone's night are over, a firing still stays")


def case(words):
    print(f"PASS {words}", flush=True)


def evening():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        after_the_evening(temp, case)


def first_firings():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        at = w.head
        out, rc = w.fire()
        assert rc == 0 and w.head == at and "NEW CODE" not in out and out.count("evening send s26") == 1, out
        assert not w.ledger() and not list((w.top / "logs/dashboard-job").glob(".job.lock.entering.*"))
        case("a checkout that is on origin/main begins as it is")
        tip = w.push()
        out, rc = w.fire("auto", "--only", "s26", "--dry-run")
        assert w.head == at and "NEW CODE" not in out
        out, rc = w.fire(*EVENING, "--dry-run")
        assert w.head == at and "NEW CODE" not in out
        case("a dry run moves nothing")
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and out.count("NEW CODE") == 1 and out.count("evening send s26") == 1, out
        assert "# NEW CODE" in (w.top / "matrices/dashboard-text-v1.cells").read_text() and not w.ledger()
        case("the evening step begins on what was pushed before it: the lists and its own code")

        # the firings that launchd starts in one minute
        tip = w.push("NEWER CODE")
        firings = [w.start() for _ in range(4)]
        outs = [p.communicate(timeout=LAST)[0] for p in firings]
        assert w.head == tip and all(o.count("NEWER CODE") == 1 for o in outs), outs
        assert not w.ledger() and not list((w.top / "logs/dashboard-job").glob(".job.lock.entering.*"))
        case("four firings of one minute do not hold each other back")
        for step in (["--evening-send"], ["--once", "--no-retake"]):
            tip = w.push(f"CODE FOR {step[0]}")
            firings = [w.launch("auto", "--only", phone, *step) for phone in ("s26", "pixel8a", "pixel11pro", "iphone18pro")]
            outs = [p.communicate(timeout=LAST)[0] for p in firings]
            assert w.head == tip and all(o.count(f"CODE FOR {step[0]}") == 1 for o in outs), outs
            assert not any("stayed behind" in row["reason"] for row in w.ledger()), w.ledger()
        assert sorted((row["device"], row["verdict"]) for row in w.ledger()) == [
            (phone, "DEVICE") for phone in ("iphone18pro", "pixel11pro", "pixel8a", "s26")], w.ledger()     # none is plugged in here
        case("nor when launchd starts them, each under a ./bench that stays")
        late = w.top / "logs/late/bench"
        put(late, "import subprocess, sys, time\ntime.sleep(6)\n"
                  "sys.exit(subprocess.call([sys.executable, '-B', 'scripts/dashboard_job.py', *sys.argv[2:]]))\n")
        tip = w.push("CODE FOR A SLOW START")
        slow = subprocess.Popen([sys.executable, str(late), "dashboard-job", *EVENING], cwd=w.top, env=w.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, rc = w.fire()
        slow_out = slow.communicate(timeout=LAST)[0]
        assert w.head == tip and "CODE FOR A SLOW START" in out and "CODE FOR A SLOW START" in slow_out and not any(
            "stayed behind" in row["reason"] for row in w.ledger()), (out, slow_out, w.ledger())
        case("nor when the ./bench of one is there long before its job is")


def fetches():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        # another fetch of this checkout at the same second: git finds the ref locked
        tip, lines = w.push("CODE BEHIND A LOCK"), len(w.ledger())
        locked = w.top / ".git/refs/remotes/origin/main.lock"
        put(locked, "")
        trace = temp / "fetches"

        def gave_up():
            """A fetch has met the lock and ended with an error."""
            events = [json.loads(ln) for ln in trace.read_text().split("\n")[:-1]] if trace.exists() else []
            fetches = {e["sid"] for e in events if e["event"] == "cmd_name" and e["name"] == "fetch"}
            return any(e["event"] == "exit" and e["code"] and e["sid"] in fetches for e in events)
        waits = w.start(GIT_TRACE2_EVENT=str(trace))
        end = time.monotonic() + LAST
        while not gave_up():
            assert time.monotonic() < end and waits.poll() is None
            time.sleep(0.05)
        locked.unlink()
        assert "CODE BEHIND A LOCK" in waits.communicate(timeout=LAST)[0] and w.head == tip and len(w.ledger()) == lines
        case("a fetch that met another one is tried again")
        at, tip = w.head, w.push("CODE BEHIND A DEAD LOCK")
        put(locked, "")
        out, rc = w.fire()
        locked.unlink()
        assert rc == 0 and w.head == at and "cannot lock ref" in w.ledger()[-1]["reason"], (out, w.ledger()[-1])
        # a firing that knows no line of its own (a machine's)
        job = w.top / "scripts/dashboard_job.py"
        job.write_text(job.read_text(encoding="utf-8").replace(MARK, MARK + "    main = lambda: (begin_on_main(), 0)[1]\n"), encoding="utf-8")
        for args, device in ((("auto",), "auto"), (("auto", "--only", "windows"), "windows")):
            lines = len(w.ledger())
            out, rc = w.fire(*args)
            rows = w.ledger()[lines:]
            assert rc == 0 and w.head == at and [(r["device"], r["verdict"]) for r in rows] == [(device, "NOTHING")], (rows, out)
            assert "the checkout stayed behind origin/main" in rows[0]["reason"]
        git(w.top, "checkout", "-q", "--", ".")
        case("when it goes on failing the line says so, and a firing that writes no line of its own gets that line too")


def locks():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        (w.top / "logs/dashboard-job").mkdir(parents=True, exist_ok=True)
        # one firing's turn after another's
        tip = w.push("CODE FOR A TURN")
        at = w.head
        with open(w.top / "logs/dashboard-job/.forward.lock", "a") as turn:
            fcntl.flock(turn, fcntl.LOCK_EX)
            waits = w.start()
            time.sleep(12)
            assert waits.poll() is None and w.head == at
        assert "CODE FOR A TURN" in waits.communicate(timeout=LAST)[0] and w.head == tip
        case("a firing waits for its turn while another one is at its beginning")

        # nor under a post, which commits in the same checkout
        tip = w.push("CODE BESIDE A POST")
        at = w.head
        lock, _ = dashboard_post.take_lock(str(w.top), 0)
        waits = w.start()
        time.sleep(dashboard_job.ENTERING_S + 6)
        assert waits.poll() is None and w.head == at
        lock.close()
        assert "CODE BESIDE A POST" in waits.communicate(timeout=LAST)[0] and w.head == tip
        case("a firing moves nothing while a post works in the checkout")

        # and the firings that wait are no sitting to the post: it brings the checkout to main itself
        tip, lines, held = w.push("CODE THE POST BRINGS"), len(w.ledger()), []
        lock, _ = dashboard_post.take_lock(str(w.top), 0)
        firings = [w.launch("auto", "--only", phone, "--evening-send") for phone in ("s26", "pixel8a", "pixel11pro", "iphone18pro")]
        there(lambda: len(w.entries()) == 4)
        time.sleep(3)
        move, hook = dashboard_post.move, w.top / ".git/hooks/post-merge"
        put(hook, "#!/bin/sh\nsleep 60 > /dev/null 2>&1 &\n")
        hook.chmod(0o755)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                dashboard_post, "move", lambda *a: held.append(w.free(dashboard_post.MOVE_LOCK)) or move(*a)):
            note, _ = dashboard_post.fast_forward(str(w.top), "main", True, False)
        hook.unlink()
        assert w.head == tip and held == [False] and all(p.poll() is None for p in firings), note
        assert w.free(".move.lock")          # though what the hook left running lives on
        lock.close()
        outs = [p.communicate(timeout=LAST)[0] for p in firings]
        assert all(o.count("CODE THE POST BRINGS") == 1 for o in outs) and len(w.ledger()) == lines and not w.entries(), outs
        case("four firings that wait for a post do not keep it from bringing the checkout to main, and begin on that")
        # one that is through with its beginning would start its sitting in the middle of somebody's move
        with open(w.top / "logs/dashboard-job/.move.lock", "a") as moving:
            fcntl.flock(moving, fcntl.LOCK_EX)
            waits = w.start()
            there(lambda: len(w.entries()) == 1)
            time.sleep(7)
            assert waits.poll() is None and len(w.entries()) == 1 and not w.free(w.entries()[0].name)
        out = waits.communicate(timeout=LAST)[0]
        assert waits.returncode == 0 and "evening send s26" in out and not w.entries() and w.free(".move.lock"), out
        case("a firing leaves its beginning only when nobody is moving the checkout")
        # the entry of a firing that died, whose pid is a sitting's by now
        tip, at = w.push("CODE BEHIND A DEAD ENTRY"), w.head
        driver = w.top / "run_campaign.py"
        driver.write_text("import time\ntime.sleep(300)\n")
        sitting = subprocess.Popen([sys.executable, str(driver)], cwd=w.top)
        put(w.top / f"logs/dashboard-job/.job.lock.entering.{sitting.pid}", str(sitting.pid))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                note, _ = dashboard_post.fast_forward(str(w.top), "main", True, False)
        finally:
            sitting.kill()
            sitting.wait()
        assert w.head == at and f"pid {sitting.pid}: run_campaign.py" in note and not w.entries(), note
        case("the entry a dead firing left hides no sitting, and is cleared away")
        # one that begins while the post waits for the move's lock
        take, late = dashboard_post.take_move_lock, []
        try:
            with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(dashboard_post, "take_move_lock", lambda top: late.append(
                    subprocess.Popen([sys.executable, str(driver)], cwd=w.top)) or take(top)):
                note, _ = dashboard_post.fast_forward(str(w.top), "main", True, False)
        finally:
            for sitting in late:
                sitting.kill()
                sitting.wait()
        driver.unlink()
        assert len(late) == 1 and w.head == at and f"pid {late[0].pid}: run_campaign.py" in note, note
        case("a sitting that begins while a post waits for its turn to move the checkout stops the move")

        # its rules in the job itself: the wait for the others of its minute comes before the move, and only the command line begins so
        steps, locks = [], [(None, "4242"), (io.StringIO(), None)]
        with mock.patch.multiple(dashboard_post, fetch_main=lambda *_, **kw: steps.append("fetch") or (0, ""),
                                 git=lambda _, what, *more, **kw: steps.append(what) or (0, "1\n" if what == "rev-list" else ""),
                                 move_note=lambda _: str(temp / "none"), running_drivers=lambda *_: [], branch_of=lambda _: "main",
                                 take_lock=lambda _, wait: steps.append(f"lock {wait}") or locks.pop(),
                                 fast_forward=lambda *_, **kw: steps.append("move") or (None, None)), \
                mock.patch.object(dashboard_job, "LOG_DIR", str(w.top / "logs/dashboard-job")), \
                mock.patch.object(dashboard_job.time, "sleep", lambda seconds: steps.append(f"wait {seconds}")):
            dashboard_job.bring_forward()
            first, steps[:] = steps[:], []
            said = dashboard_job.bring_forward()
        begins = ["fetch", "rev-list", f"wait {dashboard_job.ENTERING_S}", f"lock {dashboard_job.POST_WAIT_S}"]
        assert first[:5] == [*begins, "move"] and dashboard_job.ENTERING_S >= 10, first
        assert steps == begins and "a post held the checkout" in said and "4242" in said and dashboard_job.POST_WAIT_S <= 600, (steps, said)
        with mock.patch.object(dashboard_job, "begin_on_main", side_effect=AssertionError("begun")), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(sys, "argv", ["dashboard_job.py", "auto", "--only", "nophone"]):
            try:
                dashboard_job.main()
            except SystemExit as e:
                assert e.code == 2
        case("it waits for the others of its minute first, and never long for a post; a caller of main() is not started again")
        steps = []
        with mock.patch.multiple(dashboard_job, own_firing=lambda *a: steps.append("sittings") or 3, send_left=lambda goes_on: steps.append(goes_on)), \
                contextlib.redirect_stdout(io.StringIO()):
            for more in ([], ["--schedule", str(w.top / "ops/dashboard-v1/schedule.json")]):
                with mock.patch.object(sys, "argv", ["dashboard_job.py", "auto", "--only", "s26", *more]):
                    assert dashboard_job.main() == 3
        assert steps == ["sittings", False, "sittings"], steps
        case("a phone's own firing sends at its end what no post brought out, for the schedule of its checkout alone")
        steps, ran = [], lambda what: lambda *a, **kw: steps.append((what, dashboard_job.SHARED[0]))
        with mock.patch.multiple(dashboard_job, resolve_device=lambda *a, **kw: (None, None, []), log_report=lambda *a: None, ledger=lambda row: None,
                                 owing_phones=lambda *a: [], leave_post=ran("post"), ddp_after=ran("lab units"), send_left=ran("what is left"),
                                 morning_check_missed=lambda: None), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(sys, "argv", ["dashboard_job.py", "auto"]):
            dashboard_job.main()
        assert steps == [("post", True), ("lab units", True), ("what is left", False)], steps
        for shared in (True, False):
            dashboard_job.SHARED[0], dashboard_job._AFTER[:] = shared, [("a post", {}, lambda: steps.append(dashboard_job.GOES_ON[0]))]
            with contextlib.redirect_stdout(io.StringIO()):
                dashboard_job.after_phone()
        assert steps[3:] == [True, False] and not dashboard_job.SHARED[0], steps
        case("the shared firing's posts leave the checkout where it is until the lab units are through")


def summaries():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        # every run here builds the files of results/summary again, and every post on main changes them
        files = set(git(w.top, "ls-tree", "-r", "--name-only", "HEAD", "--", "results/summary").splitlines())
        assert files == set(dashboard_post.BUILT) == {f"results/summary/{p.name}" for p in (w.top / "results/summary").iterdir()}, files
        case("the files the job knows are what the builder writes, and all there is in results/summary")

        measured(w.top, "run-here")
        for name in ("run-main-1", "run-main-2"):
            tip, lines = w.posted(name), len(w.ledger())
            assert set(git(w.top, "diff", "--name-only").splitlines()) == set(dashboard_post.BUILT)
            out, rc = w.fire()
            assert rc == 0 and w.head == tip and len(w.ledger()) == lines and w.holds("run-here", name), (out, w.ledger()[lines:])
        case("the summary built here holds no firing back, one night after the other, and has main's runs and the ones here after it")
        tip, lines = w.posted("run-main-3"), len(w.ledger())
        git(w.top, "add", "results/summary")
        put(w.top / "results/summary/history.csv", "another build\n")
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and len(w.ledger()) == lines and w.holds("run-here", "run-main-3"), (out, w.ledger()[lines:])
        assert git(w.top, "diff", "--cached", "--name-only") == ""
        case("nor when somebody has staged it")
        for kind in ("raw", "quality", "regression-reports"):
            git(w.top, "clean", "-qfd", f"results/{kind}")
        tip = w.posted("run-main-4")
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and git(w.top, "status", "--porcelain") == "", out
        case("with no run of its own here they are main's")
        measured(w.top, "run-here")
        put(w.top / "results/raw/run-here/app-path-android/run2.json", json.dumps(dict(RUN, id="broken", model=[])))     # quality.csv is written by then
        tip = w.posted("run-main-5")
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and "CODE WITH run-main-5" in out, out
        last = w.ledger()[-1]
        assert last["verdict"] == "EVENING" and last["reason"].startswith("evening send exit 0; results/summary has the commit's runs alone"), last
        assert "build_summary.py failed (AttributeError: " in last["reason"] and "stayed behind" not in last["reason"], last
        assert git(w.top, "diff", "--name-only", "HEAD") == ""
        git(w.top, "clean", "-qfd", "results")
        case("and where the builder fails too: the firing goes on, and its line says it")
        former, = (w.top / path for path in dashboard_post.FORMER)
        for here in (None, "built again here\n"):       # as main has it, and as an older builder left it here
            put(w.other / dashboard_post.FORMER[0], "the table\n")
            git(w.other, "add", "results/summary")
            w.push("A FILE MORE")
            out, rc = w.fire()
            assert rc == 0 and former.read_text(encoding="utf-8") == "the table\n", out
            if here:
                put(former, here)
            git(w.other, "rm", "-q", dashboard_post.FORMER[0])
            tip = w.push("A FILE LESS")
            out, rc = w.fire()
            assert rc == 0 and w.head == tip and not former.exists() and git(w.top, "status", "--porcelain") == "", (here, out)
        case("a built file that main has no more goes here too, also when it was built again here")

        # its own error
        at, tip = w.head, w.push("CODE AFTER AN ERROR")
        (w.top / "logs/dashboard-job/.forward.lock").unlink()
        (w.top / "logs/dashboard-job/.forward.lock").mkdir()
        out, rc = w.fire()
        assert rc == 0 and w.head == at and "evening send s26" in out and "IsADirectoryError" in w.ledger()[-1]["reason"], out
        (w.top / "logs/dashboard-job/.forward.lock").rmdir()
        case("an error of the beginning itself costs nothing: the firing goes on, and its line says it")

        # a night firing of a phone: nothing is plugged in here, so it ends at the device
        tip = w.push("NIGHT CODE")
        out, rc = w.fire("auto", "--only", "s26", "--once", "--no-retake", PATH="/usr/bin:/bin")
        assert w.head == tip and out.count("NIGHT CODE") == 1, out
        case("a phone's own night firing does the same")


def repairs():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        # commits that do not start: each is tried in a folder of its own before the checkout moves
        def broken(path, change, words, firings=(EVENING,)):
            file = w.other / path
            good = file.read_text(encoding="utf-8")
            file.write_text(change(good), encoding="utf-8")
            bad = w.land(f"Broken {path}")
            for args in firings:
                at, lines = w.head, len(w.ledger())
                out, rc = w.fire(*args)
                rows = w.ledger()[lines:]
                assert w.head == at and "=== done" in out or "evening send s26" in out, out
                assert len(rows) == 1 and rows[0]["device"] == "s26" and bad[:8] in rows[0]["reason"] and words in rows[0]["reason"], (rows, out)
            file.write_text(good, encoding="utf-8")

        lines = len(w.ledger())

        def unknown_phone(text):
            schedule = json.loads(text)
            schedule["slots"].append({"at": "03:00", "device": "auto", "only": "nophone"})
            return json.dumps(schedule, indent=1) + "\n"
        broken("scripts/regression_watch.py", lambda s: "import no_such_module\n" + s, "No module named 'no_such_module'",
               (EVENING, ("auto", "--only", "s26", "--once", "--no-retake")))
        broken("scripts/dashboard_post.py", lambda s: s + "\nno_such_name\n", "name 'no_such_name' is not defined")
        broken("android/bench/run_cell.py", lambda s: s + "\ndef\n", "SyntaxError")
        broken("bench", lambda s: s + "\ndef\n", "SyntaxError")
        broken("ops/dashboard-v1/schedule.json", lambda s: s[:-3], "schedule unreadable")
        broken("ops/dashboard-v1/schedule.json", unknown_phone, "'nophone' is no device key of the schedule")
        broken("matrices/dashboard-text-v1-android-t.cells", lambda s: s + "android litert-lm\n", "matrices/dashboard-text-v1-android-t.cells, a list of s26")
        case("a commit that does not start is not moved to: the phone is measured as before, and the line names the commit and the error")
        tip = w.land("Repaired")
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and len(w.ledger()) == lines + 8, out
        case("its repair is moved to at the next firing")


def deaths():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        # the checkout is on a commit that does not start (a post or a person moved it there), or the firing is killed
        def died(*args, words, code, end=None, **env):
            lines = len(w.ledger())
            firing = w.launch("auto", "--only", "s26", *args, **env)
            if end:
                script, pids = str(w.top / "scripts/dashboard_job.py"), []
                limit = time.monotonic() + LAST
                while not pids:
                    assert time.monotonic() < limit and firing.poll() is None
                    time.sleep(0.2)
                    pids = [int(ln.split()[0]) for ln in run("ps", "-Ao", "pid=,args=", cwd=w.top)[1].splitlines() if script in ln and "/bench " not in ln]
                time.sleep(1)
                end(pids[0], firing)
            out, _ = firing.communicate(timeout=LAST)
            rows = w.ledger()[lines:]
            assert len(rows) == 1 and (rows[0]["device"], rows[0]["verdict"], rows[0]["exit"]) == ("s26", "DIED", str(code)), (rows, out)
            at = git(w.top, "rev-parse", "--short=8", "HEAD")
            for word in (words, "`dashboard-job auto ", "--only s26", *args, f"the checkout is on {at}"):
                assert word in rows[0]["reason"], (word, rows, out)
            assert not list((w.top / "logs/dashboard-job").glob(".ended.*"))
            return out
        whole = w.head
        for path, change, words, code in (
                ("scripts/regression_watch.py", lambda s: "import no_such_module\n" + s, "(exit 1): ModuleNotFoundError: No module named 'no_such_module'", 1),
                ("ops/dashboard-v1/schedule.json", lambda s: s[:-3], "(exit 2): schedule unreadable: ", 2)):
            file = w.top / path
            file.write_text(change(file.read_text(encoding="utf-8")), encoding="utf-8")
            git(w.top, "commit", "-qam", "Broken")
            for args in (("--evening-send",), ("--once", "--no-retake")):
                out = died(*args, words=words, code=code)
                assert words.split(": ", 1)[1] in out       # and still in launchd's log
            git(w.top, "reset", "-q", "--hard", whole)
        job = w.top / "scripts/dashboard_job.py"
        job.write_text(job.read_text(encoding="utf-8").replace(MARK, MARK + '    time.sleep(float(os.environ.get("TEST_SLEEP", 0)))\n'), encoding="utf-8")
        git(w.top, "commit", "-qam", "Slow")
        died("--no-such-word", words="(exit 2): ", code=2)
        assert "unrecognized arguments: --no-such-word" in w.ledger()[-1]["reason"], w.ledger()[-1]
        died("--once", words="(signal 9): no error was printed", code=-9, end=lambda pid, _: os.kill(pid, signal.SIGKILL), TEST_SLEEP="600")
        died("--once", words="(signal 15): no error was printed", code=-15, end=lambda _, firing: os.killpg(firing.pid, signal.SIGTERM), TEST_SLEEP="600")
        git(w.top, "reset", "-q", "--hard", whole)
        case("a firing that does not start, or is killed, gets its line from ./bench: the error, its arguments, the commit")

        # a disk that is still full when the job has ended takes the line a minute later
        ledger, kept, waits, lines = w.top / "logs/dashboard-job/ledger.tsv", w.top / "logs/ledger.kept", [], w.ledger()
        ledger.rename(kept)
        ledger.mkdir()      # nothing can be written there

        def room(seconds):
            waits.append(seconds)
            if seconds and ledger.is_dir():
                ledger.rmdir()
                kept.rename(ledger)
        loader = importlib.machinery.SourceFileLoader("bench_command", str(w.top / "bench"))
        command = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_command", loader))
        handlers = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)}
        said = io.TextIOWrapper(io.BytesIO())
        try:
            with mock.patch.dict(os.environ), mock.patch.object(sys, "path", list(sys.path)), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(said):
                loader.exec_module(command)
                with mock.patch.object(command, "time", SimpleNamespace(sleep=room, time=time.time, strftime=time.strftime)):
                    try:
                        code = command.run_firing([sys.executable, "-c", "raise OSError(28, 'No space left')", "auto"], "s26")
                    except OSError as e:
                        code = e
        finally:
            for n, handler in handlers.items():
                signal.signal(n, handler)
            if ledger.is_dir():
                room(1)
        rows = w.ledger()[len(lines):]
        assert code == 1 and waits == [0, 60] and len(rows) == 1 and "No space left" in rows[0]["reason"], (code, waits, rows)
        case("a disk that is full when the job ends takes the line a minute later")


def sittings():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        # a sitting that begins while the new commit is tried
        at, tip = w.head, w.push("CODE UNDER A NEW SITTING")
        driver, sittings = w.top / "run_campaign.py", []
        driver.write_text("import time\ntime.sleep(300)\n")

        def first(commit):
            assert commit == tip
            sittings.append(subprocess.Popen([sys.executable, str(driver)], cwd=w.top))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                note, saved = dashboard_post.fast_forward(str(w.top), "main", True, False, first=first)
        finally:
            for sitting in sittings:
                sitting.kill()
                sitting.wait()
            driver.unlink()
        assert len(sittings) == 1 and w.head == at and "a sitting or a campaign driver" in note and saved is None, note
        case("a sitting that began while the commit was tried keeps the checkout still")

        stub = temp / "stub"
        put(stub / "scripts/dashboard_job.py", "import time\ntime.sleep(300)\n")
        # another checkout's firing that ends while it is looked at, and one that goes on
        for ends in (True, False):
            other = subprocess.Popen([sys.executable, "scripts/dashboard_job.py"], cwd=stub)

            def unread(pid):
                if pid == other.pid and ends:
                    other.kill()
                    other.wait()
                return None
            with mock.patch.object(dashboard_post, "process_cwd", unread):
                seen = [pid for pid, _ in dashboard_post.running_drivers(str(w.top))]
            other.kill()
            other.wait()
            assert (other.pid in seen) == (not ends)
        case("a firing that ended while its folder was looked up is no sitting; one whose folder cannot be read is")

        # a sitting runs from this checkout
        at, tip = w.head, w.push("LATER CODE")
        driver = w.top / "run_campaign.py"
        driver.write_text("import time\ntime.sleep(300)\n")
        sitting = subprocess.Popen([sys.executable, str(driver)], cwd=w.top)
        try:
            out, rc = w.fire()
        finally:
            sitting.kill()
            sitting.wait()
        driver.unlink()
        last = w.ledger()[-1]
        assert rc == 0 and w.head == at and "LATER CODE" not in out and "evening send s26" in out, out
        assert (last["device"], last["verdict"], last["exit"]) == ("s26", "EVENING", "0")
        assert "the checkout stayed behind origin/main: no fast-forward of main" in last["reason"] and "a sitting or a campaign driver" in last["reason"]
        case("under a running sitting the checkout stays, the firing goes on, and its ledger line says so")

        # a local change in the way
        cells = w.top / "matrices/dashboard-text-v1.cells"
        mine = cells.read_text() + "# mine\n"
        cells.write_text(mine)
        out, rc = w.fire()
        assert rc == 0 and w.head == at and cells.read_text() == mine and "git refused it" in w.ledger()[-1]["reason"], out
        git(w.top, "checkout", "-q", "--", ".")
        case("over a local change the checkout stays, and the change too")

        # another git command has the index, a commit with its editor open: git refuses the move, and nothing of it stays behind
        put(w.top / "environment.lock.json", (w.top / "environment.lock.json").read_text(encoding="utf-8") + "\n")
        theirs = subprocess.Popen(["git", "-C", str(w.top), "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "--", "environment.lock.json"],
                                  env=dict(os.environ, GIT_EDITOR="sleep 300 #"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        lock, note = w.top / ".git/index.lock", w.top / ".git/bench-fast-forward.json"
        end = time.monotonic() + LAST
        while not lock.exists():
            assert time.monotonic() < end and theirs.poll() is None
            time.sleep(0.05)
        try:
            out, rc = w.fire()
            assert rc == 0 and w.head == at and "git refused it" in w.ledger()[-1]["reason"] and lock.exists() and not note.exists(), out
        finally:
            os.killpg(theirs.pid, signal.SIGKILL)
            theirs.wait()
        lock.unlink(missing_ok=True)
        cells.write_text(mine)              # and only now somebody edits a file that main changed too
        out, rc = w.fire()
        assert rc == 0 and w.head == at and cells.read_text() == mine and "git refused it" in w.ledger()[-1]["reason"], out
        git(w.top, "checkout", "-q", "--", ".")
        case("a move that git refused leaves nothing behind that a later edit could be taken for")

        # the week is done by the lists it has, and the checkout is stuck: that is said too, by both ways to start
        cells.write_text(mine)
        schedule = json.loads((w.top / "ops/dashboard-v1/schedule.json").read_text())
        schedule["devices"]["s26"].update(auto=False)       # by hand only: nothing is pending for a firing
        schedule["slots"] = [slot for slot in schedule["slots"] if slot.get("only") != "s26"]
        put(temp / "done.json", json.dumps(schedule))
        for args in (("--once",), ()):
            lines = len(w.ledger())
            out, rc = w.fire("auto", "--only", "s26", *args, "--no-retake", "--schedule", str(temp / "done.json"))
            rows = w.ledger()[lines:]
            assert rc == 0 and w.head == at and len(rows) == 1, (rc, out, rows)
            assert (rows[0]["device"], rows[0]["verdict"], rows[0]["exit"]) == ("s26", "NOTHING", "0") and "git refused it" in rows[0]["reason"], rows
        git(w.top, "checkout", "-q", "--", ".")
        case("a night firing with nothing to measure says it too when its checkout stayed behind")


def cuts():
    with tempfile.TemporaryDirectory(prefix="job-forward-selftest-") as tmp:
        temp = Path(tmp).resolve()
        w = World(temp, "a")
        w.posted("run-main-0")
        w.fire()
        at, cells = w.head, w.top / CELLS_REL
        w.push("CODE THAT WAITS ALREADY")        # the files of HEAD are not those of the target's parent
        # the move is cut while git writes the files: matrices/ is new, scripts/ is not
        put(w.top / ".git/info/attributes", "ops/slow.txt filter=slow\n")
        put(w.other / "ops/slow.txt", "slow\n")
        put(w.other / "matrices/new.cells", "# new\n")
        git(w.other, "add", "ops/slow.txt", "matrices/new.cells")
        tip = w.push("CODE BEHIND A CUT")

        go = temp / "go"

        def cut(everything, until="matrices/new.cells"):
            """git writes UNTIL into the checkout and stands before the next file until `go` is there."""
            go.unlink(missing_ok=True)
            git(w.top, "config", "filter.slow.smudge", f"while [ -e '{w.top / until}' ] && [ ! -e '{go}' ]; do sleep 0.1; done; cat")
            firing = w.start(new_session=True)
            end = time.monotonic() + LAST
            while not (w.top / until).exists():
                assert time.monotonic() < end and firing.poll() is None
                time.sleep(0.05)
            groups = {os.getpgid(firing.pid)}
            for line in run("ps", "-Ao", "pid=,args=", cwd=w.top)[1].splitlines():
                pid, _, args = line.strip().partition(" ")
                if args.startswith("git ") and " merge " in args and str(w.top) in args:
                    groups.add(os.getpgid(int(pid)))
            assert len(groups) == 2, groups         # git is in none of the firing's
            for group in groups if everything else [os.getpgid(firing.pid)]:
                os.killpg(group, signal.SIGKILL)
            firing.communicate()
            git(w.top, "config", "filter.slow.smudge", "cat")
        whole = lambda: git(w.top, "status", "--porcelain") == "" and not (w.top / ".git/index.lock").exists() and not list(   # noqa: E731
            (w.top / ".git").glob("bench-fast-forward*"))
        cut(everything=True)
        assert w.head == at and not whole() and "# CODE BEHIND A CUT" in cells.read_text() and (w.top / ".git/index.lock").exists()
        git(w.top, "remote", "set-url", "origin", str(temp / "nowhere"))
        out, rc = w.fire()
        assert rc == 0 and w.head == at and whole() and "# CODE BEHIND A CUT" not in cells.read_text() and "CODE BEHIND A CUT" not in out, out
        assert not (w.top / "matrices/new.cells").exists() and "the fetch failed" in w.ledger()[-1]["reason"]
        git(w.top, "remote", "set-url", "origin", str(w.origin))
        case("a move that was cut is put back whole by the next firing, with or without a network")
        # what somebody wrote since the cut is theirs, on disk or in the index: nothing is put back, and the line names the file
        new, lock = w.top / "matrices/new.cells", w.top / ".git/index.lock"
        here = lambda: (git(w.top, "ls-files", "-s"), {p: p.read_bytes() for p in sorted((w.top / "matrices").iterdir()) if p.is_file()})      # noqa: E731

        def add():
            lock.unlink()
            half = cells.read_bytes()
            cells.write_text("# somebody's\n")
            git(w.top, "add", CELLS_REL)
            cells.write_bytes(half)
        for edit, name, nights in ((lambda: cells.write_text("# somebody's\n" + cells.read_text()), CELLS_REL, 2),
                                   (lambda: new.write_text(new.read_text() + "# somebody's\n"), "matrices/new.cells", 1), (add, CELLS_REL, 1)):
            cut(everything=True)
            edit()
            before = here()
            for _ in range(nights):
                out, rc = w.fire()
                assert rc == 0 and w.head == at and here() == before, (name, out)
                assert f"{name} is neither the old nor the new version: somebody's, so nothing was put back" in w.ledger()[-1]["reason"], w.ledger()[-1]
            lock.unlink(missing_ok=True)        # its owner clears up
            git(w.top, "reset", "-q", "--hard", at)
            new.unlink()
        case("a file of a cut move that somebody edited since stays as it is, every night, and the line names it")
        # git writes into the file itself: what is a beginning of the new version is the move's
        cut(everything=True)
        cells.write_bytes(cells.read_bytes()[:cells.stat().st_size // 2])
        new.write_bytes(b"")
        git(w.top, "remote", "set-url", "origin", str(temp / "nowhere"))
        out, rc = w.fire()
        assert rc == 0 and w.head == at and whole() and not new.exists() and "# CODE BEHIND A CUT" not in cells.read_text(), out
        git(w.top, "remote", "set-url", "origin", str(w.origin))
        case("a file that git had half written, or only begun, is put back")
        put(w.top / "notes.txt", "a person's\n")
        cut(everything=True)
        lines = len(w.ledger())
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and git(w.top, "status", "--porcelain") == "?? notes.txt" and len(w.ledger()) == lines, out
        (w.top / "notes.txt").unlink()
        case("and then goes on to the new commit")
        # a signal to the firing's own group (launchctl bootout, a shutdown): git ends what it began
        put(w.other / "ops/slow.txt", "slow 2\n")
        put(w.other / "matrices/newer.cells", "# newer\n")
        git(w.other, "add", "matrices/newer.cells")
        tip = w.push("CODE BEHIND A SIGNAL")
        cut(everything=False, until="matrices/newer.cells")
        assert not w.free(".move.lock") and w.head != tip
        firing = w.start()
        there(w.entries)
        time.sleep(3)
        assert firing.poll() is None and w.head != tip
        go.touch()
        out, rc = firing.communicate(timeout=LAST)[0], firing.returncode
        assert rc == 0 and w.head == tip and whole() and "CODE BEHIND A SIGNAL" in out and len(w.ledger()) == lines, out
        case("a signal that ends the firing does not end git, which writes the rest, and the next firing begins after that")
        # a run after a cut has built the summary again
        put(w.other / "ops/slow.txt", "slow 3\n")
        put(w.other / "matrices/newest.cells", "# newest\n")
        tip = w.posted("run-main-6", "matrices/newest.cells")
        cut(everything=True, until="matrices/newest.cells")
        measured(w.top, "run-here")
        out, rc = w.fire()
        assert rc == 0 and w.head == tip and len(w.ledger()) == lines and w.holds("run-here", "run-main-6"), (out, w.ledger()[lines:])
        git(w.top, "checkout", "-q", "--", "results")
        git(w.top, "clean", "-qfd", "results")
        assert whole()
        case("the summary that a run built after a cut is nobody's: the move is put back, and done")
        at, tip = w.head, w.push("LAST CODE")

        for words, change in (("the fetch failed", lambda: git(w.top, "remote", "set-url", "origin", str(temp / "nowhere"))),
                              ("push_bench is off", lambda: w.push_bench(False)),
                              ("it is on weekly, which is not main", lambda: git(w.top, "switch", "-q", "-c", "weekly"))):
            change()
            out, rc = w.fire()
            assert rc == 0 and w.head == at and "evening send s26" in out and words in w.ledger()[-1]["reason"], (words, out, w.ledger()[-1:])
            git(w.top, "remote", "set-url", "origin", str(w.origin))
            git(w.top, "checkout", "-q", "--", ".")
            w.push_bench(True)
        case("no network, a switch that is off or a branch nobody named: the firing goes on and says which")
        out, rc = w.fire(DASHBOARD_POST_FF_BRANCHES="weekly")
        assert rc == 0 and w.head == tip and out.count("LAST CODE") == 1, out
        case("a job worktree's own branch moves when DASHBOARD_POST_FF_BRANCHES names it")


CASES = {part.__name__: part for part in (evening, first_firings, fetches, locks, summaries, repairs, deaths, sittings, cuts)}


def main(names):
    for name in names:
        CASES[name]()
    return 0


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(CASES, main))

#!/usr/bin/env python3
"""Offline tests of how a firing of the weekly job begins (dashboard_job.begin_on_main): on origin/main, or as it is and saying so.

  python3 scripts/dashboard_job_forward_selftest.py

The real command runs in a small checkout of its own whose origin is a bare repository here; no phone, no network."""
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

import dashboard_post

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("scripts", "android/bench", "android/ddp", "android/scripts", "ops", "matrices")
FILES = ("android/engine-pins.json", "environment.lock.json", ".gitignore", "bench")
EVENING = ("auto", "--only", "s26", "--evening-send")
MARK = '\nif __name__ == "__main__":\n    FROM_COMMAND_LINE = True\n'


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


class World:
    def __init__(self, temp, name):
        base = temp / name
        root = base / "root"
        for folder in FOLDERS:
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__", "local-paths.json"))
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
        git(root, "add", "-A")
        git(root, "commit", "-qm", "Tree")
        self.origin, self.top, self.other = base / "origin.git", base / "top", base / "other"
        git(base, "clone", "-q", "--bare", str(root), str(self.origin))
        for clone in (self.top, self.other):
            git(base, "clone", "-q", str(self.origin), str(clone))
        self.env = {k: v for k, v in os.environ.items() if k not in ("BENCH_JOB_BEGUN_ON", "DASHBOARD_POST_FF_BRANCHES")}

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

    def launch(self, *args):
        """As launchd starts a firing: a login shell and ./bench, which stays until the job ends."""
        return subprocess.Popen(["bash", "-lc", 'cd "$1" && shift && ./bench dashboard-job "$@"', "firing", str(self.top), *args], env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def start(self, *args, **env):
        return subprocess.Popen([sys.executable, "-B", "scripts/dashboard_job.py", *(args or EVENING)], cwd=self.top, env=dict(self.env, **env),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def fire(self, *args, **env):
        p = self.start(*args, **env)
        return p.communicate(timeout=120)[0], p.returncode

    @property
    def head(self):
        return git(self.top, "rev-parse", "HEAD")

    def ledger(self):
        path = self.top / "logs/dashboard-job/ledger.tsv"
        return list(csv.DictReader(path.open(encoding="utf-8"), delimiter="\t")) if path.exists() else []


def main():
    cases = 0

    def case(words):
        nonlocal cases
        cases += 1
        print(f"PASS {words}", flush=True)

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
        outs = [p.communicate(timeout=120)[0] for p in firings]
        assert w.head == tip and all(o.count("NEWER CODE") == 1 for o in outs), outs
        assert not w.ledger() and not list((w.top / "logs/dashboard-job").glob(".job.lock.entering.*"))
        case("four firings of one minute do not hold each other back")
        for step in (["--evening-send"], ["--once", "--no-retake"]):
            tip = w.push(f"CODE FOR {step[0]}")
            firings = [w.launch("auto", "--only", phone, *step) for phone in ("s26", "pixel8a", "pixel11pro", "iphone18pro")]
            outs = [p.communicate(timeout=120)[0] for p in firings]
            assert w.head == tip and all(o.count(f"CODE FOR {step[0]}") == 1 for o in outs), outs
            assert not any("stayed behind" in row["reason"] for row in w.ledger()), w.ledger()
        case("nor when launchd starts them, each under a ./bench that stays")
        late = w.top / "logs/late/bench"
        put(late, "import subprocess, sys, time\ntime.sleep(6)\n"
                  "sys.exit(subprocess.call([sys.executable, '-B', 'scripts/dashboard_job.py', *sys.argv[2:]]))\n")
        tip = w.push("CODE FOR A SLOW START")
        slow = subprocess.Popen([sys.executable, str(late), "dashboard-job", *EVENING], cwd=w.top, env=w.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, rc = w.fire()
        slow_out = slow.communicate(timeout=120)[0]
        assert w.head == tip and "CODE FOR A SLOW START" in out and "CODE FOR A SLOW START" in slow_out and not any(
            "stayed behind" in row["reason"] for row in w.ledger()), (out, slow_out, w.ledger())
        case("nor when the ./bench of one is there long before its job is")

        # a night firing of a phone: nothing is plugged in here, so it ends at the device
        tip = w.push("NIGHT CODE")
        out, rc = w.fire("auto", "--only", "s26", "--once", "--no-retake", PATH="/usr/bin:/bin")
        assert w.head == tip and out.count("NIGHT CODE") == 1, out
        case("a phone's own night firing does the same")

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
        row = w.ledger()[-1]
        assert rc == 0 and w.head == at and "LATER CODE" not in out and "evening send s26" in out, out
        assert (row["device"], row["verdict"], row["exit"]) == ("s26", "EVENING", "0")
        assert "the checkout stayed behind origin/main: no fast-forward of main" in row["reason"] and "a sitting or a campaign driver" in row["reason"]
        case("under a running sitting the checkout stays, the firing goes on, and its ledger line says so")

        # a local change in the way
        cells = w.top / "matrices/dashboard-text-v1.cells"
        mine = cells.read_text() + "# mine\n"
        cells.write_text(mine)
        out, rc = w.fire()
        assert rc == 0 and w.head == at and cells.read_text() == mine and "git refused it" in w.ledger()[-1]["reason"], out
        git(w.top, "checkout", "-q", "--", ".")
        case("over a local change the checkout stays, and the change too")

        for words, change in (("the fetch failed", lambda: git(w.top, "remote", "set-url", "origin", str(temp / "nowhere"))),
                              ("push_bench is off", lambda: (w.top / "ops/autopilot/switch.json").write_text('{"push_bench": false}')),
                              ("it is on weekly, which is not main", lambda: git(w.top, "switch", "-q", "-c", "weekly"))):
            change()
            out, rc = w.fire()
            assert rc == 0 and w.head == at and "evening send s26" in out and words in w.ledger()[-1]["reason"], (words, out, w.ledger()[-1:])
            git(w.top, "remote", "set-url", "origin", str(w.origin))
            git(w.top, "checkout", "-q", "--", ".")
        case("no network, a switch that is off or a branch nobody named: the firing goes on and says which")
        out, rc = w.fire(DASHBOARD_POST_FF_BRANCHES="weekly")
        assert rc == 0 and w.head == tip and out.count("LATER CODE") == 1, out
        case("a job worktree's own branch moves when DASHBOARD_POST_FF_BRANCHES names it")
    print(f"OK {cases} cases")


if __name__ == "__main__":
    main()

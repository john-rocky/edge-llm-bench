#!/usr/bin/env python3
"""Offline tests of how a firing of the weekly job begins (dashboard_job.begin_on_main): on origin/main, or as it is and saying so.

  python3 scripts/dashboard_job_forward_selftest.py

The real command runs in a small checkout of its own whose origin is a bare repository here; no phone, no network."""
import csv
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("scripts", "android/bench", "android/ddp", "ops", "matrices")
FILES = ("android/engine-pins.json", "environment.lock.json", ".gitignore")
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


class World:
    def __init__(self, temp, name):
        base = temp / name
        root = base / "root"
        for folder in FOLDERS:
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__", "local-paths.json"))
        for file in FILES:
            shutil.copyfile(ROOT / file, root / file)
        # no evening window: the evening step ends at once, after its beginning
        text = (root / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8")
        import json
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
        git(self.other, "commit", "-qam", words)
        git(self.other, "push", "-q", "origin", "HEAD:main")
        return git(self.other, "rev-parse", "HEAD")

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

        # a night firing of a phone: nothing is plugged in here, so it ends at the device
        tip = w.push("NIGHT CODE")
        out, rc = w.fire("auto", "--only", "s26", "--once", "--no-retake", PATH="/usr/bin:/bin")
        assert w.head == tip and out.count("NIGHT CODE") == 1, out
        case("a phone's own night firing does the same")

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

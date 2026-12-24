#!/usr/bin/env python3
"""A machine's module that outlives its firing (dashboard_job.leftovers) beside the firing and the posts: the firing's last
word to ./bench stays the firing's, and a post does not take the module for a sitting.

  python3 scripts/test_leftover_beside.py

No phone, no network, no results/raw."""
import csv
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import dashboard_job  # noqa: E402
import dashboard_post  # noqa: E402

# in the place of scripts/dashboard_job.py of a checkout of its own: the real leftovers(), a module that is at it until a
# file is there, and the job's own last lines
JOB = '''import os, signal, sys, time
sys.path.insert(0, {scripts!r})
import dashboard_job as dj
top = {top!r}
dj.LOG_DIR = top + "/logs/dashboard-job"
def until(name):
    end = time.monotonic() + 300
    while not os.path.exists(top + "/" + name) and time.monotonic() < end:
        time.sleep(0.05)
if "--leftover" in sys.argv:
    print(dj.LEFTOVER_LOADED, flush=True)
    open(top + "/at-work", "w").close()
    until("let-it-end")
    if os.environ.get("BENCH_JOB_ENDED"):
        open(os.environ["BENCH_JOB_ENDED"], "w").write("0")
    open(top + "/over", "w").close()
elif "auto" in sys.argv:
    dj.leftovers({{"devices": {{"pc": {{"platform": "windows"}}}}}}, sys.argv[1:], wait=20, command=(sys.executable, os.path.abspath(__file__)))
    open(top + "/let-it-end", "w").close()
    until("over")
    os.kill(os.getpid(), signal.SIGKILL)
else:
    open(top + "/sitting", "w").close()
    until("let-it-end")
'''


class LeftoverBeside(unittest.TestCase):
    def setUp(self):
        self.top = Path(tempfile.mkdtemp(prefix="leftover-beside-")).resolve()
        self.addCleanup(shutil.rmtree, self.top, ignore_errors=True)
        (self.top / "scripts").mkdir()
        shutil.copy2(SCRIPTS.parent / "bench", self.top / "bench")
        (self.top / "scripts/dashboard_job.py").write_text(JOB.format(scripts=str(SCRIPTS), top=str(self.top)))

    def start(self, *words):
        job = subprocess.Popen([sys.executable, *words], cwd=self.top, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.addCleanup(job.wait)
        self.addCleanup((self.top / "let-it-end").touch)
        return job

    def until(self, name):
        end = time.monotonic() + 120
        while not (self.top / name).exists():
            self.assertLess(time.monotonic(), end, f"no {name}")
            time.sleep(0.05)

    def test_a_firing_killed_after_its_leftover_ended_has_its_line(self):
        self.start("bench", "dashboard-job", "auto").wait(timeout=300)
        with open(self.top / "logs/dashboard-job/ledger.tsv", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
        self.assertEqual([(r["device"], r["verdict"], r["exit"]) for r in rows], [("pc", "TIMEOUT", str(dashboard_job.EXIT_TIMEOUT)), ("auto", "DIED", "-9")])

    def test_a_post_runs_while_a_leftover_is_at_work(self):
        self.start("scripts/dashboard_job.py", "auto", "--leftover", "windows")
        self.until("at-work")
        self.assertEqual(dashboard_post.running_drivers(str(self.top)), [])
        self.start("scripts/dashboard_job.py", "s26")     # a sitting beside it still holds the post
        self.until("sitting")
        self.assertEqual([rest for _, rest in dashboard_post.running_drivers(str(self.top))], ["scripts/dashboard_job.py s26"])


if __name__ == "__main__":
    unittest.main()

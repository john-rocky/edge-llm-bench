#!/usr/bin/env python3
"""How a firing begins (dashboard_job.begin_on_main) beside the weeks of the machines of their own, in a copy of this checkout
without its results, logs and local settings, as the trial of a new commit has it.

  python3 scripts/test_weekly_starts.py

No phone, no network, no results/raw."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
LEFT_OUT = {".git", "results", "logs", "__pycache__", "local-paths.json", "switch.local.json"}


class Starts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="weekly-starts-")
        cls.addClassCleanup(temp.cleanup)
        cls.tree = Path(temp.name) / "tree"
        cls.tree.mkdir()
        for name in ("android", "bench", "matrices", "models", "ops", "prompts", "scripts", "methodology", "windows", "devices", "environment.lock.json"):
            if (ROOT / name).is_dir():
                shutil.copytree(ROOT / name, cls.tree / name, symlinks=True, ignore=lambda folder, names: LEFT_OUT.intersection(names))
            elif (ROOT / name).exists():
                shutil.copy2(ROOT / name, cls.tree / name)
        cls.logs = cls.tree / "logs/dashboard-job"

    def job(self, *words, **more):
        shutil.rmtree(self.logs, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("BENCH_JOB_")}
        done = subprocess.run([sys.executable, "-B", str(self.tree / "scripts/dashboard_job.py"), *words], cwd=self.tree, env={**env, **more},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, done.stdout[-600:] + done.stderr[-600:])
        return sorted(p.name for p in self.logs.glob("*"))

    def test_a_cut_ledger_line_does_not_stop_the_next_sitting(self):
        self.logs.mkdir(parents=True, exist_ok=True)
        path = self.logs / "ledger.tsv"
        path.write_bytes(b"started\tended\tdevice\tcampaign\tverdict\treason\texit\tminutes\tattempt\n"
                         b"start\tend\tp\t\tDEVICE\tstorage \xe2\x80")
        check = """
import datetime
import dashboard_job as job
import session_check

job.cuts_untold("p", {"platform": "android"}, datetime.date.today())
job.ledger(dict(started="later", ended="end", device="p", campaign="trial", verdict="BUSY",
                reason="by day: busy", exit=3, minutes=1, attempt=1), checkout=False)
print(session_check.Repo(job.ROOT).ledger()[-1]["started"])
print(job.day_waits())
"""
        result = subprocess.run([sys.executable, "-B", "-c", check], cwd=self.tree / "scripts",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("later\nby day since later", result.stdout)

    def test_every_writer_begins_a_line_of_its_own(self):
        """./bench writes the line of a job that broke, and the release script its own."""
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            shutil.copy2(ROOT / "bench", top / "bench")
            (top / "scripts").mkdir()
            (top / "scripts/dashboard_job.py").write_text("raise SystemExit('broken')\n")
            path = top / "logs/dashboard-job/ledger.tsv"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"head\nstart\tend\tstorage \xe2\x80")
            subprocess.run([sys.executable, "-B", str(top / "bench"), "dashboard-job", "auto"], cwd=top, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            self.assertIn(b"\tDIED\t", path.read_bytes().split(b"\n")[2])
            path.write_bytes(path.read_bytes()[:-1])
            check = "import release_road, sys, time; release_road.ledger(sys.argv[1], 'later', time.monotonic(), 'OK', 'words', 0)"
            result = subprocess.run([sys.executable, "-B", "-c", check, str(top)], cwd=self.tree / "scripts", capture_output=True, text=True, timeout=60)
            self.assertEqual((result.returncode, path.read_bytes().split(b"\n")[3][:6]), (0, b"later\t"), result.stderr[-600:])

    def test_a_cut_line_of_the_posts_does_not_stop_the_next_push(self):
        """A push takes only the commits that the posts' ledger names."""
        shutil.rmtree(self.logs, ignore_errors=True)
        check = """
import dashboard_post as post
import night_report
top, path = post.ROOT, night_report.POST_LEDGER
post.write_ledger(top, dict(started="2026-01-02 02:00:00", bench_commit="a" * 40, note="held \u2026"))
with open(path, "rb+") as fh:
    fh.truncate(len(fh.read()) - 2)
post.write_ledger(top, dict(started="2026-01-02 03:00:00", bench_commit="b" * 40, note='"quoted" note'))
print(sorted(x[0] for x in post.ledger_commits(top, "bench_commit")), len(night_report.read_lines(path)))
"""
        result = subprocess.run([sys.executable, "-B", "-c", check], cwd=self.tree / "scripts", capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stdout), (0, "['a', 'b'] 3\n"), result.stderr[-600:])

    def test_the_trial_of_a_commit_runs_no_week(self):
        """--starts asks whether the firing's own command would start: it loads and runs nothing."""
        for words in (["auto"], ["auto", "--only", "linux-cpu"], ["auto", "--only", "winpc"], ["auto", "--only", "s26"]):
            with self.subTest(words):
                self.assertEqual(self.job(*words, "--starts"), [], "a trial leaves no log and no ledger line")

    def test_what_closes_an_earlier_week_writes_no_line_about_the_checkout(self):
        """A checkout that stays behind origin/main is said by the firing itself, not once more by each process it starts."""
        for platform in ("linux", "windows"):
            with self.subTest(platform):
                self.assertNotIn("ledger.tsv", self.job("auto", "--leftover", platform, BENCH_JOB_BEGUN_ON="the fetch failed"))


if __name__ == "__main__":
    unittest.main()

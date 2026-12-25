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

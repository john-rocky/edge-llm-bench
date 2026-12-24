#!/usr/bin/env python3
"""Run the retry decision with made-up replies from the GitHub jobs API."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).with_name("ask_again.py")
GREEN = {"conclusion": "success", "runner_name": "ubuntu", "steps": [{"name": "Set up job"}]}
SKIPPED = {"conclusion": "skipped"}
NO_MAC = {"name": "tests that need macOS", "conclusion": "cancelled", "steps": [], "runner_name": None, "runner_id": 0}


class AskAgain(unittest.TestCase):
    def check(self, expected, jobs, attempt=1, total=None):
        answer = {"total_count": len(jobs) if total is None else total, "jobs": jobs}
        run = subprocess.run([sys.executable, "-B", str(SCRIPT), str(attempt)], input=json.dumps(answer),
                             text=True, capture_output=True)
        self.assertEqual(run.returncode, expected, run.stderr or run.stdout)
        self.assertRegex(run.stdout, r"^[^\n]+\.\n$")

    def test_no_mac(self):
        self.check(0, [GREEN, NO_MAC, SKIPPED])
        self.check(0, [NO_MAC, dict(NO_MAC, name="another job", runner_name="")], attempt=2)

    def test_another_job_failed(self):
        self.check(3, [NO_MAC, dict(GREEN, conclusion="failure")])

    def test_stopped_after_start(self):
        for evidence in ({"steps": GREEN["steps"]}, {"runner_name": "mac-1"}, {"runner_id": 42}):
            with self.subTest(evidence=evidence):
                self.check(3, [NO_MAC, {**NO_MAC, **evidence}])

    def test_all_green(self):
        self.check(3, [GREEN, SKIPPED])

    def test_third_attempt(self):
        self.check(3, [NO_MAC], attempt=3)

    def test_second_page(self):
        self.check(3, [GREEN] * 99 + [NO_MAC], total=101)

    def test_incomplete_answer(self):
        self.check(3, [])
        self.check(3, [NO_MAC, {"conclusion": None}])
        self.check(3, [NO_MAC, {"conclusion": "cancelled"}])


if __name__ == "__main__":
    unittest.main()

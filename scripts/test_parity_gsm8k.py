#!/usr/bin/env python3
"""parity_gsm8k.py writes no score for a run that could not answer. A shell script stands in for litert-mac-verify.

    python3 scripts/test_parity_gsm8k.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "parity_gsm8k.py")


class Arm(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gsm8k-")
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.reports = os.path.join(self.dir, "reports")
        self.model = os.path.join(self.dir, "model.litertlm")
        open(self.model, "w").close()

    def program(self, body):
        path = os.path.join(self.dir, "verify")
        with open(path, "w") as fh:
            fh.write(f"#!/bin/sh\necho call >> {self.dir}/calls\n{body}\n")
        os.chmod(path, 0o755)
        return path

    def run_it(self, program, model=None):
        env = dict(os.environ, LITERT_MAC_VERIFY=program, GSM8K_REPORTS=self.reports)
        return subprocess.run([sys.executable, SCRIPT, "--which", "int4", "--n", "3", "--litertlm", model or self.model],
                              capture_output=True, text=True, env=env)

    def calls(self):
        try:
            with open(os.path.join(self.dir, "calls")) as fh:
                return len(fh.readlines())
        except FileNotFoundError:
            return 0

    def nothing_written(self, done, calls):
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("No report was written", done.stderr)
        self.assertFalse(os.path.exists(self.reports))
        self.assertEqual(self.calls(), calls)

    def test_no_program(self):
        self.nothing_written(self.run_it(os.path.join(self.dir, "absent")), 0)

    def test_no_model_file(self):
        self.nothing_written(self.run_it(self.program("echo 'OUTPUT: [#### 18]'"), os.path.join(self.dir, "absent")), 0)

    def test_first_call_without_output(self):
        self.nothing_written(self.run_it(self.program("echo 'cannot load the model' >&2; exit 1")), 1)

    def test_answers_are_scored(self):
        done = self.run_it(self.program("echo 'OUTPUT: [#### 18]'"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        report = [f for f in os.listdir(self.reports)]
        self.assertEqual(len(report), 1)
        with open(os.path.join(self.reports, report[0])) as fh:
            self.assertEqual(json.load(fh)["correct"], 1)


if __name__ == "__main__":
    unittest.main()

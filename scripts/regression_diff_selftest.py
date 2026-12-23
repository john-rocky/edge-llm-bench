#!/usr/bin/env python3
"""scripts/regression_diff.py on made-up scores. No device, no network.

  python3 scripts/regression_diff_selftest.py [-v]
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_summary  # noqa: E402
import gone  # noqa: E402
import regression_diff  # noqa: E402


def score(tag, acc, **more):
    return {"source": f"results/quality/{tag}.json", "tag": tag, "n": "100", "acc": str(acc), "max_tokens": "1024", "thinking": "off", **more}


class Accuracy(unittest.TestCase):
    def verdict(self, *rows):
        """-> (exit code, the first word of the pair's line)"""
        out = io.StringIO()
        words = ["regression_diff.py", "quality", "--no-rebuild", "--baseline-tag", "old", "--candidate-tag", "new"]
        with patch.object(regression_diff, "load_csv", lambda name: list(rows)), patch.object(sys, "argv", words), contextlib.redirect_stdout(out):
            code = regression_diff.main()
        return code, out.getvalue().splitlines()[-1].split()[0]

    def test_a_pair_of_scores(self):
        for new, want in ((score("new", 0.85), (1, "REGRESSION")), (score("new", 0.89), (0, "OK")), (score("new", 0.95), (0, "IMPROVED")),
                          (score("new", 0.85, max_tokens="256"), (0, "NOT-COMPARABLE")), (score("new", 0.85, thinking="on"), (0, "NOT-COMPARABLE")),
                          (score("new", 0.85, n="50"), (0, "NOT-COMPARABLE"))):
            self.assertEqual(self.verdict(score("old", 0.90), new), want, new)

    def test_the_summary_is_rebuilt_without_this_commands_own_arguments(self):
        given = []
        with patch.object(build_summary, "main", lambda args=None: given.append(sys.argv[1:] if args is None else args)), \
                patch.object(sys, "argv", ["regression_diff.py", "quality", "--baseline-tag", "old"]):
            regression_diff.rebuild_summary()
        self.assertEqual(given, [[]])

    def test_a_tag_may_be_called_device(self):
        with patch.object(sys, "argv", ["regression_diff.py", "quality", "--no-rebuild", "--baseline-tag", "device", "--candidate-tag", "new"]), \
                patch.object(regression_diff, "load_csv", lambda name: [score("device", 0.9), score("new", 0.9)]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(regression_diff.main(), 0)


class Gone(unittest.TestCase):
    """A command that is gone says in one line what to type now, ends with 2 and does nothing else (gone.py says how long)."""

    def gone(self, program, typed, *instead):
        script = os.path.join(regression_diff.ROOT, "scripts", program)
        with tempfile.TemporaryDirectory() as empty:
            run = subprocess.run([*([] if program.endswith(".sh") else [sys.executable]), script, *typed.split()], cwd=empty, capture_output=True, text=True)
            self.assertEqual(os.listdir(empty), [])
        self.assertEqual((run.returncode, run.stdout, run.stderr.count("\n")), (2, "", 1), run.stderr)
        self.assertTrue(run.stderr.startswith(f"scripts/{program}"), run.stderr)
        named = run.stderr.split("./bench ")[1:]
        self.assertEqual([part.split()[0] for part in named], list(instead))
        for part in named:      # what the line names is there
            said = subprocess.run([sys.executable, os.path.join(regression_diff.ROOT, "bench"), part.split()[0], "--help"], capture_output=True, text=True).stdout
            self.assertLessEqual(set(re.findall(r"--[a-z]+", part)), set(re.findall(r"--[a-z]+", said)), part)
        for path in re.findall(r"(?:docs|matrices)/[\w./-]+\w", run.stderr):
            self.assertTrue(os.path.isfile(os.path.join(regression_diff.ROOT, path)), path)

    def test_the_answers_go_when_the_next_litert_lm_is_pinned(self):
        with open(os.path.join(regression_diff.ROOT, "android", "engine-pins.json")) as fh:
            pinned = json.load(fh)["android_pins"]["litert-lm"]
        now, last = ([int(n) for n in re.findall(r"\d+", tag)[:3]] for tag in (pinned, gone.LAST))
        if now > last:
            print(f"LiteRT-LM {pinned} is pinned.\n" + gone.__doc__.split("\n\n")[1])
            self.skipTest("not red: the move of the pin does not wait for this")

    def test_longctx_day0(self):
        self.gone("longctx_day0.sh", "mac v0.18.0 --check-only", "regress")

    def test_longctx_ladder_diff(self):
        self.gone("longctx_ladder_diff.py", "--baseline campaign:a --candidate campaign:b", "dashboard", "digest")

    def test_regression_report(self):
        self.gone("regression_report.py", "--engine litert-lm --version v0.16.0 device --baseline campaign:a --candidate campaign:b", "regress", "digest")

    def test_regression_diff_device(self):
        self.gone("regression_diff.py", "device --baseline campaign:a --candidate campaign:b", "digest")


if __name__ == "__main__":
    unittest.main()

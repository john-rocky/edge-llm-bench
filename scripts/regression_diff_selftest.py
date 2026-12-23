#!/usr/bin/env python3
"""scripts/regression_diff.py on made-up scores. No device, no network.

  python3 scripts/regression_diff_selftest.py [-v]
"""
import contextlib
import io
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_summary  # noqa: E402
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

    def test_speed_is_sent_to_the_digest(self):
        out = io.StringIO()
        with patch.object(sys, "argv", ["regression_diff.py", "device", "--baseline", "engine:v1.4.0"]), contextlib.redirect_stderr(out), \
                self.assertRaises(SystemExit) as ended:
            regression_diff.main()
        self.assertEqual(ended.exception.code, 2)
        self.assertIn("./bench digest --subject <runtime> --run", out.getvalue())


if __name__ == "__main__":
    unittest.main()

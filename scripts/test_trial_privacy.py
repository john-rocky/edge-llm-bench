#!/usr/bin/env python3
"""Check the current files in results/trials before publication."""
import os
import re
import unittest

# Keep the privacy check on the logs that will actually be published.
TRIALS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "results", "trials"))


class TheTrialFolders(unittest.TestCase):
    """A log below results/trials holds the command of a launch and what the program printed, a record what the runner measured."""
    NOT_IN_A_LOG = {
        "a mark of the script that started the launch": re.compile(r"^[A-Z]{2,}\d*_(?:LAUNCH|COMMAND|END|DONE)\b", re.M),
        "a file that a script stops at": re.compile(r"/[\w./-]*_stop\b|\becho STOPPED\b"),
        "names of other programs": re.compile(r'"(?:busyOthers|others)"\s*:\s*\[\s*"'),
        "a home folder": re.compile(r"/(?:Users|home)/\w|(?i:[a-z]:\\+users\\+\w)"),
    }

    def wrong(self, text):
        return [what for what, words in self.NOT_IN_A_LOG.items() if words.search(text)]

    def test_no_log_says_more_than_the_command_and_the_output(self):
        folder, told, read = TRIALS, [], 0
        for where, _, names in sorted(os.walk(folder)):
            for name in sorted(names):
                with open(os.path.join(where, name), encoding="utf-8", errors="replace") as fh:
                    told += [f"{os.path.relpath(os.path.join(where, name), folder)}: {what}" for what in self.wrong(fh.read())]
                read += 1
        self.assertEqual(told, [])
        self.assertGreater(read, 300)

    def test_what_is_found_and_what_is_not(self):
        for text, what in (("$ x\nRUN2_LAUNCH n=1", 0), ("RUN_DONE launches=4", 0), ("if [ -e /data/local/tmp/a_stop ]; then exit 9; fi", 1), ("then echo STOPPED; exit 9", 1),
                           ('{"busyOthers": ["editor:21%"]}', 2), ('"others": [ "editor:21%"', 2), ("/Users/someone/models", 3), ("ls /home/someone", 3), (r"C:\Users\someone\models", 3), (r"c:\\users\\someone", 3)):
            self.assertEqual(self.wrong(text), [list(self.NOT_IN_A_LOG)[what]], text)
        for text in ("$ llama-cli -m a.gguf -n 256", "main: n_launch = 1", '"finish": "max_tokens_or_stop"', '"busyOthers": []', '"others": 3', r"C:\models\a.gguf", "/data/local/tmp/trial/a", "STOPPED"):
            self.assertEqual(self.wrong(text), [], text)


if __name__ == "__main__":
    unittest.main()

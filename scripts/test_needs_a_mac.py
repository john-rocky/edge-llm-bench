#!/usr/bin/env python3
"""Which pushes ask for a Mac: a small repository made by the test."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import needs_a_mac

ROOT = Path(__file__).resolve().parents[1]


class Push(unittest.TestCase):
    def test_records_and_lists_need_none(self):
        self.assertEqual(needs_a_mac.answer(["results/raw/a/1.json", "devices/x.tsv", "scripts/data/moves.json"]), "no")
        for files in (None, [], ["results/raw/a/1.json", "scripts/x.py"], ["ios/BenchmarkApp/x.swift"], ["environment.lock.json"], [".github/tests.tsv"]):
            self.assertEqual(needs_a_mac.answer(files), "yes", files)

    def test_the_folders_hold_nothing_that_a_mac_test_reads(self):
        """The tests of the job, and the files that they name: none lies in a folder that asks for no Mac."""
        rows = [line.split("\t") for line in (ROOT / ".github/tests.tsv").read_text(encoding="utf-8").splitlines() if line.startswith("macos-selftest\t")]
        self.assertTrue(rows)
        for row in rows:
            path = next(word for word in row[2].split() if "/" in word)
            self.assertFalse(path.startswith(needs_a_mac.RECORDS), path)
            words = re.findall(r"""(?:\$repo|\$ROOT|ROOT)["']?\s*/\s*["']?([\w./-]+)""", (ROOT / path).read_text(encoding="utf-8"))
            self.assertEqual([w for w in words if (w + "/").startswith(needs_a_mac.RECORDS)], [], path)

    def test_the_files_come_from_the_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*words):
                return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b", *words], cwd=tmp, check=True, capture_output=True, text=True).stdout.strip()

            def commit(name):
                path = Path(tmp, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
                git("add", "-A")
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")
            git("init", "-q")
            tips = [commit(name) for name in ("bench", "results/raw/a.json", "docs/\u00e4.md", "scripts/x.py")]
            event, output, here = Path(tmp, "event.json"), Path(tmp, "output"), os.getcwd()
            os.chdir(tmp)
            try:
                for before, after, want in ((tips[0], tips[2], "no"), (tips[0], tips[3], "yes"), (tips[2], tips[3], "yes"), ("0" * 40, tips[2], "yes")):
                    event.write_text(json.dumps({"before": before, "after": after}))
                    output.write_text("")
                    with patch.dict(os.environ, GITHUB_EVENT_NAME="push", GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output)), contextlib.redirect_stdout(io.StringIO()):
                        needs_a_mac.main()
                    self.assertEqual(output.read_text(), f"mac={want}\n")
                event.write_text(json.dumps({"action": "synchronize", "before": tips[0], "after": tips[2]}))
                for kind in ("pull_request", "workflow_dispatch", ""):
                    output.write_text("")
                    with patch.dict(os.environ, GITHUB_EVENT_NAME=kind, GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output)), contextlib.redirect_stdout(io.StringIO()):
                        needs_a_mac.main()
                    self.assertEqual(output.read_text(), "mac=yes\n", kind)
                event.write_text(json.dumps({"pull_request": {}}))
                with patch.dict(os.environ, GITHUB_EVENT_PATH=str(event)):
                    self.assertIsNone(needs_a_mac.pushed())
            finally:
                os.chdir(here)


if __name__ == "__main__":
    unittest.main()

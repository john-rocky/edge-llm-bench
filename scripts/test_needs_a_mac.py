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
                git("add", name)
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")
            git("init", "-q")
            tips = [commit(name) for name in ("bench", "results/raw/a.json", "docs/\u00e4.md", "scripts/x.py")]
            event, output, here = Path(tmp, "event.json"), Path(tmp, "output"), os.getcwd()
            os.chdir(tmp)
            try:
                def said(before, after, title="Add weekly measurements", runs=()):
                    event.write_text(json.dumps({"before": before, "after": after, "head_commit": {"message": title}}))
                    output.write_text("")
                    reply = runs if isinstance(runs, Exception) else [runs] if isinstance(runs, str) else \
                        [json.dumps({"workflow_runs": [{"head_sha": sha, "head_commit": {"message": of}} for sha, of in runs]})]
                    with patch.dict(os.environ, GITHUB_EVENT_NAME="push", GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output), GITHUB_REPOSITORY="o/r"), \
                            patch.object(needs_a_mac.ask_again.subprocess, "check_output", side_effect=reply) as asked, contextlib.redirect_stdout(io.StringIO()):
                        needs_a_mac.main()
                    self.assertEqual(["status=success" in str(call) for call in asked.call_args_list], [True] * (title not in needs_a_mac.ask_again.RECORDS))
                    return output.read_text()
                for before, after, want in ((tips[0], tips[2], "no"), (tips[0], tips[3], "yes"), (tips[2], tips[3], "yes"), ("0" * 40, tips[2], "yes")):
                    self.assertEqual(said(before, after), f"mac={want}\n")
                # A list after a program: the run of the program may have been stopped for it, so its files count until a run of theirs ended well.
                tips.append(commit("docs/b.md"))
                program, records = "Mend a program", "Add weekly measurements"
                for runs, want in ([(tips[3], program), (tips[2], program)], "no"), ([(tips[2], program)], "yes"), \
                        ([(tips[3], records), (tips[2], program)], "yes"), ([(tips[3], records)], "yes"), ([], "yes"), ([("0" * 40, program)], "yes"), \
                        ("null", "yes"), ("{}", "yes"), ("not json", "yes"), (OSError(), "yes"), (subprocess.TimeoutExpired("gh", 30), "yes"), \
                        (subprocess.CalledProcessError(1, "gh"), "yes"):
                    with self.subTest(runs=runs):
                        self.assertEqual(said(tips[3], tips[4], "Model list: add one", runs), f"mac={want}\n")
                self.assertEqual(said(tips[3], tips[4], records), "mac=no\n")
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

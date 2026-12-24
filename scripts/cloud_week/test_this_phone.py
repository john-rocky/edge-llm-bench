#!/usr/bin/env python3
"""A weekly comparison with the Android runner's saved engine output and a phone in a temporary folder."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import settings
import run_campaign
import run_cell

with patch.dict(os.environ):
    import selftest

ROOT = Path(settings.ROOT)
ROW = ("android litert-lm org/Tiny native-benchmark-1024x256 backend=cpu regime=warm "
       "file=tiny.litertlm context-tokens=2048 runs=2 cooldown=0 turns=tiny")


class Phone(unittest.TestCase):
    def setUp(self):
        tmp, state, dev, raw, env, _, model, _ = selftest.phone(True)
        self.addCleanup(shutil.rmtree, tmp)
        self.top, self.state, self.dev, self.raw = map(Path, (tmp, state, dev, raw))
        self.env = dict(env, BENCH_LOCK_DIR=tmp, HOME=tmp, GATE_RETRY="0", CAMPAIGN="test")
        self.cells = self.top / "list.cells"
        self.cells.write_text(ROW + "\n")
        self.files = self.top / "list.files.json"
        self.files.write_text(json.dumps({"org/Tiny": {"tiny.litertlm": {
            "local": model, "sha256": run_cell.sha256_file(model), "bytes": Path(model).stat().st_size}}}))

    def test_the_runner_keeps_the_lock_and_the_listed_file(self):
        with (self.top / "edge-llm-bench-android-FAKESELF.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ran = subprocess.run([sys.executable, run_campaign.__file__, self.cells, "--week-files", self.files,
                                  "--lock-fd", str(lock.fileno())], env=self.env, pass_fds=(lock.fileno(),),
                                 text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(ran.returncode, 0, ran.stdout)
        record = json.loads(next(self.raw.rglob("*.json")).read_text())
        self.assertEqual(record["model"]["sha256"], run_cell.sha256_file(self.top / "fake_model.litertlm"))
        self.assertNotIn("serialSha256", record["device"])


if __name__ == "__main__":
    unittest.main()

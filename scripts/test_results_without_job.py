#!/usr/bin/env python3
"""Results are summed up and shown also when the weekly job does not start: the summary, the tables and what the page reads load
neither scripts/dashboard_job.py nor scripts/session_check.py, in any way that a run takes.

A copy of this checkout without its results, in which both files end with an error, and a few made-up records of a Mac: three runs
of the pinned LiteRT-LM and three of a newer release. No device, no network.

  python3 scripts/test_results_without_job.py
"""
import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import version_pins  # noqa: E402

BROKEN = 'raise RuntimeError("loaded: a file that does not start")\n'
MODEL, TASK, ROW = "org/m-litert", "short-chat", "mac litert-lm org/m-litert short-chat runs=3"
LEFT_OUT = shutil.ignore_patterns(".git", "results", "ios", "tools", "__pycache__", "logs", ".build", "node_modules")
SHOWN = """
import sys
sys.path[:0] = ["scripts", "scripts/history_page"]
import regression_watch, render_dashboard_html, render_leaderboard  # what the page reads
import csv
rows = list(csv.DictReader(open("results/summary/device-runs.csv", encoding="utf-8", newline="")))
print("NUMBER", render_leaderboard.arm_row(rows)["engine"])
"""


def record(version, run):
    return {"schemaVersion": 1, "id": f"{version}-{run}", "runtime": "litert-lm", "task": TASK, "timestamp": f"2026-12-20T0{run}:00:00Z",
            "engineVersion": version, "modelRevision": "rev1",
            "model": {"id": MODEL, "hfRepoId": MODEL, "primaryFile": "m.litertlm", "quantization": "q4"},
            "parameters": {"maxTokens": 128, "temperature": 0, "topP": 1},
            "device": {"modelIdentifier": "Mac16,9", "systemVersion": "27.0", "buildConfiguration": "Release"},
            "conditions": {"promptVersion": "v1", "protocolFlags": []},
            "outputSample": "On-device inference keeps the data of a person on the phone and answers without a network.",
            "metrics": {"coldRun": run == 0, "decodeTokensPerSecond": 100.0 + run, "promptTokensPerSecond": 1000.0, "firstTokenLatencyMS": 50,
                        "memoryPeakTotalMB": 900, "promptTokenCount": 30, "generatedTokenCount": 128, "initialThermalState": "nominal",
                        "contextTokensConfigured": 2048, "harnessStamp": "r4", "stopReason": "length"}}


class WithoutTheJob(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve() / "repo"
        shutil.copytree(REPO, self.top, ignore=LEFT_OUT, symlinks=True)
        for name in ("dashboard_job.py", "session_check.py"):
            (self.top / "scripts" / name).write_text(BROKEN)
        self.pinned = version_pins.registry_pin("mac", "litert-lm", *version_pins.on_disk(str(REPO)))[0]
        for version in (self.pinned, "v99.0.0"):
            folder = self.top / "results/raw" / f"2026-12-20-{'pinned' if version == self.pinned else 'newer'}-mac"
            folder.mkdir(parents=True)
            (folder / "litert-lm_org_m-litert_short-chat.jsonl").write_text("".join(json.dumps(record(version, run)) + "\n" for run in range(3)))

    def run_it(self, *args):
        done = subprocess.run([sys.executable, "-B", *args], cwd=self.top, capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        self.assertNotIn("a file that does not start", done.stdout + done.stderr)
        return done.stdout

    def test_the_summary_the_dashboard_and_what_the_page_reads(self):
        self.run_it("scripts/build_summary.py")
        with (self.top / "results/summary/device-runs.csv").open(encoding="utf-8", newline="") as stream:
            self.assertEqual([r["engine_version"] for r in csv.DictReader(stream)].count(self.pinned), 3)
        (self.top / "one.cells").write_text(ROW + "\n")
        self.run_it("scripts/render_dashboard.py", "--cells", "one.cells", "--md", "D.md", "--out-dir", "out")
        # the newer release is a trial beside the pinned one: the number asks which release is pinned
        self.assertIn(f"NUMBER {self.pinned}\n", self.run_it("-c", SHOWN))


if __name__ == "__main__":
    unittest.main()

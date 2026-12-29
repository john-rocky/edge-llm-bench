"""An uncounted empty reply has no speed. A normal reply at zero speed is suspect, and so is a wrong speed beside a reply
of one repeated word: such a run counts when other engines give the same reply."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import build_summary
from session_check import Check

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "results/raw/2026-12-29-dashboard-v1-m4max-k-qwen3-1.7b-mac"


class Empty(unittest.TestCase):
    def test_zero_speed(self):
        p = next(SAMPLE.glob("mlx-swift_*8bit_long*.jsonl"))
        for empty in (True, False):
            with self.subTest(empty=empty):
                r = json.loads(p.read_text().splitlines()[0])
                m = r["metrics"]
                m["decodeTokensPerSecond"] = 0
                if empty:
                    r["outputSample"] = ""
                    m.update(generatedTokenCount=0, streamedChunkCount=0, stopReason="stop",
                             totalGenerationTimeSeconds=m["firstTokenLatencyMS"]/1000, firstTokenLatencyMS=0)
                    for k in list(m):
                        if k.endswith("WallClock") or k.startswith("interTokenLatency"):
                            del m[k]
                row = build_summary.as_csv_row(build_summary.device_row(str(p), r, {}))
                self.assertEqual("reply-broken" in row["run_flags"], empty)
                check = SimpleNamespace(repo=SimpleNamespace(top=str(ROOT), history=lambda _: []), ctx={"history": None},
                                        texts={}, raw=str(SAMPLE.parent), path=str(SAMPLE), add=mock.Mock(), note=mock.Mock())
                Check.check_truth(check, {"mlx": [(str(p), r, row)]}, {}, None)
                self.assertEqual("speed-time" in [c.args[0] for c in check.add.call_args_list], not empty)

    def test_one_repeated_word(self):
        p = next(SAMPLE.glob("mlx-swift_*8bit_long*.jsonl"))
        r = json.loads(p.read_text().splitlines()[0])
        r["outputSample"] = "word " * r["metrics"]["generatedTokenCount"]
        r["metrics"]["decodeTokensPerSecond"] = 1.0     # far below what its tokens and its time give
        row = build_summary.as_csv_row(build_summary.device_row(str(p), r, {}))
        self.assertIn("reply-one-word", row["run_flags"])
        check = SimpleNamespace(repo=SimpleNamespace(top=str(ROOT), history=lambda _: []), ctx={"history": None},
                                texts={}, raw=str(SAMPLE.parent), path=str(SAMPLE), add=mock.Mock(), note=mock.Mock())
        Check.check_truth(check, {"mlx": [(str(p), r, row)]}, {}, None)
        self.assertIn("speed-time", [c.args[0] for c in check.add.call_args_list])


if __name__ == "__main__":
    unittest.main()

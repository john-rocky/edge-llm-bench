"""The iPhone gate keeps a failed launch when a retry succeeds."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
import uuid

import session_check as check
from render_leaderboard import text_fail_flags


class Retry(unittest.TestCase):
    def test_empty_then_good(self):
        with tempfile.TemporaryDirectory() as top:
            folder = Path(top) / "2026-12-31-dashboard-v1-iphone18pro-b1-ios"
            source = Path(check.ROOT) / "results/raw/2026-12-26-dashboard-v1-iphone18pro-b1-ios/device-jsonl"
            for n, place in enumerate(("device-jsonl-flagged", "device-jsonl")):
                (folder / place).mkdir(parents=True)
                for path in sorted(source.glob("llama.cpp*short-chat*.json")):
                    rec = json.loads(path.read_text())
                    stamp = datetime.fromisoformat(rec["timestamp"]) + timedelta(days=5, minutes=5*n)
                    rec.update(id=str(uuid.uuid4()), timestamp=stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
                    if n == 0 and rec["conditions"]["run"] == 3:
                        # LlamaCppRuntime sampled an end token first. BenchmarkRunner writes zeros.
                        rec["outputSample"] = ""
                        metrics = rec["metrics"]
                        metrics.update(generatedTokenCount=0, streamedChunkCount=0, firstTokenLatencyMS=0,
                                       decodeTokensPerSecond=0, stopReason="stop", decodeRateRollingWindow=[],
                                       totalGenerationTimeSeconds=0.052)
                        for k in ("interTokenLatencyP50MS", "interTokenLatencyP95MS", "interTokenLatencyP99MS",
                                  "decodeTokensPerSecondWallClock"):
                            metrics.pop(k, None)
                    stem = path.stem.rsplit("_", 1)[0]
                    file = stem + stamp.strftime("_%Y-%m-%dT%H-%M-%S") + path.stem[-5:] + ".json"
                    (folder / place / file).write_text(json.dumps(rec))
            rows = check.measurement_rows(str(folder), "results/raw/" + folder.name, {})
            self.assertEqual(len(rows), 8)
            self.assertEqual(sum(bool(text_fail_flags(row)) for _, _, row in rows), 1)
            review = check.Check(str(folder), {"repos": {}, "history": None})
            review.check_truth({"chat": rows}, {}, None)
            self.assertEqual(review.findings, [])
            # An impossible speed on a reply that does count must still be caught.
            rows[-1][1]["metrics"]["decodeTokensPerSecond"] = -1
            review.check_truth({"chat": rows}, {}, None)
            self.assertIn("speed-time", [f["rule"] for f in review.findings])


if __name__ == "__main__":
    unittest.main()

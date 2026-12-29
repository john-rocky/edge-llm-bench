"""Two queue deferrals cannot stand for two failed launches of the new build."""
import argparse
import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard_job as job
import release_sitting as release


class ReleaseTime(unittest.TestCase):
    def test_planner(self):
        root = Path(job.ROOT)
        schedule = json.loads((root / "ops/dashboard-v1/schedule.json").read_text())
        mac = schedule["devices"]["m4max"]
        model = "mlx-community/gemma-4-e2b-it-4bit"
        part = next(p for p in mac["parts"] if p["tag"] == "n")
        cells = [c for c in job.load_cells(root / part["cells"]) if c["model_id"] == model]
        pin = next((c for c in cells if not c["opts"].get("beside")), None)
        tag = next((c["opts"]["beside"] for c in cells if c["opts"].get("beside")), None)
        if not (pin and tag):
            self.skipTest("the week's list has no newer release beside this row")
        slug = job.mac_capture_name(pin).removesuffix(".jsonl")
        now = datetime.datetime(2027, 1, 1, 2)

        def available(job, dev, pair, programs, models):
            c = pair.cell
            programs[c["runtime"], c["opts"]["beside"]] = ""
            return "" if c["model_id"] == model and c["task"] == pin["task"] else "not staged"

        for reason in ("no-time", "launch-failed"):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as t:
                top = Path(t)
                (top / "matrices").symlink_to(root / "matrices")
                sessions = {}
                for day, of in (("27", "n"), ("28", "release")):
                    src = root / f"results/raw/2026-12-{day}-dashboard-v1-m4max-{of}-mac"
                    dest = top / "results/raw" / src.name.replace("12-"+day, "12-"+str(int(day)+3))
                    dest.mkdir(parents=True)
                    doc = (src / "SESSION.json").read_text().replace("2026-12-"+day, "2026-12-"+str(int(day)+3))
                    sessions[str(dest.relative_to(top))] = json.loads(doc)
                    args = argparse.Namespace(runtime="mlx-swift", model=model, task=pin["task"], tag=tag, slug=slug, out=dest)
                    release.mac_beside.refuse(args, reason, "3 more launches take about 195 s and the pairs of this run have 0 s left"
                                              if reason == "no-time" else "launch 2 of 4 (new) says SHORT 1")
                with mock.patch.multiple(job, ROOT=t, LOG_DIR=t, session_docs=lambda: sessions), \
                        mock.patch.object(release, "missing", available), mock.patch.object(release.repeat_moved, "due", return_value=[]):
                    plan = release.due(job, schedule, "m4max", mac, now, [], [], {})
                    result = release.sitting(job, schedule, "m4max", mac, now, [], [], {})
                    print(reason, [w for p, _, w in plan.left if p.cell["model_id"] == model], "queued", bool(result))
                    self.assertEqual(len(plan.days), 1)
                    self.assertEqual(bool(result), reason == "no-time")
                    if result:
                        self.assertIn(model, (top / result["cells"]).read_text())


if __name__ == "__main__":
    unittest.main()

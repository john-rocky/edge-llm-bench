"""Admission and weekly coverage for page-only Android hand runs."""
import datetime
import json
import unittest
from unittest.mock import patch

import dashboard_job as job


class PageOnlyTest(unittest.TestCase):
    def test_reference_and_coverage(self):
        with open(job.SCHEDULE) as source:
            schedule = json.load(source)
        device = schedule["devices"]["s26"]
        page_name = schedule["page_only_campaigns"][0]
        old = "results/raw/2026-11-26-dashboard-v1-s26-android"
        page = "results/raw/" + page_name
        current = "results/raw/2026-12-03-dashboard-v1-s26-android"
        rows = []
        for name, date in [(old, "2026-11-26"), (page, "2026-12-01"), (current, "2026-12-03")]:
            for second in (1, 2, 3):
                rows.append(dict(campaign=name, platform="android", device="SM-S942Q",
                                 runtime="llama.cpp", model_id="unsloth/Qwen3-0.6B-GGUF",
                                 task="short-chat", cold_run="True", decode_tps="100",
                                 engine_version="b11721", thermal_initial="nominal",
                                 timestamp=f"{date}T00:00:0{second}Z"))
        with patch.object(job, "load_rows", return_value=rows), patch.object(job, "load_admission", return_value={}), patch.object(job, "tracked_campaign_dirs", return_value=None):
            ok, _, details = job.admit(schedule, device, current, "android")
            self.assertTrue(ok)
            self.assertEqual(old, details["anchors"][0]["reference"]["campaign"])
        with patch.object(job.gone_runs, "nowhere", return_value=set()):        # made up without a folder
            sessions = job.device_sessions(schedule, rows[:-3], {})["s26"]
        self.assertEqual([old], [name for _, name in sessions])


if __name__ == "__main__":
    unittest.main()

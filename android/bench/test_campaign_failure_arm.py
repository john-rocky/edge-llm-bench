"""The weekly runner must identify the failing backend to scripts/session_check.py."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_campaign as campaign
import held_rows
import session_check


class FailedLaunch(unittest.TestCase):
    def test_one_cpu_crash_leaves_three_good_gpu_launches(self):
        matrix = Path(campaign.ROOT) / "matrices/dashboard-native-v1-android-t.cells"
        _, payload, _ = campaign.parse_cells(matrix)
        model = "litert-community/Qwen3.5-0.8B"
        cpu, gpu = [c for c in payload if c["model_id"] == model]
        with tempfile.TemporaryDirectory() as out, patch.object(campaign.subprocess, "call", return_value=1):
            campaign.run_cell_once(cpu, out, 1)
            line = (Path(out) / "FAILURES.txt").read_text().strip()
        task = cpu["task"]
        recs = [(str(i), dict(runtime=campaign.arm_of(c), model={"id": model}, task=task,
                              conditions={"exitCode": 139 if c is cpu and i == 1 else 0}))
                for c in (cpu, gpu) for i in range(3)]
        members = [dict(group=(r["runtime"], model, task), record=r["runtime"] + i + ".json",
                        exit=r["conditions"]["exitCode"]) for i, r in recs]
        anchor = dict(primary=True, cell="llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat")
        directory = held_rows.Dir("payload", {"anchor": {"anchors": [anchor]}}, members)
        finding = dict(rule="failures", severity="HOLD", detail=line)
        plan = held_rows.plan([dict(name="payload", findings=[finding])], {"payload": directory})
        self.assertFalse(plan.whole)
        self.assertEqual({r.group[0] for r in plan.rows}, {"litert-lm-cpu"}, line)
        self.assertEqual(session_check.Check.cell_records(line, recs), 3)


if __name__ == "__main__":
    unittest.main()

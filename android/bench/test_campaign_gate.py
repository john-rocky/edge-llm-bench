#!/usr/bin/env python3
"""The campaign's gate (run_campaign.apply_gate) on a phone's CPU cells: launches that alternate with another engine's stay.

The reply rates are those of 2026-12-23 on a Galaxy S26 (tok/s, native-benchmark-1024x256, three launches in turn): the
5 % spread gate put all four CPU cells aside and ran each again as one block.
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_campaign  # noqa: E402

TASK = "native-benchmark-1024x256"
LITERT, LLAMA = "litert-community/Qwen3.5-0.8B", "bartowski/Qwen_Qwen3.5-0.8B-GGUF"
S26 = {("litert-lm", "cpu", LITERT): (47.21, 35.17, 33.65),                        # spread 38.6 %
       ("llama.cpp", None, LLAMA): (51.63, 50.81, 48.67),                          # 5.8 %
       ("litert-lm", "cpu", "litert-community/LFM3-1.7B-LiteRT"): (33.48, 31.81, 31.98),    # 5.2 %
       ("llama.cpp", None, "LiquidAI/LFM3-1.7B-GGUF"): (31.34, 29.95, 28.44)}      # 9.7 %


class GateTests(unittest.TestCase):
    def judge(self, runtime, backend, model, rates, cold=False):
        """One finished cell under the gate -> (how often it ran again, records kept, records put aside)."""
        cell = {"runtime": runtime, "model_id": model, "task": TASK, "row": "",
                "opts": {"runs": "3", **({"backend": backend} if backend else {})}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(run_campaign, "GATE_RETRY", True), \
             patch.object(run_campaign, "GATE_COOLDOWN", 0), patch.object(run_campaign, "COOLDOWN", 0), patch.object(run_campaign, "wait_nominal"), \
             patch.object(run_campaign, "run_cell_once") as again, contextlib.redirect_stdout(io.StringIO()):
            stem = run_campaign.capture_stem(runtime, backend, model, TASK, None, None)
            for i, rate in enumerate(rates):
                Path(tmp, f"{stem}_2026-12-23T0{i}_run1.json").write_text(json.dumps(
                    {"timestamp": f"2026-12-23T0{i}", "metrics": {"decodeTokensPerSecond": rate, "coldRun": cold,
                                                                  "initialThermalState": "nominal"}}))
            run_campaign.apply_gate(cell, tmp, 3)
            return again.call_count, len(list(Path(tmp).glob("*.json"))), len(list(Path(tmp).glob("*.attempt1")))

    def test_a_phones_cpu_cells_keep_their_alternating_launches(self):
        for (runtime, backend, model), rates in S26.items():
            self.assertEqual(self.judge(runtime, backend, model, rates), (0, 3, 0), f"{runtime} {model}")

    def test_a_launch_at_half_the_level_is_still_run_again(self):
        for cold in (False, True):
            self.assertEqual(self.judge("llama.cpp", None, LLAMA, (24.0, 1.3, 23.0), cold), (1, 0, 3))
            self.assertEqual(self.judge("llama.cpp", None, LLAMA, (24.0, 1.3, 1.4), cold), (1, 0, 3))

    def test_a_gpu_cell_stays_under_the_spread_gate(self):
        self.assertEqual(self.judge("litert-lm", "gpu", LITERT, (47.21, 35.17, 33.65)), (1, 0, 3))
        self.assertEqual(self.judge("litert-lm", "gpu", LITERT, (47.21, 47.0, 46.8)), (0, 3, 0))


if __name__ == "__main__":
    unittest.main()

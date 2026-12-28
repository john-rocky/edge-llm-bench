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
    def judge(self, runtime, backend, model, rates, cold=False, retry=True, last=(), more=None):
        """One finished cell under the gate -> (how often it ran again, records kept, records put aside). `last`: the rates of its
        last night. self.said: {file: its lines} of what the gate wrote."""
        cell = {"runtime": runtime, "model_id": model, "task": TASK, "row": "",
                "opts": {"runs": "3", **({"backend": backend} if backend else {}), **(more or {})}}
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as before, patch.object(run_campaign, "GATE_RETRY", retry), \
             patch.object(run_campaign, "last_sitting", lambda *_: sorted(str(p) for p in Path(before).glob("*.json"))), \
             patch.object(run_campaign, "GATE_COOLDOWN", 0), patch.object(run_campaign, "COOLDOWN", 0), patch.object(run_campaign, "wait_nominal"), \
             patch.object(run_campaign, "run_cell_once") as again, contextlib.redirect_stdout(io.StringIO()):
            stem = run_campaign.capture_stem(runtime, backend, model, TASK, None, None, beside=(more or {}).get("beside"))
            for folder, day, speeds in ((tmp, 23, rates), (before, 16, last)):
                for i, rate in enumerate(speeds):
                    Path(folder, f"{stem}_2026-12-{day}T0{i}_run1.json").write_text(json.dumps(
                        {"timestamp": f"2026-12-{day}T0{i}", "metrics": {"decodeTokensPerSecond": rate, "coldRun": cold,
                                                                         "initialThermalState": "nominal"}}))
            run_campaign.apply_gate(cell, tmp, 3)
            self.said = {p.name: p.read_text().splitlines() for p in Path(tmp).glob("*.txt")}
            return again.call_count, len(list(Path(tmp).glob("*.json"))), len(list(Path(tmp).glob("*.attempt1")))

    def test_gpu_reference(self):
        cell = dict(runtime="llama.cpp", model_id=LLAMA, task=TASK, opts={"backend": "gpu"})
        stem = run_campaign.capture_stem("llama.cpp", "gpu", LLAMA, TASK)
        with tempfile.TemporaryDirectory() as tmp:
            for day, rate, on in ((1, 50, True), (2, 20, False)):
                now = Path(tmp, f"2099-01-0{day}-dashboard-v1-phone-set-android", "app-path-android")
                now.mkdir(parents=True)
                for i in range(3):
                    (now / f"{stem}_{i}.json").write_text(json.dumps({
                        "device": {"modelIdentifier": "phone"}, "engineVersion": "b13642",
                        "conditions": {"openclFaGmem": ["kernel_flash_attn_gmem"]} if on else {},
                        "metrics": {"decodeTokensPerSecond": rate}}))
            self.assertEqual(run_campaign.gate_verdict(cell, str(now), 3), "OK")

    def test_failed_gpu_launch_is_no_reference(self):
        cell = dict(runtime="llama.cpp", model_id=LLAMA, task=TASK, opts={"backend": "gpu"})
        stem = run_campaign.capture_stem("llama.cpp", "gpu", LLAMA, TASK)

        def capture(day, rate, **conditions):
            folder = Path(tmp, f"2026-12-{day}-dashboard-v1-phone-set-android", "app-path-android")
            folder.mkdir(parents=True, exist_ok=True)
            for i in range(3):
                (folder / f"{stem}_{i}.json").write_text(json.dumps({
                    "runtime": "llama.cpp-gpu", "device": {"modelIdentifier": "phone"}, "engineVersion": "b13642",
                    "conditions": conditions, "metrics": {"decodeTokensPerSecond": rate}}))
            return str(folder)

        with tempfile.TemporaryDirectory() as tmp:
            with self.subTest("earlier runs"):
                capture(21, 50, protocolFlags=["opencl-fa-gmem-not-seen"], engineSettings={"GGML_OPENCL_FA_GMEM": "1"})
                now = capture(28, 20, openclFaGmem=["kernel_flash_attn_gmem"])
                self.assertEqual(run_campaign.gate_verdict(cell, now, 3), "OK")
                self.assertEqual(run_campaign.last_sitting(cell, now), [])
            with self.subTest("retry"):
                before = capture(21, 50, protocolFlags=["opencl-fa-gmem-unexpected"], openclFaGmem=["kernel_flash_attn_gmem"])
                self.assertEqual(run_campaign.gate_verdict(cell, before, 3), "DEAD 3")
                now = capture(28, 20)
                self.assertEqual(run_campaign.gate_verdict(cell, now, 3, run_campaign.cell_records(cell, before)), "OK")
                capture(21, 50)
                self.assertEqual(run_campaign.gate_verdict(cell, now, 3), "LEVEL 40")

    def test_wrong_gpu_program(self):
        cell = dict(runtime="llama.cpp", model_id=LLAMA, task=TASK, opts={"backend": "gpu"})
        stem = run_campaign.capture_stem("llama.cpp", "gpu", LLAMA, TASK)
        with tempfile.TemporaryDirectory() as tmp:
            for flag in ("opencl-fa-gmem-not-seen", "opencl-fa-gmem-unexpected", "backend-not-registered"):
                with self.subTest(flag=flag):
                    for i in range(3):
                        Path(tmp, f"{stem}_{i}.json").write_text(json.dumps({
                            "runtime": "llama.cpp-gpu", "conditions": {"protocolFlags": [flag]},
                            "metrics": {"decodeTokensPerSecond": 20}}))
                    self.assertEqual(run_campaign.gate_verdict(cell, tmp, 3), "DEAD 3")

    def test_last_night_skips_other_files_in_the_same_repository(self):
        cell = dict(runtime="llama.cpp", model_id="o/A", task=TASK, opts={"file": "large/l.gguf"})
        stem = run_campaign.capture_stem("llama.cpp", None, "o/A", TASK)
        with tempfile.TemporaryDirectory() as tmp:
            def capture(day, file, speed, engine="b1"):
                folder = Path(tmp, f"2099-01-{day:02d}-dashboard-v1-phone-set-android", "app-path-android")
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{stem}_{speed}.json"
                path.write_text(json.dumps({"device": {"modelIdentifier": "phone"}, "engineVersion": engine,
                                            "model": {"file": file}, "metrics": {"decodeTokensPerSecond": speed}}))
                return path

            now = capture(5, "l.gguf", 12).parent
            capture(4, "s.gguf", 30)
            self.assertEqual(run_campaign.last_sitting(cell, now), [])
            earlier = capture(2, "l.gguf", 13)
            capture(2, "s.gguf", 31)
            self.assertEqual(run_campaign.last_sitting(cell, now), [str(earlier)])
            capture(3, "l.gguf", 14, engine="b0")
            self.assertEqual(run_campaign.last_sitting(cell, now), [])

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

    def test_without_re_runs_the_verdict_is_written_and_nothing_else_happens(self):
        name = f"llama.cpp {LLAMA} {TASK}"
        stay = "the re-runs are off for this list: its records stay as they were measured)"
        for what, rates, last, line in (
                ("one launch fell", (24.0, 1.3, 23.0), (), f"no gate retry {name} verdict=COLLAPSE 6 (a launch at less than half of the others; {stay}"),
                ("all three below half of the last night", (10.0, 10.2, 9.9), (24.0, 23.5, 24.4),
                 f"no gate retry {name} verdict=LEVEL 42 (below half of its last night; {stay}"),
                ("a third slower than the last night", (16.0, 16.2, 15.9), (24.0, 23.5, 24.4), None),
                ("as fast as ever", (24.0, 23.8, 23.0), (24.0, 23.5, 24.4), None),
                ("a launch is missing", (24.0, 1.3), (), None)):
            for more in ({}, {"beside": "b9"}):      # a row in turns with a newer release has one line too, not two
                with self.subTest(what, **more):
                    self.assertEqual(self.judge("llama.cpp", None, LLAMA, rates, last=last, retry=False, more=more), (0, len(rates), 0))
                    said = line and (line.replace(" verdict=", " beside=b9 verdict=") if more else line)
                    self.assertEqual(self.said, {"session_provenance.txt": [said]} if line else {})
        self.assertEqual(self.judge("llama.cpp", None, LLAMA, (10.0, 10.2, 9.9), last=(24.0, 23.5, 24.4)), (1, 0, 3))

    def test_a_gate_that_crashes_holds_no_row_back_without_re_runs(self):
        with patch.object(run_campaign, "gate_verdict", return_value="GATE_ERROR"):
            self.assertEqual(self.judge("llama.cpp", None, LLAMA, (24.0, 23.8, 23.0), retry=False), (0, 3, 0))
        self.assertEqual(list(self.said), ["session_provenance.txt"])
        self.assertIn("the gate crashed, the row is not judged", self.said["session_provenance.txt"][0])


if __name__ == "__main__":
    unittest.main()

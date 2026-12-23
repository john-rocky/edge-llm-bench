#!/usr/bin/env python3
"""llama.cpp's Snapdragon release file in a CPU row: it stays on the CPU and the record says so. No device, no adb."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_cell as cell  # noqa: E402

FLAGS, TAG = " -ngl 0 --device none", "b13368-snapdragon"
SNAPDRAGON, PLAIN = f"/d/engines/{TAG}", "/d/engines/b13368"


def command(task, engine_dir, backend=None, two_pass=False):
    return cell.engine_command("llama.cpp", backend, "/m.gguf", task, "/p.txt", 128, None, None, engine_dir=engine_dir,
                               two_pass=two_pass)[0]


class SnapdragonCpuTests(unittest.TestCase):
    def test_only_a_cpu_row_with_that_file_gets_the_flags(self):
        # llama-cli, llama-server (a text task's two passes) and llama-bench
        for task, two_pass in (("short-chat", False), ("short-chat", True), ("native-benchmark-1024x256", False)):
            self.assertEqual(command(task, SNAPDRAGON, two_pass=two_pass).count(FLAGS), 1)
            for other in (command(task, PLAIN, two_pass=two_pass), command(task, None, two_pass=two_pass)):
                self.assertNotIn("--device", other)
                self.assertNotIn("-ngl", other)
            self.assertIn("-ngl 99 ", command(task, SNAPDRAGON, "gpu", two_pass) + " ")
            self.assertNotIn("--device none", command(task, SNAPDRAGON, "gpu", two_pass))

    def test_the_dsp_library_is_looked_for_beside_the_file(self):
        self.assertEqual(cell.launch_env(SNAPDRAGON), f"LD_LIBRARY_PATH={SNAPDRAGON}/lib ADSP_LIBRARY_PATH={SNAPDRAGON}/lib")
        self.assertEqual(cell.launch_env(PLAIN), f"LD_LIBRARY_PATH={PLAIN}/lib")

    def test_the_record_says_that_it_stayed_on_the_cpu(self):
        for tag, wanted in ((TAG, ("none", 0)), ("b13368", (None, None))):
            with tempfile.TemporaryDirectory(prefix="snapdragon-cpu-") as tmp:
                model = Path(tmp, "m.gguf")
                model.write_bytes(b"offline fixture")
                argv = ["run_cell.py", "--runtime", "llama.cpp", "--task", "short-chat", "--model-id", "o/m", "--runs", "1",
                        "--file", str(model), "--out", tmp, "--serial", "NEVER-CONNECT", "--engine-build", tag]
                console = "===ENGINE_OUTPUT===\n[ Prompt: 77.9 t/s | Generation: 34.0 t/s ]\nEXIT_CODE=0\n"
                with patch.object(sys, "argv", argv), patch.dict(os.environ, {}), \
                     patch.object(cell, "ensure_model", return_value=("/m.gguf", str(model))), \
                     patch.object(cell, "push_prompt", return_value=("/p.txt", 128)), \
                     patch.object(cell, "push_two_pass", return_value={}), \
                     patch.object(cell, "observed_engine", return_value=(tag, "sha")), \
                     patch.object(cell, "load_pins", return_value={}), patch.object(cell, "adb", return_value="present"), \
                     patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "none"}), \
                     patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
                     patch.object(cell, "screen_conditions", return_value={}), patch.object(cell, "cpu_policies", return_value={}), \
                     patch.object(cell, "battery", return_value={"batteryLevel": 0.9, "batteryState": "charging"}), \
                     patch.object(cell, "run_once", return_value=(console, 0, 371.0)), contextlib.redirect_stdout(io.StringIO()):
                    cell.main()
                records = [json.loads(p.read_text()) for p in Path(tmp).glob("*.json")]
                self.assertEqual(len(records), 2)  # one a pass
                for said in (r["conditions"] for r in records):
                    self.assertEqual((said["engineBuild"], said.get("ggmlDevice"), said.get("nGpuLayers")), (tag, *wanted))
                    self.assertEqual(FLAGS in said["engineCommand"], tag == TAG)


if __name__ == "__main__":
    unittest.main()

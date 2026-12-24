#!/usr/bin/env python3
"""llama.cpp's Snapdragon release file in a CPU row: it stays on the CPU and the record says so. No device, no adb."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import parsers  # noqa: E402
import run_cell as cell  # noqa: E402

# a launch of the file with FLAGS and -lv 4 on the Galaxy S26, 2026-12-23: its lines about where things lie, each once
BUFFERS = """\
0.00.216.177 I load_tensors: offloading 0 repeating layers to GPU
0.00.216.182 I load_tensors: offloaded 0/29 layers to GPU
0.00.216.184 I load_tensors:   CPU_Mapped model buffer size =   121.72 MiB
0.00.216.184 I load_tensors:   CPU_Mapped model buffer size =     0.00 MiB
0.00.216.219 I load_tensors:   CPU_REPACK model buffer size =   372.40 MiB
0.00.403.855 I llama_context:        CPU  output buffer size =     0.58 MiB
/\b0.00.459.627 I llama_kv_cache:        CPU KV buffer size =   448.00 MiB
0.00.461.617 I sched_reserve:        CPU compute buffer size =    32.02 MiB
"""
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

    def test_a_text_task_writes_the_log_that_says_where_it_ran(self):
        for two_pass in (False, True):
            self.assertIn(" -lv 4", command("short-chat", SNAPDRAGON, two_pass=two_pass).split(" --device none")[0])
            for other in (PLAIN, None):
                self.assertNotIn("-lv", command("short-chat", other, two_pass=two_pass))
        self.assertNotIn("-lv", command("native-benchmark-1024x256", SNAPDRAGON))     # llama-bench has no such flag

    def test_only_cpu_buffers_say_that_it_stayed_on_the_cpu(self):
        lines, stayed = parsers.llama_cpu_only("===ENGINE_OUTPUT===\n" + BUFFERS, "llama-server")
        self.assertTrue(stayed)
        self.assertEqual(lines[0], "load_tensors: CPU_Mapped model buffer size = 121.72 MiB")
        self.assertEqual(len(lines), 6)
        for old, new in (("CPU_REPACK model", "OpenCL model"), ("CPU KV", "GPUOpenCL KV"), ("CPU compute", "HTP0 compute"),
                         ("CPU  output", "OpenCL  output")):
            self.assertIs(parsers.llama_cpu_only(BUFFERS.replace(old, new), "llama-server")[1], False, (old, new))
        # lines that are not there, or in other words, say nothing: neither that it stayed nor that it left
        for old, new in (("CPU compute", "x"), ("model buffer", "x"), ("buffer size", "memory"), (BUFFERS, "")):
            self.assertIsNone(parsers.llama_cpu_only(BUFFERS.replace(old, new), "llama-server")[1], (old, new))
        self.assertIs(parsers.llama_cpu_only("load_tensors: OpenCL model buffer size = 9.00 MiB", "llama-server")[1], False)
        # what was asked for is no evidence: a file without a GPU writes "offloaded 29/29 layers to GPU" (same phone and day)
        self.assertTrue(parsers.llama_cpu_only(BUFFERS.replace("offloaded 0/29", "offloaded 29/29"), "llama-cli")[1])

    def test_llama_bench_names_its_devices_in_its_json(self):
        test = {"devices": "none", "n_gpu_layers": 0, "backends": "OpenCL,HTP"}
        self.assertTrue(parsers.llama_cpu_only("", "llama-bench", [test, test])[1])
        for other in ([test, dict(test, devices="auto")], [dict(test, n_gpu_layers=99)], [{"n_gpu_layers": 99}]):
            self.assertIs(parsers.llama_cpu_only("", "llama-bench", other)[1], False)
        for other in ([], None, [{"backends": "OpenCL,HTP"}], [test, {"n_gpu_layers": 0}]):
            self.assertIsNone(parsers.llama_cpu_only("", "llama-bench", other)[1])

    def test_the_dsp_library_is_looked_for_beside_the_file(self):
        self.assertEqual(cell.launch_env(SNAPDRAGON), f"LD_LIBRARY_PATH={SNAPDRAGON}/lib ADSP_LIBRARY_PATH={SNAPDRAGON}/lib")
        self.assertEqual(cell.launch_env(PLAIN), f"LD_LIBRARY_PATH={PLAIN}/lib")

    @patch.object(cell, "script_settings", lambda _: {"threads": 4, "GGML_HEXAGON_OPPOLL": None})    # b1 is in no registry
    def test_a_phone_whose_opencl_library_lies_elsewhere(self):
        """The phone's folder comes behind the file's own, on the CPU form alone, and the engine still starts from its bin/."""
        with patch.dict(cell.phone_settings.LLAMA_CPU, {"one": {"file": "snapdragon", "ubatch": None, "libs": "/vendor/lib64"},
                                                        "two": {"file": "snapdragon", "ubatch": None}}, clear=True):
            own, plain = f"{cell.ENGINES_DIR}/b1-snapdragon", f"{cell.ENGINES_DIR}/b1"
            env = cell.launch_env(own, phone="one")
            self.assertEqual(env, f"LD_LIBRARY_PATH={own}/lib:/vendor/lib64 ADSP_LIBRARY_PATH={own}/lib")
            self.assertEqual(cell.start_dir(env), f"{own}/bin")
            for phone in ("two", "a third", None):
                self.assertEqual(cell.launch_env(own, phone=phone), f"LD_LIBRARY_PATH={own}/lib ADSP_LIBRARY_PATH={own}/lib")
            self.assertEqual(cell.launch_env(plain, phone="one"), f"LD_LIBRARY_PATH={plain}/lib")
            self.assertNotIn("/vendor/lib64", cell.launch_env(own, "gpu", phone="one"))
            # the wrapper of the lab phones finds the same folder in the same words
            script = Path(cell.ROOT, "android/ddp/ddp_cell.sh").read_text()
            body = script[script.index("start_dir() {"):script.index("\n}\n", script.index("start_dir() {")) + 3]
            for e in (env, cell.launch_env(own), cell.launch_env(plain), cell.launch_env()):
                got = subprocess.run(["sh", "-c", f'DIR={cell.DEV_DIR}\n{body}start_dir "$1"', "sh", e], capture_output=True, text=True).stdout.strip()
                self.assertEqual(got, cell.start_dir(e), e)

    def test_the_record_says_that_it_stayed_on_the_cpu(self):
        away = BUFFERS.replace("CPU compute", "OpenCL compute")
        other_words = BUFFERS.replace("buffer size", "memory")
        for tag, log, wanted, flags in ((TAG, BUFFERS, ("none", 0), []), (TAG, away, ("none", 0), ["backend-not-registered"]),
                                        (TAG, "", ("none", 0), []), (TAG, other_words, ("none", 0), []),
                                        ("b13368", "", (None, None), [])):
            known = "buffer size" in log
            with tempfile.TemporaryDirectory(prefix="snapdragon-cpu-") as tmp:
                model = Path(tmp, "m.gguf")
                model.write_bytes(b"offline fixture")
                argv = ["run_cell.py", "--runtime", "llama.cpp", "--task", "short-chat", "--model-id", "o/m", "--runs", "1",
                        "--file", str(model), "--out", tmp, "--serial", "NEVER-CONNECT", "--engine-build", tag]
                # a phone without a Qualcomm chip: the file says so at its start and goes on
                console = ("CPUPOLICY policy0 3000000 0 1 2 3\nCPUMAX 3000000\nCpus_allowed_list:\t0-3\n"
                           f"E ggml-hex: failed to load libcdsprpc.so\n===ENGINE_OUTPUT===\n{log}[ Prompt: 77.9 t/s | Generation: 34.0 t/s ]\n"
                           "EXIT_CODE=0\n")
                with patch.object(sys, "argv", argv), patch.dict(os.environ, {}), \
                     patch.object(cell, "ensure_model", return_value=("/m.gguf", str(model))), \
                     patch.object(cell, "push_prompt", return_value=("/p.txt", 128)), \
                     patch.object(cell, "push_two_pass", return_value={}), \
                     patch.object(cell, "observed_engine", return_value=(tag, "sha")), \
                     patch.object(cell, "load_pins", return_value={}), patch.object(cell, "adb", return_value="present"), \
                     patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "one"}), \
                     patch.dict(cell.phone_settings.LLAMA_CPU, {"one": {"file": "snapdragon", "ubatch": None, "libs": "/vendor/lib64"}}, clear=True), \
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
                    self.assertEqual("backendRegistered" in said, known)
                    self.assertEqual("backendNotKnown" in said, tag == TAG and not known)
                    self.assertEqual(":/vendor/lib64 " in said["engineCommand"], tag == TAG)
                    # without the clock two rows on a CPU are not compared
                    self.assertEqual((said["cpuMaxFreqMHz"]["policy0"]["start"], said["cpusAllowedList"]), (3000, "0-3"))
                    self.assertEqual([x for x in said.get("protocolFlags", []) if x == "backend-not-registered"], flags)


if __name__ == "__main__":
    unittest.main()

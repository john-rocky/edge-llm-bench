#!/usr/bin/env python3
"""Contract checks for CPU delegate evidence from a Yardstick stderr log."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from litertlm_cpu_mac import annotate_records, cpu_conditions


XNNPACK = "INFO: Replacing 4 out of 4 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 1 partitions for subgraph 0 (prefill_128).\n"
YNNPACK = "VERBOSE: Replacing 42 out of 42 node(s) with delegate (YNNPackDelegate) node, yielding 1 partitions for subgraph 1 (decode).\n"


class LiteRTLMCPUConditionsTests(unittest.TestCase):
    def test_ynnpack_partitions(self):
        log = "enable_ynnpack: auto\n" + XNNPACK + YNNPACK + YNNPACK
        log += "INFO: tensorflow/lite/delegates/ynnpack/ynnpack_delegate.cc:123: delegated op\n"
        self.assertEqual(cpu_conditions(log), {
            "ynnpackMode": "auto", "ynnpackLines": {"ops": 1, "partitions": 2},
            "cpuKernels": "ynnpack", "cpuLibrary": "both 42/42",
        })

    def test_xnnpack_only(self):
        self.assertEqual(cpu_conditions("enable_ynnpack: auto\n" + XNNPACK), {
            "ynnpackMode": "auto", "ynnpackLines": {"ops": 0, "partitions": 0},
            "cpuKernels": "xnnpack", "cpuLibrary": "xnnpack",
        })

    def test_no_delegate_line(self):
        log = "enable_ynnpack: auto\nINFO: XNNPACK CPU accelerator registered.\n"
        self.assertEqual(cpu_conditions(log), {
            "ynnpackMode": "auto", "ynnpackLines": {"ops": 0, "partitions": 0},
            "cpuKernels": None, "cpuLibrary": "xnnpack",     # YNNPACK is not in this build
        })
        self.assertIsNone(cpu_conditions(log + "INFO: YNNPACK CPU accelerator registered.\n")["cpuLibrary"])
        self.assertIsNone(cpu_conditions("")["ynnpackMode"])

    def test_path_of_the_weight_cache_leaves_the_log(self):
        # The whole script, as the runner starts it: the log it leaves is the one that is kept with the records.
        cache = "VERBOSE: XNNPack weight cache: written to '/var/folders/ab/cd/T/m.litertlm.xnnpack_cache'.\n"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            console = output.with_suffix(".log")
            for records in (b"", b'{"task": "short-chat"}\n'):      # b"": the launch failed before it wrote one
                output.write_bytes(records)
                console.write_text("first\n" + cache * 3 + YNNPACK + cache + "last\n" + cache.rstrip("\n"), encoding="utf-8")
                subprocess.run([sys.executable, str(Path(__file__).with_name("litertlm_cpu_mac.py")),
                                str(output), str(console), "0"], check=True)
                self.assertEqual(console.read_text(encoding="utf-8"), "first\n" + YNNPACK + "last\n")
            self.assertEqual(json.loads(output.read_text())["conditions"]["cpuLibrary"], "ynnpack 42/42")

    def test_only_new_records_annotated(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            console = output.with_suffix(".log")
            previous = b'{"conditions": {"cpuKernels": "xnnpack"}, "task": "short-chat"}\n'
            new = {"runtime": "litert-lm-cpu", "conditions": {"promptVersion": "v1"},
                   "metrics": {"decodeTokensPerSecond": 42.5}}
            output.write_bytes(previous + (json.dumps(new) + "\n").encode() * 2)
            console.write_text("enable_ynnpack: auto\n" + YNNPACK, encoding="utf-8")

            annotate_records(output, console, len(previous))

            self.assertTrue(output.read_bytes().startswith(previous))
            records = [json.loads(line) for line in output.read_bytes().splitlines()[1:]]
            expected = dict(new, conditions={**new["conditions"], **cpu_conditions(console.read_text())})
            self.assertEqual(records, [expected, expected])


    def test_partial_last_line_kept(self):
        # A launch killed mid-write: the complete record is annotated, the partial line stays as it was.
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            console = output.with_suffix(".log")
            full = {"runtime": "litert-lm-cpu", "conditions": {}}
            partial = b'{"runtime": "litert-lm-cpu", "cond'
            output.write_bytes((json.dumps(full) + "\n").encode() + partial)
            console.write_text(XNNPACK, encoding="utf-8")

            annotate_records(output, console, 0)

            first, rest = output.read_bytes().split(b"\n", 1)
            self.assertEqual(json.loads(first)["conditions"]["cpuKernels"], "xnnpack")
            self.assertEqual(rest, partial)


    def test_partial_inside_a_character_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            console = output.with_suffix(".log")
            full = (json.dumps({"conditions": {}}) + "\n").encode()
            partial = '{"note": "é'.encode("utf-8")[:-1]  # cut inside the two-byte character
            output.write_bytes(full + partial)
            console.write_text(XNNPACK, encoding="utf-8")

            annotate_records(output, console, 0)

            first, rest = output.read_bytes().split(b"\n", 1)
            self.assertEqual(json.loads(first)["conditions"]["cpuKernels"], "xnnpack")
            self.assertEqual(rest, partial)

    def test_bad_complete_last_line_fails(self):
        # A newline-terminated last line is a complete write: if it does not parse, that is corruption, not a cut.
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            console = output.with_suffix(".log")
            before = (json.dumps({"conditions": {}}) + "\n").encode() + b"{not json}\n"
            output.write_bytes(before)
            console.write_text(XNNPACK, encoding="utf-8")

            with self.assertRaises(ValueError):
                annotate_records(output, console, 0)
            self.assertEqual(output.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

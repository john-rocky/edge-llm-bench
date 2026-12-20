#!/usr/bin/env python3
"""Contract checks for CPU delegate evidence from a Yardstick stderr log."""
import json
from pathlib import Path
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
            "cpuKernels": "ynnpack",
        })

    def test_xnnpack_only(self):
        self.assertEqual(cpu_conditions("enable_ynnpack: auto\n" + XNNPACK), {
            "ynnpackMode": "auto", "ynnpackLines": {"ops": 0, "partitions": 0},
            "cpuKernels": "xnnpack",
        })

    def test_no_delegate_line(self):
        log = "enable_ynnpack: auto\nINFO: XNNPACK CPU accelerator registered.\n"
        self.assertEqual(cpu_conditions(log), {
            "ynnpackMode": "auto", "ynnpackLines": {"ops": 0, "partitions": 0},
            "cpuKernels": None,
        })
        self.assertIsNone(cpu_conditions("")["ynnpackMode"])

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


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Where a LiteRT-LM launch on a phone's GPU had its GPU programs from: compiled in the launch, or taken from the engine's cache
(conditions.gpuPrograms, android/bench/parsers.py litert_gpu_programs; summary column mem_state)."""
import glob
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android" / "bench")]
import build_summary  # noqa: E402
import parsers  # noqa: E402
import render_leaderboard as board  # noqa: E402

# Three launches of one build on the Galaxy S26
FOLDER = ROOT / "results/raw/2026-12-24-dashboard-v1-s26-b2-android/app-path-android"
STEM = "litert-lm-gpu_*E4B*short-chat_*_run1"
STATES = [("compiled", 0), ("cache", 4), ("cache", 4)]
# A fixture with three graphs: the second came from the cache
PARTLY = """delegate_kernel.cc:1015] Initializing OpenCL-based API from serialized data.
delegate_kernel.cc:911] Deserialization failed: DATA_LOSS: Deserialization failed.
delegate_kernel.cc:1015] Initializing OpenCL-based API from serialized data.
delegate_kernel.cc:902] Initialized InferenceContext from serialized data.
delegate_kernel.cc:1015] Initializing OpenCL-based API from serialized data.
"""


class GpuPrograms(unittest.TestCase):
    def test_real_logs_that_compiled_and_that_used_the_cache(self):
        logs = [pathlib.Path(p).read_text(errors="replace") for p in sorted(glob.glob(f"{FOLDER}/{STEM}.log"))]
        self.assertEqual([parsers.litert_gpu_programs(log) for log in logs],
                         [{"state": state, "graphs": 4, "fromCache": n} for state, n in STATES])
        self.assertTrue(all("API from serialized data" in log for log in logs))       # these words alone say nothing of the cache

    def test_some_graphs_from_the_cache(self):
        self.assertEqual(parsers.litert_gpu_programs(PARTLY), {"state": "partly", "graphs": 3, "fromCache": 1})

    def test_a_log_that_does_not_say_it(self):
        for log in ("", None, "VERBOSE: Replacing 2068 out of 2068 node(s) with delegate (LITERT_CL) node, yielding 1 partitions for subgraph 0 (decode).\n",
                    PARTLY + "===ENGINE_OUTPUT===\nno line of the engine\n"):
            self.assertIsNone(parsers.litert_gpu_programs(log))

    def test_an_older_record_has_it_from_its_log_and_stays_as_it_is(self):
        paths = sorted(p for p in glob.glob(f"{FOLDER}/{STEM}.json") if "gpuPrograms" not in (json.loads(pathlib.Path(p).read_bytes()).get("conditions") or {}))
        before = [pathlib.Path(p).read_bytes() for p in paths]
        found = {}
        for p in paths:
            record = json.loads(pathlib.Path(p).read_bytes())
            found.setdefault(record["provenance"]["rawLog"], set()).add(build_summary.device_row(p, record, {}, campaign="c")["mem_state"])
        self.assertEqual([found[log] for log in sorted(found)], [{state} for state, _ in STATES])
        self.assertEqual([pathlib.Path(p).read_bytes() for p in paths], before)

    def test_the_record_goes_before_the_log(self):
        with tempfile.TemporaryDirectory(prefix="gpu-programs-") as tmp:
            pathlib.Path(tmp, "a.log").write_text(PARTLY)

            def column(arm="litert-lm-gpu", system="Android", log="a.log", **conditions):
                record = {"runtime": arm, "task": "short-chat", "timestamp": "2026-12-24T01:00:00Z", "model": {"id": "org/m", "file": "m.litertlm"}, "metrics": {"decodeTokensPerSecond": 12},
                          "device": {"modelIdentifier": "SM-S942Q", "systemName": system}, "conditions": conditions, "provenance": {"rawLog": log}}
                return build_summary.device_row(os.path.join(tmp, "r.json"), record, {}, campaign="c")["mem_state"]
            self.assertEqual(column(), "partly")
            self.assertEqual(column(gpuPrograms={"state": "cache", "graphs": 3, "fromCache": 3}), "cache")
            self.assertFalse(column(gpuPrograms=None))         # the launch's own reading: its log does not say
            self.assertFalse(column(log="gone.log"))
            self.assertFalse(column(arm="litert-lm-cpu"))
            self.assertFalse(column(system="macOS"))

    def test_a_number_whose_launches_differ_says_so_and_keeps_its_order(self):
        def number(*states, cold=False):
            rows = [build_summary.as_csv_row(build_summary.device_row(f"results/raw/s/{n}.json", {
                "runtime": "litert-lm-gpu", "task": "long-context-1024-gen256", "timestamp": f"2026-12-24T01:0{n}:00Z", "engineVersion": "v0.21.0",
                "model": {"id": "org/m", "file": "m.litertlm"}, "device": {"modelIdentifier": "SM-S942Q", "systemName": "Android"},
                "conditions": {"gpuPrograms": state and {"state": state}}, "metrics": {"decodeTokensPerSecond": 12 + n, "coldRun": cold}}, {}))
                for n, state in enumerate(states)]
            return board.arm_row(rows)
        mixed, same = number("compiled", "cache", "cache"), number("cache", "cache", "cache")
        words = "GPU programs compiled in 1 launch, taken from the engine's cache in 2"
        self.assertEqual((board.beside_words(mixed, "warm"), board.beside_words(same, "warm")), (words, ""))
        self.assertEqual(board.beside_words(number("compiled", "cache", cold=True), "cold"), "GPU programs compiled in 1 launch, taken from the engine's cache in 1")
        self.assertEqual(board.beside_words(number("cache", "cache", "partly", None), "warm"),
                         "GPU programs taken from the engine's cache in 2 launches, partly compiled in 1, not known in 1")
        self.assertEqual(board.beside_words(number("cache", None), "warm"), "")      # one state known, the other not: nothing to say
        # the words are all that differs: the number, its runs and what an order is read from stay
        self.assertEqual({k: v for k, v in mixed.items() if k not in ("warm_programs", "mem_state")}, {k: v for k, v in same.items() if k not in ("warm_programs", "mem_state")})
        old = [{k: v for k, v in r.items() if k != "mem_state"} for r in [dict.fromkeys(build_summary.DEVICE_FIELDS, "")]]
        self.assertEqual(board.gpu_programs_words(old * 2), "")      # a summary from before the column


if __name__ == "__main__":
    unittest.main()

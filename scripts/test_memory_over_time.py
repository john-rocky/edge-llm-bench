#!/usr/bin/env python3
"""Tests of `./bench memory`: small logs in the words the engines print, records made by the test. No phone, no network.

  python3 scripts/test_memory_over_time.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import memory_over_time as memory  # noqa: E402

LITERT = """BenchmarkInfo:
  Init Phases (7):
    - Init Total: {load} ms
  Prefill Turns (Total 1 turns):
    Prefill Turn 1: Processed 1359 tokens in {prompt} duration.
      Prefill Speed: 1872.08 tokens/sec.
  Decode Turns (Total 1 turns):
    Decode Turn 1: Processed 256 tokens in {reply} duration.
      Decode Speed: 88.53 tokens/sec.
"""


def console(values, output, before=""):
    """An Android log: a VmHWM and a VmRSS line for each read in MB, then what the engine printed. A pair = (VmRSS, VmHWM)."""
    lines, top = ["CPUPOLICY policy0 3628800 0 1 2 3 4 5"], 0
    for value in values:
        now, top = value if isinstance(value, tuple) else (value, max(top, value))
        lines += [f"VmHWM:\t{int(top * 1024):>8} kB", f"VmRSS:\t{int(now * 1024):>8} kB", "Cpus_allowed_list:\t0-7"]
    return before + "\n".join(lines) + "\n===ENGINE_OUTPUT===\n" + output + "EXIT_CODE=0\n"


def record(runtime, elapsed=None, metrics=None, **conditions):
    return {"runtime": runtime, "engineVersion": "v1", "model": {"id": "made/up"}, "task": "short-chat",
            "device": {"systemName": "Android", "modelIdentifier": "Pixel 8a"}, "metrics": metrics or {},
            "conditions": dict(conditions, **({"elapsedSeconds": elapsed} if elapsed else {})), "provenance": {"rawLog": "run.log"}}


def rounded(parts):
    return [(p.name, round(p.begin, 1), round(p.end, 1)) for p in parts]


class PartsTest(unittest.TestCase):
    """Where the load, the prompt and the reply lie, from each engine's own words."""

    def test_litert_lm_with_the_time_on_its_lines(self):
        """Two passes in one process, a pause between them, and memory that stays after the reply."""
        def report(at, **times):
            return f"I0000 00:00:{1700000000 + at:.6f}    2581 litert_lm_lib.cc:582] " + LITERT.format(load=3000, **times)
        output = ("I0000 00:00:1700000000.000000    2581 litert_lm_lib.cc:917] Choose backend: gpu\n"
                  + report(8, prompt="1.5s", reply="3.25s") + report(18, prompt="500ms", reply="3s")
                  + "I0000 00:00:1700000018.100000    2581 litert_lm_lib.cc:835] Aggregated " + LITERT.format(load=1, prompt="1s", reply="1s"))
        reads, parts, notes = memory.android_run(record("litert-lm-gpu", memory.AROUND + 50 * .5), console([900] * 50, output))
        self.assertEqual(rounded(parts), [("load", 0, 3.2), ("prompt", 3.2, 4.8), ("reply", 4.8, 8), ("rest", 8, 14.5), ("prompt", 14.5, 15),
                                          ("reply", 15, 18), ("after", 18, 26)])
        self.assertEqual([r.at for r in reads[:3]], [1, 1.5, 2])
        self.assertEqual(memory.titles(memory.table_of(reads, parts)),
                         ["load", "prompt, pass 1", "reply, pass 1", "between two passes", "prompt, pass 2", "reply, pass 2", "after the reply"])
        self.assertEqual(len(notes), 1)

    def test_litert_lm_without_times(self):
        """An older version: load, prompt and reply follow each other. Seconds that nobody accounts for are named."""
        output = LITERT.format(load=2000, prompt="96.5ms", reply="1m1.5s")
        for elapsed, reads, unknown in ((memory.AROUND + 64, 128, 0), (memory.AROUND + 80, 160, 1)):
            _, parts, notes = memory.android_run(record("litert-lm-cpu", elapsed), console([900] * reads, output))
            self.assertEqual(rounded(parts)[:3], [("load", 0, 2), ("prompt", 2, 2.1), ("reply", 2.1, 63.6)])
            self.assertEqual(sum("does not say where those seconds were" in n for n in notes), unknown)

    def test_litert_lm_reads_more_after_the_reply(self):
        """In this synthetic example the second turn follows the reply."""
        output = LITERT.format(load=5000, prompt="15.0s", reply="15.0s").replace(
            "  Decode Turns", "    Prefill Turn 2: Processed 1500 tokens in 20.0s duration.\n  Decode Turns")
        stamped = ("I0000 00:00:1700000000.000000    2581 litert_lm_lib.cc:917] Choose backend: cpu\n"
                   "I0000 00:00:1700000055.000000    2581 litert_lm_lib.cc:582] " + output)
        for text in (output, stamped):
            reads, parts, notes = memory.android_run(record("litert-lm-cpu", memory.AROUND + 110 * .5), console([900] * 110, text))
            self.assertEqual(rounded(parts)[:4], [("load", 0, 5), ("prompt", 5, 20), ("reply", 20, 35), ("again", 35, 55)])
            self.assertIn("second prompt turn", memory.titles(memory.table_of(reads, parts)))
            self.assertIn("the engine read 1500 more tokens", notes[0])

    def test_llama_cpp_with_its_log(self):
        """The progress wheel and the reply stand in the same lines as the log."""
        output = ("0.00.001.116 W Setting\n-\\|/0.12.574.726 I srv  llama_server: model loaded\n"
                  "0.12.630.772 I slot   operator(): id  0 | task 0 | new prompt, n_ctx_slot = 4096, n_keep = 0, task.n_tokens = 20\n"
                  "right there,0.19.303.731 I slot print_timing: id  0 | task 0 | n_gen =    100, tg =  15.94 t/s\n"
                  "0.21.057.297 I slot print_timing: id  0 | task 0 | prompt eval time =     461.42 ms /    20 tokens\n"
                  "1.01.057.308 I slot print_timing: id  0 | task 0 |        eval time =   47965.08 ms /   128 tokens\n")
        _, parts, _ = memory.android_run(record("llama.cpp-gpu", memory.AROUND + 62), console([900] * 124, output))
        self.assertEqual(rounded(parts), [("load", 0, 12.6), ("prompt", 12.6, 13.1), ("reply", 13.1, 61.1), ("after", 61.1, 63)])

    def test_llama_cpp_without_its_log(self):
        """Two speeds and no time: one part, and how long the reply was at most."""
        _, parts, notes = memory.android_run(record("llama.cpp", memory.AROUND + 12, {"decodeTokensPerSecond": 64.0}, outputTokenBudget=256),
                                             console([900] * 24, "[ Prompt: 174.0 t/s | Generation: 64.0 t/s ]\n"))
        self.assertEqual(rounded(parts), [("load, prompt and reply", 0, 13)])
        self.assertIn("at most the last 4.0 s (256 tokens at 64 a second)", notes[0])

    def test_llama_bench_ran_twice(self):
        log = ("===LAUNCH 1/2 prefill===\n" + console([500, 600], "[]\n") + "===LAUNCH 2/2 decode===\n" + console([400, 450], "[]\n"))
        d = record("llama.cpp", 6, launches=[{"elapsedSeconds": 2.3}, {"elapsedSeconds": 2.3}])
        reads, parts, _ = memory.android_run(d, log)
        self.assertEqual([(r.name, r.start, r.highest, r.last) for r in memory.table_of(reads, parts)],
                         [("load and prompt", 500, 600, 600), ("load and reply", 400, 450, 450)])

    def test_executorch(self):
        stats = json.dumps({"model_load_start_ms": 1000, "model_load_end_ms": 2000, "inference_start_ms": 2000,
                            "prompt_eval_end_ms": 2500, "inference_end_ms": 6500})
        output = f"PyTorchObserver {stats}\nI 00:00:01.250000 executorch:text_llm_runner.cpp:92] RSS after loading model: 1737.2 MiB\n"
        gemma = "=== Report ===\n  Model load:        3.50 s\n  Prefill:           500.0 ms (20 tokens, 88 tok/s)\n  Generation:        4.00 s (128 tokens)\n"
        for text, load in ((output, 1.2), (gemma, 3.5)):
            self.assertEqual(rounded(memory.executorch_parts(text)), [("load", 0, load), ("prompt", load, round(load + .5, 1) if load > 2 else 1.8),
                                                                      ("reply", round(load + .5, 1) if load > 2 else 1.8, 8 if load > 2 else 5.8)])

    def test_onnxruntime_genai(self):
        line = "ORTGENAI prompt_tokens=19 prefill_ms=100.0 ttft_ms=92.2 decode_ms_total=3000.0 decode_tps=41.1 load_ms=2100.0 generator_ms=100.0\n"
        self.assertEqual(rounded(memory.ortgenai_parts(line)), [("load", 0, 2.2), ("prompt", 2.2, 2.3), ("reply", 2.3, 5.3)])

    def test_an_engine_that_died(self):
        """No word of the engine about its times: one part, no guess."""
        for runtime in ("litert-lm-gpu", "llama.cpp-gpu", "executorch-xnnpack", "onnxruntime-genai-cpu", "another-engine"):
            _, parts, _ = memory.android_run(record(runtime, 5.3), console([100] * 8, "Segmentation fault\n"))
            self.assertEqual([p.name for p in parts], ["load, prompt and reply"], runtime)


class TableTest(unittest.TestCase):
    PARTS = [memory.Part("load", 0, 2.2), memory.Part("prompt", 2.2, 2.4), memory.Part("reply", 2.4, 5)]

    def table(self, values, parts=None):
        return memory.table_of(memory.reads_of(console(values, ""), memory.AROUND + .5 * len(values)), parts or self.PARTS)

    def test_a_peak_between_two_reads(self):
        """The kernel's high-water mark has it: here 900 MB between the reads at 1.5 and 2.0 s, both in the load."""
        load, prompt, reply = self.table([(300, 300), (500, 500), (600, 900), (610, 900), (620, 900), (630, 900)])
        self.assertEqual((load.start, load.highest, load.last), (300, 900, 600))
        self.assertEqual((prompt.start, prompt.highest, prompt.last), (None, None, None), "no read fell into it, and nothing rose")
        self.assertEqual((reply.start, reply.highest, reply.last), (610, 630, 630), "the mark of the load is not the reply's")

    def test_where_the_run_came_near_its_highest(self):
        """The mark creeps up by a few pages until the end; that is not where the memory went."""
        self.assertIn("within 2 % of it in the load", memory.said_of_the_highest(self.table([300, 995, 1000, 1001, 1002, 1003])))
        self.assertIn("within 2 % of it in the reply", memory.said_of_the_highest(self.table([300, 500, 500, 500, 900, 1000])))

    def test_the_drawing(self):
        lines = memory.drawing(memory.reads_of(console([100, 100, 100, 800, 800, 800], ""), memory.AROUND + 3), self.PARTS)
        self.assertEqual(lines[1], "     800 |   ###")
        self.assertEqual(lines[8], "     100 |######")
        self.assertEqual(lines[10], "          LLLRRR")
        wide = memory.drawing(memory.reads_of(console([100] * 1000, ""), memory.AROUND + 500), self.PARTS)
        self.assertLessEqual(max(map(len, wide)), 10 + memory.WIDTH)

    def test_one_read(self):
        lines = memory.drawing(memory.reads_of(console([100], ""), memory.AROUND + .6), self.PARTS)
        self.assertIn("one column = 0.5 s", lines[-1])


class CommandTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="memory-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def write(self, name, *records, log=None):
        path = os.path.join(self.folder, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(map(json.dumps, records)) + "\n")
        if log is not None:
            with open(os.path.join(self.folder, "run.log"), "w", encoding="utf-8") as fh:
                fh.write(log)
        return path

    def told(self, *words, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(memory.main(list(words)), code, out.getvalue())
        return out.getvalue()

    def test_an_android_record(self):
        log = console([300, 1500, 1500, 1510, 1510, 1510, 1510], LITERT.format(load=2000, prompt="500ms", reply="2s"))
        path = self.write("run.json", record("litert-lm-gpu", 4.8), log=log)
        text = subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "bench"), "memory", path], stdout=subprocess.PIPE, text=True,
                              check=True).stdout
        self.assertRegex(text, r"(?m)^  load +0\.0 to 2\.0 s +300 +1,500 +1,500$")
        self.assertRegex(text, r"(?m)^  reply +2\.5 to 4\.5 s +1,510 +1,510 +1,510$")
        self.assertIn("The highest value is 1,510 MB. The run first came within 2 % of it in the load.", text)
        # the half second in which it rose lies in the load, the prompt and the reply
        self.write("run.json", record("litert-lm-gpu", 4.8), log=console([300, 300, 1500, 1510, 1510, 1510, 1510], LITERT.format(load=1600, prompt="200ms", reply="2.4s")))
        self.assertIn("within 2 % of it in the load or in the prompt or in the reply: it rose between two reads", self.told(path))
        self.write("run.json", record("litert-lm-gpu", 4.8), log=log)
        self.assertIn("Memory of the GPU or NPU is not all in it.", text)
        self.write("run.json", record("litert-lm-gpu-drafter-on", 4.8), log=log)
        self.assertIn("Memory of the GPU or NPU is not all in it.", self.told(path))
        self.write("run.json", record("litert-lm-cpu", 4.8))
        self.assertNotIn("GPU", self.told(path))

    def test_a_log_that_is_not_there_or_holds_no_reads(self):
        path = self.write("run.json", record("litert-lm-cpu", 4.8, {"memoryPeakResidentMB": 1234.5}))
        self.assertIn("Its log is not here.\nThis record holds only the highest value: 1,234 MB, of the whole run", self.told(path))
        self.write("run.json", record("litert-lm-cpu", 4.8, {"memoryPeakResidentMB": 1234.5}), log="===ENGINE_OUTPUT===\n")
        self.assertIn("Its log holds no reads.\nThis record holds only the highest value", self.told(path))

    def test_a_mac_or_iphone_record(self):
        metrics = {"memoryBaselineMB": 60, "memoryAfterLoadMB": 440, "memoryPeakDuringDecodeMB": 500, "memoryAfterGenerationMB": 490,
                   "loadTimeSeconds": 2.0, "totalGenerationTimeSeconds": 3.0, "coldRun": True}
        warm = {k: v for k, v in dict(metrics, memoryBaselineMB=490, coldRun=False).items() if k != "loadTimeSeconds"}
        rows = [dict(record("mlx-swift", metrics=m), device={"systemName": "macOS", "modelIdentifier": "Mac16,9"}, provenance={})
                for m in (metrics, dict(warm, memoryPeakTotalMB=2000))]
        path = self.write("mac.jsonl", *rows)
        first, second = self.told(path), self.told(path + ":2")
        self.assertRegex(first, r"(?m)^  load +0\.0 to 2\.0 s +60 +- +440$")
        self.assertRegex(first, r"(?m)^  prompt and reply +2\.0 to 5\.0 s +440 +500 +490$")
        self.assertIn("Record 1 of the 2 in this file.", first)
        self.assertIn("the prompt and the reply are not apart, and the highest value of the load is not in it", first)
        self.assertNotRegex(second, r"(?m)^  load ")
        self.assertIn("an earlier pass of the same process loaded the model", second)
        self.assertIn("the highest value of the prompt and the reply is 2,000 MB", second)

    def test_the_second_record_in_a_first_capture(self):
        path = self.write("mac.jsonl.attempt1", {"id": "first"}, {"id": "second"})
        self.assertEqual(memory.find(path + ":2"), ({"id": "second"}, path, ""))
        path = self.write("phone.json.attempt1", {"id": "phone"})
        self.assertEqual(memory.find(path), ({"id": "phone"}, path, ""))

    def test_a_record_with_its_own_reads(self):
        """What the Linux runner writes."""
        kept = {"reads": [[0.0, 20, 20], [0.5, 700, 700], [1.0, 900, 1000], [1.5, 900, 1000]],
                "parts": [["load", 0, 1.2], ["prompt", 1.2, 1.4], ["reply", 1.4, 1.9]]}
        d = dict(record("litert-lm-cpu"), device={"systemName": "Linux", "modelIdentifier": "a CPU"}, provenance={"rawLog": "x.log", "memoryReads": kept})
        text = self.told(self.write("linux.jsonl", d))
        self.assertRegex(text, r"(?m)^  load +0\.0 to 1\.2 s +20 +1,000 +900$")
        self.assertIn("No read fell into: prompt (0.2 s). There is one about every half second.", text)
        self.assertNotIn("carry no time", text)
        later = {"reads": [[2.1, 900, 1000], [2.6, 905, 1000], [2.9, 905, 1200]], "parts": [["prompt", 1.9, 2.4], ["reply", 2.4, 3]]}
        text = self.told(self.write("linux.jsonl", d, dict(d, provenance={"memoryReads": later})) + ":2")
        self.assertRegex(text, r"(?m)^  prompt +1\.9 to 2\.4 s +900 +900 +900$", "the mark of the pass before is not this one's")
        self.assertIn("The highest value is 1,200 MB, and 900 MB were in use when the prompt began.", text)
        self.assertIn("The load is not in this record: an earlier pass of the same process loaded the model.", text)
        self.assertNotIn("first came within", text)

    def test_only_the_highest_value_and_none(self):
        windows = dict(record("llama.cpp", metrics={"memoryPeakResidentMB": 5298.2}), device={"systemName": "Windows"},
                       provenance={"rssBasis": "PeakWorkingSet64 of the engine process"})
        text = self.told(self.write("windows.jsonl", windows))
        self.assertIn("This record holds only the highest value: 5,298 MB, of the whole run: load, prompt and reply.", text)
        mac = dict(record("llama.cpp", metrics={"memoryPeakDuringDecodeMB": 514.6, "memoryPeakTotalMB": 10175.7}), device={"systemName": "macOS"}, provenance=None)
        text = self.told(self.write("mac.json", mac))
        self.assertIn("515 MB, of the prompt and the reply", text)
        self.assertIn("A model file that is mapped, as LiteRT-LM and llama.cpp do, is not in it", text)
        self.assertIn("the highest value of the prompt and the reply is 10,176 MB", text)
        self.assertIn("This record holds no memory.", self.told(self.write("none.json", dict(windows, metrics={})), code=3))

    def test_what_is_no_record(self):
        self.assertIn("no such file", self.told(os.path.join(self.folder, "missing.json"), code=2))
        self.assertIn("holds 1 record", self.told(self.write("one.jsonl", record("x")) + ":2", code=2))
        self.assertIn("is no record of a run", self.told(self.write("other.json", {"a": 1}), code=2))
        self.assertIn("cannot be read", self.told(self.write("broken.json") and self.folder + "/broken.json", code=2))
        text = self.told("no", "such", "words", "xyzzy", code=2)
        self.assertIn("no stored row has all of: no such words xyzzy", text)


if __name__ == "__main__":
    unittest.main()

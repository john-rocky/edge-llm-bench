#!/usr/bin/env python3
"""same-pass-rule on a computer: the number of a llama-bench launch is the middle one of its prompt repetitions 1 to 3 and of its
reply repetitions 2 to 4 (parsers.LLAMA_BENCH_MIDDLE_OF); on a phone it stays one repetition (scripts/test_same_pass.py)."""
import copy
import json
import pathlib
import statistics
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android" / "bench"), str(ROOT / "scripts" / "history_page")]
import bench_common  # noqa: E402
import build_summary  # noqa: E402
import check_against  # noqa: E402
import parsers  # noqa: E402
import render_dashboard  # noqa: E402
import run_cell  # noqa: E402
import words  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402

# llama.cpp's CUDA build, Qwen3 0.6B on the Windows laptop, three launches of five repetitions each
FILE = ROOT / "results/raw/2026-12-23-windows-native/llama.cpp-cuda_unsloth_Qwen3-0.6B-GGUF_native-benchmark-1024x256.jsonl"
MIDDLE = "prefill middle of 1 to 3 of 5; decode middle of 2 to 4 of 5"


def records():
    return [json.loads(line) for line in FILE.read_text(encoding="utf-8").splitlines() if line.strip()]


def row(record):
    return build_summary.as_csv_row(build_summary.device_row(str(FILE), record, {}, campaign="c"))


def made(prompts, replies, system="Windows 11", own=None):
    """The first record with these repetitions in it; own = the rates it holds itself, else what the runner writes."""
    record = copy.deepcopy(records()[0])
    record["device"]["systemName"] = system
    tests = [{"n_prompt": 1024, "n_gen": 0, "n_depth": 0, "avg_ts": statistics.mean(prompts), "samples_ts": prompts},
             {"n_prompt": 0, "n_gen": 256, "n_depth": 1024, "avg_ts": statistics.mean(replies), "samples_ts": replies}]
    record["conditions"]["launches"] = [{"phase": phase, "llamaBenchTests": [test]} for phase, test in zip(("prefill", "decode"), tests)]
    middle = system != "Android"
    prompt, reply = own or [parsers.llama_bench_rate(test, middle)[0] for test in tests]
    record["metrics"].update(promptTokensPerSecond=prompt, decodeTokensPerSecond=reply)
    return record


class MiddleOfThree(unittest.TestCase):
    def test_stored_launches(self):
        before, rows = FILE.read_bytes(), [row(r) for r in records()]
        self.assertEqual([(round(float(r["prefill_tps"]), 1), round(float(r["decode_tps"]), 1)) for r in rows], [(32308.6, 492.5), (31273.8, 500.3), (31172.9, 499.7)])
        self.assertEqual({r["bench_pass"] for r in rows}, {MIDDLE})
        for r in rows:
            for speed in ("prefill_tps", "decode_tps"):
                three = [float(v) for v in r[f"{speed}_counted"].split()]
                self.assertEqual((len(three), statistics.median(three)), (3, float(r[speed])))
        # a launch is one number: the three repetitions beside it add no launch and move no speed
        cell, bare = arm_row(rows), arm_row([dict(r, prefill_tps_counted="", decode_tps_counted="") for r in rows])
        for field in ("warm", "warm_n", "prefill", "bench_other", "bench_left_out_n"):
            self.assertEqual(cell[field], bare[field], field)
        self.assertLessEqual(cell["warm_n"], len(rows))
        self.assertEqual(FILE.read_bytes(), before)

    def test_every_computer_and_no_phone(self):
        prompts, replies = [100.0, 130.0, 120.0, 90.0, 80.0], [50.0, 40.0, 44.0, 42.0, 60.0]
        for system in ("Windows 11", "macOS", "Linux"):
            r = row(made(prompts, replies, system))
            self.assertEqual((r["prefill_tps"], r["decode_tps"], r["bench_pass"], r["decode_tps_before"]), ("120.0", "42.0", MIDDLE, "50.0"), system)
            self.assertEqual((r["prefill_tps_counted"], r["decode_tps_counted"]), ("100.0 130.0 120.0", "40.0 44.0 42.0"))
        r = row(made(prompts, replies, "Android"))
        self.assertEqual((r["prefill_tps"], r["decode_tps"], r["bench_pass"], r["decode_tps_before"]), ("100.0", "40.0", "prefill 1 of 5; decode 2 of 5", "50.0"))
        self.assertEqual((r["prefill_tps_counted"], r["decode_tps_counted"]), ("", ""))

    def test_the_rate_the_record_holds_changes_nothing(self):
        """The mean, one repetition or the middle one itself, as a runner before or after this rule wrote it."""
        prompts, replies = [100.0, 130.0, 120.0, 90.0], [50.0, 40.0, 44.0, 42.0]
        for own in ((110.0, 44.0), (100.0, 40.0), (120.0, 42.0)):
            r = row(made(prompts, replies, own=own))
            self.assertEqual((r["prefill_tps"], r["decode_tps"]), ("120.0", "42.0"), own)

    def test_too_few_repetitions_keep_one_and_say_so(self):
        few = row(made([100.0, 130.0], [50.0, 40.0, 44.0]))
        self.assertEqual((few["prefill_tps"], few["decode_tps"], few["bench_pass"]), ("100.0", "40.0", "prefill only 1 of 2; decode only 2 of 3"))
        self.assertEqual((few["prefill_tps_counted"], few["decode_tps_counted"]), ("", ""))
        self.assertEqual(arm_row([few])["bench_other"], "one repetition only")
        self.assertEqual(render_dashboard.pass_mark({"bench_other": "one repetition only"}), "(one repetition only)")
        rows = [row(r) for r in records()]
        with_it, without = arm_row(rows + [few]), arm_row(rows)
        self.assertEqual((with_it["warm"], with_it["warm_n"], with_it["bench_left_out_n"]), (without["warm"], without["warm_n"], 1))
        # one of the two speeds with too few: the row is not the middle one either
        self.assertEqual(bench_common.other_pass(row(made([100.0, 130.0, 120.0], [50.0, 40.0]))["bench_pass"]), "one repetition only")
        self.assertEqual(bench_common.other_pass(row(made([100.0], [50.0]))["bench_pass"]), "first repetition only")

    def test_a_launch_that_slows_down_between_its_counted_repetitions(self):
        def slowed(record, metric="decode_tps"):
            rows = [dict(row(record), timestamp=f"2026-12-24T01:0{n}:00Z") for n in range(3)]
            return bench_common.slowed_down(rows, rows, metric)
        steady = [100.0] * 4
        self.assertIsNone(slowed(made(steady, [50.0, 50.0, 49.0, 48.0, 20.0])))        # the fifth counts for nothing
        fall, best, last = slowed(made(steady, [50.0, 50.0, 49.0, 30.0]))
        self.assertEqual((round(fall, 3), round(best[0], 3), round(last[0], 3)), (0.6, round(50 / 49, 3), round(30 / 49, 3)))     # the loss: against the first repetition
        self.assertEqual(round(slowed(made(steady, [50.0, 30.0, 30.0, 30.0]))[0], 3), 0.6)      # against the repetition before the first of them
        # the prompt's first counted repetition has none before it; the second and the third have
        self.assertIsNone(slowed(made([100.0, 99.0, 98.0], [50.0] * 4), "prefill_tps"))
        self.assertEqual(round(slowed(made([100.0, 60.0, 60.0], [50.0] * 4), "prefill_tps")[0], 3), 0.6)

    def test_a_phones_row_is_judged_as_before(self):
        rows = [dict(row(made([100.0] * 5, [50.0, 30.0, 49.0, 20.0, 50.0], "Android")), timestamp=f"2026-12-24T01:0{n}:00Z") for n in range(3)]
        bare = [{k: v for k, v in r.items() if not k.endswith("_tps_counted")} for r in rows]
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            self.assertEqual(bench_common.slowed_down(rows, rows, metric), bench_common.slowed_down(bare, bare, metric))
        self.assertEqual(round(bench_common.slowed_down(rows, rows, "decode_tps")[0], 3), 0.6)

    def test_what_the_windows_runner_writes(self):
        def console(phase, samples):
            prompt = phase == "prefill"
            return json.dumps([{"n_prompt": 1024 if prompt else 0, "n_gen": 0 if prompt else 256, "n_depth": 0 if prompt else 1024,
                                "avg_ts": statistics.mean(samples), "samples_ts": samples}], indent=1)
        launches = [{"phase": "prefill", "console": console("prefill", [100.0, 130.0, 120.0])}, {"phase": "decode", "console": console("decode", [50.0, 40.0, 44.0, 42.0])}]
        rates, flags = run_cell.llama_bench_rates(launches, (1024, 256), middle=True)
        self.assertEqual((rates["promptTokensPerSecond"], rates["decodeTokensPerSecond"], flags), (120.0, 42.0, []))
        self.assertEqual(run_cell.llama_bench_rates(launches, (1024, 256))[0]["decodeTokensPerSecond"], 40.0)

    def test_a_file_of_someone_else_is_read_as_our_row_of_that_device(self):
        test = {"build_number": 13368, "model_filename": "Qwen3-0.6B-Q4_K_M.gguf", "devices": "CUDA0", "n_gpu_layers": 99, "n_threads": 4, "stddev_ts": 1.0}
        prompt = dict(test, n_prompt=1024, n_gen=0, n_depth=0, avg_ts=110.0, samples_ts=[100.0, 130.0, 120.0, 90.0, 110.0])
        reply = dict(test, n_prompt=0, n_gen=256, n_depth=1024, avg_ts=47.2, samples_ts=[50.0, 40.0, 44.0, 42.0, 60.0])
        with tempfile.TemporaryDirectory(prefix="bench-middle-") as tmp:
            path = pathlib.Path(tmp, "theirs.json")
            path.write_text(json.dumps([prompt, reply]))
            for device, numbers, said in (("Stealth 16 AI+ laptop", (120.0, 42.0), MIDDLE), ("Galaxy S26", (100.0, 40.0), "prefill 1 of 5; decode 2 of 5")):
                read = check_against.load_set(str(path), None, "theirs", said={"device": device})
                one = read.singles[0]
                self.assertEqual(((one["numbers"][("prefill", None)], one["numbers"][("decode", None)]), one["counted"]), (numbers, said))
                self.assertIn(said, read.read_as["counted"])
        for name in ("MacBookPro18,3", "Macmini9,1", "iMac21,1", "Mac16,9", "13th Gen Intel(R) Core(TM) i9-13900HX", "AMD EPYC 7763", "GeForce GTX 1080", "RTX5090",
                     "Radeon 780M", "Steam Deck", "Jetson Orin Nano", "DGX Spark", "Galaxy Book4 Ultra", "Huawei MateBook X", "Snapdragon X Elite", "Stealth 16 AI+"):
            self.assertFalse(check_against.handheld(name), name)
        for name in ("iPad Pro M4", "M3 iPad Air", "iPhone18,1", "SM-S942Q", "Samsung Galaxy S24 Ultra", "S26", "Pixel 8a (DDP akita-35)", "akita", "OnePlus 13",
                     "Xiaomi 15", "Galaxy Tab S10", "Snapdragon 8 Elite", "Android phone"):
            self.assertTrue(check_against.handheld(name), name)
        both = [check_against.passes(text) for text in (MIDDLE, "prefill middle of 1 to 3 of 3; decode middle of 2 to 4 of 4", "prefill 1 of 5; decode 2 of 5",
                                                        "prefill only 1 of 2; decode only 2 of 2")]
        self.assertEqual(both[0], both[1])      # how many follow is no condition
        self.assertEqual(len(set(both)), 3)

    def test_the_sentence_beside_a_number(self):
        self.assertEqual(words.pass_words(MIDDLE), "The program repeats its test within a run. The prompt speed here is the middle one of repetitions 1 to 3, "
                                                   "decode is the middle one of repetitions 2 to 4.")
        self.assertIn("is repetition 1 of 5, decode is repetition 2 of 5", words.pass_words("prefill 1 of 5; decode 2 of 5"))
        self.assertIn("read here: prompt speed only 1 of 2; decode only 2 of 2", words.pass_words("prefill only 1 of 2; decode only 2 of 2"))


if __name__ == "__main__":
    unittest.main()

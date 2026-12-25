"""Tests of count_sittings_differ.py: python3 -m unittest scripts/test_count_sittings_differ.py"""
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import count_sittings_differ as count

NONE = lambda name, row: set()


def run(campaign, reply, **more):
    row = {k: "" for k in count.KEY + ("model_sha256", "first_ever", "text_check", "prefill_tps", "ttft_ms", "os_version", "gen_tokens")}
    return {**row, "campaign": "results/raw/" + campaign, "timestamp": "2026-12-06T00:00:00Z", "device": "Mac16,9", "platform": "mac", "runtime": "mlx-swift",
            "task": "short-chat", "cold_run": "False", "decode_tps": str(reply), "model_id": "a/one", **more}


def sets(name, *replies, **more):
    return [run(f"{name}-{i}", r, **more) for i, r in enumerate(replies) for _ in range(2)]


def of(rows, revisions=NONE, metric="decode_tps", kind="counted", place="GPU", device="Mac16,9", system=lambda row: None):
    return [round(a, 1) for a, _ in count.pairs(rows, revisions, system).get((device, place, rows[0]["task"], kind, metric), [])]


class Pairs(unittest.TestCase):
    def test_file_revisions_follow_the_summary_capture_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "night", "app-path-android")
            folder.mkdir(parents=True)
            (folder / "session_provenance.txt").write_text("gate retry llama.cpp a/one short-chat verdict=SPREAD 10\n")
            row = {"runtime": "llama.cpp", "model_id": "a/one", "task": "short-chat"}
            for i, ending, revision in ((1, ".json.attempt1", "first"), (2, ".json", "again"), (3, ".json.quarantine-manual", "ignored")):
                path = folder / f"llama.cpp_a_one_short-chat_2026-12-10T00-0{i}-00_run1{ending}"
                path.write_text(json.dumps({"runtime": "llama.cpp", "model": {"id": "a/one"}, "task": "short-chat", "modelRevision": revision}, indent=2))
            self.assertEqual(count.revisions_of(tmp)("night", row), {"first", "again"})

    def test_a_pair_is_the_same_row_in_two_sets_of_runs(self):
        self.assertEqual(of(sets("s", 100, 110)), [10.0])
        self.assertEqual(of(sets("s", 100) + sets("t", 110, engine_version="2")), [])

    def test_litert_native_prompt(self):
        """A text and a filled prompt are two ways of measuring: their difference says nothing about two sets of runs."""
        for model in ("org/dense", "org/Inkling-2-Mini"):
            fixed = dict(runtime="litert-lm", task="native-benchmark-1024x256", model_id=model)
            before = sets("s", 100, harness_stamp="cli+litert-one-engine", **fixed)
            after = sets("t", 110, harness_stamp="cli+litert-one-engine+text-prompt", **fixed)
            self.assertEqual(of(before + after), [])

    def test_one_pass_is_no_median(self):
        self.assertEqual(of(sets("s", 100) + [run("t", 150)]), [])

    def test_two_model_files_under_one_name_are_no_pair(self):
        one, other = sets("s", 100, model_sha256="a"), sets("t", 150, model_sha256="b")
        self.assertEqual(of(one + other), [])
        self.assertEqual(of(one + sets("t", 150)), [50.0], "a file without a checksum may be the same")
        self.assertEqual(of(sets("s", 100) + sets("t", 150), lambda name, row: {name}), [], "two revisions")

    def test_runs_that_take_no_part(self):
        self.assertEqual(of(sets("s", 100) + sets("t", 150, text_check="FAIL:loop")), [])
        self.assertEqual(of(sets("s", 100, 150, cold_run="True"), kind="first"), [], "the first passes of a Mac")
        self.assertEqual(of(sets("s", 100, 150, timestamp="2026-09-30T00:00:00Z")), [])
        check = next(iter(count.CHECKS))
        self.assertEqual(of(sets("s", 100) + [run(check, 150), run(check, 150)]), [])
        self.assertEqual(of(sets("s", 100, 150, platform="android", device="Pixel 8a", runtime="litert-lm-cpu"), device="Pixel 8a", place="CPU"), [])

    def test_a_time_in_steps_of_ten_takes_the_larger_difference(self):
        def row(c, prompt):
            return [run(c, 100, platform="windows", runtime="litert-lm-gpu", prefill_tps=str(prompt), prompt_tokens="20", ttft_ms="60") for _ in "ab"]
        self.assertGreater(of(row("s", 400) + row("t", 500), metric="ttft_ms")[0], 10)

    def test_the_whole_task_has_one_length_for_both_sets(self):
        same = {"prefill_tps": "1000", "prompt_tokens": "1000", "task": "long-context-1024-gen256"}
        rows = sets("s", 100, gen_tokens="256", **same) + sets("t", 100, gen_tokens="128", **same)
        self.assertEqual(of(rows, metric="task_ms"), [0.0], "a reply that stopped earlier is no faster task")
        rows = sets("s", 100, gen_tokens="100", **same) + sets("t", 50, gen_tokens="100", **same)
        self.assertEqual(of(rows, metric="task_ms"), [50.0], "1 s + 1 s against 1 s + 2 s")


class Repairs(unittest.TestCase):
    def gone(self, old, new, **more):
        """Two sets before the repair, two after: only the pair after it counts."""
        rows = sets("a", 100, 150, **{**more, **old}) + sets("b", 200, 210, **{**more, **new})
        for i, r in enumerate(rows):
            r["campaign"] += str(i // 2)
        place = count.place(rows[0]["platform"], rows[0]["runtime"])
        return of(rows, device=rows[0]["device"], place=place, kind=count.state(rows[0]))

    def test_windows_by_the_hour_and_not_by_the_day(self):
        self.assertEqual(self.gone({"timestamp": "2026-11-10T12:41:00Z"}, {"timestamp": "2026-11-10T14:14:00Z"}, platform="windows", runtime="litert-lm-cpu"), [5.0])

    def test_the_mac_before_a_set_of_runs_had_it_alone(self):
        self.assertEqual(self.gone({"timestamp": "2026-10-05T00:00:00Z"}, {"timestamp": "2026-10-20T00:00:00Z"}), [5.0])

    def test_litert_lm_before_its_output_cap_whatever_the_day(self):
        old, new = {"harness_stamp": "r4"}, {"harness_stamp": "r4+litert-cap-engine-kvfilter-off"}
        phone = {"platform": "ios", "device": "iPhone19,2", "runtime": "litert-lm"}
        self.assertEqual(self.gone(old, new, **phone), [5.0])
        fixed = sets("s", 100, 110, task="native-benchmark-1024x256", harness_stamp="r4", **phone)
        self.assertEqual(of(fixed, device="iPhone19,2"), [10.0], "the fixed task never had the fault")

    def test_the_npu_of_a_mac_has_a_harness_of_its_own(self):
        self.assertEqual(count.board.before_repair(run("x", 1, runtime="litert-lm-npu", task="long-context-1024-gen256", harness_stamp="litert-lm-npu-mac-v1")), "")

    def test_llama_cpp_with_the_early_prompt_clock(self):
        self.assertEqual(self.gone({"harness_stamp": "r4+prompt-clock-early"}, {"harness_stamp": "r4"}, runtime="llama.cpp"), [5.0])

    def test_gemma_4_with_hidden_thinking(self):
        phone = {"platform": "android", "device": "SM-S942Q", "runtime": "llama.cpp-gpu", "model_id": "unsloth/gemma-4-E2B-it-GGUF"}
        self.assertEqual(self.gone({"timestamp": "2026-10-11T00:00:00Z"}, {"timestamp": "2026-10-26T00:00:00Z"}, **phone), [5.0])
        self.assertEqual(count.board.before_repair(run("x", 1, **{**phone, "model_id": "unsloth/Qwen3-0.6B-GGUF", "timestamp": "2026-10-11T00:00:00Z"})), "")

    def test_the_fixed_task_on_an_iphone_without_pauses(self):
        phone = {"platform": "ios", "device": "iPhone18,1", "runtime": "litert-lm", "task": "native-benchmark-1024x256"}
        self.assertEqual(self.gone({"timestamp": "2026-10-19T00:00:00Z"}, {"timestamp": "2026-10-20T05:00:00Z"}, **phone), [5.0])

    def test_every_repair_has_a_day_and_a_reason(self):
        for name, day, what in ((r["name"], r["day"], r["what"]) for r in count.repairs()):
            self.assertTrue(name and what and day.startswith("2026-"), name)


class Updates(unittest.TestCase):
    TABLE = ("platform\tdevice\tfirst_day\tlast_day\tos_version\tos_build\tsecurity_patch\tgpu_driver\tsource\n"
             "android\tPixel 11 Pro\t2026-11-04\t2026-12-10\t17\t\t2026-09-01\t\t\nandroid\tPixel 11 Pro\t2026-12-19\t2026-12-22\t17\t\t2026-12-05\t\t\n"
             "ios\tiPhone19,2\t2026-09-25\t2026-10-06\t27.0\t24A437\t\t\t\nios\tiPhone19,2\t2026-10-06\t2026-12-23\t27.2\t24B5099f\t\t\t\n")

    def setUp(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False) as file:
            file.write(self.TABLE)
        self.addCleanup(os.remove, file.name)
        self.system = count.systems_of(file.name)

    def test_a_pair_across_a_patch_does_not_count_and_stands_apart(self):
        phone = {"platform": "android", "device": "Pixel 11 Pro", "runtime": "litert-lm-gpu", "os_version": "17"}
        rows = (sets("a", 100, 102, timestamp="2026-11-05T00:00:00Z", **phone) + sets("b", 70, timestamp="2026-12-20T00:00:00Z", **phone))
        self.assertEqual(of(rows, device="Pixel 11 Pro", system=self.system), [2.0])
        across = [p for some in count.all_pairs(rows, NONE, self.system).values() for p in some if p.system]
        self.assertEqual({p.system for p in across}, {(("17", "", "2026-09-01"), ("17", "", "2026-12-05"))})
        self.assertEqual({(p.before, p.after) for p in across}, {(100, 70), (102, 70)}, "the earlier one is `before`")

    def test_on_the_day_of_the_update_the_run_says_which(self):
        at = lambda version: self.system(run("x", 1, device="iPhone19,2", os_version=version, timestamp="2026-10-06T12:00:00Z"))[0]
        self.assertEqual((at("27.0"), at("27.2")), ("27.0", "27.2"))

    def test_a_day_after_the_last_line_stands_on_the_last_line(self):
        self.assertEqual(self.system(run("x", 1, device="Pixel 11 Pro", timestamp="2026-12-24T00:00:00Z")), ("17", "", "2026-12-05"))

    def test_a_device_the_table_does_not_hold_goes_by_the_run(self):
        self.assertIsNone(self.system(run("x", 1)))
        self.assertEqual(of(sets("s", 100, os_version="27.0") + sets("t", 110, os_version="27.2"), system=self.system), [])


class Value(unittest.TestCase):
    def test_few_pairs_take_the_largest(self):
        self.assertIsNone(count.value([(1, "a")] * 4))
        self.assertEqual(count.value([(1, "a")] * 98 + [(40, "a")]), (40, 40))

    def test_many_pairs_take_what_99_of_100_stay_under(self):
        self.assertEqual(count.value([(1, "a")] * 199 + [(40, "a")]), (1, 40))
        self.assertEqual(count.value([(1, "a")] * 197 + [(40, "a")] * 3), (40, 40))

    def test_one_program_does_not_set_the_line_alone(self):
        found = [(1, "a")] * 10000 + [(1, "b")] * 5 + [(30, "b")]
        self.assertEqual(count.value(found), (30, 30), "a sixth of b's pairs, although one pair in ten thousand")

    def test_a_program_with_fewer_than_five_pairs_does_not_set_it_either(self):
        self.assertEqual(count.value([(1, "a")] * 200 + [(40, "b")]), (1, 40))
        self.assertEqual(count.value([(9, p) for p in range(120)]), (9, 9), "no program with five pairs: the largest")


class Table(unittest.TestCase):
    def test_a_row_says_what_it_was_counted_from(self):
        row, = count.table(count.pairs(sets("s", 100, 101, 102, 103), NONE), "2026-12-24")
        self.assertEqual((row["decode_tps"], row["pairs"], row["programs"], row["counted"], row["largest"]), (3.0, 6, 1, "2026-12-24", {"decode_tps": 3.0}))
        self.assertNotIn("ttft_ms", row, "nothing to count: no value")

    def test_the_wide_line_holds_the_runs_from_before_a_repair(self):
        rows = sets("s", 100, 101, 102, 103) + sets("old", 140, timestamp="2026-10-05T00:00:00Z")
        row, = count.table(count.pairs(rows, NONE), "2026-12-24", count.widest(count.all_pairs(rows, NONE)))
        self.assertEqual((row["decode_tps"], row["largest"]["decode_tps"], row["wide"]["decode_tps"]), (3.0, 3.0, 40.0))

    def test_no_wide_line_from_a_repair_that_changed_the_number(self):
        pc = {"platform": "windows", "device": "a laptop", "runtime": "litert-lm-cpu"}
        rows = sets("s", 100, 101, 102, 103, **pc) + sets("old", 60, timestamp="2026-11-09T00:00:00Z", **pc)
        row, = count.table(count.pairs(rows, NONE), "2026-12-24", count.widest(count.all_pairs(rows, NONE)))
        self.assertEqual(row["wide"]["decode_tps"], 3.0)

    def test_no_prompt_speed_for_a_short_chat(self):
        rows = sets("s", 100, 101, 102, 103, prefill_tps="500")
        self.assertNotIn("prefill_tps", count.table(count.pairs(rows, NONE), "")[0])

    def test_the_long_tables_name_every_repair_and_show_a_cell_without_a_value(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = sets("s", 100, 110) + sets("old", 100, timestamp="2026-10-05T00:00:00Z")
            count.long_tables(count.all_pairs(rows, NONE), folder, [r["name"] for r in count.repairs()])
            with open(os.path.join(folder, "OWN_DIFFERENCE.tsv")) as file:
                text = file.read()
            line, = csv.DictReader([t for t in text.splitlines() if not t.startswith("#")], delimiter="\t")
            self.assertEqual((line["pairs_of_one_program"], line["largest_pct"], line["the_value_pct"], line["pairs_left_out_before_a_repair"]), ("1", "10.0", "", "2"))
            self.assertTrue(all(r["name"] in text for r in count.repairs()))


if __name__ == "__main__":
    unittest.main()

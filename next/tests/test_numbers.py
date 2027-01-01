"""Check the warnings and ranking evidence derived from legacy summary rows for one result."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.read import numbers, told
from next.read.asides import _EMPTY
from next.read.fields import DECODE, PREFILL, TTFT
from next.read.measure import outside_clock

page = told.page
BUSY = "other programs ran beside it"


def rows(*launches, **shared):
    """Build legacy summary rows for passes 1 through 4, marking the first as cold."""
    return [{**_EMPTY, "campaign": "set", "platform": "mac", "runtime": "litert-lm-gpu", "device": "Mac16,9", "task": "long-context-1024-gen256", "timestamp": f"2026-12-31T0{i}:00:00Z", "engine_version": "1",
             "compare_start": "one start", "launch_pass": str(n), "cold_run": str(n == 1), DECODE: "100", PREFILL: "900", TTFT: "1900", "prompt_tokens": "1746", **shared, **more}
            for i, more in enumerate(launches) for n in (1, 2, 3, 4)]


class Older(unittest.TestCase):
    def ask(self, *launches, conditions=(), **shared):
        with patch.object(page, "_record_conditions", return_value=list(conditions)):
            words, facts = numbers.words(page, page.prompt_clock, rows(*launches, **shared), False)
        return words, facts["for_order"], facts["order_facts"]

    def test_cores_that_a_tool_held_the_engine_to(self):
        for mask, said in (("ff, ran on 0-3", True), ("ff", False), ("", False)):
            with self.subTest(mask): self.assertEqual("the cores were limited from outside" in self.ask({}, cpu_mask=mask)[0], said)

    def test_the_rest_before_the_counted_replies(self):
        """Take the median rest across records, preferring the measured duration to the requested one. Any missing duration makes the median unknown."""
        own, asked = "restBeforePassSeconds", "restBeforeSecondPassSeconds"
        for conditions, rest in (([{own: 120}, {own: 100}, {asked: 90}], 100), ([{own: 0, asked: 30}], 0), ([{own: 120}, {}], None), ([], None), ([{own: -1}], None)):
            with self.subTest(conditions): self.assertEqual(self.ask({}, conditions=conditions)[2].get("rest"), rest)

    def test_the_gain_of_one_repeated_token(self):
        """What a prompt of one repeated token was measured to gain goes off the number ahead. Nobody measured it for the task with a text, or for the reply."""
        said = lambda **more: [(e["as"], round(1 / e["times"], 6), sorted(e["measures"])) for e in self.ask({}, {}, {}, **more)[1] if e["says"].startswith("read one repeated token")]
        with patch.object(page.widths, "prompt_line", side_effect=lambda plat, device, arm, m, task, package: .4 if m != DECODE else 0):
            self.assertEqual(said(task="native-benchmark-1024x256"), [("ahead", 1.004, [PREFILL, TTFT])])
            self.assertEqual(said(), [])
            self.assertEqual(said(task="native-benchmark-1024x256", runtime="mlx-swift"), [])

    def test_a_prompt_step_of_the_benchmark(self):
        said = "one side read the prompt in a step that our program set, the usual rows read it in MLX's own steps"
        self.assertEqual(numbers.spoken(said), "read the prompt in steps that this benchmark set, not in MLX's own steps")

    def test_a_device_that_slowed_down(self):
        """Behind, a number is asked with the best pass of each launch, and ahead with the last one. One that lost speed only before its last pass can only be faster."""
        def said(*speeds, m=DECODE, **shared):
            found = [{**row, **({m: str(speeds[(i % 4) - 1])} if i % 4 else {m: "1900" if m == TTFT else "100"})} for i, row in enumerate(rows({}, {}, {}, **shared))]
            with patch.object(page, "_record_conditions", return_value=[]):
                entries = numbers.words(page, page.prompt_clock, found, False)[1]["for_order"]
            return [(e["as"], round(e["times"], 4), e["measures"]) for e in entries if "times" in e and "during its runs" in e["says"]]
        self.assertEqual(said(100, 99, 98), [])
        self.assertEqual(said(100, 90, 80), [("behind", round(100 / 90, 4), [DECODE]), ("ahead", round(80 / 90, 4), [DECODE])])
        self.assertEqual(said(100, 80, 80), [("behind", 1.25, [DECODE])])
        self.assertEqual(said(1900, 2100, 2400, m=TTFT), [("behind", round(2100 / 1900, 4), [TTFT]), ("ahead", round(2100 / 2400, 4), [TTFT])])

    def test_the_cores_that_the_bench_gave_on_a_phone(self):
        """The cores that a program picks by itself are its maker's. Asked of the processor of an Android phone."""
        phone = dict(platform="android", runtime="litert-lm-cpu", device="SM-S942Q", cpu_threads="4")
        for masks, cores in ((("f0", "f0"), ["f0"]), (("f0", "ff"), ["f0", "ff"]), (("none, picked 4-8",), None), (("",), None), (("none",), ["none"])):
            with self.subTest(masks): self.assertEqual(self.ask(*(dict(cpu_mask=mask) for mask in masks), **phone)[2].get("cores"), cores)
        for other in (dict(phone, runtime="litert-lm-gpu"), dict(phone, platform="ios"), dict(phone, platform="mac")):
            self.assertIsNone(self.ask(dict(cpu_mask="f0"), **other)[2].get("cores"), other)

    def test_a_set_that_was_left_out_of_the_count(self):
        """How far a row moves between two sets was counted without this one."""
        phone = dict(platform="android", runtime="llama.cpp-cpu", device="SM-S942Q", cpu_threads="4")
        with patch.object(page, "_out_of_the_count", lambda task, arm, a, m: m != TTFT):
            for more, left in ((phone, [DECODE, PREFILL]), (dict(phone, platform="ios"), [DECODE, PREFILL]), (dict(phone, runtime="litert-lm-gpu"), None), (dict(phone, platform="mac"), None)):
                self.assertEqual(self.ask({}, **more)[2].get("uncounted"), left, more)
        self.assertNotIn("uncounted", self.ask({}, **phone)[2])

    def test_other_programs_beside_it(self):
        words, entries, facts = self.ask(dict(beside_cores="2.0", beside_read="before the start"))
        self.assertIn(BUSY, words)
        self.assertEqual([(e["as"], e["percent"], e["against"]) for e in entries if e["says"] == BUSY], [("ahead", [[1.0, 10]], {"load_read": "programs"}), ("behind", [[1.0, 10], [2.0, 16]], {"load_read": "programs"})])
        self.assertEqual((facts["load"], facts["load_read"]), (2, "programs"))
        words, entries, facts = self.ask({})
        self.assertEqual((BUSY in words, [e for e in entries if e["says"] == BUSY], facts.get("load")), (False, [], None))
        words, entries, facts = self.ask(dict(beside_cores="1.9", beside_read="before the start"))       # on the GPU of a Mac a detail with its number
        self.assertIn("other programs used up to 1.9 processor cores beside it", words)
        self.assertEqual((BUSY in words, bool(entries), facts["load"]), (False, True, 1.9))

    def test_a_processor_of_a_mac_that_was_read_whole(self):
        """Whole-machine load and process samples are incompatible. Use each launch's own estimated loss when adjusting the best speed."""
        mac = dict(runtime="litert-lm-cpu", cpu_threads="4", beside_read=page.LOAD_READ)
        _, entries, facts = self.ask(*(dict(mac, beside_cores="3.0", **{DECODE: v}) for v in ("95", "100", "108")))
        self.assertEqual(facts["load_read"], "whole machine")
        self.assertEqual([(e["against"], sorted(e["measures"])) for e in entries if e["says"] == page.LOAD_UNKNOWN], [({"load_read": "programs"}, sorted((DECODE, PREFILL, TTFT)))])
        self.assertEqual([(e["as"], round(e["fastest"], 4)) for e in entries if "fastest" in e and DECODE in e["measures"]], [("behind", 1.03)])
        # The end of an estimate can lie beyond what a timed launch could have been. Then the launch says nothing.
        with patch.object(page, "clock_ends", return_value=((100, (95, 100, 3)), (110, (95, 112, 3)))):
            _, entries, _ = self.ask(*(dict(mac, beside_cores="3.0", **{DECODE: v}) for v in ("95", "100", "108")))
        self.assertEqual([e for e in entries if "fastest" in e and DECODE in e["measures"]], [])

    def test_a_clock_beside_the_engines(self):
        """Drop invalid fields. An invalid wait time also makes wallSeconds unusable."""
        fine = dict(promptTokenCount=80, promptTokensPerSecond=100, harnessStamp="v1", wallSeconds=3, wallSecondsBeforeRequest=0)
        self.assertEqual(outside_clock(dict(fine, other=1)), fine)
        for key, gone in (("promptTokensPerSecond", {"promptTokensPerSecond"}), ("harnessStamp", {"harnessStamp"}), ("wallSecondsBeforeRequest", {"wallSecondsBeforeRequest", "wallSeconds"})):
            with self.subTest(key): self.assertEqual(outside_clock({**fine, key: ["x"]}).keys(), fine.keys() - gone)
        self.assertNotIn("wallSeconds", outside_clock(dict(fine, wallSeconds=0)))


if __name__ == "__main__":
    unittest.main()

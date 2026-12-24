#!/usr/bin/env python3
"""The widths inside which two numbers count as about the same (scripts/widths.py, methodology/widths.tsv)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import widths


class TheFile(unittest.TestCase):
    def test_every_place_has_a_line_with_its_count(self):
        want = {(kind, place, number) for kind in widths.KIND.values() for place in ("CPU", "GPU") for number in widths.NUMBER.values()}
        self.assertEqual(want - set(widths.lines()), set())
        for key, line in widths.lines().items():
            with self.subTest(key):
                self.assertGreaterEqual(float(line["width_percent"]), widths.ELSEWHERE)
                self.assertLessEqual(int(line["sets_past_the_width"]), int(line["sets"]))
                self.assertEqual(bool(int(line["sets"])), bool(line["measured_on"]))

    def test_the_readers_ask_by_runtime_or_by_processor(self):
        for platform, at, metric, percent in (("android", "litert-lm-gpu", "decode_tps", 20), ("android", "GPU", "prefill_tps", 30), ("android", "llama.cpp", "ttft_ms", 10),
                                              ("mac", "litert-lm", "decode_tps", 5), ("windows", "integrated GPU", "decode_tps", 5), ("android", "NPU", "decode_tps", 5),
                                              ("a new system", "GPU", "decode_tps", 5)):
            with self.subTest(platform=platform, at=at):
                self.assertEqual(widths.width(platform, at, metric), percent)

    def test_the_words_say_where_nobody_measured(self):
        self.assertEqual(widths.said("linux", "CPU", "decode_tps"), "5 %, not measured yet")
        self.assertEqual(widths.said("android", "NPU", "decode_tps"), "5 %, not measured yet")
        self.assertEqual(widths.said("android", "GPU", "decode_tps"), "20 %")


class TheCount(unittest.TestCase):
    def test_the_launches_are_dealt_in_turn(self):
        self.assertAlmostEqual(widths.move([1969, 1741, 1898, 1489, 1985, 1457]), 32.23, places=1)
        self.assertEqual(widths.move([100, 100, 100, 100]), 0)
        self.assertAlmostEqual(widths.move([100, 80, 100, 80]), widths.move([80, 100, 80, 100]))

    def test_the_passes_of_a_launch_are_one_launch(self):
        def row(platform, at, cold, runtime="litert-lm", n=""):
            return {"platform": platform, "runtime": runtime, "source": "one file", "timestamp": f"2026-12-01T00:00:{at:02d}Z", "cold_run": str(cold), "launch_pass": n}
        for platform in ("mac", "ios", "linux"):
            self.assertEqual([len(x) for x in widths.launches([row(platform, 1, True), row(platform, 2, False), row(platform, 3, False), row(platform, 9, True), row(platform, 10, False)])], [3, 2])
        for platform in ("windows", "android"):
            self.assertEqual([len(x) for x in widths.launches([row(platform, 1, False, n="2"), row(platform, 1, True, n="1"), row(platform, 9, True, n="1"), row(platform, 12, True)])], [2, 1, 1])
        self.assertEqual(len(widths.launches([row("mac", 1, True, "executorch"), row("mac", 2, False, "executorch")])), 2)

    def test_the_count_is_made_anew_and_the_width_stays(self):
        old = {("Mac", "GPU", "reply speed"): {"device_kind": "Mac", "processor": "GPU", "number": "reply speed", "width_percent": "5", "sets": "0"}}
        one = {"device_kind": "Mac", "processor": "GPU", "number": "reply speed", "runtime": "LiteRT-LM", "short": False, "file": "a", "device": "a Mac", "day": "2026-12-01", "launches": "1, 1 against 1, 1"}
        found = [{**one, "move": 3.0}, {**one, "move": 7.0, "day": "2026-12-02"}, {**one, "move": 40.0, "short": True}, {**one, "move": 90.0, "processor": "CPU"}]
        line, = widths.counted(found, old)
        self.assertEqual((line["width_percent"], line["sets"], line["sets_past_the_width"], line["largest_percent"], line["largest_day"], line["days"]), ("5", 2, 1, 7.0, "2026-12-02", 2))
        self.assertEqual((line["short_chat_sets"], line["short_chat_largest_percent"]), (1, 40.0))


if __name__ == "__main__":
    unittest.main()

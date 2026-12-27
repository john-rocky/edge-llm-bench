#!/usr/bin/env python3
"""Which memory may be called more or less, and from which difference on (memory_moves.py): made-up sessions, and the stored file against its own rule."""
import contextlib
import io
import itertools
import json
import os
import random
import statistics
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memory_moves  # noqa: E402

GROUP = ("android", "Pixel 9", "litert-lm-gpu", "org/M", "cache", "middle")


def halves(values):
    """Every two of the sessions against every two others."""
    for a in itertools.combinations(range(len(values)), 2):
        for b in itertools.combinations([i for i in range(len(values)) if i not in a], 2):
            if a < b:
                yield [values[i] for i in a], [values[i] for i in b]


def by_hand(values):
    """The test of the groups in every way: (how many, how often it calls one side more)."""
    n = spoke = 0
    for a, b in halves(values):
        low, high = sorted((a, b), key=statistics.mean)
        n, spoke = n + 1, spoke + (max(low) < min(high) and statistics.mean(high) > 1.05 * statistics.mean(low))
    return n, spoke


def file_of(folder, groups=(), lines=()):
    path = os.path.join(folder, "moves.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"groups": list(groups), "lines": list(lines)}, fh)
    return path


class Moves(unittest.TestCase):
    def test_the_count_is_that_of_every_draw(self):
        rnd = random.Random(1)
        for n in range(4, 9):
            for _ in range(60):
                values = [rnd.choice((500, 510, 520, 560, 700)) + rnd.choice((0, 0, 1)) for _ in range(n)]
                pairs, largest, *draws = memory_moves.tried(values)
                self.assertEqual(tuple(draws), by_hand(values), values)
                self.assertEqual(pairs, n * (n - 1) // 2)
                self.assertAlmostEqual(largest, max(100 * (b / a - 1) for a in values for b in values))
                for line in (0, 5, 9):
                    self.assertEqual(memory_moves.spoken(values, line), sum(memory_moves.moved(a, b, line) is not None for a, b in halves(values)), (values, line))

    def verdict(self, *versions):
        line, = memory_moves.judged([(GROUP, f"v{i}", f"2026-12-{day + 1:02d}", mb) for i, v in enumerate(versions) for day, mb in enumerate(v)])
        return line

    def words(self, *versions):
        return tuple(self.verdict(*versions)[k] for k in ("sittings", "versions", "pairs", "largest", "draws", "false_alarms", "say"))

    def test_the_words(self):
        self.assertEqual(self.verdict((500, 505, 510, 512)), dict(zip(memory_moves.GROUP, GROUP), sittings=4, versions=1, pairs=6, largest=2.4, draws=3,
                                                                  false_alarms=0, say="yes", line=5, last="2026-12-04"))
        self.assertEqual(self.words((500, 500, 560, 560)), (4, 1, 6, 12.0, 3, 1, "no"))
        # one session that is far off never makes the test speak alone, and two versions are never held against each other
        self.assertEqual(self.words((500, 500, 500, 700), (900, 900, 900, 900)), (8, 2, 12, 40.0, 6, 0, "yes"))
        self.assertEqual(self.words((500, 500, 560), (500, 900)), (5, 0, 0, None, 0, 0, "not enough sittings"))
        # one version of a group that moves by itself is enough
        self.assertEqual(self.words((500, 505, 510, 512), (500, 500, 560, 560))[-2:], (1, "no"))
        # 5 % is no change yet, a little more is one
        self.assertEqual([self.verdict((1000, 1000, x, x))["say"] for x in (1050, 1051)], ["yes", "no"])

    def test_the_line_of_a_group(self):
        """The least whole percent at which moved() is silent on every version, never under 5."""
        for values, line in (((500, 505, 510, 512), 5), ((500, 500, 560, 560), 12), ((500, 500, 561, 561), 13), ((500, 500, 700, 700), None), ((500, 520, 540, 560), 5)):
            self.assertEqual(self.verdict(values)["line"], line, values)
        self.assertEqual(self.verdict((500, 505, 510, 512), (500, 500, 560, 560))["line"], 12)
        self.assertIsNone(self.verdict((500, 500, 560))["line"])

    def test_moved(self):
        moved = memory_moves.moved
        self.assertAlmostEqual(moved([1890, 1894], [1274, 1268, 1293], 5), 100 * (1274 / 1892 - 1))         # the middles, not the nearest two
        self.assertAlmostEqual(moved([1274, 1268], [1890, 1894], 5), 100 * (1892 / 1271 - 1))
        self.assertIsNone(moved([1890, 1894], [1274, 1268], None))                                          # no line, no word
        self.assertIsNone(moved([1890], [1274, 1268], 5))
        self.assertIsNone(moved([1890, 1894], [1274], 5))
        self.assertIsNone(moved([1000, 1100], [1090, 1500], 5))                                             # they overlap
        # the nearest two decide: the middles lie 9 % apart here, the nearest two 5 %, then a little more
        self.assertEqual([moved([1000, 1040], [1092, x], 5) is None for x in (1130, 1140)], [True, True])
        self.assertAlmostEqual(moved([1000, 1040], [1093, 1140], 5), 100 * (1116.5 / 1020 - 1))
        self.assertIsNone(moved([1000, 1040], [1093, 1140], 6))

    def test_limit_asks_the_group_first_and_then_the_place(self):
        line = dict(zip(memory_moves.LINE, ("Pixel", "litert-lm-gpu", "text", "cache", "middle")), line=8, pairs=20)
        with tempfile.TemporaryDirectory() as folder:
            for versions, want in ((((500, 505, 510, 512),), 5), (((500, 500, 560, 560),), 12), (((500, 500, 700, 700),), None), (((500, 900),), 8)):
                path = file_of(folder, [self.verdict(*versions)], [line])
                memory_moves._kept.cache_clear()
                self.assertEqual(memory_moves.limit(*GROUP[:4], "short-chat", *GROUP[4:], path=path), want)
            self.assertEqual(memory_moves.limit("android", "Pixel 8a", "litert-lm-gpu", "org/Other", "short-chat", "cache", path=path), 8)      # another Pixel
            for other in (("ios", "Pixel 9", "litert-lm-gpu", "org/M", "short-chat", "cache", "middle"), ("android", "SM-S942Q", "litert-lm-gpu", "org/M", "short-chat", "cache", "middle"),
                          ("android", "Pixel 8a", "litert-lm-cpu", "org/M", "short-chat", "cache", "middle"), ("android", "Pixel 8a", "litert-lm-gpu", "org/M", "native-benchmark-1024x256", "cache", "middle"),
                          ("android", "Pixel 8a", "litert-lm-gpu", "org/M", "short-chat", "compiled", "middle"), ("android", "Pixel 8a", "litert-lm-gpu", "org/M", "short-chat", "cache", "peak")):
                self.assertIsNone(memory_moves.limit(*other, path=path), other)
                self.assertEqual(memory_moves.line_for(*other, path=path), (memory_moves.UNCOUNTED, False), other)
        memory_moves._kept.cache_clear()

    def test_a_place_with_too_few_pairs_has_a_line_that_nobody_counted(self):
        """Ten percent until there are enough pairs; no word where the pairs are there and lie too far apart."""
        key = dict(zip(memory_moves.LINE, ("windows", "llama.cpp-gpu", "text", "", "peak")))
        ask = lambda: memory_moves.line_for("windows", "PC", "llama.cpp-gpu", "org/M", "short-chat", "", "peak", path=path)
        with tempfile.TemporaryDirectory() as folder:
            for line, pairs, want in ((7, 20, (7, True)), (None, 19, (10, False)), (None, 20, (None, True))):
                path = file_of(folder, [], [dict(key, line=line, pairs=pairs)])
                memory_moves._kept.cache_clear()
                self.assertEqual(ask(), want)
                self.assertEqual(memory_moves.limit("windows", "PC", "llama.cpp-gpu", "org/M", "short-chat", "", "peak", path=path), want[0] if want[1] else None)
            # a group that was counted by itself needs no line of its place
            wide = dict(self.verdict((500, 500, 700, 700)), platform="windows", device="PC", runtime="llama.cpp-gpu", state="", way="peak")
            path = file_of(folder, [wide], [dict(key, line=None, pairs=3)])
            memory_moves._kept.cache_clear()
            self.assertEqual(ask(), (None, True))
        memory_moves._kept.cache_clear()

    def test_a_caller_that_does_not_know_the_state(self):
        lines = [dict(zip(memory_moves.LINE, (*key, "text", state, "middle")), line=5, pairs=20) for key, state in ((("mac", "litert-lm"), ""), (("mac", "litert-lm"), "built"), (("mac", "mlx-swift"), ""))]
        with tempfile.TemporaryDirectory() as folder:
            path = file_of(folder, [], lines)
            memory_moves._kept.cache_clear()
            ask = lambda runtime, *state: memory_moves.limit("mac", "Mac16,9", runtime, "org/M", "short-chat", *state, path=path)
            self.assertEqual([ask("mlx-swift"), ask("litert-lm"), ask("litert-lm", ""), ask("litert-lm", "built"), ask("litert-lm", "cache")], [5, None, 5, 5, None])
        memory_moves._kept.cache_clear()

    def lines(self, *versions, task="short-chat"):
        out = memory_moves.lined([(GROUP, ((f"v{i}", "", task), "alike"), "2026-12-01", mb) for i, v in enumerate(versions) for mb in v])
        return [(x["pairs"], x["nine_of_ten"], x["line"], x["draws"], x["false_alarms"]) for x in out]

    def test_the_line_of_a_place(self):
        near = [(1000, 1010)] * 20
        self.assertEqual(self.lines(*near), [(20, 1.0, 5, 0, 0)])
        self.assertEqual(self.lines(*near[:19]), [(19, 1.0, None, 0, None)])                                # too few pairs
        self.assertEqual(self.lines(*[(1000, 1074)] * 20), [(20, 7.4, 8, 0, 0)])                            # nine of ten, in whole percent
        self.assertEqual(self.lines(*[(1000, 1300)] * 20), [(20, 30.0, None, 0, None)])                     # wider than any word
        # one version with many sessions has one voice: nine others that agree keep the line
        self.assertEqual(self.lines(*near[:9], (1000,) * 8 + (1200,))[0][1:3], (1.0, 5))
        # nine of ten are near, but one version falls into two halves: the line rises until the test is silent on it
        self.assertEqual(self.lines(*near, (1000, 1000, 1120, 1120))[0][1:], (1.0, 12, 3, 0))
        self.assertEqual(self.lines(*near, task="native-benchmark-1024x256"), [(20, 1.0, 5, 0, 0)])
        self.assertEqual(self.lines((1000,), (1010,)), [])

    def test_a_group_that_the_file_does_not_hold_says_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = file_of(folder, [self.verdict((500, 505, 510, 512))])
            memory_moves._kept.cache_clear()
            self.assertEqual(memory_moves.said(*GROUP, path=path), "yes")
            for i in range(len(GROUP)):
                self.assertEqual(memory_moves.said(*GROUP[:i], "another", *GROUP[i + 1:], path=path), "not enough sittings")
                self.assertIsNone(memory_moves.limit(*[*GROUP[:i], "another", *GROUP[i + 1:]][:4], "short-chat", *[*GROUP[:i], "another", *GROUP[i + 1:]][4:], path=path))
        memory_moves._kept.cache_clear()

    def test_the_last_day_is_that_of_a_session_that_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "results", "summary")
            folder.mkdir(parents=True)
            (folder / "device-runs.csv").write_text("timestamp,beside,session_rejected\n2026-12-01T08:00:00Z,,\n2026-12-05T08:00:00Z,,the phone was hot\n", encoding="utf-8")
            out = io.StringIO()
            with patch.object(memory_moves, "sittings", lambda *_: []), patch.object(sys, "argv", ["memory_moves.py", "--root", tmp]), contextlib.redirect_stdout(out):
                self.assertEqual(memory_moves.main(), 0)
        self.assertIn("0 groups to 2026-12-01:", out.getvalue())

    def test_the_stored_file(self):
        kept = json.loads(memory_moves.MOVES.read_text(encoding="utf-8"))
        self.assertEqual((kept["schema"], kept["percent"]), (2, memory_moves.PERCENT))
        keys = [tuple(g[k] for k in memory_moves.GROUP) for g in kept["groups"]]
        self.assertEqual(keys, sorted(set(keys)))
        states = ("", "cache", "compiled", "partly", "mixed", "built")
        for g in kept["groups"]:
            self.assertEqual(list(g), [*memory_moves.GROUP, "sittings", "versions", "pairs", "largest", "draws", "false_alarms", "say", "line", "last"])
            self.assertTrue(g["line"] == 5 if g["say"] == "yes" else g["line"] is None if g["say"] == "not enough sittings" else g["line"] is None or 5 <= g["line"] <= 25, g)
            self.assertEqual(g["say"], "not enough sittings" if not g["versions"] else "no" if g["false_alarms"] else "yes", g)
            self.assertTrue(g["sittings"] >= 4 * g["versions"] and g["draws"] >= 3 * g["versions"] and g["false_alarms"] <= g["draws"] and g["last"] <= kept["until"], g)
            self.assertTrue(g["versions"] > 0 or (g["pairs"], g["largest"], g["draws"]) == (0, None, 0), g)
            self.assertTrue(g["state"] in states and g["way"] in ("middle", "peak"), g)
        self.assertEqual({g["say"] for g in kept["groups"]}, {"yes", "no", "not enough sittings"})
        keys = [tuple(x[k] for k in memory_moves.LINE) for x in kept["lines"]]
        self.assertEqual(keys, sorted(set(keys)))
        for x in kept["lines"]:
            self.assertEqual(list(x), [*memory_moves.LINE, "versions", "pairs", "middle", "nine_of_ten", "largest", "line", "draws", "false_alarms"])
            self.assertTrue(x["middle"] <= x["nine_of_ten"] <= x["largest"] and x["state"] in states, x)
            self.assertTrue(x["line"] is None or x["pairs"] >= memory_moves.PAIRS and max(5, x["nine_of_ten"] - .1) <= x["line"] <= memory_moves.WIDEST, x)


if __name__ == "__main__":
    unittest.main()

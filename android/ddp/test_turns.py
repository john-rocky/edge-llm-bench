#!/usr/bin/env python3
"""Rows in turns on a lab's phone: the order of the launches (turns.legs). No phone, no network.

  python3 android/ddp/test_turns.py
"""
import collections
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(ROOT, "android", "bench"), os.path.join(ROOT, "scripts")]
import render_leaderboard as judge  # noqa: E402
import turns  # noqa: E402

TASK = "native-benchmark-1024x256"


def cell(arm, runs=4, task=TASK, model="m"):
    runtime, _, backend = arm.rpartition("-")
    return {"arm": arm, "runtime": runtime, "backend": {"cpu": None if runtime == "llama.cpp" else "cpu"}.get(backend, backend),
            "modelId": f"{runtime}/{model}", "task": task, "runs": runs, "binname": "llama-bench" if runtime == "llama.cpp" else runtime,
            "engineBuild": "b1-snapdragon" if arm == "llama.cpp-gpu" else None}


def more(row, **change):
    return {**row, **change}


L, G = cell("litert-lm-cpu"), cell("litert-lm-gpu")             # LiteRT-LM's first launch does not count: one more
C, D = cell("llama.cpp-cpu", 3), cell("llama.cpp-gpu", 3)


class Order(unittest.TestCase):
    def order(self, *rows):
        """The launches as letters, a bar between two rounds: the rows are a, b, c ... Of any two rows the launches that count stand in
        turns, as the judge asks."""
        done, out = turns.legs([row["runs"] for row in rows], [turns.first_builds(row) for row in rows]), ""
        self.assertEqual(collections.Counter(i for _, i in done), {i: row["runs"] for i, row in enumerate(rows)})
        for n, (number, i) in enumerate(done):
            self.assertIn(number - (done[n - 1][0] if n else 0), (0, 1))
            out += "|" * bool(n and done[n - 1][0] != number) + turns.LETTERS[i]
        counted = [[n for n, (_, x) in enumerate(done) if x == i][turns.first_builds(row):] for i, row in enumerate(rows)]
        for a, one in enumerate(counted):
            for other in counted[:a]:
                self.assertTrue(judge._in_turns({"launches": one}, {"launches": other}), done)
        return out

    def test_in_turns_on_every_phone(self):
        """Whatever the numbers of launches are: the odd launch comes last."""
        self.assertEqual(self.order(L, C, G, D), "ac|dcba|abcd|dcba")
        new = more(L, runs=5)       # a new release: each row on the CPU that both versions run starts once more
        self.assertEqual(self.order(new, new, C), "ab|cba|abc|cba|ab")
        self.assertEqual(self.order(L, more(C, runs=4), more(C, runs=4)), "a|cba|abc|cba|bc")
        self.assertEqual(self.order(new, new, more(C, runs=4), more(C, runs=4)), "ab|dcba|abcd|dcba|abcd")
        self.assertEqual(self.order(more(L, runs=3), C), "a|ba|ab|b")


if __name__ == "__main__":
    unittest.main()

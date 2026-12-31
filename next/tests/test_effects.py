"""Positive controls for the experiments on the public input."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import effects
from next.tests.test_choose import run, read_lists, LISTS, D2, D3


class Effects(unittest.TestCase):
    def test_day_switch_and_weak_marks(self):
        lists = read_lists.read(LISTS)
        launches = [run("a", mark="rev:x"), run("b", "ash"),
                    run("c", mark="rev:x", hour=4, unit="red")]
        view, pairs, _ = effects.baseline(launches, lists)
        lost, won, days, *_ = effects.experiments(launches, lists, view, pairs)
        self.assertEqual(days, {("reed", "day"): 1, ("ash", "day"): 1})
        weak, shown, _ = effects.weak_counts(view, lists)
        self.assertEqual(weak, {("reed", "rev"): 2})
        self.assertEqual(shown["reed", "day"], 1)
        effects.check_weak(launches, lists, view, weak)

    def test_conflict_and_length(self):
        lists = read_lists.read(LISTS)
        lists["allowances"].clear()
        launches = [run("x", settings={"a": 1}), run("y", settings={"a": 2}, day=D2),
                    run("z", day=D3, speed=20), run("b", "ash")]
        launches[-1]["context"] = 1500
        view, pairs, bridges = effects.baseline(launches, lists)
        self.assertEqual(bridges, {("reed", "newest"): 1, ("reed", "fastest"): 1})
        _, _, _, blocked, sole, _, _ = effects.experiments(launches, lists, view, pairs)
        self.assertEqual(sole, blocked)
        self.assertGreater(blocked["reed", "newest"], 0)


if __name__ == "__main__":
    unittest.main()

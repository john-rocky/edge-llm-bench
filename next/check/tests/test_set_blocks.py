"""Set selection counts launches within each repetition of a row."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.evidence import Evidence, instant
from next.check.tests.test_sets import run
from next.check.tests.test_v5 import Witness


class SetBlocks(Witness):
    def setUp(self):
        super().setUp()
        self.machine = self.data["machines"][0]
        self.machine.update(launches=3, complete={"*": {"passes": 3}})
        self.starts = [run(i, count=2, start=f"2026-03-01T00:0{i}:00Z")
                       for i in range(1, 4)]

    def test_three_short_blocks(self):
        plain, first, again = self.starts
        first["made_again"] = "first"
        again["made_again"] = "again"
        for need in ({"passes": 3}, {"launches": 3}, {"launches": 2}):
            with self.subTest(need=need):
                self.machine["complete"]["*"] = need
                number = Evidence(self.starts, self.data).support["1"]
                self.assertEqual(number.runs.grade, 0)
                self.assertFalse(number.runs.complete)
                self.assertFalse(number.short)
                self.assertEqual(number.runs.starts, [instant(plain), instant(first)])

    def test_complete_older_set_wins_over_three_short_blocks(self):
        older = run(4, day=1, count=3)
        newer = [run(i, day=2, count=2) for i in range(1, 4)]
        newer[1]["made_again"] = "first"
        newer[2]["made_again"] = "again"
        self.good(older, *newer)
        for mode in ("newest", "fastest"):
            self.chose(4, 1, mode)

    def test_full_block_beside_one_longer_launch(self):
        self.machine["complete"]["*"] = {"launches": 3, "passes": 6}
        for label in ("first", "again", None):
            with self.subTest(label=label):
                xs = [dict(x, made_again=label) for x in self.starts] if label else self.starts
                extra = run(4, count=4) if label else run(4, count=4, made_again="first")
                runs = Evidence(xs + [extra], self.data).support["1"].runs
                self.assertEqual(runs.grade, 2)
                self.assertTrue(runs.complete)


if __name__ == "__main__":
    import unittest
    unittest.main()

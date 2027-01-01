"""Test which launches count when deciding whether two runtimes took turns in one set."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import measurements


def number(runtime, *turns, apart=None):
    turns = [f"2026-03-01T00:00:0{t}Z" if len(t) == 1 else t for t in turns]
    return dict(runtime=runtime, program="p", file={"mark": runtime}, release="1", session="s", machine="m", model="q", task="t", context="usual", settings={}, apart=apart, told=dict(turns=list(turns)))


def told(*numbers):
    measurements.in_company(numbers)
    return [n["told"]["in_company"] for n in numbers]


class Company(unittest.TestCase):
    def test_two_in_turns(self):
        self.assertEqual(told(number("a", "1", "4"), number("b", "2", "3")), [True, True])

    def test_two_that_started_at_one_time(self):
        self.assertEqual(told(number("a", "1", "4"), number("b", "1", "3")), [False, False])

    def test_one_kept_beside_its_set(self):
        self.assertEqual(told(number("a", "1", "4", apart="kept beside its set, not counted in it"), number("b", "2", "3")), [False, False])

    def test_a_refused_start_has_no_place(self):
        launch = lambda start, **more: dict(start=start, **more)
        self.assertEqual(measurements.turns([launch("1"), launch("2", refused=True), launch("3", made_again="again"), launch(None)]), ["1", ""])

    def test_a_start_without_a_number_that_was_refused(self):
        """The initial A in ABBA can establish the sequence without a result unless it was refused, was the second attempt or ran apart from the set."""
        for more, turns in ((dict(), True), (dict(refused=True), False), (dict(made_again="again"), False), (dict(apart="kept beside its set, not counted in it"), False)):
            with self.subTest(more):
                a, b = number("a", "4"), number("b", "2", "3")
                start = dict({k: a[k] for k in ("runtime", "program", "file", "release", "machine", "model", "task", "context", "settings")}, set="s", start="2026-03-01T00:00:01Z", in_sequence=True, **more)
                measurements.in_company([a, b], [start])
                self.assertEqual([a["told"]["in_company"], b["told"]["in_company"]], [turns] * 2)


if __name__ == "__main__":
    unittest.main()

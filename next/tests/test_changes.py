"""Test selection and comparison, including boundary cases."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.choose import choose, read_lists
from next.tests.test_choose import LISTS, run, sample, estimate, REPLY, FIRST, TOTAL, D1, D2, D3


class Changes(unittest.TestCase):
    def setUp(self):
        self.lists = read_lists.read(LISTS)

    def build(self, *launches, **options):
        self.view, self.pairs, self.where = choose(launches, self.lists, options)
        self.rows = self.view["rows"]
        self.numbers = self.view["numbers"]
        self.cells = self.rows[0]["cells"] if self.rows else {}

    def pick(self, view="newest", measure=REPLY, runtime="reed"):
        return self.numbers[str(self.cells[runtime]["show"][view][measure])]

    def pair(self, measure=REPLY, view="newest"):
        return next(p for p in self.pairs if p["measure"] == measure and p["view"] == view)

    def test_shared_settings(self):
        # The middle run matches both neighbours. Once skipped, it cannot suppress the oldest.
        self.build(run("a", settings={"x": 1}, total=5),
                   run("b", day=D2, settings={"y": 2}, total=1),
                   run("c", day=D3, settings={"x": 2}, total=10))
        self.assertEqual(self.pick()["source"], "a.json")
        self.assertEqual(len(self.cells["reed"]["all"]), 3)

    def test_failed_fastest(self):
        self.build(run("a", mark="bark"), run("b", "ash"))
        self.assertFalse(self.cells["reed"]["show"].get("fastest"))
        self.assertEqual(self.cells["reed"]["why"]["fastest"],
                         "The only file failed the check of its answers")
        self.assertFalse(self.cells["reed"].get("best"))
        self.assertFalse(any(p["view"] == "fastest" for p in self.pairs))

    def test_open_ends(self):
        self.build(run("a", passes=[sample(ttft_ms=estimate(21, 20, None)),
                                     sample(ttft_ms=estimate(25, 22, 30))]),
                   run("b", "ash", passes=[sample(ttft_ms=10)]))
        v = self.pick(measure=FIRST)["values"][FIRST]
        self.assertEqual((v["v"], v["low"], v["high"]), (23, 21, None))      # an end is made as the value is
        self.assertEqual(self.pair(FIRST)["order"], "b")
        self.build(run("a", speed=estimate(8, None, 12)), run("b", "ash", speed=10))
        self.assertEqual(self.pair()["why"], "an estimate that does not decide it")
        self.assertIsNone(self.pick()["values"][REPLY]["low"])

    def test_small_output_full_precision(self):
        self.build(run("a", speed=105.000001, source=["one", "two"], prompt="p", details={"x": 1}),
                   run("b", "ash", speed=100))
        n = self.pick()
        self.assertEqual(n["values"][REPLY]["v"], 105)
        self.assertEqual(self.pair()["order"], "a")
        self.assertEqual((n["prompt"], n["source"], n["records"]), ("p", "one", 2))
        self.assertFalse({"details", "sources", "draft", "notes", "known", "settings"} & n.keys())
        self.assertFalse(any(v in (None, {}, [], "") for v in n.values()))

    def test_release_label(self):
        self.lists["releases"]["reed", "r1"] = dict(label="One", day=D3, order=[10])
        self.build(run("a", release_day=D1), run("b", release=2))
        self.assertEqual(self.pick()["source"], "a.json")
        old = self.numbers[str(self.where["a"][0])]
        self.assertEqual((old["release"], old["label"], old["release_day"]), ("r1", "One", D3))

    def test_whole_draft(self):
        draft = dict(name="Pip", mark="pip", most=2, mode="adaptive")
        for change in (dict(mode="on"), dict(most=3), dict(mark="another")):
            with self.subTest(change=change):
                self.build(run("a", draft=draft, total=1), run("b", draft=dict(draft, **change), day=D2),
                           run("c", draft=draft, total=1, prompt="p", details={"other": 2}))
                self.assertEqual(len(self.numbers), 2)
                self.assertEqual(self.pick()["runs"], 2)

    def test_failed_newer(self):
        self.build(run("a"), run("b", release=2, mark="bark", total=1))
        self.assertEqual(self.pick()["source"], "a.json")
        self.assertEqual(self.pick("fastest")["source"], "a.json")

    def test_task_and_absolute_limits(self):
        def width(task, least):
            return dict(machine="tulip", processor="iris", measure=FIRST, task=task, percent=5, least=least)
        widths = self.lists["widths"]
        widths["tulip", "iris", FIRST, "*"] = width("*", 0)
        widths["tulip", "iris", FIRST, "verse"] = width("verse", 10)
        # Ten milliseconds keep the order from being said, and the mark goes by the percent alone.
        for a, b, order, mark in [(20, 30, "open", "a"), (20, 30.001, "a", "a"), (420, 400, "same", "same"), (421, 400, "b", "b")]:
            self.build(run("a", passes=[sample(ttft_ms=a)]), run("b", "ash", passes=[sample(ttft_ms=b)]))
            pair = self.pair(FIRST)
            self.assertEqual((pair["order"], pair.get("for_best", pair["order"]), pair["may"]), (order, mark, True))
            self.assertEqual(pair["why"], "the first tokens are 10 ms or less apart" if order == "open" else "")
            self.assertEqual([FIRST in self.cells[r].get("best", {}).get("newest", []) for r in ("reed", "ash")], [mark != "b", mark != "a"])
        self.assertIn(("*", "*", "*", "*"), widths)

    def test_three_turns(self):
        self.build(*(run(str(i), facts={"reply": role}) for i, role in
                     enumerate(("first", "after start-up", "later"))))
        self.assertEqual([r["condition"] for r in self.rows], ["four", "opening", "started"])
        self.assertTrue(all(len(r["cells"]["reed"]["all"]) == 1 for r in self.rows))

    def test_asides(self):
        self.lists["asides"] = {
            "x": dict(id="x", label="Extra", views=["day"], compare=True),
            "y": dict(id="y", label="Held", views="*", compare=False)}
        self.build(run("a", asides=["y"]), run("b", asides=["x", "y", "z"]), run("c", "ash"))
        self.assertEqual(self.cells["reed"]["beside"]["newest"], ["Extra", "Held", "z"])
        self.assertEqual(set(self.pick()["asides"]), {"x", "y", "z"})
        self.assertEqual(self.pair()["why"], "Held")
        self.build(run("a"), run("b", day=D2, asides=["x"], total=1))
        self.assertEqual(self.pick()["source"], "b.json")
        self.build(run("a"), run("b", mark="stem", asides=["x"], total=1), run("c", "ash"))
        self.assertEqual(self.pick()["source"], "b.json")
        self.assertEqual(self.pick("day")["source"], "a.json")
        del self.lists["asides"]
        self.build(run("a"), run("b", mark="stem", asides=["x"], total=1))
        self.assertEqual(self.pick()["source"], "a.json")

    def test_day_only_one_group(self):
        self.build(run("a"), run("b", "ash"), run("c", "birch", system="fall"))
        self.assertEqual(self.rows[0]["coverage"]["day"], [2, 3])
        self.assertFalse(self.cells["birch"]["show"].get("day"))
        self.assertEqual(self.cells["birch"]["why"]["day"], "Measured that day on another unit or system build")

    def test_fastest_combined_pool(self):
        # The pick of the newest view takes part whatever its words are. An older number with such a word does not.
        self.build(run("a", total=100), run("b", mark="moss", release=2, total=5, asides=["z"]))
        self.assertEqual(self.pick("fastest")["source"], "b.json")
        self.assertEqual(self.pick()["source"], "b.json")
        self.build(run("a", total=5, asides=["z"]), run("b", mark="moss", release=2, total=100))
        self.assertEqual(self.pick("fastest")["source"], "b.json")

    def test_warnings_and_day_pair(self):
        self.lists["machines"]["tulip"]["complete"]["*"] = dict(launches=2, passes=2)
        self.build(run("a", total=5), run("b", total=5), run("c", release=2),
                   run("d", release=3), run("e", release=3))
        self.assertEqual(self.cells["reed"]["beside"]["fastest"], ["older release"])
        self.build(run("a"))
        self.assertEqual(self.cells["reed"]["beside"]["newest"], ["1 of 2 runs"])
        self.lists["machines"]["tulip"].pop("complete")
        self.build(run("a"), run("b", "ash"), run("c", bits="8", day=D2, unit="red"),
                   run("d", "ash", bits="8", day=D2, unit="red"), across=["bits"])
        blocked = [p["why"] for p in self.pairs if p["view"] == "day" and not p["may"]]
        self.assertEqual(set(blocked), {"another day; another unit"})


if __name__ == "__main__":
    unittest.main()

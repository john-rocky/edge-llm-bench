"""Check how the chooser handles timestamps and record destinations."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import test_changes as changes
from next.tests.test_choose import run, sample, estimate, REPLY, FIRST, TOTAL, D1, D2


class Reading(unittest.TestCase):
    setUp = changes.Changes.setUp
    build = changes.Changes.build
    pick = changes.Changes.pick
    pair = changes.Changes.pair

    def test_partial_seconds(self):
        self.build(run("a", start=D1 + "T01:00:00Z"),
                   run("z", set="z", start=D1 + "T01:00:00.1Z"))
        self.assertEqual(self.pick()["source"], "z.json")

    def test_newest_failure_tie(self):
        self.build(run("a", "ash", broken="B", set="b"), run("z", "ash", broken="A", set="a"), run("x"))
        self.assertEqual(self.cells["ash"]["why"]["*"], "A")

    def test_split_aside_order(self):
        self.lists["asides"] = {k: dict(id=k, label=k, views=[], compare=True) for k in ("z", "a")}
        self.build(run("x", total=2, speed=30, asides=["a"]), run("y", mark="stem", total=1, asides=["z"]),
                   fastest_by="measure")
        self.assertEqual(self.cells["reed"]["beside"]["fastest"], [dict(text="z", measure=TOTAL), dict(text="a", measure=REPLY)])

    def test_kind_not_known(self):
        self.lists["widths"]["kind:None", "*", "*", "*"] = dict(
            machine="kind:None", processor="*", measure="*", task="*", percent=100)
        self.build(run("a", machine="foreign"), run("b", "ash", machine="foreign", speed=15))
        self.assertEqual(self.pair()["order"], "b")

    def test_null_fact(self):
        self.build(run("a", bits=None), run("b", "ash"))
        self.assertEqual(self.pair()["why"], "Bits: not told beside 4; this column is not in the list")

    def test_timed_rival_beats_one_end_alone(self):
        # 105 can beat 99, but not 100, the number shown: the mark goes by that one.
        self.build(run("a", speed=estimate(100, 99, 101)), run("b", "ash", 100), run("c", "birch", 105))
        self.assertIn(REPLY, self.cells["reed"]["best"]["newest"])
        self.assertEqual({(p["a"], p["b"]): (p["order"], p.get("for_best"), "veto" in p) for p in self.pairs if p["measure"] == REPLY and p["a"] == 1 and p["b"] == 3}, {(1, 3): ("open", "same", False)})

    def test_integer_precision(self):
        self.build(run("a", speed=12345678))
        self.assertEqual(self.pick()["values"][REPLY]["high"], 12345680)

    def test_id_order(self):
        self.lists["releases"]["reed", "r2"] = dict(runtime="reed", release="r2")
        self.build(run("a", set="afternoon"), run("b", set="morning"), run("c", set="morning", release=2),
                   run("d", broken="bad"), run("e", broken="bad", release=2))
        self.assertEqual(self.where["c"], [1])
        self.assertEqual(self.where["b"], [2])
        self.assertEqual(self.view["left_out"][0]["source"], "d.json")

    def test_common_path(self):
        data = [run("x", source=["same"]), run("z", day=D2, source=["same"]),
                run("a", broken="Hot", source=["same"])]
        self.build(*data)
        self.assertEqual(self.where, {"x": [1], "z": [2], "a": "Hot"})

    def test_ratio_exact(self):
        self.lists["allowances"] = {("context", "*", "*", "*", "*"): dict(
            fact="context", runtime="*", machine="*", processor="*", measure="*", slower="ratio", faster=5)}
        self.lists["allowances"]["measured"] = dict(fact="context", runtime="reed", slower=50)
        self.build(run("a", speed=4.2, context=3), run("b", "ash", 3, context=4))
        self.assertEqual(self.pair()["order"], "same")

    def test_unknown_values_are_not_measures_in_the_list(self):
        self.build(run("a", passes=[sample(12, metadata=32)]))
        self.assertEqual(list(self.pick()["values"]), [REPLY])

    def test_old_estimate_missing_bounds(self):
        self.build(run("a", passes=[sample(10, ttft_ms=dict(how="estimate", v=10))]), run("b", "ash"))
        self.assertIn(FIRST, self.pick()["values"])
        self.assertIsNone(self.pick()["values"][TOTAL]["high"])

    def test_display_prompt_cannot_control_a_pair(self):
        self.lists["views"]["newest"]["apart"] = ["prompt"]
        self.build(run("a", prompt="v1"), run("b", "ash", prompt="v2"))
        self.assertTrue(self.pair()["may"])

    def test_set_is_named_session_only_on_the_page(self):
        self.lists["views"]["newest"]["apart"] = ["set"]
        self.build(run("a", set="east"), run("b", "ash", set="west"))
        self.assertEqual(self.pair()["why"], "another set")


if __name__ == "__main__":
    unittest.main()

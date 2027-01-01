"""Check how the chooser handles missing evidence, warnings and competing results."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import choose as chooser
from next.tests import test_changes as old
from next.tests.test_choose import run, sample, estimate, D1, D2, REPLY, TOTAL, FIRST, NEXT


class Changes(unittest.TestCase):
    setUp = old.Changes.setUp
    build = old.Changes.build
    pick = old.Changes.pick
    pair = old.Changes.pair

    def test_hidden_older_release_can_remove_row_mark(self):
        # Older checked release wins on rate only. Its slow total keeps it hidden in all views.
        launches = [run("new", "ash", passes=[sample(8, 260, ttft_ms=10)], release=2, day=D2),
                    run("old", "ash", passes=[sample(18, 410, ttft_ms=300)]), run("one", speed=12, day=D2)]
        self.build(*launches)
        for view in ("newest", "fastest", "day"):
            self.assertNotIn(REPLY, self.cells["reed"].get("best", {}).get(view, []))
            p, = [p for p in self.pairs if p.get("strongest") and p["view"] == view]
            self.assertEqual((p["a"], p["b"], p["order"]), (self.where["one"][0], self.where["old"][0], "b"))
            self.assertIn(dict(text="older version faster: 18.00", measure=REPLY), self.cells["ash"]["beside"][view])
        self.lists["views"]["day"]["against"] = "group"
        self.lists["views"]["newest"]["against"] = "shown"
        self.build(*launches)
        for v in ("newest", "day"):
            self.assertIn(REPLY, self.cells["reed"]["best"][v])
            self.assertFalse(any(p.get("strongest") and p["view"] == v for p in self.pairs))
        self.assertIn(dict(text="older version faster on another day: 18.00", measure=REPLY), self.cells["ash"]["beside"]["day"])

    def test_hidden_strength_cannot_qualify(self):
        self.build(run("first", speed=30), run("other", "ash", speed=7, total=150),
                   run("absent", "ash", speed=None, release=2, total=80))
        self.assertTrue(any(p.get("strongest") and p["measure"] == REPLY for p in self.pairs))
        self.assertNotIn(REPLY, self.cells["reed"].get("best", {}).get("newest", []))

    def test_another_file_can_remove_group_mark(self):
        self.lists["views"]["day"]["against"] = "group"
        self.build(run("new", passes=[sample(10, 210, ttft_ms=10)]),
                   run("other", passes=[sample(20, 300, ttft_ms=200)], mark="stem"),
                   run("away", speed=50, day=D2, release=2), run("ash", "ash", speed=15))
        p, = [p for p in self.pairs if p["view"] == "day" and p.get("strongest") and p["measure"] == REPLY]
        self.assertEqual(p["b"], self.where["other"][0])
        self.assertNotIn(REPLY, self.cells["ash"].get("best", {}).get("day", []))
        self.assertIn(dict(text="another file faster: 20.00", measure=REPLY), self.cells["reed"]["beside"]["day"])

    def test_count_only_contributing_runs_and_passes(self):
        self.lists["machines"]["tulip"]["complete"]["*"] = dict(launches=2, passes=2)
        self.build(run("a"), run("b", speed=0), run("c", "ash"), run("d", "ash"))
        n = self.pick()
        self.assertEqual((n["values"][REPLY]["runs"], n["values"][REPLY]["passes"]), (1, 1))
        self.assertIn("Reply: no usable value in 1 of 2 passes", n["notes"])
        self.assertIn(dict(text="1 of 2 runs", measure=REPLY), self.cells["reed"]["beside"]["newest"])
        self.assertEqual(self.pair()["why"], "too few runs")
        self.assertTrue(self.pair(TOTAL)["may"])

    def test_order_and_scope_of_result_warnings(self):
        self.build(run("a", order=None, mark="odd", speed=estimate(20, 17, 21), asides=["hot"]))
        self.assertEqual(self.pick()["words"], ["not a release", "answers not checked", "Reply: estimate", "hot"])
        self.assertEqual(self.cells["reed"]["beside"]["newest"], ["not a release", "answers not checked",
                         dict(text="estimate", measure=REPLY), "hot"])

    def test_explain_skipped_newer_or_faster_files(self):
        self.build(run("a", passes=[sample(5, ttft_ms=10)]),
                   run("b", release=2, day=D2, mark="bark", passes=[sample(10, ttft_ms=10)]))
        words = self.cells["reed"]["beside"]
        self.assertIn("a newer release is not shown: its file failed the check of its answers", words["newest"])
        self.assertNotIn("a newer one is not shown: answers failed the check", words["newest"])
        self.assertIn("a faster one is not shown: answers failed the check", words["fastest"])

    def test_missing_context_can_prevent_ranking(self):
        self.build(run("a", speed=11, context=None), run("b", "ash"))
        self.assertEqual(self.pair()["order"], "same")
        self.lists["allowances"].clear()
        self.build(run("a", speed=11, context=None), run("b", "ash"))
        self.assertEqual(self.pair()["why"], "context not recorded")
        self.assertTrue(self.pair(TOTAL)["may"])
        self.build(run("a", speed=9, context=None), run("b", "ash"))
        self.assertEqual(self.pair()["order"], "b")

    def test_extra_factors(self):
        for f in ("unit", "system", "day"):
            self.lists["allowances"][f] = dict(fact=f, machine="*", processor="*", measure="*", percent=10)
        for speed, expected in [(139, "same"), (140, "a")]:
            self.build(run("a", speed=speed), run("b", "ash", 100, day=D2, unit="red", system="fall"))
            self.assertEqual(self.pair()["order"], expected)

    def test_shared_day_requires_the_measured_unit(self):
        self.lists["machines"]["tulip"]["several"] = True
        self.build(run("a", unit=None), run("b", "ash", unit=None))
        self.assertIsNone(self.rows[0]["day"])
        self.assertTrue(self.pair()["may"])

    def test_null_start(self):
        self.build(run("a", start=None), run("b", command="last"))
        self.assertEqual(self.pick()["command"], "go")
        self.assertIsNone(self.pick()["watch"]["launches"][0]["start"])

    def test_left_out(self):
        self.build(run("a", broken="Hot", task=None))
        left, = self.view["left_out"]
        self.assertEqual([left[k] for k in ("machine", "processor", "model", "runtime")],
                         ["tulip", "iris", "finch", "reed"])
        self.assertNotIn("task", left)

    def test_fields_and_same_verdict(self):
        self.build(run("a", speed=14), run("b", "ash", speed=20, release=1),
                   run("c", "ash", speed=10, release=2), run("d", "birch", speed=5))
        self.assertEqual(self.view["contract"], 3)
        self.assertEqual(self.cells["ash"]["history"], [self.where["c"][0], self.where["b"][0]])
        for v in self.lists["views"]:
            self.assertNotIn(REPLY, self.cells["reed"]["best_in"]["reed~ash"][v])
            self.assertIn(REPLY, self.cells["reed"]["best_in"]["reed~birch"][v])

    def test_one_direction(self):
        for rule in self.lists["allowances"].values():
            rule.pop("slower")
        self.build(run("a", speed=20, context=1500), run("b", "ash"))
        self.assertEqual(self.pair()["order"], "a")
        for rule in self.lists["allowances"].values():
            rule["faster"] = None
        self.build(run("a", speed=20, context=1500), run("b", "ash"))
        self.assertEqual(self.pair()["why"], "whether a longer context helps has not been measured")

    def test_detail_notes_stay_off_the_cell(self):
        self.build(run("a", notes=["detail"]))
        self.assertEqual(self.pick()["notes"], ["detail"])
        self.assertNotIn("detail", self.cells["reed"].get("beside", {}).get("newest", []))

    def test_launch_destinations_are_keyed_by_id(self):
        records = {("same", 1): run("a", source=["same"]), ("same", 2): run("b", source=["same"], broken="Hot")}
        self.build(*records.values())
        self.assertEqual({key: self.where[x["id"]] for key, x in records.items()},
                         {("same", 1): [1], ("same", 2): "Hot"})
        self.assertFalse(hasattr(chooser, "inputs"))

    def test_usual_value_selects_the_expected_condition(self):
        self.lists["usuals"]["reply", "*", "*"] = dict(usual=["first"])
        self.build(run("a", facts={"reply": "usual"}))
        self.assertEqual(self.rows[0]["condition"], "four")

    def test_newer_outside(self):
        self.build(run("a"), run("b", "ash"), run("c", hour=20, unit="red", speed=44.9))
        self.assertEqual(self.pick("day")["source"], "a.json")
        self.assertIn(dict(text="newer that day on another unit: 44.90", measure=REPLY), self.cells["reed"]["beside"]["day"])
        # The note speaks of one measure: it is newer than the number shown of that measure, and nothing is said where none is shown.
        self.build(run("a", speed=None), run("b", "ash"), run("c", hour=20, unit="red", speed=44.9))
        self.assertNotIn("newer that day", str(self.cells["reed"].get("beside")))
        self.lists["runtimes"]["reed"]["counted_apart"] = ["p", "q"]
        self.build(run("a", hour=11, speed=70, total=100, program="p"), run("b", "ash"),
                   run("c", hour=12, speed=80, total=100, program="p", unit="red"), run("d", hour=13, speed=90, total=110, program="q"))
        self.assertNotIn("newer that day", str(self.cells["reed"].get("beside")))

    def test_never_looser(self):
        a, b = run("a", speed=20), run("b", "ash", context=1500)
        self.build(a, b)
        self.assertTrue(self.pair()["may"])
        for rules in ({}, {"x": dict(fact="context", runtime="reed", machine="other", slower=1, faster=1)}):
            self.lists["allowances"] = rules
            self.build(a, b)
            self.assertEqual(self.pair()["why"], "what a longer context costs has not been measured")
        del self.lists["allowances"]
        self.build(a, b)
        self.assertEqual(self.pair()["why"], "The list allowances is missing")

    def test_watch_preserves_launch_precision_and_build_evidence(self):
        self.build(run("a", speed=12.3456789, builds=["z"], way={"a": "z"}, out={"*": "first"}, guest=True),
                   run("b", builds=["b", "z"], way={"a": "b"}, out={"*": "second"}, refused=True,
                       passes=[sample(estimate(3, 1, 5), tokens=9)]))
        w = self.pick()["watch"]
        self.assertEqual(w["launches"][0]["values"][REPLY], 12.3456789)
        self.assertEqual(w["launches"][1]["values"], {})
        self.assertEqual((w["builds"], w["way"], w["out"]), (["b","z"], {"a":"b and z"}, {"*":"first"}))
        self.assertEqual((w["guest"], w["refused"], w["order"], w["reply_tokens"], w["prompt_tokens"]),
                         (True, True, [1], 6, 30))
        self.assertNotIn("lab", w)
        self.assertTrue(w["complete"][REPLY])
        self.build(run("x"))
        w = self.pick()["watch"]
        self.assertEqual((w["way"], w["out"]), ({}, {}))
        self.assertNotIn("builds", w)

    def test_machine_kind_controls_comparison(self):
        self.lists["allowances"] = {"r":dict(fact="context", machine="kind:Android", runtime="ash",
                                             processor="*", measure="*", slower=0, faster=0)}
        a, b = run("a", machine="phone", speed=20, context=1500), run("b", "ash", machine="phone")
        self.build(a, b)
        self.assertFalse(self.pair()["may"])
        self.build(dict(a, kind="Android"), b)
        self.assertEqual(self.pair()["order"], "a")

    def test_a_ratio_cannot_replace_measured_context_cost(self):
        cap = dict(runtime="*", fact="context", machine="*", processor="*", measure="*", slower="ratio",
                   ratio_times=1.2)
        self.lists["allowances"] = {"cap": cap, "r":dict(cap, runtime="reed", slower=150)}
        for speed, expected in [(157.5, "same"), (158, "a")]:
            self.build(run("a", speed=speed, context=100), run("b", "ash", speed=100, context=125))
            self.assertEqual(self.pair()["order"], expected)
        del self.lists["allowances"]["r"]
        self.build(run("a", speed=158, context=100), run("b", "ash", speed=100, context=125))
        self.assertEqual(self.pair()["why"], "what a longer context costs has not been measured")

    def test_attach_answer_checks_to_the_matching_file(self):
        self.build(run("a"), run("b", "ash", mark="bark"), run("x", "birch", mark="other"))
        self.assertEqual(self.pick()["answers"], "All right")
        self.assertNotIn("answers", self.pick(runtime="birch"))
        failed = self.pick(runtime="ash")
        self.assertEqual((failed["answers"], failed["words"]), ("Two wrong", ["answers failed the check"]))

    def test_first_reply_has_its_own_condition_and_extra_measure(self):
        m = "memory_steady_mb"
        a = run("a", passes=[sample(10, memory_steady_mb=900)])
        b = dict(a, id="a#first", conditions=dict(a["conditions"], reply="first"))
        self.build(a, b)
        self.assertEqual(len(self.numbers), 2)
        self.assertEqual([r["condition"] for r in self.rows], ["four", "opening"])
        self.lists["measures"] = chooser.read_lists.read(Path(chooser.read_lists.__file__).parent / "lists")["measures"]
        self.build(a, b)
        self.assertTrue(all(n["values"][m]["v"] == 900 for n in self.numbers.values()))


if __name__ == "__main__":
    unittest.main()

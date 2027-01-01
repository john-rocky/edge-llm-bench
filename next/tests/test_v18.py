"""Test how selection and comparison interact across views."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import test_changes as old
from next.tests.test_choose import run, sample, estimate, D1, D2, REPLY, TOTAL, FIRST, NEXT, read_lists


class Changes(unittest.TestCase):
    setUp = old.Changes.setUp
    build = old.Changes.build
    pick = old.Changes.pick
    pair = old.Changes.pair

    def test_fastest_representative_veto(self):
        self.lists["asides"] = {"x": dict(label="X", views=["newest"], compare=True)}
        self.build(run("one", speed=15), run("two", "ash", 10),
                   run("hidden", "ash", 30, day=D2, asides=["x"]))
        self.assertNotIn(REPLY, self.cells["reed"]["best"]["newest"])
        self.assertNotIn(REPLY, self.cells["reed"]["best_in"]["reed~ash"]["newest"])
        self.assertIn(dict(text="another setting faster: 30.00", measure=REPLY), self.cells["ash"]["beside"]["newest"])

    def test_exclude_failed_files_before_grading(self):
        self.build(run("v2", mark="bark", release=2), run("v1", mark="unseen"), run("other", "ash"))
        for v in self.lists["views"]:
            self.assertEqual(self.pick(v)["release"], "r1")
            self.assertIn("a newer release is not shown: its file failed the check of its answers",
                          self.cells["reed"]["beside"][v])
        self.build(run("bad", mark="bark"))
        self.assertEqual(self.pick()["words"], ["answers failed the check"])
        self.assertEqual(self.cells["reed"]["why"]["fastest"], "The only file failed the check of its answers")

    def test_shared_day_checks_files_within_its_group(self):
        self.build(run("bad", mark="bark", release=2), run("only", "ash"), run("ok", day=D2))
        self.assertEqual(self.pick("day")["file"]["mark"], "bark")
        self.assertEqual(self.pick()["file"]["mark"], "leaf")
        self.assertFalse(self.pair(view="day")["may"])

    def test_scoped_representatives(self):
        self.lists["asides"] = {"x": dict(label="X", views=["newest"], compare=True)}
        self.build(run("old"), run("new", day=D2, asides=["x"]), run("ash", "ash", day=D2))
        self.assertEqual([self.pick(v)["source"] for v in self.lists["views"]],
                         ["old.json", "new.json", "new.json"])

    def test_only_listed_count(self):
        self.build(run("a"), run("b", "ash"), run("c", day=D2), run("u", "unknown", day=D2))
        self.assertEqual(self.rows[0]["day"], D1)
        self.assertEqual(self.rows[0]["coverage"]["day"], [2, 2])
        self.assertFalse(self.cells["unknown"].get("best"))
        self.assertTrue(all(not p["may"] for p in self.pairs if self.where["u"][0] in (p["a"], p["b"])))

    def test_listed_contexts(self):
        for size in (256, 512):
            col = str(size)
            self.lists["columns"][col] = dict(id=col, label=col, when=dict(bits="4", context=size))
        self.build(run("a", facts=dict(context=256)), run("b", "ash", facts=dict(context=512)))
        self.assertEqual(len(self.rows), 2)
        self.assertTrue({r["condition"] for r in self.rows} <=
                        {c["id"] for c in self.view["conditions"] if c["listed"]})
        self.assertIn("Reserve: 256 beside 512", self.pair()["why"])

    def test_conflicting_program_marks_split_results(self):
        a, b, c = run("a", program_mark="X"), run("b"), run("c", program_mark="Y")
        self.build(a, b)
        self.assertEqual(len(self.numbers), 1)
        self.build(c, b, a)
        self.assertEqual(len(self.numbers), 3)

    def test_prefer_internal_clocks_over_external_timing(self):
        x = dict(v=30, how="outside")
        a = run("a", passes=[sample(x, ttft_ms=estimate(20, 19, 21)), sample(estimate(2, 1, 4))])
        b = run("b", "ash", 10)
        self.build(a, b)
        n = self.pick()
        self.assertEqual(n["values"][REPLY]["how"], "outside")
        self.assertEqual(n["values"][REPLY]["v"], 30)
        self.assertIn("Reply: another clock", n["words"])
        self.assertIn("First token: estimate", n["words"])
        self.assertEqual(self.pair()["why"], "timed by another clock")
        self.lists["runtimes"]["reed"]["outside_agrees"] = True
        self.build(a, b)
        self.assertEqual(self.pair()["order"], "a")
        self.build(a, b, run("c", speed=11))        # a timed pass and an estimated one: 11 and 2, and the one timed from outside gives way
        self.assertEqual([self.pick()["values"][REPLY][k] for k in ("v", "how")], [6.5, "estimate"])

    def test_list_order(self):
        line = dict(fact="context", runtime="reed", machine="*", processor="*", measure="*", slower=50)
        self.lists["allowances"] = {"x": line, "y": dict(line, machine="tulip", slower=0)}
        self.build(run("a", speed=157.5), run("b", "ash", speed=100, context=1500))
        self.assertEqual(self.pair()["order"], "same")
        self.build(run("a", context=None))
        self.assertIn("context not recorded", self.pick()["words"])

    def test_same_and_separate_barrier(self):
        self.build(run("a", speed=estimate(100, 99, 101)), run("b", "ash", 100))
        self.assertEqual(self.pair()["order"], "same")
        self.build(run("a", speed=100), run("b", "ash", 100),
                   run("c", "birch", speed=estimate(100, 80, 200), mark="bark"))
        self.assertNotIn(REPLY, self.cells["reed"]["best"]["newest"])
        self.assertFalse(any(p.get("veto") for p in self.pairs))

    def test_machine_and_day_specific_absence_reasons(self):
        self.lists["reasons"] = {1: dict(machine="tulip", text="Machine"),
                                 2: dict(processor="iris", runtime="ash", model="finch", text="Other")}
        self.build(run("a"), run("b", "ash", model="hawk"))
        self.assertEqual(self.cells["ash"]["why"]["*"], "Machine")
        self.assertEqual(self.cells["reed"]["why"]["day"], "No day on which two runtimes were measured together")

    def test_per_view_days_commands_and_record_links(self):
        self.lists["views"]["loose"] = dict(self.lists["views"]["day"], id="loose", apart=[])
        self.lists["options"]["source_base"] = dict(value="https://example.org/")
        self.lists["releases"]["reed", "r1"] = dict(label="One")
        self.build(run("a", command=["go", "two words"]), run("b", "ash", unit="red"),
                   run("c", "ash", bits="8"), run("hidden", machine="lilac"))
        self.assertEqual(self.rows[0]["day"], {"day": None, "loose": D1})
        self.assertNotIn("days", self.rows[0])
        self.assertEqual(self.where["hidden"], "Not part of this table")
        self.assertEqual(self.pick()["label"], "One")
        self.assertEqual(self.pick()["release"], "r1")
        self.assertEqual(self.pick()["command"], 'go "two words"')
        self.assertEqual(self.pick()["source"], "https://example.org/a.json")
        self.assertTrue(any(p.get("row_b") == self.rows[1]["id"] for p in self.pairs))

    def test_choose_between_results_without_timed_totals(self):
        self.build(run("a", passes=[sample(10, ttft_ms=200, tokens=None)]),
                   run("b", passes=[sample(10, ttft_ms=10, tokens=None)], mark="stem", day=D1, hour=0))
        self.assertEqual(self.pick()["source"], "b.json")

    def test_bundled_warnings_govern_comparison(self):
        self.lists["asides"] = read_lists.read(Path(read_lists.__file__).parent / "lists")["asides"]
        for word, may in [("measured beside another release", True), ("set refused by its own check", False)]:
            self.build(run("a", asides=[word]), run("b", "ash"))
            self.assertEqual(self.pair()["may"], may)
            self.build(run("a", asides=[word], day=D2), run("old"))
            # A measurement alongside another release can still win the fastest view unless its own check failed.
            self.assertEqual(self.pick("fastest")["source"], "a.json" if may else "old.json")

    def test_zero_bound_is_not_a_zero_measurement(self):
        self.build(run("a", speed=estimate(20, 0, 40)), run("b", "ash", 5))
        self.assertIsNone(self.pick()["values"][REPLY]["low"])          # an end that nobody knows
        self.assertEqual(self.pair()["order"], "open")

    def test_only_in_scope(self):
        self.lists["allowances"].clear()
        data = run("a", speed=20), run("b", "ash", context=1500, bits="8")
        self.build(*data)
        word = "what a longer context costs has not been measured"
        self.assertIn(word, self.pair()["why"])
        self.assertNotIn(word, self.cells["reed"].get("beside", {}).get("newest", []))
        self.build(*data, across=["bits"])
        self.assertIn(word, self.cells["reed"]["beside"]["newest"])

    def test_unlisted_runtime_cannot_break_group_tie(self):
        self.build(run("a"), run("b", "ash"), run("c", unit="red", hour=3),
                   run("d", "ash", unit="red", hour=3), run("other", "unknown", hour=5))
        self.assertEqual(self.pick("day")["unit"], "red")

    def test_failed_file_cannot_break_group_tie(self):
        self.build(run("a"), run("b", "ash"), run("c", unit="red", hour=3),
                   run("d", "ash", unit="red", hour=3), run("failed", hour=5, mark="bark"))
        self.assertEqual(self.pick("day")["unit"], "red")

    def test_split_clock_warning(self):
        self.build(run("one", speed=estimate(50, 40, 60)), run("two", mark="stem", total=1), fastest_by="measure")
        self.assertEqual(self.cells["reed"]["beside"]["fastest"], [dict(text="estimate", measure=REPLY)])

    def test_new_measures(self):
        del self.lists["measures"]
        self.build(run("a", passes=[sample(watts=7)]), run("b", "ash", passes=[sample(watts=1)]))
        self.assertEqual(self.view["measures"][0]["label"], "watts")
        self.assertEqual(self.pair("watts")["why"], "The list measures is missing")
        self.assertFalse(self.cells["reed"].get("best"))

    def test_weak_and_unwritten_answers(self):
        for k, ok in [("leaf", True), ("bark", False), ("name:a", True), ("rev:b", True)]:
            self.lists["answers"][k] = dict(mark=k, ok=ok)
        self.build(run("a"), run("b", "ash", mark="bark"), run("c", "birch", mark="name:a"))
        self.assertEqual(self.pick()["answers"], "checked")
        self.assertEqual(self.pick(runtime="ash")["answers"], "failed the check")
        self.assertEqual(self.pick(runtime="birch")["answers"], "checked")
        self.build(run("x", mark="rev:b"))
        self.assertEqual(self.pick()["answers"], "checked")
        # A name among the other names of a checked file proves nothing about the content.
        self.lists["files"] = {"f": dict(id="f", mark="leaf", also=["name:c"])}
        self.build(run("x", mark="name:c"))
        self.assertNotIn("answers", self.pick())

    def test_history_priority(self):
        self.lists["asides"] = {"x": dict(label="X", views=["fastest"], compare=True)}
        self.build(run("old"), run("recent", day=D2, asides=["x"]), run("release", release=2))
        self.assertEqual(self.cells["reed"]["history"], [self.where["release"][0], self.where["recent"][0]])

    def test_invalid_reasons(self):
        self.build(run("n", passes=[]), run("z", passes=[sample(0)]), run("e", machine=""))
        self.assertEqual(self.where, {"n": "No pass on record", "z": "No pass of it has a usable value",
                                      "e": "The record does not say its machine"})

    def test_challenger_when_absent(self):
        self.build(run("first", speed=12), run("second", "ash", speed=10), run("away", "birch", 20, day=D2))
        self.assertNotIn(REPLY, self.cells["reed"]["best"].get("day", []))
        self.assertIn(REPLY, self.cells["reed"]["best_in"]["reed~ash"]["day"])
        self.assertNotIn("beside", self.cells["birch"])
        self.assertIn(dict(text="a faster one is not shown: Birch r1, 20.00 on 2026-02-02 (Not measured that day)", measure=REPLY),
                      self.cells["reed"]["beside"]["day"])

    def test_a_word_names_the_date_on_which_the_set_began(self):
        """`day` stays what is compared. The date that is read is `began`, where the set has one."""
        self.build(run("first", speed=12), run("second", "ash", speed=10), run("away", "birch", 20, day=D2, began="2026-02-03"))
        self.assertIn(dict(text="a faster one is not shown: Birch r1, 20.00 on 2026-02-03 (Not measured that day)", measure=REPLY),
                      self.cells["reed"]["beside"]["day"])
        self.assertEqual({n["runtime"]: n.get("began") for n in self.view["numbers"].values()}, {"reed": None, "ash": None, "birch": "2026-02-03"})
        self.assertFalse(any("began" in n and n["began"] is None for n in self.view["numbers"].values()))

    def test_estimate_hidden(self):
        self.build(run("a", speed=100), run("b", "ash", speed=98, release=2),
                   run("c", "ash", speed=estimate(110, 90, 120), total=200))
        self.assertNotIn(REPLY, self.cells["reed"]["best"]["newest"])
        self.assertNotIn(REPLY, self.cells["reed"]["best_in"]["reed~ash"]["newest"])
        self.assertIn(dict(text="older version faster: 110.00", measure=REPLY), self.cells["ash"]["beside"]["newest"])

    def test_draft_identity(self):
        draft = dict(mark="same", mode="on", most=2, name="first")
        self.build(run("a", draft=draft), run("b", draft=dict(draft, name="alias")))
        self.assertEqual(self.where["a"], self.where["b"])

    def test_older_and_nonblocking(self):
        self.lists["asides"] = {"x": dict(label="X", views=[], compare=True)}
        self.build(run("a", total=20, mark="unchecked"),
                   run("b", day=D2, total=30, mark="unchecked", asides=["x"]))
        self.assertEqual(self.cells["reed"]["beside"]["fastest"], ["answers not checked", "X"])
        self.build(run("a", day=D2, total=10, mark="unchecked", asides=["x"]),
                   run("b", total=20, mark="unchecked", release=2))
        self.assertEqual(self.cells["reed"]["beside"]["fastest"],
                         ["answers not checked", dict(text="older version faster: 10 (answers not checked)", measure=TOTAL)])

    def test_build_order_override(self):
        self.lists["releases"]["reed", "r2"] = dict(order=None, day=D1, label="Preview")
        self.build(run("a"), run("b", release=2, day=D2))
        self.assertEqual(self.pick()["release"], "r1")
        preview = self.numbers[str(self.where["b"][0])]
        self.assertIsNone(preview["watch"]["order"])
        self.assertEqual(preview["label"], "Preview")

    def test_missing_length_details(self):
        self.build(run("a", context=None))
        self.assertIn("context not recorded", self.pick()["words"])
        # Report missing context even when there is no comparison.
        self.assertIn("context not recorded", self.cells["reed"].get("beside", {}).get("newest", []))
        self.build(run("a", speed=11, context=None), run("b", "ash"))
        self.assertIn("context not recorded", self.cells["reed"]["beside"]["newest"])

    def test_outside_with_outside(self):
        x = dict(v=30, how="outside")
        self.build(run("a", passes=[sample(x, ttft_ms=5)]), run("b", "ash", passes=[sample(x, ttft_ms=7)]))
        self.assertTrue(self.pair()["may"])
        self.assertEqual(self.pick()["values"][TOTAL]["how"], "outside")
        self.assertEqual(self.pick()["watch"]["launches"][0]["values"], {FIRST: 5})

    def test_first_rule_past_cap(self):
        rule = dict(fact="context", machine="*", runtime="reed", processor="*", measure="*")
        self.lists["allowances"] = {"short": dict(rule, slower=75, up_to=1.25),
                                    "long": dict(rule, slower=1, up_to=2)}
        self.build(run("a", speed=110), run("b", "ash", 100, context=1536))
        self.assertEqual(self.pair()["order"], "a")
        self.build(run("a", speed=110, context=None), run("b", "ash", 100, context=1536))
        self.assertEqual(self.pair()["order"], "same")

    def test_file_alias(self):
        self.lists["files"] = {"frond": dict(id="frond", mark="leaf", also=["petiole"])}
        self.build(run("a"), run("b", mark="petiole"))
        self.assertEqual(self.where["a"], self.where["b"])
        self.assertEqual(self.pick()["file"]["mark"], "leaf")

    def test_unitless_day(self):
        self.lists["machines"]["tulip"]["several"] = True
        self.lists["views"]["day"]["apart"] = []
        self.build(run("a", unit=None), run("b", "ash"))
        self.assertIsNone(self.rows[0]["day"])

    def test_a_day_whose_records_do_not_say_the_unit(self):
        """Two runtimes ran on one day where several devices bear the name. One of them does not say on which, so no day is shown and the reason says that."""
        never, unsaid = "No day on which two runtimes were measured together", "Measured on one day, but the records do not say whether on one device"
        self.lists["machines"]["tulip"]["several"] = True
        for a, b, said in ((dict(unit=None), {}, unsaid), (dict(unit=None), dict(unit=None), unsaid), ({}, dict(unit="red"), never),
                           (dict(unit=None), dict(day="2026-02-09", start="2026-02-09T01:00:00Z"), never), (dict(unit=None), dict(system="fall"), never)):
            with self.subTest(a=a, b=b):
                self.build(run("a", **a), run("b", "ash", **b))
                self.assertIsNone(self.rows[0]["day"])
                self.assertEqual({c["why"]["day"] for c in self.cells.values()}, {said})

    def test_missing_list_first(self):
        del self.lists["widths"]
        self.build(run("a", mark="bark"), run("b", "ash"))
        self.assertEqual(self.pair()["why"], "The list widths is missing; answers failed the check")

    def test_command_and_source(self):
        self.build(run("a", source=["space name/a#1"], command="run as is"))
        self.assertEqual(self.pick()["source"], "space name/a#1")
        self.lists["options"]["source_base"] = dict(value="https://example.org")
        self.build(run("a", source=["space name/a#1"], command="run as is"))
        self.assertEqual(self.pick()["source"], "https://example.org/space%20name/a%231")
        self.assertEqual(self.pick()["command"], "run as is")

    def test_function_lengths(self):
        import ast
        own = ("choose.py", "fields.py", "for_page.py", "measurements.py", "output.py", "scoring.py", "selection.py")
        for path in [NEXT / name for name in own]:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.FunctionDef):
                    self.assertLessEqual(node.end_lineno - node.lineno + 1, 40, (path.name, node.name))


if __name__ == "__main__":
    unittest.main()

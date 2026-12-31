"""Exercise the public chooser interface with complete launch and list inputs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.choose import choose, read_lists
from next.tests import test_changes
from next.tests.test_choose import run, sample, estimate, REPLY, TOTAL, D1, D2, D3


class Repairs(unittest.TestCase):
    setUp = test_changes.Changes.setUp
    build = test_changes.Changes.build
    pick = test_changes.Changes.pick

    def test_equal_lengths(self):
        self.build(run("a", settings={"x": 1}, passes=[sample(10, 240, ttft_ms=50)]),
                   run("b", settings={"x": 2}, passes=[sample(10, 250, ttft_ms=30)]))
        for v in ("newest", "fastest"):         # by the whole time, not by another clock of the first token
            self.assertEqual(self.pick(v)["source"], "a.json")
            self.assertEqual(self.pick(v)["values"][TOTAL]["v"], 240)

    def test_missing_clock(self):
        self.build(run("a", total=1, speed=100, settings={"x": 1}), run("b", settings={"x": 2},
                   passes=[sample(10, 220, ttft_ms=20)]))
        self.assertEqual(self.pick()["source"], "a.json")

    def test_timed_challenger(self):
        for hidden, holds in ((100, True), (95, False)):        # against the number shown, 102, not against its worse end
            self.build(run("a", total=estimate(102, 100, 106)), run("b", "ash", total=115),
                       run("c", "birch", total=115, release=2), run("d", "birch", total=hidden))
            self.assertEqual(TOTAL in self.cells["reed"]["best"]["newest"], holds)
            self.assertIn(TOTAL, self.cells["reed"]["best_in"]["reed~ash"]["newest"])
            self.assertEqual(TOTAL in self.cells["reed"]["best_in"]["reed~birch"]["newest"], holds)

    def test_use_release_day_for_an_unnumbered_build(self):
        for day, published, expected in [(D1, D1, False), (D3, None, True), (D3, D1, False)]:
            with self.subTest(day=day, published=published):
                self.build(run("a", day=D2), run("b", release="build", order=None,
                                                day=day, release_day=published))
                words = self.cells["reed"].get("beside", {}).get("newest", [])
                self.assertEqual("a newer one is not shown: not a release" in words, expected)

    def test_boolean_conditions_remain_distinct(self):
        self.build(run("a", facts={"draft": False}), run("b", "ash", facts={"draft": True}))
        self.assertEqual(self.pairs[0]["why"], "Guesser: false beside true")

    def test_shared_day_counts_displayed_and_available_runtimes(self):
        self.build(run("a"), run("b", "ash"))
        self.assertEqual(self.rows[0]["coverage"], {"day": [2, 2]})

    def test_warn_in_each_view_when_context_is_missing(self):
        self.build(run("a", context=None), run("b", "ash", context=None))
        self.assertIn("context not recorded", self.pick()["words"])
        for v in self.lists["views"]:
            self.assertEqual(self.cells["reed"].get("beside", {}).get(v), ["context not recorded"])

    def test_order_exclusions_by_list_then_text(self):
        self.build(run("u", machine="unknown", broken="A", set="early"),
                   run("m", broken="Z", set="morning"), run("a", broken="Y", set="afternoon"))
        self.assertEqual([x["why"] for x in self.view["left_out"]], ["Y", "Z", "A"])

    def test_unlisted_columns_follow_list_reader_order(self):
        launches = [run(str(i), facts={"light": i}) for i in (2, 100, 21, 5)]
        self.build(*launches)
        cols = [read_lists.column_of(self.lists, x["conditions"], x["runtime"], x["machine"]) for x in launches]
        expected = [c.id for c in read_lists.columns_in_order(self.lists, cols)]
        self.assertEqual([r["condition"] for r in self.rows], expected)
        self.assertEqual([c["id"] for c in self.view["conditions"] if not c["listed"]], expected)

    def test_public_fields_exclude_internal_launch_details(self):
        self.build(run("a", program_mark="abc", source=["one", "two"], false_stamp=True,
                       known={"a":"name", "b":"record", "c":"list", "d":"asked"}))
        n = self.pick()
        self.assertEqual(n["known"], {"a": "name"})
        self.assertNotIn("program_mark", n)
        self.assertEqual((n["source"], n["records"]), ("one", 2))
        self.assertFalse({"passes", "runs"} & n["values"][REPLY].keys())
        self.assertTrue(n["watch"]["false_stamp"])

    def test_better_or_worse(self):
        self.lists["asides"] = {"stop": dict(label="Uncertain", compare=False, views=[])}
        self.lists["allowances"].clear()
        self.lists["machines"]["tulip"]["complete"]["*"]["passes"] = 2
        for reason in ("few", "aside", "length"):
            for speed in (99, 101, 120):           # 101 lies within the width: nobody would call it better
                with self.subTest(reason=reason, speed=speed):
                    rival = run("c", "birch", passes=[sample(speed)] * (1 if reason == "few" else 2),
                                context=2048 if reason == "length" else 1024,
                                asides=["stop"] if reason == "aside" else [])
                    self.build(run("a", passes=[sample(100)]*2), run("b", "ash", passes=[sample(70)]*2), rival)
                    cell = self.cells["reed"]
                    for v in self.lists["views"]:
                        self.assertEqual(REPLY in cell.get("best", {}).get(v, []), speed < 120)
                        warning = dict(text=f"not compared with a better one: Birch {speed}.00", measure=REPLY)
                        self.assertEqual(warning in cell.get("beside", {}).get(v, []), speed == 120)
                        self.assertIn(REPLY, cell["best_in"]["reed~ash"][v])

    def test_best_end_and_sole_reason(self):
        self.lists["runtimes"]["elm"] = dict(id="elm", label="Elm")
        self.lists["asides"] = {"x": dict(label="Uncertain", compare=False, views=[])}
        self.build(run("a", speed=100), run("b", "ash", 70), run("c", "birch", 105, asides=["x"]),
                   run("d", "elm", estimate(80, 70, 107), asides=["x"]))
        text = dict(text="not compared with a better one: Elm 107.00 at best", measure=REPLY)
        self.assertIn(text, self.cells["reed"].get("beside", {}).get("newest", []))
        self.assertNotIn(text, self.cells["ash"].get("beside", {}).get("newest", []))

    def test_real_aside(self):
        self.lists["asides"] = read_lists.read(Path(read_lists.__file__).parent / "lists")["asides"]
        word = "answer at this length not checked"
        self.build(run("a", day=D2, asides=[word]), run("b"), run("c", "ash", day=D2))
        for v in self.lists["views"]:
            self.assertEqual(self.pick(v)["source"], "a.json")
            self.assertIn(word, self.cells["reed"]["beside"][v])
        self.assertTrue(self.pairs and all(p["may"] for p in self.pairs))     # The legacy page shows a warning but still allows comparison.
        reason = "The answer to a text of this length failed its check: wrong answer"
        self.build(run("failed", broken=reason))
        self.assertEqual(self.where["failed"], reason)
        self.assertEqual(self.view["left_out"][0]["why"], reason)
        self.assertFalse(self.numbers)

    def test_a_start_with_two_kinds_of_replies_is_left_out_once(self):
        """Its first and its later replies are two launches of the table and one start of the program."""
        reason = "It did not start"
        self.build(run("a", broken=reason), run("a#first", broken=reason), run("b", broken=reason))
        self.assertEqual([(e["why"], e["launches"]) for e in self.view["left_out"]], [(reason, 2)])

    def test_release_order_and_answer_check_states(self):
        self.build(run("a", order=None), run("b", "ash", mark="bark"), run("c", "birch", mark="free"))
        self.assertIsNone(self.pick()["order"])
        self.assertTrue(self.pick()["checked"])
        self.assertIs(self.pick(runtime="ash")["checked"], False)
        self.assertNotIn("checked", self.pick(runtime="birch"))

    def test_show_mixed_weight_widths_in_the_cell(self):
        a = run("a", mark="free")
        a["file"].update(public=False, mix="2 bit 0.4004, 4 bit 0.0996, 8 bit 0.5000")
        self.build(a)
        expected = ["file not public", "40% 2 bit, 9% 4 bit, 50% 8 bit", "answers not checked"]
        self.assertEqual(self.pick()["words"], expected)
        self.assertEqual(self.cells["reed"]["beside"]["newest"], expected)

    def test_a_width_told_by_the_label(self):
        """A width inferred from a label adds a warning and distinct labels in start order. It does not prevent comparison."""
        def told(ident, hour, label, **more):
            return dict(run(ident, start=f"{D1}T{hour:02}:00:00Z", **more), bits_label=label, bits_told=True)
        word = "bits as labelled, not read from the file"
        self.build(told("a", 12, "4-bit"), told("b", 9, "Q4_K_M"), told("c", 15, "4-bit"), dict(run("d", "ash", speed=50), bits_label="Q4"))
        self.assertEqual((self.pick()["labels"], self.pick()["runs"]), (["Q4_K_M", "4-bit"], 3))
        self.assertNotIn("labels", self.pick(runtime="ash"))
        self.assertIn(word, self.pick()["words"])
        self.assertIn(word, self.cells["reed"]["beside"]["newest"])
        self.assertNotIn(word, self.cells["ash"].get("beside", {}).get("newest", []))
        self.assertTrue(self.pairs and all(p["may"] and word not in p["why"] for p in self.pairs))

    def test_publish_measure_groups_days_and_estimate_warnings(self):
        self.lists["views"]["both"] = dict(self.lists["views"]["day"], id="both", apart=[])
        self.lists["together"] = dict(speed=dict(id="speed", label="Together", measures=[REPLY, TOTAL]))
        self.build(run("a", speed=estimate(10, 8, 12)), run("b", "ash", unit="other"))
        self.assertEqual(self.view["contract"], 3)
        self.assertEqual(self.view["together"], list(self.lists["together"].values()))
        self.assertEqual(self.rows[0]["day"], {"day": None, "both": D1})
        self.assertNotIn("days", self.rows[0])
        self.assertEqual(self.cells["reed"]["beside"]["newest"], [dict(text=t, measure=REPLY) for t in ("estimate", "could be worse, at 8.00 (the number shown is an estimate)")])
        self.assertIn("Reply: estimate", self.pick()["words"])

    def test_shared_record(self):
        records = [dict(source="a.json", record=j) for j in (1, 2)]
        first = dict(sample(11), role="first")
        self.build(run("a", records=records), run("a#first", source=["a.json"], records=records,
                                                  facts={"reply": "first"}, passes=[first]))
        self.assertEqual(len(self.rows), 2)
        self.assertNotEqual(self.where["a"], self.where["a#first"])
        self.assertTrue(all(n["source"] == "a.json" and n["records"] == 2 for n in self.numbers.values()))

    def test_source_release_history(self):
        launches = [run("a", release=2), run("b", release=1, day=D3), run("c", release="", order=None)]
        self.build(*launches)
        self.assertEqual(self.numbers[str(self.where["c"][0])]["release"], "not told")
        self.assertEqual(self.cells["reed"]["history"], [self.where["a"][0], self.where["b"][0]])
        view = choose(launches, self.lists, records="/some/examples")[0]
        self.assertEqual(view["made"]["source"], "examples")
        view = choose(launches, self.lists, source="origin", records="elsewhere")[0]
        self.assertEqual(view["made"]["source"], "origin")

    def test_unchecked_keeps_exact_pick(self):
        self.lists["asides"] = {"x": dict(label="Trial", views=["newest"], compare=True)}
        self.build(run("a", mark="free"), run("b", mark="free", day=D2, asides=["x"]))
        self.assertEqual(self.pick()["source"], "a.json")
        self.assertEqual(self.pick("fastest")["source"], "a.json")

    def test_system_warning_precedes_missing_context(self):
        self.build(run("a", context=None), run("b", "ash", system="winter", day=D2))
        words = self.cells["reed"]["beside"]["newest"]
        self.assertLess(words.index("another system build"), words.index("context not recorded"))

    def test_select_the_most_recent_compatible_file(self):
        self.build(run("a", passes=[sample(20, ttft_ms=5)]),
                   run("b", day=D2, settings={"x": 1}, passes=[sample(10, ttft_ms=50)]))
        for v in ("newest", "fastest"):
            self.assertEqual(self.pick(v)["source"], "b.json")

    def test_different_counts(self):
        self.lists["machines"]["tulip"]["complete"]["*"]["passes"] = 2
        self.build(run("a", passes=[sample(12, 300), sample(total=250)]))
        self.assertIn("Reply: 1 of 2 passes", self.pick()["words"])
        self.assertEqual(self.cells["reed"]["beside"]["newest"],
                         [dict(text="1 of 2 passes", measure=REPLY)])
        self.assertEqual(self.pick()["values"][REPLY]["passes"], 1)
        self.assertNotIn("runs", self.pick()["values"][REPLY])

    def test_wildcard_facts(self):
        self.lists["columns"]["more"] = dict(id="more", label="More", when=dict(bits="4", context="*"))
        self.build(run("a", facts=dict(context=256)), run("b", "ash", facts=dict(context=512)))
        self.assertEqual(len(self.rows), 2)
        self.assertEqual([r["condition"] for r in self.rows], ["more|context=256", "more|context=512"])
        self.assertIn("Reserve: 256 beside 512", self.pairs[0]["why"])
        self.assertTrue(all("row_b" in p and not p["may"] for p in self.pairs))


if __name__ == "__main__":
    unittest.main()

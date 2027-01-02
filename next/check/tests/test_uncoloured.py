"""The reasons belong to a number even when no view selects it."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check.tests.test_v5 import Witness, RATE, TOTAL, cell, launch, obj, sample
from next.check.tests.test_v10 import aside


CIRCLES, GARBLED = "the reply went round in circles", "the reply is garbled"
UNCOMPARED = "answers counted, not compared yet"


class Uncoloured(Witness):
    def setUp(self):
        super().setUp()
        self.opt.update(orders=False, fastest_by="reply")
        self.data["asides"] = [dict(aside("lost *", "Lost"), spoiled=True),
                               dict(aside("bad", "Wrong speed"), wrong=True, measures=[RATE]),
                               aside("warm", "Warm")]

    def reasons(self, expected, lid=1):
        self.assertEqual(obj(self.docs, lid).get("uncoloured"), expected)
        if expected is None:
            self.assertNotIn("uncoloured", obj(self.docs, lid))
            self.spoil(lambda d: obj(d, lid).update(uncoloured=["answers"]), "shows uncoloured")
        else:
            self.spoil(lambda d: obj(d, lid).pop("uncoloured"), "shows uncoloured")
            for index in range(len(expected)):
                self.spoil(lambda d: obj(d, lid)["uncoloured"].pop(index), "shows uncoloured")
            if len(expected) > 1:
                self.spoil(lambda d: obj(d, lid)["uncoloured"].reverse(), "shows uncoloured")

    def test_failed_or_spoiled_including_hidden_numbers(self):
        self.good(launch(1, mark=9), launch(2, rel=2, asides=["lost text"]), launch(3, rel=3))
        self.reasons(["answers"])
        self.reasons(["answers"], 2)
        self.reasons(None, 3)

    def test_a_word_beside_another_measure(self):
        """It names the wrong whole time, and stands at the reply speed without a reason against its colour."""
        self.data["asides"].append(dict(aside("early", "Early"), wrong=True, measures=[TOTAL], also_at=[RATE]))
        self.good(launch(1, asides=["early"]))
        self.reasons(None)
        said = [dict(measure=m, text="Early") for m in (RATE, TOTAL)]
        self.assertEqual([w for w in cell(self.view)["beside"]["newest"] if "Early" in str(w)], said)
        self.spoil(lambda d: cell(d[0])["beside"]["newest"].remove(said[0]), "shows beside")

    def test_a_spoiled_reply_among_the_asides(self):
        before = self.data["asides"]
        for fact, word in (("circles", CIRCLES), ("garbled", GARBLED)):
            with self.subTest(word):
                self.data["asides"] = [*before, dict(aside(word, word), views=[], spoiled=True)]
                self.good(launch(1, draft=dict(name="Small"), asides=["warm"], order_facts={fact: True}))
                self.reasons(["answers"])
                expected = ["Warm", word, "draft model Small"]
                self.assertEqual(obj(self.docs)["words"], expected)
                self.assertEqual(obj(self.docs)["asides"], ["warm", word])
                self.spoil(lambda d: obj(d)["words"].remove(word), "shows words")
                self.words(expected)
                self.spoil(lambda d: cell(d[0])["beside"]["fastest"].remove(word), "shows beside")

    def test_estimate_alone_and_with_short_passes(self):
        a = launch(1, passes=[sample(how="estimate"), sample(0)])
        self.good(a)
        self.reasons(["estimate"])
        self.data["machines"][0]["complete"] = {"pr1": {"passes": 2}}
        self.good(a)
        self.reasons(["passes", "estimate"])

    def test_short_launch_count_for_rate_alone(self):
        self.data["machines"][0]["complete"] = {"*": {"launches": 2}}
        self.good(launch(1), launch(2, speed=0))
        self.assertTrue(obj(self.docs)["complete"])
        self.reasons(["passes"])

    def test_all_reasons_in_order_without_repeats(self):
        self.data["machines"][0]["complete"] = {"*": {"passes": 3}}
        self.good(launch(1, mark=9, asides=["lost answer"], order_facts=dict(circles=True),
                         passes=[sample(how="estimate")]))
        self.reasons(["answers", "passes", "estimate"])
        self.spoil(lambda d: obj(d)["uncoloured"].insert(0, "answers"), "shows uncoloured")

    def test_other_measure_incomplete_and_estimated(self):
        self.data["machines"][0]["complete"] = {"*": {"passes": 2}}
        a = launch(1, passes=[sample(), sample(ms=None)])
        a["passes"][0]["values"][TOTAL].update(how="estimate")
        self.good(a)
        self.reasons(None)

    def test_no_rate_omits_reasons_but_keeps_circles(self):
        self.data["machines"][0]["complete"] = {"*": {"passes": 3}}
        self.good(launch(1, speed=0, mark=9, order_facts=dict(circles=True)))
        self.reasons(None)
        self.assertIn(CIRCLES, obj(self.docs)["words"])

    def test_answers_that_nobody_checked(self):
        self.data["machines"][0]["complete"] = {"*": {"passes": 2}}
        timed = sample()
        estimate = sample(how="estimate")
        for passes, extra in (([timed, timed], []), ([timed], ["passes"]),
                              ([estimate, estimate], ["estimate"]), ([estimate], ["passes", "estimate"])):
            with self.subTest(extra=extra):
                self.good(launch(1, mark=5, passes=passes), launch(2, rt=2))
                self.reasons(["unchecked", *extra])
                self.assertIn("answers not checked", obj(self.docs)["words"])
                self.spoil(lambda d: obj(d).update(uncoloured=["answers", *extra]),
                           "answers, unchecked, passes, estimate")

    def test_a_count_that_nothing_was_compared_with(self):
        line = next(a for a in self.data["answers"] if a["mark"] == "name:1")
        line.update(uncompared=True)
        self.good(launch(1), launch(2, rt=2, mark=2))
        self.reasons(["unchecked"])
        self.reasons(None, 2)
        self.assertIn(UNCOMPARED, obj(self.docs)["words"])
        self.spoil(lambda d: obj(d)["words"].remove(UNCOMPARED), "shows words")
        self.good(launch(1, asides=["lost text"]))
        self.reasons(["answers", "unchecked"])

    def test_broken_reply_of_a_file_that_nobody_checked(self):
        self.good(launch(1, mark=5, asides=["lost text"]), launch(2, mark=9, rt=2), launch(3, rt=3))
        self.reasons(["answers", "unchecked"])
        self.reasons(["answers"], 2)
        self.reasons(None, 3)
        self.assertIn("answers not checked", obj(self.docs)["words"])
        self.spoil(lambda d: obj(d).update(uncoloured=["unchecked"]), "shows uncoloured")
        self.spoil(lambda d: obj(d, 2)["uncoloured"].append("unchecked"), "shows uncoloured")

    def test_day_file_build_and_wrong_clock(self):
        for change in (dict(day=2), dict(mark=2), dict(rel=None),
                       dict(asides=["bad"]), dict(order_facts=dict(circles=False)),
                       dict(passes=[sample(how="outside")])):
            with self.subTest(change=change):
                self.good(launch(1, **change), launch(2, rt=2))
                self.reasons(None)
                self.assertNotIn(CIRCLES, str(self.view))

    def test_ordered_tables_omit_both_fields(self):
        a = launch(1, mark=9, asides=["lost reply"], order_facts=dict(circles=True))
        for options in ({}, {"orders": True}):
            self.opt = options
            self.good(a)
            self.reasons(None)
            self.assertNotIn(CIRCLES, str(self.view))
            self.spoil(lambda d: obj(d)["words"].append(CIRCLES), "shows words")
            self.spoil(lambda d: cell(d[0])["beside"]["newest"].append(CIRCLES), "shows beside")


if __name__ == "__main__":
    unittest.main()

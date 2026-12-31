"""An order can separate two sessions whose printed values share a mark."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.tests.test_table import cell, launch
from next.check.tests.test_v5 import RATE, Witness, estimate, pair


class SessionWidth(Witness):
    def setUp(self):
        super().setUp()
        self.rule = dict(id="sets", fact="set", says="different sessions", percent=3)
        self.data["cautions"] = [self.rule]
        self.a = launch(1, rt=2, speed=104, set="first", known_as="1")
        self.b = launch(2, set="second", known_as="2")
        self.values = self.a["passes"][0]["values"]

    def test_set_threshold_and_mark(self):
        for percent in (0, 3, 5, 8, None):
            with self.subTest(percent=percent):
                self.rule["percent"] = percent
                self.good(self.a, self.b)
                if percent in (0, 3):
                    self.decision("a", best="same")
                else:
                    self.decision("same")
                p = pair(self.docs)
                self.assertEqual((p["width"], p["width_key"]), (5, "ma1/*/*/*"))
                for rt in (1, 2):
                    self.assertIn(RATE, cell(self.view, rt)["best"]["newest"])

    def test_large_or_unknown_caution_can_still_hold_a_lead(self):
        self.values[RATE]["v"] = 107
        for percent, suffix in ((8, ", and no more than 8 % apart"), (None, "")):
            self.rule["percent"] = percent
            self.good(self.a, self.b)
            self.decision("open", "different sessions" + suffix, "a")

    def test_one_session_or_no_matching_line(self):
        self.b["set"] = "first"
        self.good(self.a, self.b)
        self.decision("same")
        self.b["set"] = "second"
        self.rule["machine"] = "elsewhere"
        self.good(self.a, self.b)
        self.decision("same")

    def test_repair_uses_the_selected_wide_limit_strictly(self):
        self.b["before_repair"] = "fix"
        self.data["cautions"].insert(0, dict(self.rule, id="general", wide=1))
        self.rule.update(machine="ma1", percent=2, wide=4)
        self.good(self.a, self.b)
        self.decision("same")
        self.values[RATE]["v"] = 104.001
        self.good(self.a, self.b)
        self.decision("a", best="same")

    def test_other_clock_reverses_the_printed_leader(self):
        self.values[RATE].update(v=90, order=104)
        self.good(self.a, self.b)
        self.decision("a", best="b")
        self.assertNotIn(RATE, cell(self.view, 2)["best"]["newest"])

    def test_estimate_straddles_only_the_set_threshold(self):
        self.values[RATE] = estimate(103, 102, 104)
        self.good(self.a, self.b)
        self.decision("open", "an estimate that does not decide it", "same", may=False)
        self.assertIn("undecided", self.view["rows"][0])

    def test_drawn_word_at_the_mark_includes_the_unit_allowance(self):
        self.b.update(drawn=True, unit="other")
        self.data["allowances"] = [dict(id="unit", fact="unit", percent=1)]
        self.data["cautions"].append(dict(id="draw", fact="drawn", says="random", percent=1))
        word = dict(measure=RATE, text="Runtime 1: random")
        # Equality at 100 times 1.03 times 1.01 times 1.01 still holds the order.
        self.values[RATE]["v"] = 105.0703
        self.good(self.a, self.b)
        self.decision("open", word["text"], "same")
        self.assertIn(word, cell(self.view, 2)["beside"]["newest"])
        self.values[RATE]["v"] = 105.0704
        self.good(self.a, self.b)
        self.decision("a", best="same")
        self.assertNotIn(word, cell(self.view, 2)["beside"].get("newest", []))
        p = pair(self.docs)
        self.assertEqual((p["factor"], p["by"], p["width"]), (1.01, ["unit"], 5))

    def test_order_and_mark_bounds_use_different_widths(self):
        order = {"id": "order", "launch": "1", "measure": RATE, "for": "order",
                 "low": 103.5, "high": 104, "because": "warm"}
        mark = dict(id="mark", launch="2", measure=RATE, low=100, high=108,
                    takes="mark", because="cold")
        self.data["bounds"] = [order, mark]
        self.good(self.a, self.b)
        self.decision("a", best="same")
        self.assertNotIn("veto", pair(self.docs))
        order["low"] = 103
        mark["high"] = 110
        self.good(self.a, self.b)
        self.decision("open", "Runtime 2: could be worse, at 103 (warm)", "same")
        self.assertEqual(pair(self.docs)["veto"], [pair(self.docs)["a"]])

    def test_hidden_leader_keeps_the_shown_mark(self):
        shown = launch(2, rel=2, ms=30, set="first")
        hidden = launch(3, rel=1, speed=104, set="second")
        self.values[RATE]["v"] = 100
        self.good(self.a, shown, hidden)
        self.decision("b", best="same", a=1, z=3)
        self.assertTrue(pair(self.docs, a=1, z=3)["strongest"])
        self.assertIn(RATE, cell(self.view, 2)["best"]["newest"])
        self.assertIn(dict(measure=RATE, text="older version faster: 104"),
                      cell(self.view)["beside"]["newest"])


if __name__ == "__main__":
    import unittest
    unittest.main()

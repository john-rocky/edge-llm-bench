"""Launch clocks can withhold an order while the printed mark stands."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.tests.test_table import cell, launch, reading, sample
from next.check.tests.test_v5 import FIRST, RATE, Witness, estimate

PROMPT = "prefill_tps"
WALL = "Runtime 1: as shown (by the wall clock); Runtime 2: could be worse, at 105 (by the wall clock)"
DELAY = "s of each call stand in none of its times"
OVERLAP = "the runs of the two overlap, or they are too few: it takes more of them"


class Clocks(Witness):
    def setUp(self):
        super().setUp()
        self.data["measures"].extend([
            dict(id=FIRST, label="First", better="low", unit="ms", digits=1),
            dict(id=PROMPT, label="Prompt", better="high", unit="t/s", digits=0)])
        self.x, self.y = {}, {}
        self.a = launch(1, rt=2, speed=125, known_as="1", order_facts=dict(clocks=self.x))
        self.b = launch(2, speed=100, known_as="2", order_facts=dict(clocks=self.y))
        for n, speed, delay in ((self.a,125,80), (self.b,100,100)):
            p = n["passes"][0]
            p.update(reply_tokens=105, prompt_tokens=210)
            p["values"].update({PROMPT:reading(speed), FIRST:reading(delay)})
        self.left = self.a["passes"][0]["values"]

    def test_wall_needs_both_and_only_changes_the_reply_order(self):
        self.x["wall_reply_tps"] = 105
        self.good(self.a,self.b)
        self.decision("a")
        self.y["wall_reply_tps"] = 100
        self.good(self.a,self.b)
        self.decision("open", WALL, "a")
        self.decision("a", m=PROMPT)
        self.assertIn(RATE, cell(self.view,2)["best"]["newest"])
        self.assertNotIn(RATE, cell(self.view,1)["best"]["newest"])

    def test_wall_list_line_replaces_one_fact(self):
        self.x["wall_reply_tps"] = 90
        self.y["wall_reply_tps"] = 100
        line = {"id":"w", "launch":"1", "measure":RATE, "for":"order", "with":"wall clock",
                "low":106, "high":106, "because":"listed"}
        self.data["bounds"] = [line]
        self.good(self.a,self.b)
        self.decision("a")
        line.update(low=105,high=105)
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: as shown (by the wall clock); "
                      "Runtime 2: could be worse, at 105 (listed)", "a")

    def test_exact_seconds_and_token_counts(self):
        # 105 tokens at 125/s take 0.84 seconds. The width is exactly 5%.
        self.x["outside_s"] = 0.159999999
        self.good(self.a,self.b)
        self.decision("a")
        self.x["outside_s"] = 0.16
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 105 (0.16 {DELAY})", "a")
        self.decision("a", m=PROMPT)
        self.x["outside_s"] = 0.32
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 105 (0.32 {DELAY})", "a", m=PROMPT)
        self.x["prompt_timed"] = True
        self.good(self.a,self.b)
        self.decision("a", m=PROMPT)

    def test_first_token_adds_milliseconds_and_inverts_fall(self):
        self.x.update(outside_s=0.017086, prompt_timed=True)
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 97.1 (0.017 {DELAY})", "a", m=FIRST)
        self.x.clear()
        self.y["fall"] = {FIRST:1.2}
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: could be better, at 83.3 (earlier passes were faster)",
                      "a", m=FIRST)

    def test_small_seconds_without_exponent_and_unknown_reply_length(self):
        self.left[RATE]["v"] = 1250000
        self.b["passes"][0]["values"][RATE]["v"] = 1000000
        self.x["outside_s"] = 0.000016
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 1,050,000 (0.000016 {DELAY})", "a")
        del self.a["passes"][0]["reply_tokens"]
        self.good(self.a,self.b)
        self.decision("a")

    def test_falls_on_both_sides_and_slowdown_at_equality(self):
        self.x["fall"] = {RATE:1.2}
        self.y.update(fall={RATE:1.5}, slowed={RATE:1.05})
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: could be better, at 119 (earlier passes were faster)", "a")
        self.y["slowed"][RATE] = 1.05000001
        self.good(self.a,self.b)
        self.decision("a")

    def test_repeating_time_keeps_every_requested_digit(self):
        self.data["measures"][-2]["digits"] = 36
        self.y["fall"] = {FIRST:1.2}
        self.good(self.a,self.b)
        value = "83." + "3" * 36
        self.decision("open", f"Runtime 1: could be better, at {value} (earlier passes were faster)",
                      "a", m=FIRST)

    def test_small_fall_beside_a_list_factor(self):
        self.left[RATE]["v"] = 105.1
        self.y["fall"] = {RATE:1.001}
        line = {"id":"t", "launch":"2", "measure":RATE, "for":"order",
                "times":1.0001, "because":"listed"}
        self.data["bounds"] = [line]
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: could be a little better than shown "
                      "(earlier passes were faster)", "a")
        line["times"] = 1.01
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: could be better, at 101 (listed)", "a")

    def test_both_factors_together_only_if_the_wall_still_supports_the_order(self):
        self.x.update(outside_s=0.08, wall_reply_tps=125)
        self.y.update(fall={RATE:1.1}, wall_reply_tps=100)
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: could be better, at 110 (earlier passes were faster); "
                      f"Runtime 2: could be worse, at 114 (0.08 {DELAY})", "a")
        self.x["wall_reply_tps"] = 105
        self.good(self.a,self.b)
        self.decision("open", WALL, "a")

    def test_adverse_estimate_end_sets_factor_but_sentence_uses_centre(self):
        self.left[RATE] = estimate(125,120,130)
        self.x["outside_s"] = 0.12499
        self.good(self.a,self.b)
        self.decision("a")
        self.x["outside_s"] = 0.125
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 109 (0.13 {DELAY})", "a")

    def test_seconds_are_carried_to_each_estimated_speed(self):
        for m, seconds in ((RATE, 0.1), (PROMPT, 0.2)):
            with self.subTest(measure=m):
                measure = next(line for line in self.data["measures"] if line["id"] == m)
                measure["digits"] = 2
                self.a["passes"] = [
                    dict(counts=True, reply_tokens=105, prompt_tokens=210, values={m:value})
                    for value in (reading(110), estimate(130,120,140), estimate(130,120,140))]
                self.x["outside_s"] = seconds
                self.good(self.a,self.b)
                self.decision("open", f"Runtime 2: could be worse, at 115.68 "
                              f"({seconds} {DELAY}); {OVERLAP}", "a", m=m)
                self.x["outside_s"] = seconds * 0.9
                self.good(self.a,self.b)
                self.decision("a", m=m)

    def test_list_factor_charges_time_at_the_estimate_end(self):
        self.data["measures"][0]["digits"] = 2
        self.a["passes"] = [dict(counts=True, values={RATE:value}) for value in
                            (reading(110), estimate(130,120,140), estimate(130,120,140))]
        line = {"id":"t", "launch":"1", "measure":RATE, "for":"order",
                "times":0.9, "because":"listed"}
        self.data["bounds"] = [line]
        # Slowing 120 to 108 costs 1/1080 second per token, even at 110 and 130.
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 116.03 (listed); {OVERLAP}", "a")
        line["times"] = 0.91
        self.good(self.a,self.b)
        self.decision("a")

    def test_estimated_time_carries_milliseconds_to_centre_and_slowest_run(self):
        self.a["passes"] = [dict(counts=True, values={FIRST:value}) for value in
                            (reading(96), estimate(80,70,90), estimate(80,70,90))]
        self.x["outside_s"] = 0.004
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 84.0 (0.004 {DELAY}); {OVERLAP}",
                      "a", m=FIRST)
        self.x["outside_s"] = 0.00399
        self.good(self.a,self.b)
        self.decision("a", m=FIRST)
        self.data["bounds"] = [{"id":"t", "launch":"1", "measure":FIRST, "for":"order",
                                "times":1.05, "because":"listed"}]
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 84.5 (listed); {OVERLAP}", "a", m=FIRST)

    def test_clock_facts_skip_total_but_list_factors_still_apply(self):
        self.b["passes"][0]["values"]["total_ms"]["v"] = 60
        self.x["outside_s"] = 0.02
        self.y.update(fall={"total_ms":2}, slowed={"total_ms":1.1})
        self.good(self.a,self.b)
        self.decision("a", m="total_ms")
        self.data["bounds"] = [{"id":"t", "launch":"1", "measure":"total_ms", "for":"order",
                                "times":1.16, "because":"listed"}]
        self.good(self.a,self.b)
        self.decision("open", "Runtime 2: could be worse, at 58.0 (listed)", "a", m="total_ms")

    def test_order_clock_reverses_the_printed_lead(self):
        self.left[RATE].update(v=90, order=125)
        self.x["outside_s"] = 0.16
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be better, at 105 (0.16 {DELAY})", "b")
        self.assertIn(RATE, cell(self.view,1)["best"]["newest"])

    def test_line_and_fact_take_only_the_farther_change(self):
        self.x["outside_s"] = 0.16
        line = {"id":"t", "launch":"1", "measure":RATE, "for":"order",
                "times":0.85, "because":"listed"}
        self.data["bounds"] = [line]
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 105 (0.16 {DELAY})", "a")
        for times,value in ((0.84,105), (0.832,104)):
            line["times"] = times
            self.good(self.a,self.b)
            self.decision("open", f"Runtime 2: could be worse, at {value} (listed)", "a")

    def test_delay_is_fixed_across_runs(self):
        self.a["passes"] = [dict(sample(v),reply_tokens=108) for v in (120,180,180)]
        self.x["outside_s"] = 0.15
        self.good(self.a,self.b)
        self.decision("a")
        # The slowest run takes 0.90 + 0.18 seconds, touching the rival.
        self.x["outside_s"] = 0.18
        self.good(self.a,self.b)
        self.decision("open", f"Runtime 2: could be worse, at 138 (0.18 {DELAY}); {OVERLAP}", "a")

    def test_first_launch_with_clocks_supplies_the_whole_object(self):
        del self.a["order_facts"], self.b["order_facts"]
        self.good(self.a,self.b)
        self.decision("a")
        second = launch(3,rt=2,speed=125,order_facts=dict(clocks=dict(outside_s=0.16)))
        third = launch(4,rt=2,speed=125,order_facts=dict(clocks=dict(outside_s=0.01)))
        self.good(self.a,self.b,second,third)
        self.decision("open", f"Runtime 2: could be worse, at 105 (0.16 {DELAY})", "a")


if __name__ == "__main__":
    import unittest
    unittest.main()

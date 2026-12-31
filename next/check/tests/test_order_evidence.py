"""Regression tests for the evidence behind a stated order."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.tests.test_table import launch, reading, sample
from next.check.tests.test_v5 import Witness, RATE

PROMPT = "prefill_tps"


class FirstText(Witness):
    def setUp(self):
        super().setUp()
        self.data["measures"].append(dict(id=PROMPT, label="Prompt", better="high",
                                          unit="t/s", digits=2))
        self.data["cautions"] = [dict(id="text", fact="first text", says="late text",
                                      measure=PROMPT, percent=None)]
        # Make the order sensitive to both sides of the fixed 5% threshold.
        self.data["widths"][0]["percent"] = 1
        self.a = launch(1, rt=2, order_facts=dict(first_text=dict(tokens=100, ms=100)))
        self.b = launch(2, order_facts=dict(first_text=dict(tokens=100, ms=100)))
        self.left = self.a["passes"][0]["values"]
        self.right = self.b["passes"][0]["values"]
        self.left[PROMPT], self.right[PROMPT] = reading(110), reading(100)

    def check_text(self, holds):
        self.good(self.a, self.b)
        if holds:
            self.decision("open", "late text", "a", m=PROMPT)
        else:
            self.decision("a", m=PROMPT)

    def test_prompt_and_text_thresholds(self):
        self.left[PROMPT]["v"] = 105
        self.check_text(False)
        self.left[PROMPT]["v"] = 105.001
        text = self.a["order_facts"]["first_text"]
        text["tokens"] = 105
        self.check_text(True)
        text["tokens"] = 106
        self.check_text(False)
        text.update(tokens=100, ms=100)
        self.b["order_facts"]["first_text"]["ms"] = 105
        self.check_text(True)
        text["ms"] = 95
        self.b["order_facts"]["first_text"]["ms"] = 100
        self.check_text(False)

    def test_missing_fact(self):
        del self.b["order_facts"]
        self.check_text(False)

    def test_tag_depends_on_the_other_side(self):
        self.check_text(True)
        self.a["order_facts"]["tag_ms"] = 10
        self.check_text(False)
        self.a["order_facts"]["hidden_tag"] = True
        self.check_text(False)
        self.b["order_facts"].update(hidden_tag=True, tag_ms=5)
        self.check_text(True)
        del self.a["order_facts"]["hidden_tag"]
        self.a["order_facts"]["first_text"]["ms"] = 92
        self.check_text(True)

    def test_tag_leaves_no_measurable_time(self):
        for n in (self.a, self.b):
            for ms in (100, 101):
                with self.subTest(side=n["id"], ms=ms):
                    n["order_facts"].update(hidden_tag=True, tag_ms=ms)
                    self.check_text(n is self.b)
            del n["order_facts"]["hidden_tag"], n["order_facts"]["tag_ms"]

    def test_only_nonpositive_text_times_are_replaced(self):
        self.a["order_facts"]["tag_ms"] = 100
        text = self.b["order_facts"]["first_text"]
        text["ms"] = 0.00000105
        self.check_text(True)
        text["ms"] = 0.000001051
        self.check_text(False)
        self.a["order_facts"]["tag_ms"] = 99.9999995
        text["ms"] = 0.000001
        self.check_text(False)

    def test_order_clock_reverses_the_prompt_lead(self):
        self.a["order_facts"]["first_text"]["tokens"] = 120
        self.left[PROMPT]["order"] = 80
        self.check_text(True)
        self.b["order_facts"]["first_text"]["tokens"] = 130
        self.good(self.a, self.b)
        self.decision("b", best="a", m=PROMPT)

    def test_other_measure_still_reads_prompt_speed(self):
        self.data["cautions"][0]["measure"] = RATE
        self.left[RATE]["v"] = 80
        self.a["order_facts"]["first_text"]["tokens"] = 120
        self.good(self.a, self.b)
        self.decision("b")
        self.a["order_facts"]["first_text"]["tokens"] = 100
        self.good(self.a, self.b)
        self.decision("open", "late text", "b")
        del self.right[PROMPT]
        self.good(self.a, self.b)
        self.decision("b")


class OrderBounds(Witness):
    def setUp(self):
        super().setUp()
        self.a = launch(1, rt=2, speed=125, known_as="1")
        self.b = launch(2, speed=100, known_as="2")
        self.data["bounds"] = []

    def bound(self, who, reason, value, **options):
        self.data["bounds"].append({"id": reason, "because": reason, "launch": who["id"],
                                    "measure": RATE, "for": "order", "low": value,
                                    "high": value, **options})

    def test_bound_follows_only_the_named_launch(self):
        self.bound(self.a, "listed", 104)
        del self.a["known_as"]
        self.good(self.a,self.b)
        self.decision("a")
        # A second launch shares the first number but has a longer record id.
        extra = launch(3, id="folder/1", rt=2, speed=125, known_as="1")
        self.good(self.a,self.b,extra)
        self.decision("open", "Runtime 2: could be worse, at 104 (listed)", "a")
        extra["known_as"] = "elsewhere"
        self.good(self.a,self.b,extra)
        self.decision("a")

    def test_factor_ignores_ends_even_alongside_an_ordinary_bound(self):
        self.bound(self.a, "charge", 90, times=0.99)
        self.bound(self.b, "boost", 150, times=1.01)
        self.good(self.a, self.b)
        self.decision("a")
        self.bound(self.a, "ordinary", 104)
        self.good(self.a, self.b)
        self.decision("open", "Runtime 2: could be worse, at 104 (ordinary)", "a")

    def test_shared_condition_still_reads_ends(self):
        self.bound(self.a, "outside", 104, times=0.5, **{"with": "wall clock"})
        self.good(self.a, self.b)
        self.decision("a")
        self.bound(self.b, "other", 100, **{"with": "wall clock"})
        self.good(self.a, self.b)
        self.decision("open", "Runtime 1: as shown (other); "
                      "Runtime 2: could be worse, at 104 (outside)", "a")

    def test_second_check_takes_the_farthest_factor_on_each_side(self):
        self.bound(self.a, "little", 80, times=0.99)
        self.bound(self.a, "charge", 95, times=0.88)
        self.bound(self.a, "tie", 70, times=0.88)
        self.bound(self.b, "boost", 170, times=1.05)
        self.bound(self.b, "wrong way", 190, times=0.9)
        self.good(self.a, self.b)
        self.decision("open", "Runtime 1: could be better, at 105 (boost); "
                      "Runtime 2: could be worse, at 110 (charge)", "a")


class PairCautions(Witness):
    def setUp(self):
        super().setUp()
        self.a = launch(1, rt=2, speed=125, order_facts={})
        self.b = launch(2, speed=100, order_facts={})

    def check_rests(self, left, right, holds):
        text = "different rests before the counted replies"
        self.data["cautions"] = [dict(id="rest", fact="rest", says=text, percent=None)]
        for n,rest in ((self.a,left), (self.b,right)):
            n["order_facts"] = {} if rest is None else dict(rest=rest)
        self.good(self.a,self.b)
        if holds:
            self.decision("open", text, "a")
        else:
            self.decision("a")

    def test_rests_of_another_length(self):
        # The last pair is 5 seconds apart, and a little more in rounded floats.
        for long,short,holds in ((120,110,False), (120,109,True), (5,0,False), (5.1,0,True), (16.1,11.1,False)):
            for left,right in ((long,short), (short,long)):
                with self.subTest(left=left, right=right):
                    self.check_rests(left, right, holds)

    def test_a_rest_that_one_side_does_not_tell(self):
        for told,other in ((120,None), (0,None), (None,None), (120,True)):
            for left,right in ((told,other), (other,told)):
                with self.subTest(left=left, right=right):
                    self.check_rests(left, right, False)

    def test_other_cores(self):
        text = "not started on the same cores"
        self.data["cautions"] = [dict(id="cores", fact="cores", says=text, percent=None)]
        for left,right,holds in ((["f0"],["f0"],False), (["f0"],["ff"],True), (["f0"],["f0","ff"],True),
                                 (["f0"],None,False), (None,["f0"],False), (None,None,False)):
            with self.subTest(left=left, right=right):
                for n,cores in ((self.a,left), (self.b,right)):
                    n["order_facts"] = {} if cores is None else dict(cores=cores)
                self.good(self.a, self.b)
                if holds:
                    self.decision("open", text, "a")
                else:
                    self.decision("a")

    def two_sets(self, percent, **fields):
        """Use the same warning for distinct sets and same-day sets. Only the general rule can have a percentage threshold."""
        text = "another set of runs"
        self.data["cautions"] = [dict(id="set", fact="set", says=text, percent=percent),
                                 dict(id="day", fact="set of one day", says=text, percent=None)]
        self.good(self.a, launch(2, speed=100, **fields))
        return text

    def test_sets_of_two_days_go_by_the_percent(self):
        self.two_sets(10, day=2)
        self.decision("a")
        text = self.two_sets(30, day=2)
        self.decision("open", text + ", and no more than 30 % apart", "a")

    def test_sets_of_one_day_are_held_and_the_sentence_stands_once(self):
        for percent in (10, None):
            with self.subTest(percent=percent):
                text = self.two_sets(percent, set="later that day")
                self.decision("open", text, "a")
        # Within the percent of the first line the two sentences are not the same.
        text = self.two_sets(30, set="later that day")
        self.decision("open", f"{text}, and no more than 30 % apart; {text}", "a")

    def test_sets_that_began_on_one_date_are_of_one_day(self):
        """A measuring day ends at noon, here in UTC. Each side is its day, its start and whether the record says `began`."""
        before, after = (1,"2026-03-02T11:00:00Z"), (2,"2026-03-02T13:00:00Z")
        eve = 1,"2026-03-01T13:00:00Z"
        for left,right,holds in (
                ((*before,True), (*after,True), True),      # two measuring days, one date
                ((*eve,True), (*after,True), False),        # two measuring days, two dates
                ((*before,False), (*after,False), False),   # nobody says a date, so the days decide
                ((*before,True), (*after,False), True),     # the day stands in for the date that is missing
                ((*eve,True), (*before,True), True)):       # one measuring day, two dates
            with self.subTest(left=left, right=right):
                a, b = (dict(day=day, start=start, set=start, **(dict(began=start[:10]) if says else {}))
                        for day,start,says in (left,right))
                self.a = launch(1, rt=2, speed=125, **a)
                text = self.two_sets(10, **b)
                if holds:
                    self.decision("open", text, "a")
                    continue
                self.decision("a")
                self.two_sets(30, **b)
                self.decision("open", text + ", and no more than 30 % apart", "a")

    def test_one_set_on_one_day_is_no_other_set(self):
        self.two_sets(None)
        self.decision("a")

    def test_wide_and_repairs_do_not_reach_sets_of_one_day(self):
        line = dict(id="day", fact="set of one day", says="same day", percent=10, wide=50)
        self.data["cautions"] = [line]
        self.data["repairs"] = [dict(id="fix", moved=True)]
        self.b.update(set="later that day", before_repair="fix")
        self.good(self.a, self.b)
        self.decision("a")
        line["percent"] = 30
        self.good(self.a, self.b)
        self.decision("open", "same day, and no more than 30 % apart", "a")

    def uncounted(self, left, right, speed=900, **fields):
        """Two numbers of two sets, each with the measures for which its set was left out of the count."""
        a, b = (dict(order_facts=dict(uncounted=out) if out else {}) for out in (left,right))
        self.good(launch(1, rt=2, speed=speed, **a), launch(2, speed=100, **{"set":"elsewhere", **b, **fields}))

    def test_set_left_out_of_the_count(self):
        text = "another set of runs"
        line = dict(id="set", fact="set", says=text, percent=30)
        self.data["cautions"] = [line]
        rate, other = [PROMPT,RATE], [PROMPT]
        for left,right,holds in ((None,None,False), (rate,None,True), (None,rate,True), (rate,rate,True),
                                 (other,None,False), (None,other,False), (other,rate,True)):
            with self.subTest(left=left, right=right):
                self.uncounted(left, right)
                if holds:
                    self.decision("open", text, "a")
                else:
                    self.decision("a")
        self.uncounted(rate, rate, set=self.a["set"])
        self.decision("a")
        # The other percent of the line, for a set from before a repair, was counted from the same sets.
        line["wide"] = 40
        self.uncounted(None, None, before_repair="fix")
        self.decision("a")
        self.uncounted(rate, None, before_repair="fix")
        self.decision("open", text, "a")
        # A percent below the 5 of the place no longer narrows it for the order.
        line["percent"] = 3
        self.uncounted(None, None, speed=104)
        self.decision("a", best="same")
        self.uncounted(rate, None, speed=104)
        self.decision("same")

    def test_other_facts_keep_their_percent_for_a_set_left_out(self):
        self.data["cautions"] = [dict(id=fact, fact=fact, says=fact, percent=30) for fact in ("set of one day","runs")]
        self.uncounted([RATE], [RATE])
        self.decision("a")

    def test_word_without_percent_is_informational(self):
        text = "different setting"
        self.data["asides"] = [dict(id="setting", label=text, measures=["total_ms"])]
        line = dict(id="word", fact="word", says=text, measure=RATE)
        self.data["cautions"] = [line]
        self.b["asides"] = ["setting"]
        self.good(self.a,self.b)
        self.decision("a")
        self.words([dict(text="Runtime 1: " + text, measure=RATE)], rt=2)
        line["percent"] = None
        self.good(self.a,self.b)
        self.decision("open", "Runtime 1: " + text, "a")
        self.a["asides"] = ["setting"]
        self.good(self.a,self.b)
        self.decision("a")


class Overlap(Witness):
    def test_each_endpoint_uses_its_own_step(self):
        self.good(launch(1, rt=2, passes=[sample(9.994), sample(1234.5)]),
                  launch(2, passes=[sample(9.995), sample(31.25)]))
        self.decision("open", "the runs of the two overlap: 9.99 to 1,235 "
                      "against 10.0 to 31.3 t/s", "a")

    def test_fixed_digits_for_starts(self):
        self.data["measures"][0]["digits"] = 2
        self.good(launch(1, rt=2, speed=99.949), launch(2, rt=2, speed=150),
                  launch(3, speed=100))
        self.decision("open", "the starts of the two overlap: 99.95 to 150.00 "
                      "against 100.00 to 100.00 t/s", "a")


if __name__ == "__main__":
    import unittest
    unittest.main()

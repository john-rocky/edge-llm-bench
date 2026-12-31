"""Apply unaccounted call time to every run for reply speed, prompt speed and first-token latency only."""
import sys
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.bounds import two_digits
from next.choose import choose
from next.output import formatted
from next import read_lists
from next.tests.test_choose import D1, FIRST, LISTS, PROMPT, REPLY, TOTAL, estimate, run, sample


class Seconds(unittest.TestCase):
    def setUp(self):
        self.lists = read_lists.read(LISTS)

    def pair(self, *passes, other=100, m=REPLY, clocks=None, its=None, tokens=105, prompt=1050):
        """The pair of reed, with these passes, and ash, which has one value."""
        made = lambda values: [dict(sample(tokens=tokens, **{m: v}), n=i, prompt_tokens=prompt) for i, v in enumerate(values, 1)]
        launches = run("a", passes=made(passes), order_facts={"clocks": clocks or {}}), run("b", "ash", passes=made([other]), order_facts={"clocks": its or {}})
        return next(p for p in choose(launches, self.lists)[1] if p["measure"] == m and p["view"] == "newest")

    def test_a_warmer_start(self):
        """Asked of the one behind alone, by the middle launches, in the view of one day. Where the launches of one side started as far apart as the two did, the middle ones say nothing."""
        self.with_our_cautions()
        self.kind("Android")
        steps, unknown = [[3, 1.2], [6, 1.5]], [[3, None]]
        for lead, mine, its, warmer, order in ((130, [30], [33], steps, "a"), (120, [30], [33], steps, "open"), (120, [30], [32.9], steps, "a"), (120, [30.3], [33.3], steps, "open"), (120, [33], [30], steps, "a"), (130, [30], [36], steps, "open"),
                                               (160, [30], [36], steps, "a"), (120, [30, 30, 33], [30, 33.5, 34], steps, "a"), (120, [30, 30, 31], [33, 33.5, 34], steps, "open"),
                                               (120, None, [36], steps, "a"), (120, [30], None, steps, "a"), (900, [30], [33], unknown, "open"), (120, [30], [32], unknown, "a")):
            entry = lambda: [dict(says="its launches started warmer", one_day=True, warmer=warmer, measures=[REPLY], **{"as": "behind"})]
            launches = [run(i, rt, speed=v, for_order=entry(), order_facts={"start_c": c} if c else {}) for i, rt, v, c in (("a", "reed", lead, mine), ("b", "ash", 100, its))]
            for view, says in (("day", order), ("newest", "a"), ("fastest", "a")):
                p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == view)
                self.assertEqual((p["order"], "started warmer" in p["why"]), (says, says == "open"), (view, lead, mine, its, warmer))
        slow = dict(says="its setting was slow", times=1.3, measures=[REPLY], **{"as": "behind"})       # what keeps the order back is named alone
        for its, named in ([33], True), ([30], False):
            launches = run("a", speed=120, order_facts={"start_c": [30]}), run("b", "ash", speed=100, for_order=[dict(says="its launches started warmer", one_day=True, warmer=steps, measures=[REPLY], **{"as": "behind"}), slow], order_facts={"start_c": its})
            why = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "day")["why"]
            self.assertEqual(("setting was slow" in why, "started warmer" in why), (True, named), why)

    def test_every_run_gets_the_same_seconds(self):
        """The end that speaks against the lead is ahead by more than the width; the slowest run is not, once it has the whole time: 105 / (105 / 110 + 0.1) = 99.57."""
        wide = estimate(130, 120, 140)
        for m, by in ((REPLY, 1), (PROMPT, 10)):
            with self.subTest(m):
                values = [estimate(*(v * by for v in e)) for e in ((110, 110, 110), (130, 120, 140), (130, 120, 140))]
                self.assertEqual(self.pair(*values, other=100 * by, m=m)["order"], "a")
                p = self.pair(*values, other=100 * by, m=m, clocks=dict(outside_s=.1))
                self.assertEqual(p["order"], "open")
                self.assertIn("overlap", p["why"])
        self.assertEqual(self.pair(estimate(112, 112, 112), wide, wide, clocks=dict(outside_s=.1))["order"], "a")       # 101.2: still ahead of 100

    def test_the_sentence_tells_the_value_with_these_seconds(self):
        p = self.pair(estimate(125, 120, 130), other=100, clocks=dict(outside_s=.14))
        self.assertEqual(p["order"], "open")
        self.assertIn("could be worse, at 107.14 (0.14 s of each call stand in none of its times)", p["why"])         # 105 / (105 / 125 + 0.14)

    def test_the_total_and_the_memory_have_none_of_it(self):
        self.lists["measures"][TOTAL].pop("between", None)
        self.assertEqual(self.pair(90, other=100, m=TOTAL, clocks=dict(outside_s=.16), its=dict(fall={TOTAL: 1.3}))["order"], "a")
        self.assertEqual(self.pair(90, other=100, m=FIRST, clocks=dict(outside_s=.16))["order"], "open")

    def test_a_prompt_that_has_them_already(self):
        """With prompt_timed, only the lower prompt speed bound already includes the extra time. Reply speed still needs the correction."""
        clocks = dict(outside_s=.2, prompt_timed=True)
        self.assertEqual(self.pair(1100, other=1000, m=PROMPT, clocks=clocks)["order"], "a")
        self.assertEqual(self.pair(1100, other=1000, m=PROMPT, clocks=dict(outside_s=.2))["order"], "open")
        self.assertEqual(self.pair(110, other=100, clocks=clocks)["order"], "open")

    def with_our_cautions(self):
        """The test's own lists with the cautions of this tree."""
        self.lists["cautions"] = read_lists.read(Path(read_lists.__file__).parent / "lists")["cautions"]

    def kind(self, name):
        for line in self.lists["machines"].values():
            line["kind"] = name

    def test_unlike_rests(self):
        """Only Android uses this caution. Both rests must be known and differ by more than five seconds and more than 10% of the shorter rest."""
        self.with_our_cautions()
        self.kind("Android")
        for rests, order in (((120, 0), "open"), ((0, 120), "open"), ((120, 110), "a"), ((120, 109), "open"), ((5, 0), "a"), ((5.1, 0), "open"), ((120, None), "a"), ((None, None), "a"), ((0, 0), "a")):
            launches = [run(i, rt, speed=v, order_facts={} if rest is None else {"rest": rest}) for i, rt, v, rest in zip("ab", ("reed", "ash"), (110, 100), rests)]
            p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
            self.assertEqual((p["order"], "different rests before the counted replies" in p["why"]), (order, order == "open"), rests)
        self.kind("Linux")
        launches = [run(i, rt, speed=v, order_facts={"rest": rest}) for i, rt, v, rest in (("a", "reed", 110, 120), ("b", "ash", 100, 0))]
        self.assertEqual({p["order"] for p in choose(launches, self.lists)[1] if p["measure"] == REPLY}, {"a"})

    def test_other_cores_of_a_processor(self):
        """The bench gave the two programs other cores: no lead is enough. Where one of them picks its own, nothing is asked."""
        self.with_our_cautions()
        self.kind("Android")
        for mine, its, order in ((["f0"], ["f0"], "a"), (["f0"], ["ff"], "open"), (["f0"], None, "a"), (["f0", "ff"], ["f0"], "open")):
            launches = [run(i, rt, speed=v, order_facts={"cores": c} if c else {}) for i, rt, v, c in (("a", "reed", 900, mine), ("b", "ash", 100, its))]
            p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
            self.assertEqual((p["order"], "not started on the same cores" in p["why"]), (order, order == "open"), (mine, its))

    def test_a_set_that_was_left_out_of_the_count(self):
        """A line for two sets says how far a number moves between them. That was counted without this set, so no lead is enough beside a number of another one."""
        self.with_our_cautions()
        line = dict(id="set", fact="set", says="another set of runs", percent=30)
        self.lists["cautions"] = {"set": line}
        for left, name, day, order in (([], "other", "2026-01-02", "a"), ([REPLY], "other", "2026-01-02", "open"), ([PROMPT], "other", "2026-01-02", "a"), ([REPLY], D1, D1, "a")):
            for side in (0, 1):
                facts = [{}, {}]; facts[side] = {"uncounted": left} if left else {}
                launches = [run("a", speed=900, day=day, set=name, order_facts=facts[0]), run("b", "ash", speed=100, hour=2, order_facts=facts[1])]
                p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
                self.assertEqual((p["order"], p["why"]), (order, "" if order == "a" else "another set of runs"), (left, name, side))

    def test_only_the_line_for_two_sets_loses_its_percent(self):
        """The other lines were counted from something else. And a percent that does not count makes no width smaller."""
        self.with_our_cautions()
        self.lists["cautions"] = {"runs": dict(id="runs", fact="runs", says="other runs", percent=30)}
        ask = lambda speed: next((p["order"], p["why"]) for p in choose([run("a", speed=speed, order_facts={"uncounted": [REPLY]}), run("b", "ash", speed=100, set="other", day="2026-01-02", hour=2)], self.lists)[1]
                                 if p["measure"] == REPLY and p["view"] == "newest")
        self.assertEqual(ask(900), ("a", ""))
        self.lists["cautions"] = {"set": dict(id="set", fact="set", says="another set of runs", percent=1)}
        near = 100 + min(w["percent"] for w in self.lists["widths"].values() if w.get("percent")) / 2
        self.assertEqual(ask(near)[0], "same")

    def test_what_the_fastest_run_could_have_been(self):
        """The leader's slowest run must beat the rival's adjusted fastest run. Apply the adjustment only to the rival."""
        self.with_our_cautions()
        said = "other programs ran beside it"
        spread = lambda *values: [dict(sample(speed=v), n=i) for i, v in enumerate(values, 1)]
        for top, side, order in ((None, "b", "a"), (1.05, "b", "a"), (1.1, "b", "open"), (1.1, "a", "a")):
            launches = [run("a", passes=spread(118, 121, 125)), run("b", "ash", passes=spread(95, 100, 108))]
            if top:
                next(x for x in launches if x["id"] == side)["for_order"] = [{"says": said, "fastest": top, "measures": [REPLY], **({"as": "behind"} if side == "b" else {})}]
            p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
            self.assertEqual((p["order"], said in p["why"]), (order, order == "open"), (top, side))

    def test_the_fastest_run_of_a_time_and_the_larger_of_two(self):
        self.with_our_cautions()
        spread = lambda *values: [dict(sample(tokens=105, **{FIRST: v}), n=i, prompt_tokens=1050) for i, v in enumerate(values, 1)]
        for tops, order in (((), "a"), ((1.05,), "a"), ((1.1,), "open"), ((1.1, 1.05), "open"), ((1.05, 1.05), "a")):
            launches = [run("a", passes=spread(80, 82, 85)), run("b", "ash", passes=spread(92, 100, 105), for_order=[dict(says=f"line {i}", fastest=t, measures=[FIRST], **{"as": "behind"}) for i, t in enumerate(tops)])]
            p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == FIRST and p["view"] == "newest")
            self.assertEqual(p["order"], order, tops)

    def test_the_launches_beside_which_others_ran_count_once(self):
        """Two sentences of one number say how good it is without the same launches."""
        self.with_our_cautions()
        entries = [dict(says=f"line {i}", unless=1.04, measures=[REPLY], **{"as": "behind"}) for i in (1, 2)]
        for speed, order in ((111, "a"), (108, "open")):
            p = next(p for p in choose([run("a", speed=speed), run("b", "ash", speed=100, for_order=entries)], self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
            self.assertEqual(p["order"], order, speed)

    def test_two_sets_of_one_day(self):
        """A same-day caution can prevent ranking even when the lead clears the threshold for different sets."""
        self.with_our_cautions()
        lines = [dict(id="set", fact="set", says="another set of runs", percent=30), dict(id="set of one day", fact="set of one day", says="another set of runs of the same day", percent=None)]
        self.lists["cautions"] = {line["id"]: line for line in lines}
        next_day, both = "2026-01-02", dict(began="2026-01-02")
        for day, name, speed, more, order in ((next_day, "other", 140, {}, "a"), (next_day, "other", 120, {}, "open"), (D1, "other", 140, {}, "open"), (D1, D1, 140, {}, "a"),
                                              (next_day, "other", 140, both, "open")):       # the last: an evening whose written date is one and whose measuring days are two
            launches = [run("a", speed=speed, day=day, set=name, **more), run("b", "ash", speed=100, hour=2, **more)]
            p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
            self.assertEqual((p["order"], "runs of the same day" in p["why"]), (order, order == "open" and (day == D1 or bool(more))), (day, name, speed, more))

    def test_the_sentences_stand_as_the_list_has_them(self):
        """Insert warnings specific to a result at their assigned position in the cautions list."""
        self.with_our_cautions()
        self.kind("Android")
        entry = dict(says="two clocks disagree", measures=[REPLY])
        launches = [run("a", speed=110, order_facts={"rest": 120}, for_order=[entry]), run("b", "ash", speed=100, order_facts={"rest": 0})]
        p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == REPLY and p["view"] == "newest")
        said = [w for w in p["why"].split("; ") if "clocks" in w or "rests" in w]
        self.assertEqual([w.split(": ")[-1] for w in said], ["two clocks disagree", "different rests before the counted replies"])

    def test_a_tag_longer_than_the_time_before_the_first_text(self):
        """Then nothing is left of that time, and the text came as good as at once: ahead in every case."""
        self.with_our_cautions()
        text = lambda ms, **more: dict(first_text=dict(tokens=1050, ms=ms), **more)
        for tag, order in ((None, "open"), (99, "a"), (100, "a"), (5000, "a")):
            launches = [run("a", passes=[dict(sample(tokens=105, **{PROMPT: 1100}), prompt_tokens=1050)], order_facts=text(100, **({"tag_ms": tag} if tag else {}))),
                        run("b", "ash", passes=[dict(sample(tokens=105, **{PROMPT: 1000}), prompt_tokens=1050)], order_facts=text(100))]
            p = next(p for p in choose(launches, self.lists)[1] if p["measure"] == PROMPT and p["view"] == "newest")
            self.assertEqual(p["order"], order, (tag, p["why"]))

    def test_a_drop_that_a_number_has_already(self):
        """The slower one gets what its earlier passes were faster by, less its best pass, which another line gives it already."""
        self.assertEqual(self.pair(110, its=dict(fall={REPLY: 1.2}))["order"], "open")
        self.assertEqual(self.pair(110, its=dict(fall={REPLY: 1.2}, slowed={REPLY: 1.2}))["order"], "a")
        self.assertEqual(self.pair(110, clocks=dict(slowed={REPLY: 1.2}), its=dict(fall={REPLY: 1.2}))["order"], "open")       # that of the faster one is no part of it


class Printed(unittest.TestCase):
    def test_seconds_have_two_digits(self):
        for seconds, text in ((".125", "0.13"), (".12", "0.12"), (".0105", "0.011"), ("1.25", "1.3"), ("12.5", "13"), (".00012", "0.00012"), (".995", "1"), ("0.2", "0.2"), ("125", "130")):
            with self.subTest(seconds): self.assertEqual(two_digits(Fraction(seconds)), text)

    def test_an_exact_value_is_rounded_once(self):
        self.assertEqual(formatted(Fraction(250, 3), dict(digits=36)), "83." + "3" * 36)
        self.assertEqual(formatted(Fraction(5, 4), dict(digits=1)), "1.3")
        self.assertEqual(formatted(Fraction(12494, 10000), dict(digits=1)), "1.2")
        self.assertEqual(formatted(Fraction(1234567891, 1000), dict(digits=2)), "1,234,567.89")
        self.assertEqual([formatted(v, dict(digits=[[100, 0], [0, 2]])) for v in (Fraction(1999, 20), Fraction(201, 2), 0.0, -0.0, Decimal("1.005"))], ["99.95", "101", "0.00", "0.00", "1.01"])


if __name__ == "__main__":
    unittest.main()

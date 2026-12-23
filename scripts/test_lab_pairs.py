"""lab_pairs.verdict: which of two sides is faster on a lab phone, pair by pair.  python3 -m unittest scripts/test_lab_pairs.py"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lab_pairs  # noqa: E402

SAME = (87.8, 71.7)


def job(rows, name="one job"):
    """[(side, round, value, (small, big) cores at the start in %, built the cache)] in the order they ran -> launches."""
    return [{"side": side, "round": n, "at": f"2026-12-23T05:{at:02d}:00Z", "job": name, "built": built, "value": value,
             "starts": dict(zip(("policy0", "policy6"), start))} for at, (side, n, value, start, built) in enumerate(rows)]


def turns(old, new, first=(0, 1, 0, 1, 0, 1), start=SAME, built=()):
    """Rounds of one old (side 0) and one new (side 1) launch; first: which side begins in each round."""
    rows = []
    for n, (o, w) in enumerate(zip(old, new), 1):
        two = [(0, n, o, start, n in built), (1, n, w, start, n in built)]
        rows += two[::-1] if first[n - 1] else two
    return job(rows)


# The two sessions of 2026-12-23 on lab Galaxy S26 phones: Gemma 4 E2B, LiteRT-LM on the CPU, 1,024 / 256. The new version always
# ran first, round 1 built the cache.
NIGHT_0190 = dict(prompt=((644.86, 663.41, 666.54, 670.34), (441.07, 451.79, 455.45, 454.69)),
                  reply=((39.71, 39.75, 38.48, 37.95), (41.58, 41.54, 41.31, 39.89)))
NIGHT_0202 = dict(prompt=((240.31, 240.42, 242.13, 241.00), (287.53, 290.33, 287.71, 287.19)),
                  reply=((26.48, 26.54, 26.63, 26.15), (28.88, 28.31, 28.88, 29.00)))
STARTS_0202 = {1: (SAME, SAME), 2: (SAME, SAME), 3: ((68.8, 51.4), (75.7, 56.3)), 4: ((61.4, 47.0), (61.4, 47.0))}


class TheFirstNight(unittest.TestCase):
    def night(self, numbers, starts=None):
        rows = []
        for n, (old, new) in enumerate(zip(*numbers), 1):
            s_old, s_new = (starts or {}).get(n, (SAME, SAME))
            rows += [(1, n, new, s_new, n == 1), (0, n, old, s_old, n == 1)]
        return lab_pairs.verdict(job(rows))

    def test_the_prompt_became_slower(self):
        v = self.night(NIGHT_0190["prompt"])
        self.assertEqual((v.faster, v.counted, v.formed, v.left_out), (0, 3, 4, {1: "a launch built the file cache"}))
        self.assertAlmostEqual(v.ratio, 0.681, 3)

    def test_the_side_that_always_ran_first_is_never_called_faster(self):
        v = self.night(NIGHT_0190["reply"])
        self.assertEqual((v.faster, v.decided, v.why), (None, True, "the side that is ahead ran first in every pair, on the cooler phone"))
        self.assertAlmostEqual(v.ratio, 1.051, 3)

    def test_a_pair_with_other_clocks_is_left_out_and_two_pairs_decide_nothing(self):
        for numbers in NIGHT_0202.values():
            v = self.night(numbers, STARTS_0202)
            self.assertEqual((v.faster, v.decided, v.counted, v.formed), (None, False, 2, 4))
            self.assertEqual(v.left_out[3], "the clocks at the start were 6.9 points apart")
            self.assertEqual(v.why, "not decided yet: 2 of 4 pairs of launches count, and it takes 3")


class TheRule(unittest.TestCase):
    def test_sides_change_places_and_the_answer_stays(self):
        old, new = (100, 101, 99, 102), (106, 107, 104.5, 108)
        one, other = lab_pairs.verdict(turns(old, new)), lab_pairs.verdict(turns(new, old))
        self.assertEqual((one.faster, other.faster), (1, 0))
        self.assertAlmostEqual(one.ratio * other.ratio, 1)

    def test_five_percent_and_the_middle_of_an_even_number(self):
        self.assertEqual(lab_pairs.verdict(turns((100,) * 3, (105, 105, 120))).why, "the middle pair of launches is not more than 5 % apart")
        self.assertEqual(lab_pairs.verdict(turns((100,) * 3, (104, 105.1, 120))).faster, 1)
        self.assertAlmostEqual(lab_pairs.verdict(turns((100,) * 4, (101, 104, 108, 120))).ratio, 1.06)

    def test_one_pair_the_other_way_or_level_takes_the_order_away(self):
        for last in (99, 100):
            v = lab_pairs.verdict(turns((100,) * 4, (120, 120, 120, last)))
            self.assertEqual((v.faster, v.decided, v.why), (None, True, "the pairs of launches do not all point the same way"))

    def test_nobody_gets_a_new_partner(self):
        rows = turns((100,) * 4, (120,) * 4)
        v = lab_pairs.verdict([x for x in rows if (x["side"], x["round"]) != (1, 2)])
        self.assertEqual((v.counted, v.left_out), (3, {2: "one of its launches is missing"}))
        self.assertEqual(v.faster, 1)

    def test_the_clocks_of_both_groups_count_and_two_points_are_alike(self):
        for start, alike in (((85.8, 71.7), True), ((85.7, 71.7), False), ((87.8, 69.7), True), ((87.8, 69.6), False)):
            rows = turns((100,) * 3, (120,) * 3)
            rows[0]["starts"] = dict(zip(("policy0", "policy6"), start))
            self.assertEqual(lab_pairs.verdict(rows).decided, alike, start)

    def test_a_start_that_nobody_recorded_or_a_launch_without_a_number(self):
        for key, value, why in (("starts", {}, "the clocks at the start were not recorded"), ("value", None, "a launch gave no number"),
                                ("starts", {"policy0": 87.8}, "the clocks at the start were not recorded")):
            rows = turns((100,) * 4, (120,) * 4)
            rows[3][key] = value
            v = lab_pairs.verdict(rows)
            self.assertEqual((v.counted, v.left_out), (3, {2: why}))

    def test_a_third_program_between_the_two(self):
        rows = turns((100,) * 4, (120,) * 4)
        rows[0]["at"], rows[2]["at"] = rows[2]["at"], rows[0]["at"]      # now A2 B1 A1 B2: neither pair runs one after the other
        self.assertEqual(lab_pairs.verdict(rows).left_out, {2: "its launches did not follow each other"})

    def test_a_time_is_better_when_it_is_smaller_and_takes_ten_milliseconds(self):
        self.assertEqual(lab_pairs.verdict(turns((500,) * 3, (400,) * 3), time=True).faster, 1)
        self.assertEqual(lab_pairs.verdict(turns((50,) * 3, (41,) * 3), time=True).why, "the middle pair of launches is not more than 10 ms apart")

    def test_two_jobs_say_nothing_together(self):
        rows = turns((100,) * 3, (120,) * 3)
        rows[-1]["job"] = "another"
        self.assertEqual(lab_pairs.verdict(rows)[:3], (None, False, None))

    def test_two_launches_of_a_side_in_one_round_are_an_error(self):
        rows = turns((100,) * 3, (120,) * 3)
        rows[2]["round"] = 1
        with self.assertRaises(ValueError):
            lab_pairs.verdict(rows)

    def test_nothing_ran(self):
        self.assertEqual(lab_pairs.verdict([])[:5], (None, False, None, 0, 0))


class ARecord(unittest.TestCase):
    def test_what_is_read_from_it(self):
        record = {"timestamp": "2026-12-23T05:07:21Z", "metrics": {"firstEver": False}, "conditions": {
            "ddp": {"sessionId": "s", "jobId": "j", "runIndex": 1},
            "engineCache": {"xnnpackWeightCache": "built", "gpuCache": "absent"},
            "cpuMaxFreqMHz": {"policy0": {"min": 2745.6, "start": 3187.2, "hw": 3628.8}, "policy6": {"min": 2668.8, "start": 3398.4, "hw": 4742.4}}}}
        got = lab_pairs.launch(record, 1, 441.07)
        self.assertEqual((got["round"], got["job"], got["built"]), (1, ("s", "j"), True))
        self.assertAlmostEqual(got["starts"]["policy0"], 87.83, 2)
        self.assertAlmostEqual(got["starts"]["policy6"], 71.66, 2)
        self.assertFalse(lab_pairs.built_cache({"conditions": {"engineCache": "beside the model, before: none"}}))
        record["conditions"]["engineCache"]["xnnpackWeightCache"] = "loaded"
        self.assertFalse(lab_pairs.built_cache(record))
        del record["conditions"]["cpuMaxFreqMHz"]
        self.assertEqual(lab_pairs.starts(record), {})


if __name__ == "__main__":
    unittest.main()

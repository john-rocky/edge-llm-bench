#!/usr/bin/env python3
"""The first-token check, with known measurements and the records of this repository."""
import contextlib
from decimal import Decimal
import io
import unittest
from unittest.mock import patch

import first_steps
import first_token_check as check
from test_first_steps import run


def timed(**more):
    """A 100 ms prompt and a measured step of 200 ms. The engine's sum is 110 ms."""
    return run(**dict({"prompt_tokens": "100", "prefill_tps": "1000", "ttft_how": "timed", "ttft_ms": "300",
                       "ttft_engine_ms": "110", "model_file": "a.litertlm", "source": "a.json"}, **more))


def hide(*rows):
    return check.trials(rows, first_steps.Calibration(rows))


class HeldOut(unittest.TestCase):
    def test_one_run_cannot_teach_its_own_estimate(self):
        row = timed()
        _, _, got = hide(row)[0]
        self.assertEqual(len(got), 4)
        for result in got.values():
            self.assertEqual(result, check.Trial("engine sum", 300, 110, 100, None))

    def test_each_round_hides_the_named_runs_in_the_lookups_and_table(self):
        want = timed()
        alike = timed(source="b.json", first_step_ms="180", ttft_ms="280")
        same_file = timed(source="c.json", first_step_ms="140", first_step_in_reply_ms="120", ttft_ms="240", engine_version="v0.20.0")
        other_file = timed(source="d.json", first_step_ms="100", first_step_in_reply_ms="90", ttft_ms="200", model_id="b", model_file="b.litertlm")
        other_device = timed(source="e.json", first_step_ms="80", first_step_in_reply_ms="60", ttft_ms="180", device="SM-S942U1", model_id="c")
        _, _, got = hide(want, alike, same_file, other_file, other_device)[0]
        self.assertEqual([(result.stage, result.value) for result in got.values()],
                         [("alike runs", 280), ("same file", 240), ("usual step", 190), ("usual step", 180)])

    def test_an_estimate_from_other_runs_has_no_upper_end(self):
        rows = [timed(), timed(source="b.json", first_step_ms="20", first_step_in_reply_ms="15", ttft_ms="120")]
        _, _, got = hide(*rows)[0]
        self.assertEqual(got["run"], check.Trial("alike runs", 300, 120, 100, None))
        stats = dict(zip(check.SCORES, check.scores([(rows[0], got["run"])], check.starts_of(rows))))
        self.assertEqual((stats["outside_range"], stats["open_upper"], stats["too_short"]), (0, 1, 1))

    def test_a_measurement_above_the_range_counts_without_failing(self):
        """The first run's own clock says that its first step took 20 ms at most."""
        rows = [timed(first_step_max_ms="20"), timed(source="b.json", first_step_ms="20", first_step_in_reply_ms="15", ttft_ms="120")]
        _, _, got = hide(*rows)[0]
        self.assertEqual(got["run"], check.Trial("alike runs", 300, 120, 100, 120))
        stats = dict(zip(check.SCORES, check.scores([(rows[0], got["run"])], check.starts_of(rows))))
        self.assertEqual((stats["outside_range"], stats["above_most"], stats["too_short"]), (1, 1, 1))
        with patch.object(first_steps, "summary", return_value=rows), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.main([]), 0)

    def test_a_lower_end_above_the_measurement_fails(self):
        with patch.object(first_steps, "summary", return_value=[timed(ttft_ms="90")]), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check.main([]), 1)
        self.assertIn("4 of 4 comparisons", out.getvalue())

    def test_starts_and_the_agreement_limits(self):
        good = check.Trial("usual step", 100, 100, 90, 110)
        short = good._replace(value=89)
        high = good._replace(value=111)
        rows = [timed(source=f"run{i % 30}_iter{i // 30 + 1}.json") for i in range(50)]
        starts = check.starts_of(rows)

        def get(results):
            return dict(zip(check.SCORES, check.scores(list(zip(rows, results)), starts)))

        stats = get([short] * 2 + [high] * 3 + [good] * 45)
        self.assertEqual((stats["runs"], stats["starts"], stats["off_over_10_share"]), (50, 30, Decimal("0.1")))
        self.assertTrue(stats["passes"])
        self.assertFalse(get([short] * 3 + [good] * 47)["passes"])
        self.assertFalse(get([high] * 6 + [good] * 44)["passes"])
        self.assertFalse(get([good._replace(value=104)] * 50)["passes"])

    def test_windows_records_of_one_start_can_have_different_ids(self):
        rows = [timed(platform="windows", source="runs.jsonl", timestamp="00:00:00", launch_pass=turn, source_record=str(i))
                for i, turn in enumerate(("1", "2", "3", "1", "2", "3"))]
        starts = check.starts_of(rows)
        self.assertEqual(len(set(starts.values())), 2)
        self.assertEqual(starts[id(rows[0])], starts[id(rows[2])])
        self.assertNotEqual(starts[id(rows[2])], starts[id(rows[3])])


class StoredRecords(unittest.TestCase):
    def test_no_lower_end_exceeds_the_measurement(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check.main([]), 0)
        self.assertRegex(out.getvalue(), r"0 of [1-9][0-9,]* comparisons of [1-9][0-9,]* measured runs[.]")


if __name__ == "__main__":
    unittest.main()

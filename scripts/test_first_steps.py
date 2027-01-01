#!/usr/bin/env python3
"""The first-step table, from timed passes and the stored limits."""
import contextlib
import datetime
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    from frozen_records import checkout
    checkout()

import first_steps
import new_records
import prompt_clock
from test_first_step import TWO


def run(**more):
    """A first pass on a phone's GPU, with both clocks on record."""
    return dict({"device": "SM-S942Q", "platform": "android", "runtime": "litert-lm-gpu", "model_id": "a",
                 "engine_version": "v0.21.0", "task": "native-benchmark-1024x256", "cold_run": "True",
                 "first_step_ms": "200", "first_step_in_reply_ms": "160", "first_step_warm_ms": "30",
                 "decode_tps": "100"}, **more)


def find(lines, processor, before, task):
    return next((line for line in lines if not first_steps.bound_only(line) and (line["processor"], line["pass"], line["task"]) == (processor, before, task)), None)


class FixedDay(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2028, 1, 2, 23, 59, 59, tzinfo=tz)


class FirstSteps(unittest.TestCase):
    def test_the_general_gpu_limit_includes_later_laptop_passes(self):
        later = run(platform="windows", device=first_steps.LAPTOP, cold_run="False", first_step_ms="10.873")
        limit = {"device": "", "processor": "GPU", "pass": "later", "task": ""}
        self.assertTrue(first_steps.source_matches(limit, later))

    def test_a_session_that_does_not_count_keeps_its_reason(self):
        from build_summary import why_rejected
        self.assertIsNone(why_rejected({"admitted": True, "reason": "x"}))
        for said, want in (({"reason": "the anchor  fell"}, "the anchor fell"), ({"reason": None, "verdict": "HELD"}, "HELD"), ({}, "no reason given")):
            self.assertEqual(why_rejected(dict(said, admitted=False)), want)

    def test_first_and_later_passes_read_their_own_step(self):
        rows = [run(), run(cold_run="False", first_step_ms="25", first_step_in_reply_ms="20")]
        lines = first_steps.table(rows)
        first = find(lines, "GPU", "first", "native-benchmark-1024x256")
        later = find(lines, "GPU", "later", "")
        self.assertEqual((first["whole"], first["in_reply"]), ("200", "160"))
        self.assertEqual((later["whole"], later["in_reply"]), ("2.50", "2.00"))

    def test_new_engines_and_other_releases_have_their_own_state(self):
        first = run()
        later = run(cold_run="False", pass_state=prompt_clock.NEW_ENGINE)
        other_release = run(engine_version="v0.22.0", first_step_ms="800")
        self.assertEqual(first_steps.pass_kind(later), "new engine")
        lines = first_steps.table([first, later, other_release])
        self.assertIsNone(find(lines, "GPU", "later", ""))
        self.assertEqual(find(lines, "GPU", "first", first["task"])["whole"], "200")

    def test_one_model_has_one_vote_across_the_phones(self):
        here = [run(first_step_ms=str(ms)) for ms in (200, 220, 240)]
        there = run(device="SM-S942U1", model_id="b", first_step_ms="300")
        unrelated = run(device="another phone", model_id="c", first_step_ms="900")
        rows = [*here, there, unrelated]
        both = find(first_steps.table(rows), "GPU", "first", there["task"])
        one = find(first_steps.table(rows, without=[there]), "GPU", "first", there["task"])
        self.assertEqual((both["whole"], both["whole_lowest"], both["whole_highest"], both["models"]), ("260", "220", "300", "2"))
        self.assertIn("4 timed runs", both["measured on"])
        self.assertEqual((one["whole"], one["models"]), ("220", "1"))
        self.assertIn("3 timed runs", one["measured on"])
        self.assertIsNone(find(first_steps.table(rows, without=[*here, there]), "GPU", "first", there["task"]))

    def test_reply_clock_uses_its_own_rate_and_measured_part(self):
        first = run(runtime="litert-lm-cpu", task=first_steps.LONG, first_step_ms="25", first_step_in_reply_ms="15", decode_tps="200")
        short = run(**{**first, "first_step_in_reply_ms": "1"})
        absent = run(**{**first, "first_step_in_reply_ms": ""})
        line = find(first_steps.table([first, short, absent]), "CPU", "first", "")
        self.assertEqual((line["whole"], line["in_reply"]), ("5.00", "3.00"))
        self.assertEqual(find(first_steps.table([short, absent]), "CPU", "first", "")["in_reply"], "")

    def test_first_pass_uses_one_record_or_log_per_launch(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("here", "there"):
                (root / f"{name}.log").write_text(TWO, encoding="utf-8")
            for name, log in (("first", "here"), ("later", "here"), ("warm", "there"), ("again", "there")):
                record = {"conditions": {"warmupIteration": {"decodeTokensPerSecond": 100}},
                          "provenance": {"rawLog": f"{log}.log"}}
                (root / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")
            first = run(source="results/raw/first.json", first_step_ms="200")
            later = run(source="results/raw/later.json", cold_run="False", first_step_ms="20")
            warm = run(source="results/raw/warm.json", cold_run="False", first_step_ms="20", model_id="b")
            again = dict(warm, source="results/raw/again.json")
            rows = [later, first, warm, again]
            count = first_steps.Calibration(rows, raw=root)
            line = find(count.table(), "GPU", "first", first["task"])
            self.assertEqual((line["whole"], line["models"]), ("215", "2"))
            self.assertIn("1 from the summary and 1 from start-up logs", line["measured on"])
            held = find(count.table(without=[again]), "GPU", "first", first["task"])
            self.assertEqual((held["whole"], held["models"]), ("200", "1"))

    def test_the_record_can_identify_a_launch_with_no_summary_rows(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            records = root / "session" / "app-path-android"
            records.mkdir(parents=True)
            record = {"device": {"systemName": "Android", "modelIdentifier": "SM-S942Q"}, "runtime": "litert-lm-gpu",
                      "engineVersion": "v0.21.0", "task": "native-benchmark-1024x256", "model": {"id": "a"},
                      "metrics": {"coldRun": False}, "provenance": {"rawLog": "console.log"}}
            (records / "litert-lm-gpu_a.json").write_text(json.dumps(record), encoding="utf-8")
            (records / "console.log").write_text(TWO, encoding="utf-8")
            line = prompt_clock.first_steps()[0]
            counted, = first_steps.Calibration([], [line], raw=root).table()
            self.assertEqual((counted["whole"], counted["models"]), ("230", "1"))

    def test_engine_version_comes_from_the_line(self):
        original = prompt_clock.first_steps()[0]
        line = dict(original, **{"measured on": original["measured on"].replace("v0.21.0", "v0.22.0")})
        counted, = first_steps.Calibration([run(), run(engine_version="v0.22.0", first_step_ms="222")], [line]).table()
        self.assertEqual(counted["whole"], "222")
        self.assertIn("v0.22.0", counted["measured on"])

    def test_a_file_that_gives_the_token_with_the_prompt_is_counted_apart(self):
        rows = [run(), run(model_id="b", model_file="b.litertlm", first_step_ms="0.8"),
                run(model_id="b", model_file="b.litertlm", first_step_ms="0.2")]
        line = prompt_clock.first_steps()[0]
        count = first_steps.Calibration(rows, [line])
        (_, new, runs, graphs), = count.recount_with_graphs()
        self.assertEqual((new["whole"], new["models"], runs), ("200", "1", rows[:1]))
        self.assertEqual(graphs, {"b.litertlm": rows[1:]})
        (_, new, runs, graphs), = first_steps.Calibration([*rows, dict(rows[-1], first_step_ms="1.0")], [line]).recount_with_graphs()
        self.assertEqual((len(runs), new["models"], graphs), (4, "2", {}))

    def test_check_reports_changes_over_a_tenth_and_lets_the_counts_grow(self):
        line = prompt_clock.first_steps()[0]
        expected = "238 188 283 235 179 279 16 102"
        known = ("210 188 246 205 179 245 5 33", expected, "The 16 models include those measured on remote devices.")
        replaced = patch.object(first_steps, "DIFFERENCES", {first_steps.kind(line): known})
        replaced.start()
        self.addCleanup(replaced.stop)
        *sizes, models, runs = expected.split()
        recounted = dict(line, **dict(zip(first_steps.SIZES, sizes)), models=models, **{"measured on": f"{runs} timed runs"})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(first_steps.check_line(line, recounted, True))
            self.assertFalse(first_steps.check_line(line, dict(recounted, whole="261"), True))
            self.assertTrue(first_steps.check_line(line, dict(recounted, whole="262"), True))
            self.assertFalse(first_steps.check_line(line, dict(recounted, whole="210"), True))       # back at the stored value
            self.assertFalse(first_steps.check_line(line, dict(recounted, whole_lowest="170"), True))
            self.assertTrue(first_steps.check_line(line, dict(recounted, whole_lowest="169"), True))
            self.assertFalse(first_steps.check_line(line, dict(recounted, models="99", **{"measured on": "9999 timed runs"}), True))
            self.assertTrue(first_steps.check_line(line, dict(recounted, **{"measured on": f"{int(runs) * 8 // 10} timed runs"}), True))
        self.assertIn("whole: 210 -> 262 (expected 238)", out.getvalue())
        self.assertIn("whole_lowest: 188 -> 170\n", out.getvalue())
        self.assertIn("whole_lowest: 188 -> 169 (expected 188)", out.getvalue())

    @patch.object(datetime, "datetime", FixedDay)
    def test_a_value_that_new_runs_move_is_named_some_days_before_it_fails(self):
        def day(ago):
            return f"{datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(ago)}T00:00:00Z"

        first = run(timestamp=day(20))
        line, = first_steps.Calibration([first], [prompt_clock.first_steps()[0]]).table()
        for ago, more, code in ((1, {}, 0), (new_records.DAYS + 1, {}, 1), (1, {"measured on": line["measured on"].replace("1 timed", "9 timed", 1)}, 1)):
            rows = [first, *(run(timestamp=day(ago), first_step_ms="300", first_step_in_reply_ms="240") for _ in range(2))]
            with self.subTest(ago=ago, more=more), patch.object(first_steps, "summary", lambda numbers=None: rows), patch.object(first_steps, "RAW", "no folder"), \
                    patch.object(first_steps, "DIFFERENCES", {}), patch.object(prompt_clock, "first_steps", lambda: [dict(line, **more)]), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(first_steps.main(["--check"]), code)
            self.assertIn("whole: 200 -> 300 (expected 200)", out.getvalue())
            self.assertEqual("needs a person" in out.getvalue(), not code)
        # the whole step was away for a week and is back, the part in the reply is away since yesterday
        rows = [first, *(run(timestamp=day(8), first_step_ms="300") for _ in range(2)), *(run(timestamp=day(1), first_step_in_reply_ms="230") for _ in range(4))]
        self.assertEqual(first_steps.Calibration(rows, [line]).moved_since(line), day(1)[:10])

    def test_dates_of_contributing_runs(self):
        today = datetime.date(2026, 12, 28)
        line, = first_steps.Calibration([run()], [prompt_clock.first_steps()[0]]).table()

        class Python39(datetime.datetime):
            @classmethod
            def fromisoformat(cls, value):
                if ".1+" in value or ".1Z" in value:
                    raise ValueError
                return super().fromisoformat(value)

        for stamp, day in ((123, None), ("2026-12-28T00:00:00+00:99", None), ("2026-12-28", None),
                           ("2026-12-28T10:00:00", None), ("2026-12-28T10:00:00.1Z", "2026-12-28"),
                           ("2026-12-28T00:00:00.123456789+00:59", "2026-12-27")):
            count = first_steps.Calibration([run(timestamp=stamp, first_step_ms="300")], [line])
            with self.subTest(stamp=stamp), patch.object(first_steps, "DIFFERENCES", {}), patch.object(datetime, "datetime", Python39):
                self.assertEqual(count.moved_since(line, today), day)

    @patch.object(datetime, "datetime", FixedDay)
    def test_lost_measurement_and_falling_count(self):
        today = datetime.datetime.now(datetime.timezone.utc).date()
        for whole, missing in (("200", True), ("300", True), ("300", False)):
            stored = [run()] if missing else [run(), run(model_id="b")]
            line, = first_steps.Calibration(stored, [prompt_clock.first_steps()[0]]).table()
            day = str(today) if missing else "2026-12-09"
            rows = [run(timestamp=day + "T10:00:00Z", first_step_ms=whole, first_step_in_reply_ms="" if missing else "160")]
            with self.subTest(whole=whole, missing=missing), patch.object(first_steps, "summary", return_value=rows), \
                    patch.object(first_steps, "RAW", "absent"), patch.object(first_steps, "DIFFERENCES", {}), \
                    patch.object(prompt_clock, "first_steps", return_value=[line]), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(first_steps.main(["--check"]), 1)
                if missing:
                    self.assertIn("runs no longer give in_reply", out.getvalue())
                    self.assertNotIn("since ", out.getvalue())
                    self.assertNotIn("needs a person", out.getvalue())
                else:
                    self.assertIn("since 2026-12-09", out.getvalue())
                    self.assertIn("write the reason", out.getvalue())

    @patch.object(datetime, "datetime", FixedDay)
    def test_days_of_changed_measurements(self):
        today = datetime.datetime.now(datetime.timezone.utc).date()
        then = today - datetime.timedelta(days=new_records.DAYS)
        line, = first_steps.Calibration([run()], [prompt_clock.first_steps()[0]]).table()
        old = run(timestamp="2026-01-02T00:00:00Z", first_step_in_reply_ms="")
        new = run(timestamp=f"{then - datetime.timedelta(days=1)}T23:59:00-08:00", first_step_in_reply_ms="230")
        with patch.object(first_steps, "DIFFERENCES", {}):
            for rows in ([new], [old, dict(new, timestamp=f"{then}T00:00:00Z")]):
                with self.subTest(rows=rows):
                    self.assertEqual(first_steps.Calibration(rows, [line]).moved_since(line), str(then))

    @patch.object(datetime, "datetime", FixedDay)
    def test_check_names_bad_dates_and_overdue_lines(self):
        today = datetime.datetime.now(datetime.timezone.utc).date()
        old = f"{today - datetime.timedelta(days=10)}T00:00:00Z"
        lines = first_steps.Calibration([run(), run(task=first_steps.LONG)], prompt_clock.first_steps()[:2]).table()
        for stamp in ("", "wrong", f"{today + datetime.timedelta(days=1)}T00:00:00Z", old):
            rows = [run(timestamp=f"{today}T00:00:00Z", task=line["task"]) for line in lines]
            rows += [run(source=f"bad-{i}.json", timestamp=stamp, task=line["task"], first_step_ms="300")
                     for line in lines for i in range(2)]
            with self.subTest(stamp=stamp), patch.object(first_steps, "summary", return_value=rows), patch.object(first_steps, "RAW", "absent"), \
                    patch.object(first_steps, "DIFFERENCES", {}), patch.object(prompt_clock, "first_steps", return_value=lines), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
                self.assertEqual(first_steps.main(["--check"]), 1)
                if stamp == old:
                    for line in lines:
                        self.assertIn(f"{first_steps.kind_text(line)}: since {old[:10]}", out.getvalue())
                else:
                    self.assertIn("bad-0.json", out.getvalue())

    def test_check_reports_damaged_numbers_in_the_table(self):
        lines = Path(first_steps.TABLE).read_text().splitlines()
        for number, bad in ((2, "oops"), (11, "NaN")):
            damaged = lines.copy()
            fields = damaged[number - 1].split("\t")
            fields[5] = bad
            damaged[number - 1] = "\t".join(fields)
            with self.subTest(number=number), TemporaryDirectory() as folder:
                path = Path(folder, "first-steps.tsv")
                path.write_text("# comment\n" + "\n".join(damaged))
                with patch.object(first_steps, "TABLE", path), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
                    self.assertEqual(first_steps.main(["--check"]), 1)
                self.assertIn(f"first-steps.tsv line {number + 1}", out.getvalue())
                self.assertIn("whole", out.getvalue())

    def test_the_table_names_the_limits(self):
        rows = first_steps.summary(Path(first_steps.ROOT, "first-pass.csv"))
        lines = first_steps.table(rows)
        stored = [line for line in prompt_clock.first_steps() if first_steps.bound_only(line)]
        self.assertEqual(len(stored), 5)
        self.assertEqual([line for line in lines if first_steps.bound_only(line)], stored)
        native = find(lines, "GPU", "first", "native-benchmark-1024x256")
        self.assertEqual((native["whole"], native["in_reply"]), ("235", "228"))
        # Check the measured line alongside all the hand-entered bounds, with
        # and without the raw folder. The public recount runs in records_fit.
        with patch.object(first_steps, "summary", return_value=rows), patch.object(first_steps, "DIFFERENCES", {}), \
                patch.object(prompt_clock, "first_steps", return_value=[dict(native, whole="236"), *stored]):
            self.check_limits(stored)

    def check_limits(self, stored):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(first_steps.main(["--check"]), 0)
        for line in stored:
            self.assertIn(f"{first_steps.kind_text(line)}. Entered by hand", out.getvalue())
            self.assertIn("results/raw/", line["measured on"])
        with TemporaryDirectory() as folder, patch.object(first_steps, "RAW", Path(folder) / "raw"):
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(first_steps.main(["--check"]), 0)
            self.assertRegex(out.getvalue(), r"\d timed runs \(summary only\)")
            self.assertEqual(len(err.getvalue().splitlines()), 1)
            self.assertIn("No results/raw folder.", err.getvalue())


if __name__ == "__main__":
    unittest.main()

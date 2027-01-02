#!/usr/bin/env python3
"""Run the retry decision with made-up replies from the GitHub jobs API."""
import contextlib
import datetime
import io
import json
import os
import re
import tempfile
import threading
import time
from unittest.mock import patch

from pathlib import Path
import subprocess
import sys
import unittest

import ask_again

SCRIPT = Path(__file__).with_name("ask_again.py")
GREEN = {"id": 1, "status": "completed", "name": "checks", "conclusion": "success", "runner_name": "ubuntu", "steps": [{"name": "Set up job", "status": "completed", "conclusion": "success"}]}
SKIPPED = {"name": "unused", "conclusion": "skipped", "steps": []}
NO_MAC = {"name": "tests that need macOS", "conclusion": "cancelled", "steps": [], "runner_name": None, "runner_id": 0}


@patch.dict(os.environ, GITHUB_STEP_SUMMARY="")  # never publish the made-up failures in CI
class AskAgain(unittest.TestCase):
    def check(self, expected, jobs, attempt=1, total=None):
        jobs = [dict({"id": i, "status": "completed"}, **job) for i, job in enumerate(jobs, 2)]
        jobs = [dict(job, steps=[dict({"status": "completed"}, **s) for s in job["steps"]])
                if "steps" in job else job for job in jobs]
        answer = {"total_count": len(jobs) if total is None else total, "jobs": jobs}
        run = subprocess.run([sys.executable, "-B", str(SCRIPT), str(attempt)], input=json.dumps(answer),
                             text=True, capture_output=True)
        self.assertEqual(run.returncode, expected, run.stderr or run.stdout)
        self.assertRegex(run.stdout, r"^[^\n]+\.\n$")

    def test_no_mac(self):
        self.check(0, [GREEN, NO_MAC, SKIPPED])
        self.check(0, [NO_MAC, dict(NO_MAC, name="another job", runner_name="")], attempt=2)
        self.check(0, [NO_MAC], attempt=5)
        self.check(3, [NO_MAC], attempt=6)

    def test_a_failed_job_needs_a_name(self):
        self.check(3, [NO_MAC, {"conclusion": "failure", "steps": [{"name": "x", "conclusion": "failure"}]}])

    def test_failed_jobs_once(self):
        failed = dict(GREEN, id=22, name="linux", conclusion="failure", steps=[{"name": "a", "conclusion": "failure"}])
        self.check(0, [GREEN, failed, SKIPPED])
        self.check(0, [failed, NO_MAC])
        for steps in ([], [{"name": "a", "conclusion": "success"}], [{"conclusion": "failure"}],
                      [{"name": " ", "conclusion": "failure"}], [{"name": "a", "conclusion": "timed_out"}]):
            self.check(3, [failed, dict(failed, id=23, name="another", steps=steps)])
        timed_out = {"name": "another step", "conclusion": "timed_out"}
        self.check(3, [dict(failed, steps=failed["steps"] + [timed_out])])
        self.check(3, [dict(failed, status="in_progress")])
        self.check(3, [dict(failed, id=1), dict(GREEN, id=1)])
        self.check(3, [failed, NO_MAC], attempt=2)
        self.check(3, [failed], attempt=3)
        self.check(3, [failed, dict(NO_MAC, runner_id=9)])
        self.check(3, [failed, dict(failed, id=23, conclusion="timed_out")])
        self.check(3, [failed], total=2)
        with patch.dict(os.environ, ONLY_NO_RUNNER="true"):     # a build of programs: its next scheduled run tries again
            self.check(3, [GREEN, failed])
            self.check(3, [failed, NO_MAC])
            self.check(0, [GREEN, NO_MAC, SKIPPED], attempt=5)

    def test_summary(self):
        jobs = [GREEN, dict(GREEN, id=2, name="one", conclusion="failure", steps=[
            {"name": name, "conclusion": "failure"} for name in ("<bad>", "also failed")]),
            dict(GREEN, id=3, name="two", conclusion="failure", steps=[])]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "summary")
            with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(path)):
                self.check(3, jobs)
                self.check(3, jobs, attempt=2)
            said = path.read_text()
        self.assertIn("one (failure) — &lt;bad&gt;, also failed", said)
        self.assertIn("two (failure) — no failed step reported", said)
        self.assertIn("Incomplete evidence", said)
        self.assertIn("gh auth login", said)
        self.assertIn("python3 scripts/ask_again.py --since", said)
        self.assertNotIn("Set up job", said)
        self.assertEqual(said.count("First attempt"), 1)

    def test_read_every_page_and_check_the_attempt_just_before_retry(self):
        failed = dict(GREEN, id=101, conclusion="failure", steps=[{"name": "widths", "status": "completed", "conclusion": "failure"}])
        first = {"total_count": 101, "jobs": [dict(GREEN, id=i) for i in range(1, 101)]}
        last = {"total_count": 101, "jobs": [failed]}
        current = {"id": 17, "run_attempt": 1, "status": "completed", "conclusion": "failure"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "summary")
            def run(*replies, event="failure"):
                path.write_text("")
                with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(path), GITHUB_REPOSITORY="org/repo", RUN_CONCLUSION=event), \
                        patch.object(ask_again.subprocess, "check_output", side_effect=replies) as get, \
                        patch.object(ask_again.subprocess, "run") as post, contextlib.redirect_stdout(io.StringIO()):
                    code = ask_again.retry("1", "17")
                    self.assertEqual(post.called, code == 0)
                    if post.called:
                        self.assertEqual(post.call_args.args[0][-2:], ["POST", "repos/org/repo/actions/runs/17/rerun-failed-jobs"])
                return code, path.read_text(), [call.args[0][-1] for call in get.call_args_list]
            for state in (current, dict(current, status="in_progress"), dict(current, run_attempt=2), dict(current, id=18), dict(current, id="17"),
                          *(dict(current, conclusion=c) for c in ("timed_out", "success", None, "cancelled")), {}):
                code, text, paths = run(*map(json.dumps, (first, last, state)))
                self.assertEqual(code, 0 if state == current else 3)
                self.assertIn("widths", text)
                self.assertIn("&page=2", paths[1])
                self.assertTrue(paths[-1].endswith("/runs/17"))
            self.assertEqual(run(*map(json.dumps, (first, last, current)), event="cancelled")[0], 3)
            for wrong in (dict(failed, run_id=18), dict(failed, run_id="17"), dict(failed, run_attempt="1")):
                self.assertEqual(run(*map(json.dumps, (first, dict(last, jobs=[wrong]), current)))[0], 3)
            unassigned = dict(NO_MAC, id=101, status="completed")
            for event in ("failure", "cancelled"):
                replies = (first, dict(last, jobs=[unassigned]), dict(current, conclusion=event))
                self.assertEqual(run(*map(json.dumps, replies), event=event)[0], 0)
            # What a later push checks as well is not asked for again. A failure still is: it may have been chance.
            stopped = dict(last, jobs=[unassigned])
            records, counts, program = "Add weekly measurements", "Record counts of right answers", "Mend a program"
            for event, mine, others, expected in (
                    ("cancelled", records, [(18, counts)], 3), ("cancelled", counts, [(18, program)], 3), ("cancelled", program, [(18, program)], 3),
                    ("cancelled", program, [(19, records), (18, program), (17, program)], 3),
                    ("cancelled", program, [(19, records), (18, counts)], 0),       # the run of records may leave out the tests that need a Mac
                    ("cancelled", program, [(17, program), (16, program)], 0), ("cancelled", records, [(17, records), (16, records)], 0),
                    ("cancelled", program, [], 0), ("failure", records, [(18, records)], 0), ("failure", program, [(18, program)], 0)):
                with self.subTest(event=event, mine=mine, others=others):
                    of_run = dict(current, conclusion=event, workflow_id=5, head_commit=dict(message=mine))
                    listed = dict(workflow_runs=[dict(id=n, head_commit=dict(message=message)) for n, message in others])
                    code, text, paths = run(*map(json.dumps, (first, stopped, of_run, listed)), event=event)
                    self.assertEqual(code, expected)
                    self.assertEqual("The run of a later push checks the same" in text, expected == 3)
                    self.assertEqual(paths[-1].endswith("/actions/workflows/5/runs?branch=main&event=push&per_page=100"), event == "cancelled")
            of_run = dict(current, conclusion="cancelled", workflow_id=5, head_commit=dict(message=records))
            for unread in (OSError(), subprocess.CalledProcessError(1, "gh"), subprocess.TimeoutExpired("gh", 30), "not json", "null", "[]", "{}",
                           '{"workflow_runs": null}', '{"workflow_runs": [null]}', '{"workflow_runs": [{}]}', '{"workflow_runs": [{"id": "18"}]}'):
                with self.subTest(runs=unread):
                    self.assertEqual(run(*map(json.dumps, (first, stopped, of_run)), unread, event="cancelled")[0], 0)
            for bad in ("not json", OSError(), json.dumps(dict(last, total_count=100)), json.dumps(dict(last, jobs=[]))):
                code, text, _ = run(json.dumps(dict(first, jobs=[failed] + [GREEN] * 99)), bad)
                self.assertEqual(code, 3)
                self.assertIn("Incomplete evidence", text)
                self.assertIn("widths", text)
            self.assertIn("Incomplete evidence", run("not json")[1])

    def test_contradictory_jobs_never_request_a_retry(self):
        failed = dict(GREEN, id=2, conclusion="failure", steps=[dict(GREEN["steps"][0], conclusion="failure")])
        missing = dict(failed)
        del missing["id"]
        for extra in (missing, dict(GREEN, status=None), dict(GREEN, run_attempt=2),
                      dict(GREEN, steps=[dict(GREEN["steps"][0], status="in_progress")]),
                      dict(GREEN, steps=failed["steps"]), dict(GREEN, steps=[{"conclusion": "success"}])):
            with self.subTest(extra=extra):
                self.assertEqual(ask_again.decide("1", dict(total_count=2, jobs=[failed, extra]))[0], 3)
        workflow = (SCRIPT.parents[1] / ".github/workflows/ask-again-for-a-mac.yml").read_text()
        self.assertRegex(workflow, r"concurrency:\s+group: .*github.event.workflow_run.id")
        pipeline = (SCRIPT.parents[1] / ".github/workflows/data-pipeline.yml").read_text(encoding="utf-8")
        self.assertEqual(2, pipeline.split("\njobs:")[0].count(f"contains(fromJSON('{json.dumps(ask_again.RECORDS)}'), github.event.head_commit.message)"))
        # Every workflow on main that asks for a Mac by the clock is watched, by the name that it has.
        macs = [p.read_text(encoding="utf-8") for p in sorted((SCRIPT.parents[1] / ".github/workflows").glob("*.yml"))]
        named = [t.split("name: ", 1)[1].splitlines()[0] for t in macs if "runs-on: xcode" in t and "  schedule:" in t]
        self.assertIn("ExecuTorch programs", named)
        self.assertEqual([], [n for n in named if f'"{n}"' not in workflow])

    def test_every_page_has_a_total_and_jobs_have_distinct_ids(self):
        for key, pages in (("workflow_runs", [{"workflow_runs": []}]), ("jobs", [{"jobs": [GREEN]}]),
                           ("jobs", [dict(total_count=2, jobs=[GREEN])] * 2),
                           ("jobs", [dict(total_count=1, jobs=[{}])])):
            with self.subTest(pages=pages), patch.object(ask_again.subprocess, "check_output", return_value=json.dumps(pages)):
                with self.assertRaises(ValueError):
                    list(ask_again.api("path", key))

    def test_overlapping_run_pages_before_filtering(self):
        day = datetime.date(2026, 12, 25)
        runs = [dict(id=i, run_attempt=1, conclusion="success", created_at="2026-12-25T02:00:00Z") for i in range(101, 1, -1)]
        failed = dict(runs[0], id=1, conclusion="failure")
        jobs = [dict(total_count=1, jobs=[dict(GREEN, name="linux", conclusion="failure",
                                               steps=[dict(name="widths", conclusion="failure")])])]
        for last in (runs[-1], failed, dict(runs[-1], conclusion="failure")):
            pages = [dict(total_count=101, workflow_runs=part) for part in (runs, [last])]
            with patch.object(ask_again, "test_paths", return_value={}), contextlib.redirect_stdout(io.StringIO()) as out, \
                    patch.object(ask_again.subprocess, "check_output", side_effect=[json.dumps(pages), json.dumps(jobs)]):
                ask_again.report(day, today=day)
            said = out.getvalue()
            self.assertEqual("incomplete" in said.lower(), last != failed, said)
            self.assertEqual("linux — widths — 1 run" in said, last["conclusion"] == "failure", said)
            self.assertNotIn("No named failures to count", said)

    def test_missing_retry_keeps_first_failure(self):
        day = datetime.date(2026, 12, 25)
        runs = [dict(id=i, run_attempt=2, conclusion="success", created_at="2026-12-25T02:00:00Z") for i in (1, 2, 3)]
        def jobs(path, key):
            if path.startswith("runs/3/attempts/2/"):
                raise OSError("503")
            result = "failure" if "/attempts/1/" in path else "success"
            return [dict(GREEN, conclusion=result, steps=[dict(name="widths", conclusion=result)])]
        with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=runs), \
                patch.object(ask_again, "api", jobs), contextlib.redirect_stdout(io.StringIO()) as out:
            ask_again.report(day)
        said = out.getvalue()
        self.assertIn("checks — widths — 3 runs, 2 passed on second try, 1 with no second result", said)
        self.assertIn("failed in at least three runs in seven days", said)
        self.assertRegex(said, "Run 3.*attempt 2.*not looked at.*503")

    def test_every_failure_counts_even_when_one_request_fails(self):
        start = datetime.datetime(2026, 12, 24, tzinfo=datetime.timezone.utc)
        runs = [dict(id=i, run_attempt=1, conclusion="failure", created_at="2026-12-25T02:00:00Z") for i in range(13)]
        runs.extend([dict(runs[0], id=15, run_attempt=3, conclusion="success"), runs[0]])
        active = peak = 0
        lock = threading.Lock()
        def jobs(path, key):
            nonlocal active, peak
            _, run, _, attempt, _ = path.split("/")
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(.01)
            with lock:
                active -= 1
            if run == "12":
                raise OSError("away")
            names = ["widths"] if attempt == "1" else ["widths", "other"] if attempt == "2" else ["later"]
            return [dict(GREEN, conclusion="failure", steps=[dict(name=n, conclusion="failure") for n in names])]
        for cutoff in (start, None):
            with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=runs), \
                    patch.object(ask_again, "api", jobs), contextlib.redirect_stdout(io.StringIO()) as out:
                ask_again.report(start.date(), cutoff)
            said = out.getvalue()
            self.assertIn("widths — 13 runs", said)
            self.assertIn("other — 1 run", said)
            self.assertIn("later — 1 run", said)
            self.assertRegex(said, r"Run 12.*not looked at")
            self.assertIn("failed in at least three runs in seven days: mend it", said)
            self.assertTrue(1 < peak <= 8)

    def test_unfinished_and_stopped_runs_are_visible(self):
        start = datetime.datetime(2026, 12, 24, tzinfo=datetime.timezone.utc)
        runs = [dict(id=i, run_attempt=1, conclusion=c, status="completed" if c else "in_progress",
                     created_at="2026-12-25T02:00:00Z") for i, c in enumerate(("timed_out", "cancelled", None, "failure"))]
        job = dict(GREEN, status="in_progress", conclusion=None, steps=[dict(name="step", conclusion=None)])
        with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=runs), \
                patch.object(ask_again, "api", return_value=[job]), contextlib.redirect_stdout(io.StringIO()) as out:
            ask_again.report(start.date(), start)
        for i, state in enumerate(("timed_out", "cancelled", "unfinished", "unfinished")):
            self.assertRegex(out.getvalue(), f"Run {i}.*{state}")

    def test_cancellation_after_start_is_not_a_missing_runner(self):
        run = dict(id=14, run_attempt=1, conclusion="cancelled", created_at="2026-12-25T02:00:00Z")
        with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=[run]), \
                patch.object(ask_again, "api", return_value=[dict(GREEN, conclusion="cancelled")]), contextlib.redirect_stdout(io.StringIO()) as out:
            ask_again.report(datetime.date(2026, 12, 24))
        self.assertIn("cancelled", out.getvalue())
        self.assertNotIn("no runner", out.getvalue())

    def test_a_run_that_gave_way_to_a_later_one(self):
        """A run of records that waited has no job at all. It is nothing to look at, and a run that failed without a job still is."""
        for conclusion, clean in (("cancelled", True), ("failure", False)):
            run = dict(id=14, run_attempt=1, conclusion=conclusion, created_at="2027-01-02T02:00:00Z")
            with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=[run]), \
                    patch.object(ask_again, "api", return_value=[]), contextlib.redirect_stdout(io.StringIO()) as out:
                ask_again.report(datetime.date(2027, 1, 2))
            self.assertEqual("No named failures to count." in out.getvalue(), clean, out.getvalue())
            self.assertEqual("run 14 → not needed" in out.getvalue(), clean, out.getvalue())

    def test_which_push_stops_which(self):
        """The two lines of the workflow, read as GitHub reads them."""
        head = (SCRIPT.parents[1] / ".github/workflows/data-pipeline.yml").read_text(encoding="utf-8").split("\njobs:")[0]
        rules = re.search(r"\n  group: >-\s+data-pipeline-\$\{\{(.*?)\}\}\n  cancel-in-progress: \$\{\{(.*?)\}\}\n", head, re.S).groups()
        def said(rule, kind, attempt, message):
            rule = re.sub(r"contains\(fromJSON\('(.*?)'\), (\S+?)\)", r"(\2 in \1)", " ".join(rule.split())).replace("!(", "not (").replace("&&", "and").replace("||", "or")
            for name, value in {"event.head_commit.message": message, "event_name": kind, "run_attempt": attempt, "run_id": 7}.items():
                rule = rule.replace("github." + name, repr(value))
            return eval(rule, {"__builtins__": {}})
        for push, group, stops in ((("push", 1, "Mend a program"), "programs", True), *((("push", 1, title), "records", False) for title in ask_again.RECORDS)):
            with self.subTest(push=push):
                self.assertEqual((group, stops), tuple(said(rule, *push) for rule in rules))
        for alone in (("push", 2, "Mend a program"), ("push", 2, ask_again.RECORDS[0]), ("pull_request", 1, None), ("workflow_dispatch", 1, None)):
            with self.subTest(alone=alone): self.assertEqual(7, said(rules[0], *alone))

    def test_a_run_that_was_stopped_for_a_later_one(self):
        """It is nothing to look at, unless a test had failed, or only the Mac never came."""
        waits = dict(NO_MAC, status="completed", conclusion="cancelled", run_attempt=1)
        began = dict(GREEN, id=51, conclusion="cancelled", steps=[dict(name="step", conclusion="cancelled")])
        red = dict(GREEN, id=52, name="tests", conclusion="failure", steps=[dict(name="widths", conclusion="failure")])
        other = dict(waits, id=53, name="another job")
        cut = dict(red, conclusion="cancelled", steps=[*red["steps"], dict(name="next", conclusion="cancelled")])       # red, and not at its end when it was stopped
        for jobs, mine, later, clean in (([waits, other], "Mend", "Mend", True), ([waits, began, GREEN], "Mend", "Mend", True),
                                         ([waits, other], "Mend", "Add weekly measurements", False), ([waits, other], "Add weekly measurements", "Mend", True),
                                         ([waits, other], "Mend", None, False), ([waits, GREEN], "Mend", "Mend", False), ([waits, other, red], "Mend", "Mend", False),
                                         ([waits, other, cut], "Mend", "Mend", False), ([began, GREEN], "Mend", "Mend", True)):
            run = dict(id=14, run_attempt=1, conclusion="cancelled", created_at="2027-01-02T02:00:00Z", head_commit=dict(message=mine))
            runs = [dict(run, id=15, conclusion="success", head_commit=dict(message=later))] * bool(later) + [run]
            with self.subTest(jobs=[j["name"] for j in jobs], mine=mine, later=later), patch.object(ask_again, "test_paths", return_value={}), \
                    patch.object(ask_again, "runs_since", return_value=iter(runs)), patch.object(ask_again, "api", return_value=jobs), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                ask_again.report(datetime.date(2027, 1, 2))
                self.assertEqual("run 14 → not needed" in out.getvalue(), clean, out.getvalue())
                self.assertEqual("No named failures to count." in out.getvalue(), clean, out.getvalue())
                self.assertEqual("never got a runner in 1 run" in out.getvalue(), not clean, out.getvalue())
                self.assertEqual("widths — 1 run" in out.getvalue(), red in jobs or cut in jobs, out.getvalue())

    def test_a_failed_run_without_a_failed_job_is_not_clean(self):
        run = dict(id=14, run_attempt=1, conclusion="failure", created_at="2026-12-25T02:00:00Z")
        with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=[run]), \
                patch.object(ask_again, "api", return_value=[GREEN]), contextlib.redirect_stdout(io.StringIO()) as out:
            ask_again.report(datetime.date(2026, 12, 24))
        self.assertRegex(out.getvalue(), "Run 14.*no failed job")

    def test_since(self):
        today = datetime.date(2028, 1, 2)
        runs = [dict(id=i, run_attempt=2, created_at=f"{today - datetime.timedelta(days=d)}T01:00:00Z",
                     conclusion="failure" if i == 2 else "success") for i, d in enumerate((0, 3, 5, 6, 12))]
        def gh(command, text, timeout, stderr):
            self.assertTrue(0 < timeout < 30)
            self.assertEqual(command[:2], ["gh", "api"])
            self.assertEqual(command[-2:], ["--paginate", "--slurp"])
            path = command[2]
            if "workflows/" in path:
                self.assertIn("branch=main&event=push", path)
                if str(today) in path:
                    return json.dumps([{"total_count": 6, "workflow_runs": runs[:2]}, {"total_count": 6, "workflow_runs": runs[1:4] + [{"run_attempt": 1, "conclusion": "success"}]}])
                return json.dumps([{"total_count": 1, "workflow_runs": runs[4:]}])
            if "/attempts/2/" in path and "/runs/2/" not in path:
                return json.dumps([{"total_count": 1, "jobs": [GREEN]}])
            names = (["often"] if "/runs/4/" not in path else []) + (["rare"] if any(f"/runs/{i}/" in path for i in (0, 2, 4)) else [])
            return json.dumps([{"total_count": 2, "jobs": [GREEN]}, {"total_count": 2, "jobs": [dict(id=2, name="checks", conclusion="failure",
                               steps=[dict(name=n, conclusion="failure") for n in names])]}])
        with patch.object(ask_again.subprocess, "check_output", gh), patch.object(ask_again, "test_paths", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            ask_again.report(today - datetime.timedelta(days=12), today=today)
        said = out.getvalue()
        self.assertIn("checks — often — 4 runs", said)
        self.assertEqual(said.count("failed in at least three runs in seven days: mend it"), 1)
        self.assertIn("run 2 (2 attempts) → failure", said)
        self.assertIn("run 4 (2 attempts) → success", said)
        self.assertIn("attempt 1  checks (failure) — often, rare", said)
        self.assertIn("checks — rare — 3 runs", said)
        self.assertEqual(said.count("run 1 ("), 1)

    def test_the_week_follows_a_test_file_but_keeps_setup_with_its_job(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ask_again, "ROOT", Path(tmp)):
            table = Path(tmp, ".github/tests.tsv")
            table.parent.mkdir()
            line = 'linux\t1\tX="a b" python scripts/test_x.py -v\t'
            table.write_text(line + "new title\n")
            with patch.object(ask_again.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "-" + line + "old title")):
                titles = ask_again.test_paths()
        start = datetime.datetime(2026, 12, 24, tzinfo=datetime.timezone.utc)
        runs = [dict(id=i, run_attempt=1 if i == 3 else 2, conclusion="failure",
                     created_at=(start + datetime.timedelta(seconds=t)).isoformat())
                for i, t in enumerate((-1, 0, 100, 7 * 86400))]
        def jobs(path, key):
            i = int(path.split("/")[1])
            self.assertNotEqual(i, 0)
            again = "/attempts/2/" in path
            name = "new title" if again or i == 3 else "old title"
            step = dict(name=name, conclusion="success" if again and i == 1 else "failure")
            return [dict(name=f"job {i}", conclusion="failure", steps=[step, step, dict(name="Set up job", conclusion="failure")])]
        with patch.object(ask_again, "test_paths", return_value=titles), patch.object(ask_again, "runs_since", return_value=runs), \
                patch.object(ask_again, "api", jobs), contextlib.redirect_stdout(io.StringIO()) as out:
            ask_again.report(start.date(), start)
        said = out.getvalue()
        self.assertIn("scripts/test_x.py — 3 runs, 1 failed on second try, 1 passed on second try, 1 without a retry — failed in at least three runs in seven days: mend it", said)
        self.assertEqual(said.count("failed in at least three runs in seven days: mend it"), 1)
        self.assertEqual(said.count("Set up job — 1 run"), 3)
        self.assertNotIn("attempt 1", said)

    def test_a_run_that_never_got_its_runner_is_named(self):
        run = dict(id=5, run_attempt=6, conclusion="failure", created_at="2026-12-30T01:00:00Z")
        for conclusion, told in (("failure", 1), ("success", 0)):
            with patch.object(ask_again, "test_paths", return_value={}), patch.object(ask_again, "runs_since", return_value=[dict(run, conclusion=conclusion)]), \
                    patch.object(ask_again, "api", lambda path, key: [GREEN, NO_MAC]), contextlib.redirect_stdout(io.StringIO()) as out:
                ask_again.report(datetime.date(2026, 12, 29))
            self.assertEqual(out.getvalue().count("tests that need macOS — never got a runner in 1 run, the newest is 5"), told)

    def test_stopped_after_start(self):
        for evidence in ({"steps": GREEN["steps"]}, {"runner_name": "mac-1"}, {"runner_id": 42}):
            with self.subTest(evidence=evidence):
                self.check(3, [NO_MAC, {**NO_MAC, **evidence}])

    def test_all_green(self):
        self.check(3, [GREEN, SKIPPED])

    def test_the_last_attempt(self):
        self.check(3, [NO_MAC], attempt=6)

    def test_second_page(self):
        self.check(3, [GREEN] * 99 + [NO_MAC], total=101)

    def test_incomplete_answer(self):
        self.check(3, [])
        self.check(3, [NO_MAC, {"conclusion": None}])
        self.check(3, [NO_MAC, {"conclusion": "cancelled"}])


if __name__ == "__main__":
    unittest.main()

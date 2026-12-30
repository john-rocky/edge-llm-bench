#!/usr/bin/env python3
"""A run whose folder is not in this checkout (scripts/gone_runs.py): what the week, the job's log and the morning check make of it.
Made-up runs in a temp git checkout, no network, no device.

  python3 scripts/test_gone_runs.py
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dashboard_job as dj  # noqa: E402
import linux_week  # noqa: E402
import render_dashboard  # noqa: E402
import night_report  # noqa: E402
import regression_watch  # noqa: E402

gone_runs = getattr(dj, "gone_runs", None)

MONDAY = datetime.datetime(2026, 1, 5).astimezone()
NOW = MONDAY + datetime.timedelta(days=3, hours=12)
LISTS = ("a", "b", "x")
DEV = {"platform": "android", "display": "Phone", "identifier": "PH", "serial": "stand-in", "auto_window": "02:00-07:00",
       "split": [{"cells": "a.cells"}, {"cells": "b.cells"}], "extra_cells": [{"cells": "x.cells"}]}
SCHEDULE = {"cells": "whole.cells", "devices": {"ph": DEV}}


def campaign(day, tag):
    return f"results/raw/2026-01-{day:02}-dashboard-v1-ph{'-' if tag else ''}{tag}-android"


def noon(day):
    """Noon of that day here, as the summary writes a time."""
    return datetime.datetime(2026, 1, day, 12).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Gone(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.top = stack.enter_context(tempfile.TemporaryDirectory(prefix="gone-runs-"))
        self.rows = []
        for m in (dj, night_report, render_dashboard):
            stack.enter_context(mock.patch.object(m, "ROOT", self.top))
        stack.enter_context(mock.patch.object(dj, "LOG_DIR", os.path.join(self.top, "logs")))
        stack.enter_context(mock.patch.object(dj, "load_rows", lambda path=None: self.rows))
        stack.enter_context(mock.patch.object(linux_week, "ROOT", Path(self.top)))
        self.git("init", "-q")

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "-C", self.top, "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, env=env,
                       capture_output=True)

    def run_of(self, day, tag, commit=True, files=(), **words):
        """A run of the phone on this day of the week, its row in the summary; `words`: its SESSION.json, none: by hand."""
        camp = campaign(day, tag)
        os.makedirs(os.path.join(self.top, camp))
        for name in ("record.json", *files):
            path = Path(self.top, camp, name)
            path.parent.mkdir(exist_ok=True)
            path.write_text("{}")
        if words:
            with open(os.path.join(self.top, camp, "SESSION.json"), "w") as fh:
                json.dump({"device_key": "ph", **words}, fh)
        self.rows.append({"campaign": camp, "platform": "android", "device": "PH", "timestamp": noon(day)})
        if commit:
            self.git("add", "-A", "results")
            self.git("commit", "-q", "-m", "x")
        return camp

    def take_away(self, camp):
        shutil.move(os.path.join(self.top, camp), os.path.join(self.top, f"moved-{os.path.basename(camp)}"))

    def known(self):
        return dict(rows=self.rows, admitted=dj.load_admission(), skip=regression_watch.retake_sitting_dirs(self.top),
                    session_cells=dj.load_session_cells(), session_gate=dj.load_session_gate())

    def week(self):
        """What the readers of the week say: whether it is done, the lists and rows that are left, the runs it counts."""
        k = self.known()
        sessions = dj.device_sessions(SCHEDULE, k["rows"], k["admitted"], k["skip"])["ph"]
        done = dj.week_state(SCHEDULE, DEV, sessions, k["session_cells"], MONDAY, k["session_gate"])[0]
        left = dj.plan_left(SCHEDULE, DEV, sessions, k["session_cells"], MONDAY, k["session_gate"], now=NOW)
        return done, left["set"], left["extras"], left.get("rerun"), [c for _, c in sessions]

    def log_line(self):
        """The phone's line in the log of a firing."""
        with mock.patch.object(dj, "register_devices"), mock.patch.object(dj, "firing_note", return_value=""):
            report = dj.resolve_device(SCHEDULE, "auto", now=NOW, retakes={})[2]
        return report[0]["state"], report[0]["detail"]

    def sheet(self):
        """The morning check's lines about it."""
        k, lost = self.known(), {}
        week = mock.Mock(sessions=dj.device_sessions(SCHEDULE, k["rows"], k["admitted"], k["skip"], lost=lost), lost=lost)
        return [(f.person, f.what) for f in night_report.without_records(week, MONDAY)]

    def test_the_commit_has_it(self):
        """A run of one list is no run by hand because its folder was renamed: the week lacks the same lists as before."""
        camp = self.run_of(6, "b", cells="b.cells", carries=["r0"], not_run=[{"cell": "r1", "again": "due"}])
        before = self.week()
        self.assertEqual((before[0], before[1], before[2]), (False, ["a.cells"], ["x.cells"]))
        gate = dj.load_session_gate()
        self.take_away(camp)
        self.assertEqual(self.week(), before)
        self.assertEqual((dj.load_session_gate(), dj.read_session_json(camp)["cells"]), (gate, "b.cells"))
        self.assertEqual([d["cells"] for d in dj.phone_sittings("ph", NOW.replace(tzinfo=None))], ["b.cells"])
        self.assertNotIn("no folder", self.log_line()[1])
        (person, what), = self.sheet()
        self.assertFalse(person)
        self.assertTrue(what.startswith("a run of 01-06 has no records here: 2026-01-06-dashboard-v1-ph-b-android; the week counts by the last commit"), what)
        self.git(*what.split("`")[1].split()[1:])       # the command it names brings it back
        self.assertEqual((self.sheet(), self.week()), ([], before))

    def test_nobody_has_it(self):
        """It counts for no list, the older ones count as before, and what it left out runs once more, not every night."""
        self.run_of(5, "a", cells="a.cells")
        self.run_of(6, "x", cells="x.cells")
        lost = self.run_of(7, "b", commit=False, cells="b.cells")
        self.assertTrue(self.week()[0])
        self.take_away(lost)
        self.assertEqual(self.week(), (False, ["b.cells"], [], None, [campaign(6, "x"), campaign(5, "a")]))
        state, words = self.log_line()
        self.assertEqual(state, "waiting")
        self.assertIn(f"no folder here or in the last commit for {lost}: what it measured is not known", words)
        self.assertEqual(self.sheet(), [(False, "a run of 01-07 has no records here: 2026-01-07-dashboard-v1-ph-b-android; the last commit has none either, "
                                                "so no list counts as done by it and the week runs what it lacks")])
        self.run_of(8, "b", commit=False, cells="b.cells")
        self.assertTrue(self.week()[0])
        self.assertIn(lost, self.log_line()[1])

    def test_a_clone_without_the_records(self):
        """A finished week stays finished, a withdrawn run stays out, a retake is none of the week's, and nobody is told of folders left out on purpose."""
        for day, tag in enumerate(LISTS, 5):
            self.run_of(day, tag, cells=f"{tag}.cells")
        self.run_of(8, "a-retake", cells="r.cells", retake=["x"])
        for admitted in (True, False):
            with self.subTest(admitted=admitted):
                if not admitted:
                    camp = campaign(6, "b")
                    self.git("sparse-checkout", "disable")
                    with open(os.path.join(self.top, camp, "SESSION.json"), "w") as fh:
                        json.dump({"cells": "b.cells", "admitted": False, "withdrawn": {"day": "2026-01-07"}}, fh)
                    self.git("commit", "-q", "-am", "x")
                here = self.week()
                self.assertEqual((here[0], here[1]), (admitted, None if admitted else ["b.cells"]))
                self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/")
                self.assertFalse(os.path.exists(os.path.join(self.top, "results", "raw")))
                self.assertEqual(self.week(), here)
                self.assertEqual(self.sheet(), [])

    def only_on_main(self, day, tag, **words):
        """A run that another checkout posted: origin/main has it, this checkout is behind, and its summary has no row of it."""
        camp = self.run_of(day, tag, **{"platform": "android", "device_identifier": "PH", "ended": f"2026-01-{day:02} 12:00:00", **words})
        self.rows.pop()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.assertFalse(os.path.exists(os.path.join(self.top, camp)))
        return camp

    def test_another_checkout_posted_it(self):
        """Its list is done for this one too, which stays on its commit until the night is over. What it left out is known as well."""
        self.run_of(5, "a", cells="a.cells")
        self.run_of(6, "x", cells="x.cells")
        self.assertEqual(self.week()[:2], (False, ["b.cells"]))
        there = self.only_on_main(7, "b", cells="b.cells")
        self.assertEqual(self.week(), (True, None, [], None, [there, campaign(6, "x"), campaign(5, "a")]))
        self.assertEqual(dj.device_sessions(SCHEDULE, self.rows, dj.load_admission())["ph"][0], (datetime.datetime(2026, 1, 7, 12).astimezone(), there))
        self.assertEqual(self.sheet(), [])      # nothing was taken away here
        there = self.only_on_main(8, "b", cells="b.cells", not_run=[{"row": "r1", "again": dj.not_run.WEEK}])
        self.assertEqual((dj.load_session_gate()[there]["deferred"], dj.read_session_json(there)["cells"]), (["r1"], "b.cells"))
        self.assertEqual(self.week()[:4], (False, None, [], ["r1"]))

    def test_a_list_for_the_spread_ran_there_too(self):
        first = self.run_of(5, "a", cells="a.cells")
        there = self.only_on_main(7, "spread", cells="b.cells", admitted=False, spread_only="spread")
        self.assertEqual(self.week()[-1], [there, first])

    def test_a_folder_that_is_here_speaks_for_itself(self):
        """What main has under its name says nothing more: neither while the summary has no row of it, nor when the folder is gone and the last commit has it."""
        camp = self.run_of(7, "b", cells="b.cells", platform="android", device_identifier="PH", ended="2026-01-07 12:00:00")
        row = self.rows.pop()
        self.assertEqual(self.week()[-1], [])
        with open(os.path.join(self.top, camp, "SESSION.json"), "w") as fh:
            json.dump({"device_key": "ph", "cells": "a.cells"}, fh)
        self.git("commit", "-q", "-am", "x")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.rows.append(row)
        self.take_away(camp)
        self.assertEqual(dj.load_session_cells()[camp], "b.cells")

    def test_the_releases_that_were_measured_there(self):
        """A list that runs once more for a newer release has had it when the run on main has captures of it."""
        self.run_of(5, "a", cells="a.cells")
        there = self.only_on_main(7, "b", files=("app-path-android/m__besidev9.9_short.json", "app-path-android/m_short.json"), cells="b.cells")
        self.assertEqual(dj.beside_measured(there), {"v9.9"})
        here = self.run_of(8, "b", files=("app-path-android/m__besidev9.8_short.json",), cells="b.cells")
        self.assertEqual((dj.beside_measured(here), dj.beside_measured(campaign(6, "none"))), ({"v9.8"}, set()))

    def test_what_main_has_and_does_not_count(self):
        self.run_of(5, "a", cells="a.cells")
        self.run_of(6, "x", cells="x.cells")
        before = self.week()
        for tag, words in (("b", {"admitted": False}), ("b", {"device_identifier": "OTHER"}), ("b", {"platform": "mac"}), ("b-retake", {"retake": ["r1"]}),
                           ("b-anchor", {}), ("b", {"ended": ""})):
            with self.subTest(tag, **words):
                self.only_on_main(7, tag, **{"cells": "b.cells", **words})
                self.assertEqual(self.week(), before)

    def test_a_run_by_hand(self):
        """It covers the week as before, also when only the commit still has it; without either it is no run by hand."""
        camp = self.run_of(6, "")
        self.assertTrue(self.week()[0])
        self.take_away(camp)
        self.assertTrue(self.week()[0])
        other = self.run_of(7, "again", commit=False)
        self.rows = [r for r in self.rows if r["campaign"] == other]
        self.assertTrue(self.week()[0])
        self.take_away(other)
        self.assertEqual(self.week()[:2], (False, "whole"))

    def test_no_repository(self):
        """Without an answer of git the run counts for no list: a list too many costs a night, a week too few is lost."""
        camp = self.run_of(6, "b", cells="b.cells")
        self.take_away(camp)
        shutil.rmtree(os.path.join(self.top, ".git"))
        self.assertEqual(self.week()[:2], (False, "whole"))
        self.assertIn("no folder here", self.log_line()[1])
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(ROOT, ".git")}):
            self.assertEqual(gone_runs.folders(self.top), {})

    def test_git_does_not_answer(self):
        """A git request that times out suppresses further requests during the morning check."""
        self.take_away(self.run_of(6, "b", cells="b.cells"))
        self.addCleanup(gone_runs._SILENT.clear)
        limits = []

        def hang(cmd, timeout, **k):
            limits.append(timeout)
            raise subprocess.TimeoutExpired(cmd, timeout)
        with mock.patch.object(gone_runs.subprocess, "run", hang), mock.patch.dict(gone_runs._FOLDERS, clear=True):
            self.assertEqual(self.week()[:2], (False, "whole"))
            self.sheet()
        self.assertEqual(limits, [gone_runs.LIMIT_S])
        self.assertLessEqual(gone_runs.LIMIT_S, 5)

    def test_main_does_not_answer(self):
        """The last commit is still asked: a list that it has as done does not run again because nobody could read origin/main."""
        self.take_away(self.run_of(6, "b", cells="b.cells"))
        self.addCleanup(gone_runs._SILENT.clear)
        before, run, asked = self.week(), subprocess.run, []

        def hang(cmd, **k):
            asked.append(cmd)
            if gone_runs.MAIN in cmd:
                raise subprocess.TimeoutExpired(cmd, 5)
            return run(cmd, **k)
        with mock.patch.object(gone_runs.subprocess, "run", hang), mock.patch.dict(gone_runs._FOLDERS, clear=True), mock.patch.dict(gone_runs._SESSIONS, clear=True):
            self.assertEqual(self.week(), before)
            self.assertEqual(self.week(), before)
        self.assertEqual(sum(gone_runs.MAIN in cmd for cmd in asked), 1)

    def test_timeout_does_not_prove_the_commit_lacks_the_run(self):
        self.take_away(self.run_of(6, "b", cells="b.cells"))
        with mock.patch.dict(gone_runs._SILENT, clear=True), mock.patch.object(
                gone_runs.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 5)):
            self.assertEqual(self.week()[:2], (False, "whole"))
            for line in (self.log_line()[1], self.sheet()[0][1]):
                self.assertIn("git timed out", line)
                self.assertNotIn("the last commit has none", line)

    def test_an_unread_tree_is_not_a_hand_run(self):
        self.take_away(self.run_of(6, "b", cells="b.cells"))
        real = gone_runs.git

        def broken(top, command, *args, **kwargs):
            return b"" if command == "cat-file" else real(top, command, *args, **kwargs)

        with mock.patch.dict(gone_runs._SESSIONS, clear=True), mock.patch.object(gone_runs, "git", broken):
            self.assertEqual(self.week()[:2], (False, "whole"))
            self.assertIn("could not read", self.sheet()[0][1])
        self.assertEqual(self.week()[1], ["a.cells"])

    def test_rename_inside_raw_counts_beside_time_once(self):
        now = NOW.replace(tzinfo=None)
        camp = self.run_of(8, "b", cells="b.cells", started=now.strftime("%F %T"),
                           beside=["BESIDE_TIME build=x beside=x run=1 over=75 slower="])
        before = dj.beside_used("ph", now)
        self.assertEqual(before["x"]["over"], 75)
        Path(self.top, camp).rename(Path(self.top, camp + "-saved"))
        self.assertEqual(dj.beside_used("ph", now), before)

    def test_morning_run_tags_survive_a_sparse_checkout(self):
        self.run_of(6, "b", cells="b.cells", phase="payload", admitted=True,
                    started="2026-01-06 02:00:00", ended="2026-01-06 03:00:00")
        since = MONDAY.replace(tzinfo=None)
        before = night_report.load_sessions(since)
        self.assertIn(os.path.basename(campaign(6, "b")), before)
        self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/")
        self.assertEqual(night_report.load_sessions(since), before)

    def test_unread_sessions_do_not_allow_a_second_automatic_run(self):
        lab, _ = self.lab(admitted=False, verdict="REJECTED", ddp={"sessions": 1})
        linux, week = self.linux()
        self.commit_raw()
        self.take_away(lab)
        self.take_away(linux)
        real = gone_runs.git

        def broken(top, command, *args, **kwargs):
            return b"" if command == "cat-file" else real(top, command, *args, **kwargs)

        with mock.patch.dict(gone_runs._SESSIONS, clear=True), mock.patch.object(gone_runs, "git", broken):
            with self.subTest("lab"):
                self.assertIsNotNone(dj.ddp_tried("lab", MONDAY))
            with self.subTest("linux"):
                self.assertEqual(week.done_this_week(), os.path.basename(linux))

    def test_damaged_committed_session_does_not_cover_the_week(self):
        camp = self.run_of(6, "b", commit=False, cells="b.cells")
        Path(self.top, camp, "SESSION.json").write_text("{")
        self.commit_raw()
        self.take_away(camp)
        self.assertEqual(self.week()[:2], (False, "whole"))
        self.assertIn("could not read", self.sheet()[0][1])

    def test_one_line_for_many(self):
        for camp in [self.run_of(day, tag, cells=f"{tag}.cells") for day, tag in enumerate(LISTS, 5)]:
            self.take_away(camp)
        (_, what), = self.sheet()
        self.assertTrue(what.startswith("3 runs of this week have no records here: 2026-01-05-"), what)
        self.assertEqual(what.count("results/raw/"), 3)

    def test_a_commit_is_read_once(self):
        """The morning check asks for the sessions of every phone and night: a folder that a commit has is not looked up again."""
        self.take_away(self.run_of(6, "b", cells="b.cells"))
        self.week()
        k = self.known()
        with mock.patch.object(gone_runs.subprocess, "run", side_effect=AssertionError("git was asked again")):
            dj.device_sessions(SCHEDULE, k["rows"], {}, k["skip"])
            self.assertEqual(dj.read_session_json(campaign(6, "b"))["cells"], "b.cells")

    def test_forecast_knows_the_lost_run(self):
        lost = self.run_of(7, "b", commit=False, cells="b.cells")
        self.take_away(lost)
        k = self.known()
        with mock.patch.object(dj, "own_firings", return_value={}), contextlib.redirect_stdout(io.StringIO()):
            week = night_report.Forecast(SCHEDULE, k, mock.Mock(), NOW.replace(tzinfo=None))
        self.assertEqual([c for _, c in week.lost["ph"]], [lost])

    def test_present_folder_without_a_session_is_still_a_hand_run(self):
        camp = self.run_of(6, "b", cells="b.cells")
        self.assertEqual(self.week()[1], ["a.cells"])
        Path(self.top, camp, "SESSION.json").unlink()
        self.assertTrue(self.week()[0])
        self.assertEqual(dj.load_session_cells(), {})

    def test_cut_desk_run_still_has_its_anchor(self):
        camp = self.run_of(6, "b", commit=False)
        anchor = self.run_of(6, "b-anchor", commit=False)
        self.commit_raw()
        before = self.week()
        self.assertEqual(before[-1], [])
        self.take_away(anchor)
        self.assertEqual(self.week(), before)
        self.take_away(camp)
        self.assertEqual(self.week(), before)

    def test_spread_only_still_counts_but_its_rows_stay_out_of_the_gate(self):
        camp = self.run_of(6, "b", cells="b.cells", admitted=False, spread_only=True, carries=["a row"])
        before = self.week()
        self.assertEqual(before[-1], [camp])
        self.assertEqual(dj.load_session_gate(), {})
        self.take_away(camp)
        self.assertEqual(self.week(), before)
        self.assertEqual(dj.load_session_gate(), {})

    def evidence(self, name, platform, device, files):
        camp = f"results/raw/{name}"
        for file, value in files.items():
            path = Path(self.top, camp, file)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))
        self.rows.append(dict(campaign=camp, platform=platform, device=device, timestamp="2026-01-06T03:00:00Z"))
        return camp

    def commit_raw(self):
        self.git("add", "results")
        self.git("commit", "-q", "-m", "Store the runs")

    def lab(self, **words):
        dev = {"platform": "ddp", "identifier": "Lab phone", "ddp_id": "test"}
        camp = self.evidence("2026-01-06-dashboard-v1-lab-test-android", "android", dev["identifier"],
                             {"SESSION.json": dict(started="2026-01-06 02:00:00", **words)})
        schedule = {"devices": {"lab": dev}}
        return camp, lambda: dj.device_sessions(schedule, self.rows, dj.load_admission())["lab"]

    def test_lab_admitted_is_still_counted_when_nowhere(self):
        camp, counted = self.lab(admitted=True, ddp={"sessions": 1})
        expected = counted()
        self.assertEqual([c for _, c in expected], [camp])
        self.take_away(camp)
        self.assertEqual(counted(), expected)

    def test_lab_summary_alone_holds_off_another_attempt(self):
        camp, _ = self.lab(admitted=True, ddp={"sessions": 1})
        self.assertIsNone(dj.ddp_tried("lab", MONDAY))
        self.take_away(camp)
        self.assertEqual(dj.ddp_tried("lab", MONDAY),
                         (os.path.basename(camp), "RECORDS MISSING", "the summary has records but the folder is missing"))
        self.assertIsNone(dj.ddp_tried("lab", NOW))
        self.assertIsNone(dj.ddp_tried("other", MONDAY))

    def test_lab_rejection_and_withdrawal_survive_missing_folder(self):
        camp, counted = self.lab(admitted=False, verdict="REJECTED", reason="Anchor differed", ddp={"sessions": 1})
        self.commit_raw()
        path = Path(self.top, camp, "SESSION.json")
        for marker, reason in (("REJECTED", "Anchor differed"), ("WITHDRAWN", "Taken out")):
            with self.subTest(marker=marker):
                if marker == "WITHDRAWN":
                    session = json.loads(path.read_text())
                    path.write_text(json.dumps(dict(session, withdrawn={"why": reason})))
                    self.commit_raw()
                before = dj.ddp_tried("lab", MONDAY)
                self.assertEqual(before, (os.path.basename(camp), marker, reason))
                self.assertEqual(counted(), [])
                self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/")
                try:
                    self.assertFalse(Path(self.top, "results/raw").exists())
                    self.assertEqual(dj.ddp_tried("lab", MONDAY), before)
                    self.assertEqual(counted(), [])
                finally:
                    self.git("sparse-checkout", "disable")

    def test_lab_committed_cut_uses_operation_time(self):
        name = "2026-01-06-dashboard-v1-lab-test-android"
        camp = self.evidence(name, "android", "Lab phone",
                             {"ddp/operation-create-1.json": {"metadata": {"createTime": "2026-01-06T02:00:00.123456789Z"}}})
        self.commit_raw()
        op = Path(self.top, camp, "ddp/operation-create-1.json")
        t = datetime.datetime(2026, 1, 6, 2, tzinfo=datetime.timezone.utc).timestamp()
        os.utime(op, (t, t))
        before = dj.ddp_tried("lab", MONDAY)
        self.assertEqual(before[:2], (name, "CUT OFF"))
        self.take_away(camp)
        self.assertEqual(dj.ddp_tried("lab", MONDAY), before)
        self.assertIsNone(dj.ddp_tried("lab", datetime.datetime.fromtimestamp(t + 1).astimezone()))

    def test_lab_committed_creates_without_an_answer_count_as_an_attempt(self):
        older = "2026-01-06-dashboard-v1-lab-test-android"
        newer = "2026-01-07-dashboard-v1-lab-test-android"
        asked = self.evidence(older, "android", "Lab phone", {"ddp/creates.json": {"1": None}})
        empty = self.evidence(newer, "android", "Lab phone", {"ddp/creates.json": {}})
        self.commit_raw()
        self.take_away(asked)
        self.assertEqual((dj.ddp_tried("lab", MONDAY) or ())[:2], (older, "CUT OFF"))
        Path(self.top, empty, "ddp/creates.json").write_text("null")
        self.git("add", f"{empty}/ddp/creates.json")
        self.git("commit", "-q", "-m", "Store the empty request")
        self.take_away(empty)
        self.assertEqual((dj.ddp_tried("lab", MONDAY) or ())[:2], (older, "CUT OFF"))

    def test_lab_admitted_is_not_a_failed_attempt(self):
        camp, counted = self.lab(admitted=True, ddp={"sessions": 1})
        expected = counted()
        self.commit_raw()
        self.take_away(camp)
        self.assertEqual(counted(), expected)
        self.assertIsNone(dj.ddp_tried("lab", MONDAY))

    def linux(self, admitted=True, covered=1):
        name = "2026-01-06-dashboard-v1-linux-cpu-0200-linux"
        camp = self.evidence(name, "linux", "Test CPU",
                             {"SESSION.json": dict(admitted=admitted, started="2026-01-06 02:00:00",
                                                   cells_expected=1, cells_with_records=covered), "HOST.json": {}})
        entry = {"identifier": "Test CPU", "parts": [{"cells": "cpu.cells"}]}
        with mock.patch.object(linux_week, "now", return_value=NOW):
            week = linux_week.Firing({}, entry, {"linux_host": "unused", "linux_queue": "unused"}, argparse.Namespace(device="auto"))
        return camp, week

    def test_linux_git_keeps_the_count_and_rare_retry(self):
        camp, week = self.linux(covered=0)
        self.commit_raw()
        before = week.lists_this_week()
        self.assertEqual(len(before), 1)
        self.assertIsNone(week.done_this_week())
        self.take_away(camp)
        self.assertEqual(week.lists_this_week(), before)
        self.assertIsNone(week.done_this_week())

    def test_linux_nowhere_still_blocks_another_attempt(self):
        camp, week = self.linux()
        self.assertEqual(week.done_this_week(), os.path.basename(camp))
        self.take_away(camp)
        self.assertEqual(week.done_this_week(), os.path.basename(camp))
        row = self.rows[0]
        self.rows[0] = dict(row, device="Some other CPU")
        self.assertIsNone(week.done_this_week())
        self.rows[0] = dict(row, campaign=camp.replace("01-06", "01-01"))
        self.assertIsNone(week.done_this_week())
        self.rows[0] = dict(row, campaign=camp.replace("linux-cpu", "other"))
        self.assertIsNone(week.done_this_week())

    def test_linux_commit_needs_the_host_record(self):
        camp, week = self.linux()
        Path(self.top, camp, "HOST.json").unlink()
        self.commit_raw()
        self.assertIsNone(week.done_this_week())
        self.take_away(camp)
        self.assertIsNone(week.done_this_week())

    def test_linux_local_withdrawal_takes_precedence(self):
        camp, week = self.linux()
        self.commit_raw()
        path = Path(self.top, camp, "SESSION.json")
        doc = json.loads(path.read_text())
        path.write_text(json.dumps(dict(doc, admitted=False, withdrawn={"why": "Taken out"})))
        self.assertIsNone(week.done_this_week())

    def test_linux_withdrawn_stays_out_in_sparse_checkout(self):
        camp, week = self.linux()
        self.commit_raw()
        with self.subTest(admitted=True):
            self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/")
            try:
                self.assertEqual(week.done_this_week(), os.path.basename(camp))
            finally:
                self.git("sparse-checkout", "disable")
        path = Path(self.top, camp, "SESSION.json")
        doc = json.loads(path.read_text())
        path.write_text(json.dumps(dict(doc, admitted=False, withdrawn={"why": "Taken out"})))
        self.commit_raw()
        self.assertEqual(week.lists_this_week(), [])
        self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/")
        self.assertFalse(Path(self.top, "results/raw").exists())
        self.assertEqual(week.lists_this_week(), [])


if __name__ == "__main__":
    unittest.main(warnings="ignore")        # render_dashboard leaves the closing of the files it reads to Python

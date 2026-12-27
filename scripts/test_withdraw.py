#!/usr/bin/env python3
"""scripts/withdraw.py on a made-up repository with a main of its own: no network, no device.

  python3 scripts/test_withdraw.py
"""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import dashboard_job  # noqa: E402
import night_report  # noqa: E402
import release_road  # noqa: E402
import render_dashboard  # noqa: E402
import session_check  # noqa: E402
import withdraw  # noqa: E402

WHY = "the phone lay on a heater all night"
NAME = "2030-01-02-dashboard-v1-s26-t-android"
ANCHOR = "2030-01-02-dashboard-v1-s26-anchor-android"
OTHER = "2030-01-02-dashboard-v1-pixel8a-t-android"
BY_HAND = "2029-12-01-by-hand-android"
FAILED = "2030-01-01-dashboard-v1-s26-t-android"
HELD = "2030-01-02-dashboard-v1-s26-native-qwen06-android"      # of the same evening, and never admitted


def session(name, key="s26", **more):
    return {"schema": session_check.SESSION_SCHEMA, "job": session_check.JOB, "campaign": f"results/raw/{name}", "phase": "payload", "cells": "matrices/a.cells", "device_key": key,
            "device_display": "Galaxy S26", "platform": "android", "started": f"{name[:10]} 02:00:07", "ended": f"{name[:10]} 04:05:30",
            "admitted": True, "verdict": "COMPLETED", "reason": "anchor nominal, 20 °C", **more}


class Withdraw(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="withdraw-test-")
        self.addCleanup(folder.cleanup)
        self.origin, self.top = Path(folder.name, "origin.git"), Path(folder.name, "bench")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.top], check=True)
        self.git("config", "user.name", "T")
        self.git("config", "user.email", "t@example.com")
        self.git("remote", "add", "origin", self.origin)
        (self.top / "ops/autopilot").mkdir(parents=True)
        shutil.copy(ROOT / "ops/autopilot/switch.json", self.top / "ops/autopilot/switch.json")
        self.add(NAME, json.dumps(session(NAME), indent=1))
        self.add(ANCHOR, json.dumps(session(ANCHOR, phase="anchor"), indent=1))
        self.add(OTHER, json.dumps(session(OTHER, "pixel8a"), indent=2, ensure_ascii=False) + "\n")
        self.add(FAILED, json.dumps(session(FAILED, admitted=False, reason="anchor-collapse"), indent=1))
        self.add(HELD, json.dumps(session(HELD, admitted=False, reason="anchor-thermal"), indent=1))
        self.add(BY_HAND, None)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "records")
        self.git("push", "-q", "origin", "main")
        self.own({"push_bench": True})

    def add(self, name, text):
        path = self.top / "results/raw" / name / "app-path-android"
        path.mkdir(parents=True)
        (path / "a_run1.json").write_text(json.dumps({"runtime": "litert-lm-cpu", "metrics": {"decodeTokensPerSecond": 20.0}}))
        if text is not None:
            (path.parent / "SESSION.json").write_text(text)

    def own(self, switch, **paths):
        (self.top / "ops/autopilot/switch.local.json").write_text(json.dumps(switch))
        (self.top / "ops/local-paths.json").write_text(json.dumps(paths))

    def git(self, *args):
        return subprocess.run(["git", "-C", self.top, *args], check=True, capture_output=True, text=True).stdout

    def main_has(self, name):
        """The session's SESSION.json on origin's main, None without one."""
        got = subprocess.run(["git", "-C", self.origin, "show", f"main:results/raw/{name}/SESSION.json"], capture_output=True)
        return None if got.returncode else got.stdout.decode()

    def tip(self):
        return subprocess.run(["git", "-C", self.origin, "rev-parse", "main"], check=True, capture_output=True, text=True).stdout.strip()

    def run_it(self, *args, typed=NAME, code=0):
        """What the command says to a person who types TYPED (or what TYPED answers); None: there is no terminal."""
        answer = typed if callable(typed) else lambda words: typed
        out = io.StringIO()
        stdin = mock.Mock(isatty=lambda: typed is not None)
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.input", answer):
            self.assertEqual(withdraw.main(list(args), top=str(self.top)), code, out.getvalue())
        return out.getvalue()

    def refused(self, *args, words, **more):
        before = self.tip()
        said = self.run_it(*args, code=1, **more)
        self.assertIn("Nothing was changed: ", said)
        self.assertIn(words, said)
        self.assertEqual(self.tip(), before)

    def test_out_and_back(self):
        before, head = {n: self.main_has(n) for n in (NAME, ANCHOR, OTHER)}, self.git("rev-parse", "HEAD")
        said = self.run_it(f"results/raw/{NAME}/", "--why", WHY + ".")
        doc = json.loads(self.main_has(NAME))
        day = doc["withdrawn"]["day"]
        datetime.date.fromisoformat(day)
        self.assertIn(f"withdrawn: {WHY} ({day})", said)
        self.assertIn("This reason will be public", said)
        self.assertIn(ANCHOR, said, "the other folder of the evening is named")
        self.assertEqual((doc["admitted"], doc["withdrawn"]), (False, {"day": day, "why": WHY, "before": {"admitted": True}}))
        self.assertEqual({**doc, "admitted": True}, {**json.loads(before[NAME]), "withdrawn": doc["withdrawn"]}, "nothing else changed")
        self.assertEqual([self.main_has(n) for n in (ANCHOR, OTHER)], [before[ANCHOR], before[OTHER]])
        changed = subprocess.run(["git", "-C", self.origin, "show", "--name-only", "--format=%s%n%b", "main"], capture_output=True, text=True).stdout
        self.assertIn(f"Withdraw session {NAME}", changed)
        self.assertIn(f"The reason: {WHY}.", changed)
        self.assertEqual(changed.strip().split("\n")[-1], f"results/raw/{NAME}/SESSION.json")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain", "-uno")), (head, ""), "the checkout did not move")
        self.git("merge", "-q", "--ff-only", "origin/main")
        self.assertFalse(render_dashboard.load_admission(raw_dirs=[str(self.top / "results/raw")])[NAME])

        self.refused(NAME, "--why", WHY, words=f"was withdrawn on {day} already: {WHY}")
        said = self.run_it(NAME, "--undo")
        self.assertIn(f"It was withdrawn for this reason: {WHY}", said)
        self.assertEqual(self.main_has(NAME), before[NAME], "byte for byte as before")
        self.refused(NAME, "--undo", words="was not withdrawn")

    def test_back_is_byte_for_byte_in_every_form(self):
        no_word = session(NAME)
        del no_word["admitted"]
        for text in (json.dumps(session(NAME), indent=1), json.dumps(session(NAME), indent=2, ensure_ascii=False) + "\n",
                     json.dumps(session(NAME), indent=4) + "\n", json.dumps(no_word, indent=1), ""):
            with self.subTest(text[:40]):
                out = withdraw.out_text(text, NAME, WHY, "2030-01-04")
                self.assertIs(json.loads(out)["admitted"], False)
                self.assertEqual(withdraw.back_text(out, NAME), text or None)

    def test_a_session_that_is_only_for_the_spread(self):
        """It is in no table, and without a withdrawal its records count for the spread by chance: taken out, for nothing, and its list is due again."""
        one = "2030-01-02-dashboard-v1-s26-spread-android"
        self.published(one, session(one, **dashboard_job.spread_session(True, "ok", "one version beside itself"), runner_exit=0))
        before = self.main_has(one)

        def counts():
            self.git("merge", "-q", "--ff-only", "origin/main")
            doc = json.loads(self.main_has(one))
            read = night_report.load_sessions(datetime.datetime(2026, 12, 20), str(self.top))
            with mock.patch.object(dashboard_job, "ROOT", str(self.top)):
                seen = [{"campaign": f"results/raw/{one}", "platform": "android", "device": "S", "timestamp": "2030-01-02T04:00:00Z"}]
                ran = dashboard_job.device_sessions({"devices": {"s26": {"platform": "android", "identifier": "S"}}}, seen, {f"results/raw/{one}": doc["admitted"]})
            return doc["admitted"], bool(doc["spread_only"]), read[one]["admitted"], len(ran["s26"])
        self.assertEqual(counts(), (False, True, True, 1))
        self.run_it(one, "--why", WHY, typed=one)
        self.assertEqual(counts(), (False, False, False, 0))
        self.refused(one, "--why", WHY, words="already", typed=one)
        self.run_it(one, "--undo", typed=one)
        self.assertEqual(self.main_has(one), before, "byte for byte as before")
        self.run_it(NAME, "--why", WHY, "--sitting")
        self.assertEqual(counts()[1], False, "--sitting takes it too")

    def test_a_folder_without_a_session_file(self):
        self.run_it(BY_HAND, "--why", WHY, typed=BY_HAND)
        self.assertEqual(sorted(json.loads(self.main_has(BY_HAND))), ["admitted", "withdrawn"])
        self.run_it(BY_HAND, "--undo", typed=BY_HAND)
        self.assertIsNone(self.main_has(BY_HAND))

    def test_the_whole_sitting(self):
        held = self.main_has(HELD)
        self.run_it(NAME, "--why", WHY, "--sitting")
        self.assertEqual(self.main_has(HELD), held, "one that counts in no table stays as it is and stops nothing")
        gone = {n: "withdrawn" in json.loads(self.main_has(n)) for n in (NAME, ANCHOR, OTHER, FAILED)}
        self.assertEqual(gone, {NAME: True, ANCHOR: True, OTHER: False, FAILED: False})
        self.run_it(NAME, "--undo", "--sitting")
        self.assertFalse(any("withdrawn" in self.main_has(n) for n in (NAME, ANCHOR)))

    def published(self, name, doc):
        self.add(name, json.dumps(doc, indent=1))
        self.git("add", "results")
        self.git("commit", "-q", "-m", "one more")
        self.git("push", "-q", "origin", "main")

    def test_a_session_that_arrives_meanwhile_is_shown_first(self):
        late, asked = "2030-01-02-dashboard-v1-s26-u-android", []

        def answer(words):
            asked.append(words)
            if len(asked) == 1:         # it is published while the person reads
                self.published(late, session(late))
            return NAME if len(asked) == 1 else ""
        said = self.run_it(NAME, "--why", WHY, "--sitting", typed=answer, code=1)
        self.assertIn("Main moved meanwhile", said)
        self.assertIn(f"{late}: Galaxy S26", said.split("Main moved meanwhile")[1])
        self.assertFalse(any("withdrawn" in self.main_has(n) for n in (NAME, late)))
        self.run_it(NAME, "--why", WHY, "--sitting")
        self.assertTrue(all("withdrawn" in self.main_has(n) for n in (NAME, late)))

    def test_a_lab_session_is_not_paid_for_again_and_is_no_open_case(self):
        now = datetime.datetime.now().astimezone()
        lab, start = f"{now:%F}-dashboard-v1-s26-ddp-e3q-android", now - datetime.timedelta(days=6)
        self.published(lab, session(lab, "s26-ddp", platform="ddp", started=f"{now:%F %T}", ddp={"sessions": ["s-1"]}))
        said = self.run_it(lab, "--why", WHY, typed=lab)
        self.assertIn("nothing repeats it by itself before its next turn", said)
        self.assertNotIn("due again", said)
        self.git("merge", "-q", "--ff-only", "origin/main")
        tried = dashboard_job.ddp_tried("s26-ddp", start, root=str(self.top))
        self.assertEqual(tried, (lab, dashboard_job.WITHDRAWN, WHY))
        due, why = dashboard_job.ddp_due("s26-ddp", {"display": "Galaxy S26"}, now, [], True, tried)
        self.assertFalse(due)
        self.assertIn(WHY, why)
        self.assertIsNone(night_report.lab_case("s26-ddp", tried))
        self.assertIn("was not admitted (DEVICE)", night_report.lab_case("s26-ddp", (lab, "DEVICE", "no record")).what)

    def test_the_morning_report_gives_the_reason_it_was_withdrawn_for(self):
        whole = session(NAME, cells_expected=2, cells_with_records=2)
        gone = json.loads(withdraw.out_text(json.dumps(whole), NAME, WHY, "2030-01-04"))
        self.assertEqual(night_report.cut_words(None, {}, NAME, gone), (f"withdrawn: {WHY} (2030-01-04); 2 of 2 rows have a record", None))
        refused = {**whole, "admitted": False, "reason": "anchor-collapse"}
        self.assertIn("not admitted: anchor-collapse", night_report.cut_words(None, {}, NAME, refused)[0])

    def test_nothing_without_a_person(self):
        before = self.tip()
        said = self.run_it(NAME, "--why", WHY, typed=None)
        self.assertIn("wants a person at a terminal", said)
        self.assertIn(f"withdrawn: {WHY}", said, "it shows what it would do")
        self.assertEqual(self.tip(), before)
        self.refused(NAME, "--why", WHY, typed="yes", words="another name was typed")

    def test_what_it_refuses(self):
        self.refused("2030-01-02-dashboard-v1-s26-u-android", "--why", WHY, words=f"close to it: {NAME}")
        self.add("2030-01-03-dashboard-v1-s26-t-android", "{}")
        self.refused("2030-01-03-dashboard-v1-s26-t-android", "--why", WHY, words="not on main: it is not published")
        self.refused(FAILED, "--why", WHY, words="is in no table anyway: anchor-collapse")
        self.refused(NAME, "--why", "wrong", words="one sentence of 10 to 300 characters")
        self.refused(NAME, "--why", "the first round was read from a cold phone", words="the first pass was read from a cold phone")
        self.refused(NAME, "--why", "see /Users/somebody/notes for what happened", words="holds a name or an id")
        with mock.patch.object(withdraw, "EXPECTED", set()):
            self.refused(NAME, "--why", WHY, words="the session check finds something new")
        with contextlib.redirect_stderr(io.StringIO()):
            for args in ([NAME], [NAME, "--undo", "--why", WHY]):
                self.assertRaises(SystemExit, withdraw.main, args, str(self.top))
        self.own({"push_bench": False})
        self.refused(NAME, "--why", WHY, words="this checkout does not push")

    def test_a_hook_that_stops_the_push(self):
        hooks = self.top / ".git/hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "pre-push").write_text("#!/bin/sh\nwhile read a sha rest; do git log -1 --format=%B $sha | grep -q heater && echo 'STOPPED: heater' && exit 1; done\nexit 0\n")
        (hooks / "pre-push").chmod(0o755)
        self.refused(NAME, "--why", WHY, words="STOPPED: heater")
        self.run_it(NAME, "--why", "the phone lay in the sun all day")

    def test_a_commit_with_another_file_never_goes_out(self):
        (self.top / "other.txt").write_text("x")
        self.git("add", "other.txt")
        self.git("commit", "-q", "-m", "another file")
        other = self.git("rev-parse", "HEAD").strip()
        with mock.patch.object(withdraw.dp, "make_index_commit", lambda *args: (other, None)):
            self.refused(NAME, "--why", WHY, words="the commit would change other files: other.txt")

    def test_main_moves_meanwhile(self):
        make, moved = withdraw.commit, []

        def commit(top, tip, files, words):
            sha = make(top, tip, files, words)
            if not moved:       # somebody else is faster
                tree = self.git("rev-parse", f"{tip}^{{tree}}").strip()
                moved.append(self.git("commit-tree", tree, "-p", tip, "-m", "another commit").strip())
                self.git("push", "-q", "origin", f"{moved[0]}:refs/heads/main")
            return sha
        with mock.patch.object(withdraw, "commit", commit):
            self.assertIn("Done, pushed", self.run_it(NAME, "--why", WHY))
        self.assertEqual(self.git("rev-parse", "origin/main^").strip(), moved[0], "one commit on top of the other one")
        self.assertIn("withdrawn", self.main_has(NAME))

    def test_hours_without_a_push_and_a_timing_run(self):
        now = datetime.datetime.now()
        near = [(now + datetime.timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M") for m in (-5, 60)]
        self.own({"push_bench": True}, no_push=[near])
        self.refused(NAME, "--why", WHY, words="nothing is pushed from")
        lock = self.top / "lock"
        lock.write_text(f"timing pid {os.getpid()}")
        self.own({"push_bench": True}, mac_timing_lock=str(lock))
        waits = []
        with mock.patch.object(release_road.time, "sleep", lambda s: (waits.append(s), lock.write_text(""))):
            self.run_it(NAME, "--why", WHY)
        self.assertEqual(waits[0], 2, "it waited for the timing run and went on by itself")

    def test_what_follows(self):
        today = datetime.date.fromisoformat(session(NAME)["started"][:10])
        monday = today - datetime.timedelta(days=today.weekday())
        this_week, before = (f"{day} 02:00:07" for day in (monday, monday - datetime.timedelta(days=1)))

        class WeekDay(datetime.date):
            @classmethod
            def today(cls):
                return today

        with mock.patch.object(withdraw.datetime, "date", WeekDay):
            for started, phase, undo, due in ((this_week, "payload", False, True), (before, "payload", False, False),
                                              (this_week, "anchor", False, False), (this_week, "payload", True, False)):
                said = " ".join(withdraw.what_follows(str(self.top), [session(NAME, started=started, phase=phase)], undo))
                self.assertEqual("due again" in said, due, (started, phase, undo))
                self.assertIn("The page changes with its next build", said)


if __name__ == "__main__":
    unittest.main()

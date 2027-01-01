#!/usr/bin/env python3
"""Device-free checks of the heartbeat (scripts/heartbeat.py, docs/morning-check-v1.md "Seen from outside"): real git with a local
bare remote, the real sender as a process of its own, the real morning check with made-up findings.

  python3 scripts/test_heartbeat.py
"""
import collections
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dashboard_job as job  # noqa: E402
import dashboard_post as post  # noqa: E402
import heartbeat  # noqa: E402
import night_report  # noqa: E402

REF = "refs/heads/heartbeat"
REAL_LOGS = job.LOG_DIR
OLD = datetime.timedelta(hours=48)      # docs/morning-check-v1.md: older than this means that somebody has to look


def ago(**k):
    return (datetime.datetime.now().astimezone() - datetime.timedelta(**k)).replace(microsecond=0)


def facts(findings=()):
    """A made-up report: any part of it that is not named here is empty."""
    return collections.defaultdict(list, first="", head=["made up"], findings=list(findings))


class Checkout(unittest.TestCase):
    """A checkout on main with a remote, whose branch heartbeat was begun by hand."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.origin, self.top, self.logs = base / "origin.git", base / "top", base / "top" / "logs" / "dashboard-job"
        env = {f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER") for what, v in (("NAME", "T"), ("EMAIL", "t@example.com"))}
        for p in (patch.dict(os.environ, env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull),
                  patch.object(job, "LOG_DIR", str(self.logs)), patch.object(night_report, "MORNING", str(self.logs / "morning")),
                  patch.object(job, "LOCAL_PATHS", str(self.top / "ops" / "local-paths.json")),
                  patch.object(night_report, "ROOT", str(self.top)), patch.object(heartbeat, "ROOT", str(self.top))):
            p.start()
            self.addCleanup(p.stop)
        self.run_git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.run_git(base, "init", "-q", "-b", "main", str(self.top))
        (self.logs / "morning").mkdir(parents=True)
        (self.top / "ops" / "autopilot").mkdir(parents=True)
        linked = ("scripts", "android", "models", "matrices", "schema", "environment.lock.json")
        for name in linked:
            (self.top / name).symlink_to(ROOT / name)
        (self.top / "ops" / "autopilot" / "switch.json").write_text((ROOT / "ops" / "autopilot" / "switch.json").read_text())
        (self.top / "ops" / "autopilot" / "switch.local.json").write_text('{"push_bench": true}')
        self.keys()
        (self.top / "a").write_text("1\n")
        (self.top / ".git" / "info" / "exclude").write_text("".join(f"/{name}\n" for name in ("logs", "ops", *linked)))
        self.git("add", "a")
        self.git("commit", "-qm", "first")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")
        empty = base / "empty"
        self.run_git(base, "init", "-q", str(empty))
        (empty / heartbeat.FILE).write_text(heartbeat.text_of(dict.fromkeys((heartbeat.CHECK, heartbeat.CALL, heartbeat.NIGHT), "-")))
        self.run_git(empty, "add", heartbeat.FILE)
        self.run_git(empty, "commit", "-qm", heartbeat.SUBJECT)
        self.run_git(empty, "push", "-q", str(self.origin), f"HEAD:{REF}")

    def run_git(self, where, *args):
        return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout.strip()

    def git(self, *args):
        return self.run_git(self.top, *args)

    def keys(self, **more):
        keys = {k: v for k, v in {"heartbeat_branch": "heartbeat", **more}.items() if v is not None}
        new = self.top / "ops" / "local-paths.json.new"
        new.write_text(json.dumps(keys))
        new.replace(self.top / "ops" / "local-paths.json")     # a sender that starts now never reads an empty file: it would take that for "off"

    def check_ended(self, at, sent=None, **more):
        (self.logs / "morning" / "last.json").write_text(json.dumps(
            {"at": at.replace(tzinfo=None).isoformat(timespec="seconds"), "seconds": 0, "called": int(bool(sent)), "sent": sent, **more}))

    def night(self, at):
        (self.logs / job.NIGHT_BEGAN).write_text(at.isoformat(timespec="seconds") + "\n")

    def start(self):
        return subprocess.Popen([sys.executable, str(self.top / "scripts" / "heartbeat.py"), "--send"], cwd=self.top,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def send(self):
        """The real sender -> (its exit code, its words)."""
        p = self.start()
        out, _ = p.communicate(timeout=120)
        return p.returncode, out

    def outside(self):
        """The file as somebody without this computer reads it."""
        return json.loads(self.run_git(self.origin, "show", f"{REF}:{heartbeat.FILE}"))

    def commits(self):
        return int(self.run_git(self.origin, "rev-list", "--count", REF))

    def wait_for_send(self):
        """The sender can still write into the checkout after the commit is visible."""
        log = self.logs / "heartbeat.log"
        end = time.monotonic() + 60
        while time.monotonic() < end:
            if log.exists() and "\n" in (line := log.read_text()):
                self.assertIn("\tsent: ", line)
                return
            time.sleep(0.1)
        said = self.logs / "morning-check.out"
        alive = subprocess.run(["ps", "-eo", "pid,etime,stat,args"], capture_output=True, text=True).stdout.splitlines()
        self.fail(f"no completed send in {log}\n" + "\n".join([line for line in alive if self.tmp.name in line] or ["no sender lives"])
                  + "\n" + (said.read_text()[-2000:] if said.exists() else "nothing was written"))

    def at_push(self, body):
        """A hook of this computer that does BODY when the heartbeat's branch is pushed, and nothing for main."""
        hook = self.top / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\nwhile read a b ref d; do if [ "$ref" = {REF} ]; then {body}; fi; done\n')
        hook.chmod(0o755)

    def results(self, text):
        """A post's commit and its push, by the post's own functions, the way a night makes them -> the ledger's words."""
        (self.top / "a").write_text(text)
        index, msg = os.path.join(self.tmp.name, "index"), os.path.join(self.tmp.name, "msg")
        head = post.rev(str(self.top), "HEAD")
        for args in (["read-tree", head], ["add", "a"]):
            self.assertEqual(post.git(str(self.top), *args, index=index)[0], 0)
        pathlib.Path(msg).write_text("results\n")
        sha, why, *_ = post.commit_index(str(self.top), index, head, "main", msg, ["a"])
        self.assertIsNone(why)
        return post.push(str(self.top), sha, {sha}, True, "bench")

    def clock(self, also=lambda slept: None):
        """The sender's own waits take no time: a clock that only they move -> (the patch, the list of the waits)."""
        slept = []

        def sleep(s):
            slept.append(s)
            also(slept)
        return patch.object(heartbeat, "time", types.SimpleNamespace(sleep=sleep, monotonic=lambda: sum(slept), strftime=time.strftime)), slept

    def main_state(self):
        return [self.git(*a) for a in (("rev-parse", "HEAD"), ("symbolic-ref", "HEAD"), ("status", "--porcelain"), ("ls-files", "-s"),
                                       ("rev-parse", "origin/main"))] + [self.run_git(self.origin, "rev-parse", "main")]

    def morning(self, findings=(), broken=False):
        """The real morning check with made-up findings; its sender runs as it does every morning -> the check's exit code."""
        def build(*_):
            if broken:
                raise RuntimeError("made up")
            return facts(findings)
        log = self.logs / "heartbeat.log"
        had = log.read_text() if log.exists() else ""
        with patch.object(night_report, "build", build), patch.object(night_report, "Probes", lambda *_, asks_nobody=night_report.Probes({}): asks_nobody):
            code = night_report.main([])
        end = time.monotonic() + 60
        while (log.read_text() if log.exists() else "") == had and time.monotonic() < end:
            time.sleep(0.1)
        return code


class WhatItSays(Checkout):
    def test_only_a_time_or_a_letter_changes_and_each_stands_alone(self):
        def words(text):
            return tuple(ln for ln in text.split("\n") if re.search(r"[A-Za-z]{2}|[A-Za-z]/\d", ln))
        files = [heartbeat.text_of({"check_ended": a, "call_sent": b, "night_started": c}) for a, b, c in (
            ("-", "-", "-"), ("2026-01-02T08:31:07+09:00", "Y", "2026-01-02T05:30:05+09:00"),
            ("2026-10-12T08:30:59-08:00", "N", "2026-10-12T02:00:00-08:00"))]
        self.assertEqual({words(t) for t in files}, {('"form":', '"check_ended":', '"call_sent":', '"night_started":')})
        for t in files:
            self.assertEqual(heartbeat.values_of(t), json.loads(t))

    def test_another_form_is_not_read(self):
        good = {"form": 1, "check_ended": "-", "call_sent": "-", "night_started": "2026-01-02T05:30:05+09:00"}
        self.assertEqual(heartbeat.values_of(json.dumps(good)), good)
        for bad in ({"form": 2}, {"call_sent": "yes"}, {"check_ended": "2026-01-02 08:30"}, {"host": "x"}, {"night_started": None}):
            self.assertEqual(heartbeat.values_of(json.dumps(dict(good, **bad))), {}, bad)
        for text in ("", "[]", "{", None):
            self.assertEqual(heartbeat.values_of(text), {})

    def test_whole_check_with_nothing_to_send(self):
        self.night(ago(hours=3))
        self.assertEqual(self.morning(), 0)
        got = self.outside()
        self.assertLess(datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(got["check_ended"]), datetime.timedelta(minutes=5))
        self.assertEqual((got["form"], got["call_sent"]), (1, "-"))
        self.assertEqual(got["night_started"], (self.logs / job.NIGHT_BEGAN).read_text().strip())

    def test_check_that_broke_leaves_the_old_time_and_the_new_night_goes_out(self):
        self.keys(morning_call="cat > /dev/null")
        self.assertEqual(self.morning(), 0)
        before = self.outside()
        time.sleep(1.1)
        self.night(ago(seconds=0))
        self.assertEqual(self.morning(broken=True), 1)
        after = self.outside()
        self.assertNotEqual(before["check_ended"], "-")
        self.assertEqual((after["check_ended"], after["call_sent"]), (before["check_ended"], before["call_sent"]))
        self.assertNotEqual(after["night_started"], before["night_started"])

    def test_call_that_could_not_be_sent_and_one_that_was(self):
        finding = [night_report.Finding("x", True, "made up", "cd / && ls", "x", "")]
        self.keys(morning_call="exit 1")
        self.morning(finding)
        self.assertEqual(self.outside()["call_sent"], "N")
        time.sleep(1.1)
        self.keys(morning_call="cat > /dev/null")
        self.morning(finding)
        self.assertEqual(self.outside()["call_sent"], "Y")

    def test_the_letter_of_the_call(self):
        for last, broken, want in (
                ({"called": 0, "sent": None}, {}, "-"), ({"called": 2, "sent": True}, {}, "Y"), ({"called": 0, "sent": False}, {}, "N"),
                ({"called": 2, "sent": True, "standing": True}, {}, "W"), ({"called": 0, "sent": None, "standing": True}, {}, "W"),
                ({"called": 0, "sent": False, "standing": True}, {}, "N"), ({"called": 0, "sent": None, "standing": False}, {}, "-"),
                ({"called": 0, "sent": None}, {"sent": False}, "N"), ({"called": 2, "sent": True}, {"sent": True}, "Y"),
                ({"called": 0, "sent": None, "standing": True}, {"sent": None}, "W"),
                # nobody says how the call ended: it counts as not sent
                ({"called": 2}, {}, "N"), ({"called": 0}, {}, "-"), ({}, {}, "-")):
            self.assertEqual(heartbeat.letter(last, broken), want, (last, broken))

    def test_check_that_broke_and_whose_call_did_not_go_out_shows_on_the_same_day(self):
        finding = [night_report.Finding("x", True, "made up", "cd / && ls", "x", "")]
        self.keys(morning_call="cat > /dev/null")
        self.morning(finding)
        before = self.outside()
        self.assertEqual(before["call_sent"], "Y")
        self.keys(morning_call="exit 1")
        self.assertEqual(self.morning(broken=True), 1)
        self.assertEqual((self.outside()["check_ended"], self.outside()["call_sent"]), (before["check_ended"], "N"))
        time.sleep(1.1)
        self.assertEqual(self.morning(), 0)     # a whole check: what broke before is over
        self.assertNotEqual(self.outside()["check_ended"], before["check_ended"])
        self.assertEqual(self.outside()["call_sent"], "-")

    def test_finding_that_has_stood_for_days_shows_on_one_day(self):
        finding = [night_report.Finding("x", True, "made up", "cd / && ls", "x", "")]
        notes = self.logs / "morning" / "since.json"

        def days_ago(**keys):
            day = {k: str(datetime.date.today() - datetime.timedelta(days=n)) for k, n in keys.items()}
            notes.write_text(json.dumps({k: dict(n, **day) for k, n in json.loads(notes.read_text()).items()}))
        self.keys(morning_call="cat > /dev/null")
        self.morning(finding)
        self.assertEqual(self.outside()["call_sent"], "Y")
        time.sleep(1.1)
        days_ago(since=night_report.STANDING_DAYS)
        self.morning(finding)
        self.assertEqual(self.outside()["call_sent"], "W")
        time.sleep(1.1)
        days_ago(since=night_report.STANDING_DAYS + 1, said=1)
        self.morning(finding)
        self.assertEqual(self.outside()["call_sent"], "-")

    def test_check_that_does_not_load_still_shows_the_night(self):
        """The night's start goes out by the guard when neither the check nor the weekly job loads."""
        scripts = self.top / "scripts"
        scripts.unlink()
        scripts.mkdir()
        for f in (ROOT / "scripts").iterdir():
            if f.name not in ("night_report.py", "dashboard_job.py", "gap_fill.py", "__pycache__"):      # a link to gap_fill.py would plan for the real checkout
                (scripts / f.name).symlink_to(f)
        for name in ("night_report.py", "dashboard_job.py"):
            (scripts / name).write_text("import (\n")
        self.night(ago(hours=3))
        p = subprocess.run([sys.executable, str(scripts / "night_report_guard.py")], cwd=self.top, capture_output=True, text=True, timeout=100)
        self.assertNotEqual(p.returncode, 0)
        self.wait_for_send()
        self.assertEqual((self.outside()["night_started"], self.outside()["check_ended"]),
                         ((self.logs / job.NIGHT_BEGAN).read_text().strip(), "-"))

    def test_no_night_for_three_days_shows_beside_a_check_that_goes_on(self):
        self.night(ago(days=3, hours=6))
        for days in (3, 2, 1, 0):
            self.check_ended(ago(days=days, minutes=1))
            self.assertEqual(self.send()[0], 0)
        got, now = self.outside(), datetime.datetime.now().astimezone()
        self.assertGreater(now - datetime.datetime.fromisoformat(got["night_started"]), OLD)
        self.assertLess(now - datetime.datetime.fromisoformat(got["check_ended"]), OLD)
        self.assertEqual(self.commits(), 5)

    def test_times_only_move_forward_and_a_wrong_clock_does_not_stay(self):
        now = ago(seconds=0)
        late, early, ahead = (t.isoformat() for t in (now, now - datetime.timedelta(days=1), now + datetime.timedelta(days=900)))
        new = {"check_ended": late, "call_sent": "N", "night_started": early}
        old = {"check_ended": early, "call_sent": "Y", "night_started": late}
        for a, b in ((new, old), (old, new)):
            self.assertEqual(heartbeat.newest(a, b, now), {"check_ended": late, "call_sent": "N", "night_started": late})
        self.assertEqual(heartbeat.newest(new, dict(old, check_ended=ahead, night_started=ahead), now), new)


class WeeklyFinding(Checkout):
    def publish(self, at, call):
        """A letter that another sender has already brought to the branch."""
        self.git("fetch", "-q", "origin", REF)
        tip = self.run_git(self.origin, "rev-parse", REF)
        published = {heartbeat.CHECK: at.isoformat(), heartbeat.CALL: call, heartbeat.NIGHT: "-"}
        commit, _ = heartbeat.commit_on(tip, {heartbeat.FILE: heartbeat.text_of(published)}, heartbeat.SUBJECT)
        self.git("push", "-q", "origin", f"{commit}:{REF}")

    def test_refused_once_twice_and_for_a_week(self):
        for days, age in ((1, 30), (2, 20), (7, 10)):
            with self.subTest(days=days):
                start = ago(days=age)
                self.check_ended(start, standing=True)
                self.at_push("exit 1")
                for day in range(days):
                    if day:
                        self.check_ended(start + datetime.timedelta(days=day))
                    self.assertEqual(self.send()[0], 1)
                self.at_push("true")
                today = start + datetime.timedelta(days=days)
                self.check_ended(today)
                code, words = self.send()
                self.assertEqual(code, 0, words)
                self.assertEqual((self.outside()["call_sent"], self.outside()["check_ended"]), ("W", today.isoformat()))
                self.assertNotIn("takes precedence", words)
                self.assertTrue(words.rstrip().endswith(f"weekly finding {start.isoformat()}"), words)
                self.assertTrue((self.logs / "heartbeat-week" / start.isoformat() / "sent").exists(), "a successful push leaves a receipt")
                commits = self.commits()
                self.assertEqual(self.send()[0], 0)
                self.assertEqual(self.commits(), commits, "a second send of the same check keeps its letter")
                self.check_ended(today + datetime.timedelta(days=1))
                self.assertEqual(self.send()[0], 0)
                self.assertEqual(self.outside()["call_sent"], "-", "a delivered W does not go out the next day")

    def test_report_killed_before_its_sender_starts(self):
        import signal
        write = night_report.write_whole

        def stop_before_last(path, text):
            if os.path.basename(path) == "last.json":
                os.kill(os.getpid(), signal.SIGKILL)
            write(path, text)

        pid = os.fork()
        if not pid:
            try:
                with patch.object(night_report, "build", return_value=facts()), patch.object(night_report, "Probes"), \
                        patch.object(night_report, "standing", return_value=(True, {})), \
                        patch.object(night_report, "write_whole", stop_before_last), patch.object(night_report, "send_heartbeat"):
                    night_report.main([])
            finally:
                os._exit(1)
        self.assertEqual(os.waitpid(pid, 0)[1], signal.SIGKILL)
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "W")

    def test_failed_call_after_a_weekly_report_was_killed(self):
        self.check_ended(ago(days=1))
        week = ago(minutes=2)
        outbox = self.logs / "heartbeat-week"
        heartbeat.keep_week(outbox, {heartbeat.CHECK: week.isoformat(), heartbeat.CALL: "W"}, ago())
        (self.logs / "morning" / "broken.json").write_text('{"sent": false}')
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "N")
        self.assertFalse((outbox / week.isoformat() / "sent").exists())
        (self.logs / "morning" / "broken.json").unlink()
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "W")

    def test_newer_letters(self):
        self.check_ended(ago(days=5), standing=True)
        self.at_push("exit 1")
        self.assertEqual(self.send()[0], 1)
        self.at_push("true")
        self.check_ended(ago(days=4), sent=False)
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "N", "a call that failed is more urgent")
        self.check_ended(ago(days=3), sent=True)
        code, words = self.send()
        self.assertEqual(code, 0, words)
        self.assertEqual(self.outside()["call_sent"], "W", "N left the W pending and W comes ahead of Y")
        self.assertIn("W takes precedence over Y", words)
        self.check_ended(ago(days=2), sent=True)
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "Y")

    def test_failed_call_replaces_a_weekly_letter_for_the_same_check(self):
        self.check_ended(ago(minutes=1), standing=True)
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "W")
        (self.logs / "morning" / "broken.json").write_text('{"sent": false}')
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "N")

    def test_newer_weekly_finding_covers_the_older_one(self):
        old, new = ago(days=9), ago(days=2)
        self.at_push("exit 1")
        self.check_ended(old, standing=True)
        self.assertEqual(self.send()[0], 1)
        self.check_ended(new, standing=True)
        self.assertEqual(self.send()[0], 1)
        self.at_push("true")
        self.check_ended(ago(days=1))
        code, words = self.send()
        self.assertEqual(code, 0, words)
        self.assertEqual(self.outside()["call_sent"], "W")
        self.assertIn(f"weekly finding {new.isoformat()} covers {old.isoformat()}", words)
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "-")

    def test_damaged_or_empty_state_keeps_the_weekly_finding(self):
        today = ago(minutes=1)
        for days, damage in ((3, b"\xff"), (1, b"")):
            with self.subTest(damage=damage):
                then = today - datetime.timedelta(days=days)
                if not damage:
                    self.publish(then - datetime.timedelta(minutes=1), "N")
                self.check_ended(then, standing=True)
                self.at_push("exit 1")
                self.assertEqual(self.send()[0], 1)
                (self.logs / "morning" / "last.json").write_bytes(damage)
                week = self.logs / "heartbeat-week" / then.isoformat()
                for attempt in week.glob("*"):
                    attempt.write_bytes(damage)
                if week.is_dir():
                    self.git("fetch", "-q", "origin", REF)
                    self.git("tag", "-f", "made-up", "FETCH_HEAD")
                    (week / "made-up").write_bytes(damage)
                    (week.parent / "unreadable").mkdir(exist_ok=True)
                    (week.parent / ago(days=-7).isoformat()).mkdir(exist_ok=True)
                    (week.parent / ago(days=5).isoformat()).write_bytes(damage)
                self.at_push("true")
                self.assertEqual(self.send()[0], 0)
                self.assertEqual((self.outside()["call_sent"], self.outside()["check_ended"]), ("W", then.isoformat()))
                self.check_ended(today - datetime.timedelta(days=days - 1), sent=False)
                self.assertEqual(self.send()[0], 0)
                self.check_ended(today - datetime.timedelta(days=days - 1) + datetime.timedelta(seconds=1))
                self.assertEqual(self.send()[0], 0)
                self.assertEqual(self.outside()["call_sent"], "-")

    def test_weekly_finding_is_kept_when_origin_does_not_answer(self):
        self.check_ended(ago(days=1), standing=True)
        self.git("remote", "set-url", "origin", self.tmp.name + "/gone")
        with self.assertRaises(heartbeat.Away):
            heartbeat.send("heartbeat")
        self.git("remote", "set-url", "origin", str(self.origin))
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "W")

    def test_another_push_goes_first_and_the_retry_brings_a_failed_call(self):
        real, moved = heartbeat.git, []
        now = ago()

        def overtake(*args, **kwargs):
            if args[0] == "push" and not moved:
                tip = self.run_git(self.origin, "rev-parse", REF)
                other = {heartbeat.CHECK: "-", heartbeat.CALL: "-", heartbeat.NIGHT: now.isoformat()}
                commit, _ = heartbeat.commit_on(tip, {heartbeat.FILE: heartbeat.text_of(other)}, heartbeat.SUBJECT)
                self.git("push", "-q", "origin", f"{commit}:{REF}")
                moved.append(commit)
                self.check_ended(now - datetime.timedelta(minutes=1), sent=False)
            return real(*args, **kwargs)

        self.check_ended(now - datetime.timedelta(days=1), standing=True)
        with patch.object(heartbeat, "git", overtake):
            self.assertRegex(heartbeat.send("heartbeat"), "^sent: ")
        self.assertEqual(self.outside()["call_sent"], "N")
        self.assertEqual(self.outside()["night_started"], now.isoformat())
        self.check_ended(now)
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "W", "the failed weekly push was kept through the retry")

    def test_weekly_finding_appears_while_origin_is_being_read(self):
        real = heartbeat.tip_of

        def answered(ref):
            self.check_ended(ago(days=1), standing=True)
            return real(ref)

        self.at_push("exit 1")
        with patch.object(heartbeat, "tip_of", answered):
            self.assertIn("push was refused", heartbeat.send("heartbeat"))
        self.check_ended(ago())
        self.at_push("true")
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "W")

    def test_accepted_push_is_found_after_the_sender_stops(self):
        real = heartbeat.git

        def stops(*args, **kwargs):
            got = real(*args, **kwargs)
            if args[0] == "push" and got[0] == 0:
                raise heartbeat.Over("after the push")
            return got

        self.check_ended(ago(days=1), standing=True)
        with patch.object(heartbeat, "git", stops), self.assertRaises(heartbeat.Over):
            heartbeat.send("heartbeat")
        self.assertEqual(self.outside()["call_sent"], "W")
        self.publish(ago(hours=12), "-")
        self.check_ended(ago(), sent=True)
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "Y", "the branch already received the W")

    def test_wrong_clock_does_not_leave_a_weekly_finding(self):
        future = ago(days=-10)
        self.check_ended(future, standing=True)
        self.night(ago(minutes=1))
        self.at_push("exit 1")
        self.assertEqual(self.send()[0], 1)
        self.assertFalse((self.logs / "heartbeat-week" / future.isoformat()).exists(), "a check ahead of the clock never enters the outbox")
        self.at_push("true")
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "-")

    def test_weekly_finding_without_a_check_time_is_not_kept(self):
        (self.logs / "morning" / "last.json").write_text('{"standing": true}')
        self.night(ago(minutes=1))
        self.at_push("exit 1")
        self.assertIn("push was refused", self.send()[1])
        self.at_push("true")
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "-")

    def test_weekly_finding_already_on_the_branch(self):
        then = ago(days=1)
        self.publish(then, "W")
        self.check_ended(then, standing=True)
        self.assertIn("nothing new", self.send()[1])
        self.check_ended(ago())
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(self.outside()["call_sent"], "-", "the matching W was already visible on the branch")

    def test_only_a_matching_published_weekly_finding_is_a_receipt(self):
        for days, letter in ((3, "Y"), (1, "W")):
            with self.subTest(letter=letter):
                then = ago(days=days)
                self.publish(then - datetime.timedelta(seconds=int(letter == "W")), letter)
                self.check_ended(then, standing=True)
                self.assertEqual(self.send()[0], 0)
                self.assertEqual((self.outside()["call_sent"], self.outside()["check_ended"]), ("W", then.isoformat()))

    def test_received_week_stays_received_after_attempt_files_are_lost(self):
        then = ago(days=1)
        self.check_ended(then, standing=True)
        self.assertEqual(self.send()[0], 0)
        week = self.logs / "heartbeat-week" / then.isoformat()
        for attempt in week.glob("*"):
            if attempt.name != "sent":
                attempt.unlink()
            else:
                attempt.write_bytes(b"\xff")
        self.publish(then, "Y")
        self.assertEqual(self.send()[0], 0)
        self.assertNotEqual(self.outside()["call_sent"], "W")


class InNobodysWay(Checkout):
    def test_refused_heartbeat_beside_a_night_with_results(self):
        self.at_push("echo this is why >&2; seq 900 >&2; exit 1")
        self.night(ago(hours=3))
        self.check_ended(ago(minutes=1))
        self.assertRegex(self.results("2\n"), r"^pushed bench ")
        state = self.main_state()
        code, words = self.send()
        self.assertEqual((code, self.commits()), (1, 1), words)
        self.assertIn("not sent: the push was refused: this is why 1 2 3", words)
        self.assertEqual(self.main_state(), state)
        self.assertRegex(self.results("3\n"), r"^pushed bench ")
        self.assertEqual(self.run_git(self.origin, "show", "main:a"), "3")

    def test_heartbeat_that_goes_out_changes_nothing_of_main(self):
        self.check_ended(ago(minutes=1))
        state = self.main_state()
        self.assertEqual(self.send()[0], 0)
        self.assertEqual((self.main_state(), self.commits()), (state, 2))
        self.assertRegex(self.results("2\n"), r"^pushed bench ")

    def test_results_go_out_while_the_heartbeat_is_being_pushed(self):
        there, go = os.path.join(self.tmp.name, "there"), os.path.join(self.tmp.name, "go")
        self.at_push(f"touch {there}; while [ ! -e {go} ] && [ -d {self.tmp.name} ]; do sleep 0.1; done")
        self.check_ended(ago(minutes=1))
        p = self.start()
        end = time.monotonic() + 60
        while not os.path.exists(there) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(there))
        self.assertRegex(self.results("2\n"), r"^pushed bench ")
        self.assertIsNone(p.poll())
        pathlib.Path(go).touch()
        out, _ = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, out)
        self.assertNotEqual(self.outside()["check_ended"], "-")
        self.assertEqual(self.run_git(self.origin, "show", "main:a"), "2")

    def test_two_sends_at_once(self):
        self.at_push("sleep 1")
        self.check_ended(ago(minutes=2))
        first = self.start()
        time.sleep(0.3)
        self.night(ago(minutes=1))
        second = self.start()
        for p in (first, second):
            out, _ = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, out)
        got = self.outside()
        self.assertNotIn("-", (got["check_ended"], got["night_started"]))
        self.assertIn(self.commits(), (2, 3))

    def test_a_faster_send_of_another_checkout_is_not_written_over(self):
        now, beside = ago(seconds=0), []
        real = heartbeat.commit_on

        def slow(tip, files, subject):
            if not beside:
                beside.append(real(tip, {heartbeat.FILE: heartbeat.text_of({"check_ended": "-", "call_sent": "-",
                                                                                  "night_started": now.isoformat()})}, "x")[0])
                self.git("push", "-q", "origin", f"{beside[0]}:{REF}")
            return real(tip, files, subject)
        self.check_ended(now)
        with patch.object(heartbeat, "commit_on", slow):
            self.assertRegex(heartbeat.send("heartbeat"), "^sent: ")
        self.assertEqual((self.outside()["check_ended"], self.outside()["night_started"]), (now.isoformat(), now.isoformat()))
        self.assertEqual(self.commits(), 3)

    def test_a_file_of_another_form_is_put_right(self):
        tip = self.run_git(self.origin, "rev-parse", REF)
        self.git("fetch", "-q", "origin")
        bad = heartbeat.commit_on(tip, {heartbeat.FILE: '{"form": 1}\n'}, "x")[0]
        self.git("push", "-q", "origin", f"{bad}:{REF}")
        self.check_ended(ago(minutes=1))
        self.assertEqual(self.send()[0], 0)
        self.assertEqual(set(self.outside()), {"form", "check_ended", "call_sent", "night_started"})

    def test_nothing_new_is_no_commit(self):
        self.check_ended(ago(minutes=1))
        self.assertEqual([self.send()[0], self.send()[0]], [0, 0])
        self.assertEqual(self.commits(), 2)

    def test_every_commit_has_the_same_words(self):
        for minutes in (3, 2):
            self.check_ended(ago(minutes=minutes))
            self.send()
        self.assertEqual(self.run_git(self.origin, "log", "--format=%B%x00", REF).split("\0")[:-1], ["Heartbeat\n", "\nHeartbeat\n", "\nHeartbeat\n"])

    def test_off_without_its_key_and_where_the_checkout_pushes_nothing(self):
        self.check_ended(ago(minutes=1))
        for key in (None, "main", "../x"):
            self.keys(heartbeat_branch=key)
            self.assertEqual(self.send(), (0, ""))
        self.keys()
        (self.top / "ops" / "autopilot" / "switch.local.json").write_text('{"push_bench": false}')
        self.assertEqual(self.send(), (0, ""))
        self.assertEqual(self.commits(), 1)

    def test_a_branch_that_is_missing_or_holds_something_else_stays_as_it_is(self):
        self.check_ended(ago(minutes=1))
        self.keys(heartbeat_branch="other")
        self.assertIn("begun by hand", self.send()[1])
        self.git("push", "-q", "origin", "main:refs/heads/other")
        self.assertIn("holds more than", self.send()[1])
        self.assertEqual(self.run_git(self.origin, "rev-parse", "refs/heads/other"), self.git("rev-parse", "main"))

    def test_origin_that_does_not_answer(self):
        self.git("remote", "set-url", "origin", self.tmp.name + "/gone")
        clock, slept = self.clock()
        with clock:
            self.assertIn("origin does not answer", heartbeat.run())
        self.assertEqual(slept, [300, 300])

    def timing(self, holds=True):
        lock = pathlib.Path(self.tmp.name, "timing")
        lock.write_text(f"a run pid {os.getpid()}\n" if holds else "")
        self.keys(mac_timing_lock=str(lock))

    def test_goes_out_in_the_first_free_moment_between_two_timing_runs(self):
        self.timing()
        self.check_ended(ago(minutes=1))
        clock, slept = self.clock(lambda slept: self.timing(holds=False) if len(slept) == 600 else None)
        with clock:
            self.assertRegex(heartbeat.run(), "^sent: ")
        self.assertEqual(len(slept), 600)
        self.assertFalse((self.logs / "heartbeat.log").exists())

    def test_two_mornings_with_five_hours_of_timing_each_go_out_all_the_same(self):
        for day in (1, 0):
            self.timing()
            clock, slept = self.clock(lambda slept: self.timing(holds=False) if sum(slept) >= 5 * 3600 else None)
            self.check_ended(ago(days=day, minutes=1))
            with clock, patch.object(heartbeat, "POLL_S", 60):
                self.assertRegex(heartbeat.run(), "^sent: ")
            self.assertEqual(sum(slept), 3 * 3600)
            self.assertEqual((self.logs / "heartbeat.log").read_text().count("sending now, beside a timing run"), 2 - day)
            self.assertLess(ago(days=day) - datetime.datetime.fromisoformat(self.outside()["check_ended"]), datetime.timedelta(minutes=5))
        self.assertEqual(self.commits(), 3)

    def test_nothing_waits_for_a_sender_that_waits(self):
        """The real check, by its guard and with its output read through a pipe, ends while the sender still looks for a moment."""
        self.timing()
        self.night(ago(hours=3))
        p = subprocess.run([sys.executable, str(self.top / "scripts" / "night_report_guard.py")], cwd=self.top, capture_output=True,
                           text=True, timeout=100)
        self.assertEqual(p.returncode, 1)               # this checkout has no schedule: the check breaks, and says so
        self.assertTrue((self.logs / "morning" / "FAILED").exists())
        self.assertEqual(self.commits(), 1)
        self.timing(holds=False)
        self.wait_for_send()
        self.assertEqual(self.outside()["night_started"], (self.logs / job.NIGHT_BEGAN).read_text().strip())

    def test_a_timing_run_that_died_holds_nothing(self):
        gone = subprocess.Popen(["true"])
        gone.wait()
        self.timing()
        pathlib.Path(self.tmp.name, "timing").write_text(f"a run pid {gone.pid}\n")
        self.assertFalse(heartbeat.timing_run())
        self.timing()
        self.assertTrue(heartbeat.timing_run())
        self.keys()
        self.assertFalse(heartbeat.timing_run())

    def test_ends_by_itself_also_out_of_a_push_that_hangs(self):
        self.at_push("sleep 100")
        self.check_ended(ago(minutes=1))
        with patch.object(heartbeat, "LIMIT_S", 3):
            began = time.monotonic()
            self.assertEqual(heartbeat.main(["--send"]), 1)
        self.assertLess(time.monotonic() - began, 70)
        self.assertIn("not sent: Over", (self.logs / "heartbeat.log").read_text())
        self.assertLessEqual(heartbeat.LIMIT_S, 3.5 * 3600)

    def test_the_check_ends_as_before_when_the_sender_is_missing_and_a_look_sends_nothing(self):
        with patch.object(night_report, "Probes", lambda *_, asks_nobody=night_report.Probes({}): asks_nobody), patch.object(night_report, "build", lambda *_: facts()):
            with patch.object(night_report, "ROOT", self.tmp.name + "/nowhere"):
                self.assertEqual(night_report.main([]), 0)
            with patch.object(night_report, "send_heartbeat") as sent:
                self.assertEqual(night_report.main(["--print-only"]), 0)
                sent.assert_not_called()

    def test_no_post_and_no_firing_takes_it_for_a_sitting(self):
        for line in (f"{sys.executable} {ROOT}/scripts/heartbeat.py --send", "python3 scripts/heartbeat.py --send"):
            self.assertIsNone(post.driver_script(line))


class NightsStart(unittest.TestCase):
    SLOTS = {"slots": [{"at": "02:00"}, {"at": "05:30"}, {"at": "02:00", "only": "phone"}],
             "devices": {"phone": {"platform": "android"}}}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.logs = os.path.join(self.tmp.name, "logs")
        os.mkdir(self.logs)
        self.schedule = os.path.join(self.tmp.name, "schedule.json")
        for p in (patch.object(job, "LOG_DIR", self.logs), patch.object(job, "SCHEDULE", self.schedule)):
            p.start()
            self.addCleanup(p.stop)

    def began(self, at, only=None, dry=False, schedule=None):
        job.night_began(self.SLOTS, types.SimpleNamespace(started_at=datetime.datetime.fromisoformat(at), only=only, dry_run=dry,
                                                          schedule=schedule or self.schedule))
        path = pathlib.Path(self.logs, job.NIGHT_BEGAN)
        return path.read_text().strip()[:19] if path.exists() else None

    def test_a_firing_leaves_its_time_and_a_start_in_the_day_does_not(self):
        self.assertIsNone(self.began("2026-01-02T14:00:00"))
        self.assertIsNone(self.began("2026-01-02T01:59:00"))
        self.assertIsNone(self.began("2026-01-02T02:00:05", dry=True))
        self.assertIsNone(self.began("2026-01-02T02:00:05", schedule="/other.json"))
        self.assertIsNone(self.began("2026-01-02T05:30:05", only="phone"))
        self.assertEqual(self.began("2026-01-02T02:00:05"), "2026-01-02T02:00:05")
        self.assertEqual(self.began("2026-01-02T05:30:07"), "2026-01-02T05:30:07")
        self.assertEqual(self.began("2026-01-03T02:00:06", only="phone"), "2026-01-03T02:00:06")
        self.assertEqual(os.listdir(self.logs), [job.NIGHT_BEGAN])

    def test_the_sender_reads_the_file_the_job_writes(self):
        self.assertEqual((heartbeat.NIGHT_FILE, os.path.join(str(ROOT), heartbeat.LOGS)), (job.NIGHT_BEGAN, REAL_LOGS))

    def test_a_folder_that_takes_nothing_stops_no_night(self):
        with patch.object(job, "LOG_DIR", self.logs + "/none"), patch.object(job, "log") as said:
            self.assertIsNone(self.began("2026-01-02T02:00:05"))
        self.assertIn("not noted", said.call_args[0][0])

    def test_the_job_says_it_first_and_the_evening_step_does_not(self):
        with open(self.schedule, "w") as fh:
            json.dump(self.SLOTS, fh)
        order = []
        quiet = ("register_devices", "check_parts", "check_extra_catalogs", "check_release_by", "check_slots", "check_send_limit",
                 "check_no_send", "open_log")
        for p in (*(patch.object(job, n, lambda *a, **k: None) for n in quiet),
                  patch.object(job, "night_began", lambda *_: order.append("began")),
                  patch.object(job, "own_firing", lambda *_: order.append("firing") or 0),
                  patch.object(job, "evening_send", lambda *_: order.append("evening") or 0)):
            p.start()
            self.addCleanup(p.stop)
        for more, want in (([], ["began", "firing"]), (["--evening-send"], ["evening"])):
            order.clear()
            with patch.object(sys, "argv", ["dashboard_job.py", "auto", "--only", "phone", "--schedule", self.schedule, *more]):
                self.assertEqual(job.main(), 0)
            self.assertEqual(order, want)


if __name__ == "__main__":
    unittest.main()

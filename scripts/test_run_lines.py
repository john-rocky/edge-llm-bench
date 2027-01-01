#!/usr/bin/env python3
"""Device-free checks of the lines of the nights (scripts/run_lines.py, docs/morning-check-v1.md "One line per night"): made-up ledgers
and session files in a temp dir, the real job's notes, the real sender with a local bare remote.

  python3 scripts/test_run_lines.py
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["TZ"] = "Asia/Tokyo"         # the nights below are of a computer nine hours ahead of UTC
time.tzset()
import dashboard_job as job  # noqa: E402
import heartbeat  # noqa: E402
import night_report as night  # noqa: E402
import run_lines  # noqa: E402

DEVICES = {"m4max": {"platform": "mac", "display": "Mac"}, "s26": {"platform": "android", "display": "A"}, "pixel8a": {"platform": "android", "display": "B"},
           "iphone18pro": {"platform": "iphone", "display": "C"}, "s26-ddp": {"platform": "ddp", "display": "D"}}
SLOTS = [{"at": "02:00", "device": "auto"}, *({"at": at, "device": "auto", "only": k} for k in ("s26", "pixel8a") for at in ("02:00", "05:30")),
         {"at": "05:30", "device": "auto", "only": "iphone18pro"}]
DAY = "2026-03-10"                      # the UTC day on which the night of March 11, Japan time, ends
MORNING = datetime.datetime(2026, 3, 12, 8, 31)     # the first check at which that day is over


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name)
        self.logs = self.top / "logs" / "dashboard-job"
        self.logs.mkdir(parents=True)
        (self.top / "ops").mkdir()
        self.keys(run_lines_from=DAY)
        (self.top / "schedule.json").write_text(json.dumps({"devices": DEVICES, "slots": SLOTS}))
        for p in (patch.object(job, "LOG_DIR", str(self.logs)), patch.object(job, "LOCAL_PATHS", str(self.top / "ops" / "local-paths.json")),
                  patch.object(job, "SCHEDULE", str(self.top / "schedule.json")), patch.object(night, "ROOT", str(self.top)), patch.object(job, "ROOT", str(self.top)),
                  patch.object(job, "register_devices", lambda *_: None), patch.object(job.device_ids, "merge", lambda *_: None),
                  patch.object(job, "cells_measured", lambda rel, cells, *a, **k: tuple({(cells, i): 1 for i in range(n)} for n in (9, self.with_number.get(cells, 4))))):
            p.start()
            self.addCleanup(p.stop)
        self.with_number, self.n = {}, 0
        (self.logs / "ledger.tsv").write_text("started\tended\tdevice\tcampaign\tverdict\treason\texit\tminutes\tattempt\n")

    def keys(self, **keys):
        (self.top / "ops" / "local-paths.json").write_text(json.dumps(keys))

    def note(self, what, device, at, by="schedule"):
        with open(self.logs / job.STARTED_BY, "a") as fh:
            fh.write(f"{at}\t{what}\t{device}\t{by}\n")

    def run_of(self, device, started="2026-03-11 02:00:05", ended="2026-03-11 06:30:00", verdict="OK", reason="ok", by="schedule", code=None, lists=("a",),
               session="COMPLETED", why="anchor nominal", admitted=True, end=True, name="a", folder=True):
        """A firing and its run, as they lie in the files: its notes, its ledger line, a session file per list."""
        if by:
            self.note("firing", device, started, by)
            self.note("line", device, started, by)
            if end:
                self.note("end", device, ended, by)
        with open(self.logs / "ledger.tsv", "a") as fh:
            fh.write("\t".join(map(str, (started, ended, device, f"results/raw/{started[:10]}-{job.DASHBOARD_CAMPAIGN}-{device}-{name}-x" if folder else "", verdict, reason, code if code is not None else {"OK": 0, "CONFIG": 2, "BUSY": 3, "ABORTED": 4, "DEVICE": 5, "TIMEOUT": 6}[verdict], 1, 1))) + "\n")
        for cells in lists:
            self.n += 1
            folder = self.top / "results" / "raw" / f"{ended[:10]}-{job.DASHBOARD_CAMPAIGN}-{device}-{self.n}-x"
            folder.mkdir(parents=True)
            (folder / "SESSION.json").write_text(json.dumps({"device_key": device, "cells": cells, "platform": DEVICES[device]["platform"], "device_identifier": "x", "phase": "payload",
                                                             "admitted": admitted, "verdict": session, "reason": why, "started": started, "ended": ended}))

    def lines(self, now=MORNING, there="", first=DAY):
        out, failed = run_lines.new_lines(first, there, now)
        self.assertEqual(failed, [])
        for ln in out:
            self.assertIsNotNone(run_lines.key_of(ln), ln)
        return out

    def one(self, now=MORNING):
        got = self.lines(now)
        self.assertEqual(len(got), 1, got)
        return got[0].split("\t")


class TheLine(Case):
    def test_a_night_that_started_and_ended_by_itself(self):
        self.with_number = {"a": 7, "b": 2}
        self.run_of("s26", lists=("a", "b"))
        self.run_of("pixel8a", ended="2026-03-11 07:58:00")
        self.run_of("iphone18pro", started="2026-03-11 05:30:04", ended="2026-03-11 08:10:00")
        self.assertEqual(self.lines(), [f"{DAY}\tlab phone\tschedule\tcomplete\t23"])

    def test_each_kind_of_machine_has_its_line(self):
        self.run_of("s26")
        self.run_of("m4max", ended="2026-03-11 02:30:00")
        self.run_of("s26-ddp", started="2026-03-11 06:40:00", ended="2026-03-11 07:50:00")
        self.assertEqual([ln.split("\t")[1] for ln in self.lines()], ["lab phone", "cloud phone", "Mac"])

    def test_the_day_is_that_of_the_end_in_utc_and_it_has_to_be_over(self):
        self.run_of("s26")
        self.assertEqual(self.lines(now=datetime.datetime(2026, 3, 11, 8, 31)), [])       # 23:31 UTC of that day
        self.assertEqual(self.one(now=datetime.datetime(2026, 3, 11, 9, 0))[0], DAY)

    def test_who_started_it(self):
        for by, want in (("schedule", "schedule"), ("person", "person"), (None, "person")):       # None: nothing says it
            with self.subTest(by):
                self.setUp()
                self.run_of("s26", by=by)
                self.run_of("pixel8a")
                self.assertEqual(self.one()[2:4], [want, "complete"])

    def test_a_line_of_the_ledger_that_the_job_did_not_write_itself_goes_with_its_firing(self):
        self.note("firing", "s26", "2026-03-11 02:00:05")
        self.run_of("s26", started="2026-03-11 02:00:04", by=None)
        self.assertEqual(self.one()[2], "schedule")

    def test_a_person_who_helped(self):
        self.run_of("s26")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(run_lines.main(["--helped", "lab phone", "--at", "2026-03-11 02:33"]), 0)
        self.assertIn(f"{DAY} (UTC) for lab phone", said.getvalue())
        self.run_of("m4max")
        self.assertEqual([ln.split("\t")[2] for ln in self.lines()], ["person", "schedule"])

    def test_a_run_by_hand_in_the_day_is_no_night(self):
        self.run_of("s26", started="2026-03-10 11:00:00", ended="2026-03-10 12:00:00", by="person")
        self.assertEqual(self.lines(), [])
        self.run_of("pixel8a", started="2026-03-10 13:00:00", ended="2026-03-10 14:00:00")       # one of the schedule's by day counts
        self.assertEqual(self.one()[2], "schedule")

    def test_a_list_that_was_given_back_and_one_that_ran_again(self):
        self.run_of("s26", session="LOST", why="given back early", admitted=False)
        self.assertEqual(self.one()[3:], ["stopped: no free hour", "0"])
        self.run_of("s26", started="2026-03-11 06:31:00", ended="2026-03-11 07:30:00")
        self.assertEqual(self.one()[3:], ["complete", "4"])      # the same list, by itself, in the same night

    def test_one_phone_that_was_not_there_is_not_hidden_by_the_others(self):
        self.run_of("s26")
        self.run_of("pixel8a", verdict="DEVICE", reason="28ABC not visible to adb: plug it in", lists=())
        self.assertEqual(self.one()[3:], ["stopped: not reachable", "4"])

    def test_a_phone_that_was_busy_first_and_ran_later(self):
        self.run_of("s26", ended="2026-03-11 02:01:00", verdict="BUSY", reason="device held by pid 1", lists=())
        self.assertEqual(self.one()[3], "stopped: no free hour")
        self.run_of("s26", started="2026-03-11 05:30:05")
        self.assertEqual(self.one()[3], "complete")

    def test_a_later_firing_that_found_the_phone_busy_takes_nothing_from_lists_that_ended(self):
        self.run_of("s26", ended="2026-03-11 05:00:00")
        self.run_of("s26", started="2026-03-11 05:30:05", ended="2026-03-11 05:30:09", verdict="BUSY", reason="device held by pid 1", lists=())
        self.assertEqual(self.one()[3:], ["complete", "4"])

    def test_a_later_firing_that_failed_before_its_list_is_not_hidden_by_the_first(self):
        for verdict, reason, want in (("DEVICE", "28ABC not visible to adb: plug it in", "not reachable"), ("CONFIG", "b.cells: No such file", "file missing"),
                                      ("TIMEOUT", "anchor phase timed out", "time limit"), ("ABORTED", "anchor-thermal", "too warm")):
            with self.subTest(verdict):
                self.setUp()
                self.run_of("s26", ended="2026-03-11 04:00:00")
                self.run_of("s26", started="2026-03-11 05:30:05", ended="2026-03-11 05:31:00", verdict=verdict, reason=reason, lists=())
                self.assertEqual(self.one()[3:], [f"stopped: {want}", "4"])

    def test_a_first_firing_that_failed_and_a_second_that_ran(self):
        self.run_of("s26", ended="2026-03-11 02:01:00", verdict="DEVICE", reason="28ABC not visible to adb", lists=())
        self.run_of("s26", started="2026-03-11 05:30:05", ended="2026-03-11 07:00:00")
        self.assertEqual(self.one()[3:], ["complete", "4"])

    def test_on_the_mac_each_run_is_a_list_of_its_own(self):
        def night(first, second):
            self.setUp()
            self.run_of("m4max", ended="2026-03-11 02:20:00", **{"verdict": "ABORTED", "reason": "aborted", "lists": (), **first})
            self.run_of("m4max", started="2026-03-11 02:30:00", ended="2026-03-11 03:30:00", **second)
            return self.one()[1:]
        self.assertEqual(night({"name": "a-anchor"}, {"name": "b", "lists": ("b",)}), ["Mac", "schedule", "stopped: cause not known", "4"])
        self.assertEqual(night({"verdict": "DEVICE", "reason": "the runner did not start"}, {"name": "b", "lists": ("b",)})[2], "stopped: engine did not start")
        self.assertEqual(night({"name": "a-anchor"}, {}), ["Mac", "schedule", "complete", "4"])      # the same list again, to its end
        self.assertEqual(night({"name": "a-anchor"}, {"name": "a-r2"})[2], "complete")       # its second run of the day has a folder of its own
        self.assertEqual(night({"name": "a-r2-anchor"}, {"name": "a-r3"})[2], "complete")
        self.assertEqual(night({"name": "a-r2-anchor"}, {"name": "b-r2", "lists": ("b",)})[2], "stopped: cause not known")
        self.assertEqual(night({"lists": ("a",), "session": "ABORTED"}, {"name": "a2"}), ["Mac", "schedule", "complete", "4"])       # by its list, whatever the folder's name
        self.assertEqual(night({"lists": ("a",), "session": "ABORTED"}, {"name": "b", "lists": ("b",)})[2:], ["stopped: cause not known", "8"])

    def test_a_list_that_found_the_mac_busy_is_not_hidden_by_another_that_ended(self):
        for reason in ("a Mac capture is already running", "release_by 08:00: the anchor phase (~9m) and a (~2h) would end 09:00; nothing started"):
            for busy in ("02:00", "04:00"):
                with self.subTest(reason=reason, busy=busy):
                    self.setUp()
                    self.run_of("m4max", started=f"2026-03-11 {busy}:05", ended=f"2026-03-11 {busy}:09", verdict="BUSY", reason=reason, lists=())
                    self.run_of("m4max", started="2026-03-11 02:10:00", ended="2026-03-11 03:30:00", name="b", lists=("b",))
                    self.assertEqual(self.one()[1:], ["Mac", "schedule", "stopped: no free hour", "4"])

    def test_a_mac_run_that_failed_after_its_list(self):
        self.run_of("m4max", verdict="ABORTED", reason="aborted")
        self.assertEqual(self.one()[3:], ["stopped: cause not known", "4"])

    def test_what_the_shared_firing_says_of_a_phone(self):
        self.run_of("s26")
        self.run_of("auto", ended="2026-03-11 02:01:00", verdict="BUSY", reason="busy: s26", lists=())
        self.assertEqual(self.one()[3:], ["complete", "4"])         # its own firing was at it
        self.run_of("auto", started="2026-03-11 05:30:04", ended="2026-03-11 05:31:00", verdict="BUSY", reason="busy: s26, pixel8a", lists=())
        self.assertEqual(self.one()[3:], ["stopped: no free hour", "4"])     # the second one measured nothing
        self.setUp()
        self.run_of("auto", ended="2026-03-11 02:01:00", verdict="DEVICE", reason="s26 not visible to adb", lists=())
        self.run_of("s26", started="2026-03-11 05:30:05", ended="2026-03-11 07:00:00")
        self.assertEqual(self.one()[3:], ["complete", "4"])

    def test_the_first_reason_is_said(self):
        self.run_of("s26", ended="2026-03-11 02:01:00", verdict="DEVICE", reason="28ABC not visible to adb", lists=())
        self.run_of("s26", started="2026-03-11 05:30:05", ended="2026-03-11 06:30:00", verdict="TIMEOUT", reason="anchor phase timed out", lists=())
        self.assertEqual(self.one()[3:], ["stopped: not reachable", "0"])

    def test_a_firing_that_wrote_its_line_and_not_its_end(self):
        self.run_of("s26", end=False)
        self.assertEqual(self.one()[2:], ["schedule", "complete", "4"])

    def test_one_that_a_person_started_at_night_and_that_vanished(self):
        self.note("firing", "s26", "2026-03-11 02:20:00", "person")
        self.assertEqual(self.one()[2:], ["person", "stopped: cause not known", "0"])

    def test_a_row_that_was_measured_twice_counts_once(self):
        self.with_number = {"a": 9, "b": 3}
        self.run_of("s26", ended="2026-03-11 04:00:00", verdict="TIMEOUT", reason="timeout", session="TIMEOUT")
        self.run_of("s26", started="2026-03-11 05:30:05", lists=("a", "b"))
        self.run_of("pixel8a")
        self.assertEqual(self.one()[3:], ["complete", "21"])       # 9 and 3 here, 9 there

    def test_a_list_outside_the_checkout(self):
        self.with_number = {os.path.expanduser("~") + "/work/a.cells": 6}
        self.run_of("s26", lists=("/Users/USER/work/a.cells",))
        self.assertEqual(self.one()[4], "6")

    def test_a_timer_that_never_came_is_not_hidden_by_another_phone(self):
        self.run_of("s26")
        self.assertEqual(self.one()[3], "complete")          # no other timer ever came: nobody switched them on yet
        self.note("firing", "pixel8a", "2026-03-10 02:00:05", "person")
        self.assertEqual(self.one()[3], "complete")
        self.note("firing", "pixel8a", "2026-03-10 02:00:05")
        self.assertEqual(self.one()[3:], ["stopped: did not start", "4"])
        self.keys(run_lines_from=DAY, phones_lent="pixel8a")
        self.assertEqual(self.one()[3], "complete")
        self.keys(run_lines_from=DAY)
        self.note("firing", "auto", "2026-03-11 02:00:04")       # the shared firing came: it takes a phone whose own is switched off
        self.assertEqual(self.one()[3], "complete")

    def test_a_run_by_day_is_no_part_of_the_night(self):
        self.run_of("s26")
        self.run_of("pixel8a", started="2026-03-11 08:05:06", ended="2026-03-11 08:50:00", by="by day")
        self.assertEqual(self.lines(), [f"{DAY}\tlab phone\tschedule\tcomplete\t4"])
        self.note("firing", "pixel8a", "2026-03-10 02:00:05")         # nor does it stand in for a timer of the night that did not come
        self.assertEqual(self.one()[2:], ["schedule", "stopped: did not start", "4"])

    def test_the_mac_s_timer_is_the_shared_one(self):
        self.note("firing", "auto", "2026-03-10 02:00:04")
        self.assertEqual([ln.split("\t")[1:4] for ln in self.lines()], [["lab phone", "schedule", "stopped: did not start"], ["Mac", "schedule", "stopped: did not start"]])
        self.note("firing", "auto", "2026-03-11 02:00:04")
        self.assertEqual(self.lines(), [])       # it came and had nothing to do

    def test_a_run_without_its_records_has_no_line_yet(self):
        self.run_of("s26", lists=())
        out, failed = run_lines.new_lines(DAY, "", MORNING)
        self.assertEqual((out, failed), ([], [f"{DAY} lab phone: ValueError: the records of the run of s26 at 2026-03-11 02:00 are not here"]))

    def test_a_line_that_says_nothing_ran_holds_no_night_back(self):
        self.run_of("s26", lists=("a", "b"))
        self.run_of("s26", started="2026-03-11 06:30:02", ended="2026-03-11 06:30:09", reason="gap: page of 2026-03-10: a -: no time left tonight", lists=(), folder=False)
        self.run_of("iphone18pro", started="2026-03-11 05:30:04", ended="2026-03-11 08:10:00")
        self.run_of("iphone18pro", started="2026-03-11 08:10:03", ended="2026-03-11 08:10:03", reason="gap: nothing run: only on the Android phones", lists=(), folder=False)
        self.assertEqual(self.lines(), [f"{DAY}\tlab phone\tschedule\tcomplete\t12"])

    def test_the_words_of_the_week_on_rented_phones_are_known(self):
        sys.path.insert(0, os.path.join(run_lines.ROOT, "scripts", "cloud_week"))
        import week
        self.assertEqual(set(run_lines.WEEK_STOPPED), {*week.WORDS.values(), "by hand"} - {week.WORDS[0]})

    def test_the_first_cloud_week_line_restores_an_empty_header(self):
        sys.path.insert(0, os.path.join(run_lines.ROOT, "scripts", "cloud_week"))
        import week
        ledger = self.top / "runs.tsv"
        ledger.touch()
        store = week.Folder(self.top)
        run = SimpleNamespace(s={"results": self.top}, claim={"devices": [week.settings.THIS_MAC]},
                              store=store, run="01", log=self.fail)
        week.Week.run_line(run, {"mac": {"rows": 1}}, 0, False)
        run.run = "02"
        week.Week.run_line(run, {"mac": {"rows": 2}}, 0, False)
        head, *rows = ledger.read_text().splitlines()
        self.assertEqual(head, week.RUN_HEAD)
        self.assertEqual([line.split("\t")[1:] for line in rows],
                         [["Mac", "schedule", "complete", "1"], ["Mac", "schedule", "complete", "2"]])

    def test_every_reason_is_a_word_of_the_list(self):
        for verdict, words, want in (("BUSY", "CPU frequency capped (charge/thermal throttle): 1440/2400 MHz", "too warm"), ("BUSY", "busy: s26", "no free hour"),
                                     ("BUSY", "release_by 08:00: the anchor phase (~9m) and b (~2h) would end 09:00; nothing started", "no free hour"),
                                     ("DEVICE", "phone is locked: a headless launch is refused", "not reachable"), ("DEVICE", "no record (exit 1)", "cause not known"),
                                     ("TIMEOUT", "timeout; release_by 08:00: not started, left for a later firing", "time limit"), ("TIMEOUT", "anchor phase timed out", "time limit"),
                                     ("ABORTED", "aborted", "cause not known"), ("CONFIG", "schedule unreadable, the job does not start with it", "file missing"),
                                     ("DEVICE", "the runner did not start", "engine did not start"), ("ABORTED", "", "cause not known")):
            self.assertEqual(run_lines.why(verdict, words), want, words)
            self.assertIn(want, run_lines.STOPPED)

    def test_a_night_that_never_began(self):
        self.note("firing", "s26", "2026-03-09 02:00:05")
        self.assertEqual(self.lines(), [f"{DAY}\tlab phone\tschedule\tstopped: did not start\t0"])
        self.keys(phones_lent="s26, pixel8a iphone18pro")
        self.assertEqual(self.lines(), [])

    def test_nothing_is_said_of_nights_before_the_first_note(self):
        self.assertEqual(self.lines(), [])

    def test_a_week_that_is_done_has_no_line(self):
        self.note("firing", "s26", "2026-03-11 02:00:05")
        self.note("end", "s26", "2026-03-11 02:00:09")
        self.assertEqual(self.lines(), [])

    def test_a_firing_that_vanished(self):
        self.note("firing", "s26", "2026-03-11 02:00:05")
        self.assertEqual(self.one()[2:], ["schedule", "stopped: cause not known", "0"])
        ledger = (self.logs / "ledger.tsv").read_text()
        self.run_of("s26", ended="2026-03-11 04:10:00", by=None)
        (self.logs / "ledger.tsv").write_text(ledger)       # its first list ended before that and is counted
        self.assertEqual(self.one()[2:], ["schedule", "stopped: cause not known", "4"])

    def test_one_by_hand_that_vanished_in_the_day_is_no_night(self):
        self.note("firing", "s26", "2026-03-10 13:00:05", "person")
        self.assertEqual(self.lines(), [])

    def test_what_was_not_admitted_has_no_number(self):
        self.run_of("s26", admitted=False)
        self.assertEqual(self.one()[3:], ["complete", "0"])

    def test_one_that_cannot_be_made_costs_itself_alone_and_comes_later(self):
        self.run_of("s26")
        self.run_of("m4max")
        real = run_lines.Nights.numbers

        def numbers(nights, name, d):
            if d["device_key"] == "s26":
                raise OSError("a file is gone")
            return real(nights, name, d)
        with patch.object(run_lines.Nights, "numbers", numbers):
            out, failed = run_lines.new_lines(DAY, "", MORNING)
        self.assertEqual(([ln.split("\t")[1] for ln in out], failed), (["Mac"], [f"{DAY} lab phone: OSError: a file is gone"]))
        there = "\n".join((run_lines.HEAD, *out))
        self.assertEqual(self.lines(there=there, now=MORNING + datetime.timedelta(days=1))[0], f"{DAY}\tlab phone\tschedule\tcomplete\t4")
        self.assertNotIn(DAY, "".join(self.lines(there=there, now=MORNING + datetime.timedelta(days=8))))     # a week later it stays out


class TheFile(Case):
    def main(self, *args):
        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return MORNING
        with contextlib.redirect_stdout(io.StringIO()) as out, patch.object(run_lines.datetime, "datetime", Clock):
            code = run_lines.main(list(args))
        return code, out.getvalue().strip()

    def test_the_same_day_and_machine_only_once_and_a_line_that_stands_stays(self):
        self.run_of("s26")
        path = self.logs / run_lines.NIGHTS
        self.assertEqual(self.main("--show"), (0, f"{DAY}\tlab phone\tschedule\tcomplete\t4"))
        self.assertFalse(path.exists())
        self.assertEqual(self.main("--write"), (0, "1 new"))
        first = path.read_text()
        self.assertEqual(first, f"{run_lines.HEAD}\n{DAY}\tlab phone\tschedule\tcomplete\t4\n")
        self.run_of("pixel8a", verdict="TIMEOUT", reason="timeout", lists=())        # what comes to light later changes nothing
        self.assertEqual((self.main("--write"), path.read_text()), ((0, ""), first))

    def test_off_without_a_first_day(self):
        self.run_of("s26")
        for keys in ({}, {"run_lines_from": "yes"}):
            self.keys(**keys)
            code, words = self.main("--write")
            self.assertEqual((code, words.startswith("off"), (self.logs / run_lines.NIGHTS).exists()), (0, True, False))

    def test_the_form(self):
        good = f"{DAY}\tlab phone, Mac\tperson\tstopped: too warm\t12"
        self.assertEqual(run_lines.key_of(good), (DAY, "lab phone, Mac"))
        for bad in (good + "\t", good + " ", good.replace("Mac", "lab phone"), good.replace("too warm", "warm"), good.replace("person", "Somebody"), good.replace("12", "12000"), run_lines.HEAD, ""):
            self.assertIsNone(run_lines.key_of(bad), bad)
        text, new, odd = run_lines.added("", f"{run_lines.HEAD}\n{good}\n{good}\nfree words\n")
        self.assertEqual((text, new, odd), (f"{run_lines.HEAD}\n{good}\n", 1, 1))
        self.assertEqual(run_lines.added(text, good.replace("12", "13")), (text, 0, 0))

    def test_the_readme_links_to_the_watch_and_the_run_logs(self):
        cell = next(line for line in (ROOT / "README.md").read_text().splitlines() if "how do I see that it ran?" in line)
        for path in ("actions/workflows/still-measuring.yml", "tree/heartbeat"):
            self.assertIn(f"](https://github.com/john-rocky/edge-llm-bench/{path})", cell)

    def test_the_weekly_guides_and_the_commit_instructions(self):
        table = (ROOT / "README.md").read_text().split("\n## ")[0].splitlines()
        for question in ("Can this run every week", "Can it measure by itself"):
            row = next(line for line in table if question in line)
            for guide in ("weekly-on-your-mac.md", "cloud-week.md"):
                self.assertIn(f"](docs/{guide})", row)
                self.assertTrue((ROOT / "docs" / guide).is_file())
        self.assertIn("repository owner's computer", row)
        cloud = (ROOT / "docs/cloud-week.md").read_text().splitlines()
        self.assertIn("](weekly-on-your-mac.md)", next(line for line in cloud if "your Mac alone" in line))
        before = "\n".join(cloud).split("git commit -m")[0]
        for key in ("user.name", "user.email"):
            self.assertIn(f"git config --global {key}", before, "before the first commit")

    def test_both_programs_name_the_same_files(self):
        self.assertEqual(heartbeat.LINES, run_lines.FILES)


class TheJob(unittest.TestCase):
    """The job's own notes of who started it."""
    SCHEDULE = {"slots": [*SLOTS, {"weekday": "tue", "at": "04:00", "device": "auto", "only": "pc"}],
                "devices": {"s26": {"spare_at": "04:00"}, "pc": {"release_mornings": {"on": True}}}}

    def who(self, at, label=None, device="auto", only="s26", from_firing=False, began=None, by_day=False):
        args = argparse.Namespace(device=device, only=only, from_firing=from_firing, by_day=by_day, started_at=datetime.datetime(2026, 3, 11, *at))
        env = {**({"XPC_SERVICE_NAME": label} if label else {}), **({job.BEGAN_ENV: began} if began else {})}
        with patch.dict(os.environ, env):
            if not label:
                os.environ.pop("XPC_SERVICE_NAME", None)
            return job.started_by(self.SCHEDULE, args)

    def test_only_a_timer_at_its_time_is_the_schedule(self):
        own = job.firing_label("s26")
        self.assertEqual(self.who((2, 0, 5), own), "schedule")
        self.assertEqual(self.who((2, 0, 5), job.firing_label(), only=None), "schedule")
        for words, got in {"no timer": self.who((2, 0, 5)), "a terminal": self.who((2, 0, 5), "0"), "another program's timer": self.who((2, 0, 5), "com.example.x"),
                           "started again later": self.who((2, 40), own), "at noon": self.who((12, 0), own), "by its key": self.who((2, 0, 5), own, device="s26", only=None)}.items():
            self.assertEqual(got, "person", words)
        self.assertEqual(self.who((2, 21), own, began="2026-03-11 02:00:04"), "schedule")      # it brought its checkout forward first
        self.assertEqual(self.who((3, 10), device="m4max", only=None, from_firing=True), "schedule")      # out of the timing queue
        self.assertEqual(self.who((4, 0, 5), job.firing_label("pc"), only="pc"), "schedule")      # a release morning, on a day without a slot
        self.assertEqual(self.who((4, 0, 5), own), "schedule")      # the spare start of a phone
        self.assertEqual(self.who((4, 0, 5)), "person")

    def test_a_spare_start_and_the_slot_behind_it(self):
        """It takes the week's runs alone and waits for nobody. Over before the next slot it ends there; the start of a slot that came meanwhile
        was dropped by launchd, so that slot's whole turn follows, as of the slot's time. A phone that is gone then is asked for again."""
        own, now, did, naps = job.firing_label("s26"), datetime.datetime.now(), [], []
        clock = lambda hours: f"{now + datetime.timedelta(hours=hours):%H:%M}"
        early = {"slots": [{"at": clock(2), "device": "auto", "only": "s26"}], "devices": {"s26": {"spare_at": clock(0)}}}
        late = {"slots": [{"at": clock(0), "device": "auto", "only": "s26"}], "devices": {"s26": {"spare_at": clock(-2)}}}
        long_ago, clock_now, passed = datetime.datetime(2026, 3, 11, 2, 0, 5), time.time, [0]
        for state, tries in (("busy", 9), ("not-ready", 1)):
            for schedule, at, began, label, turns in ((early, now, None, own, [1]), (early, now, None, own, [9]), (self.SCHEDULE, long_ago, None, own, [0]),
                                                      (early, now, None, None, [0]), (late, now, f"{now - datetime.timedelta(hours=2):%F %T}", own, [0])):
                args = argparse.Namespace(device="auto", only="s26", from_firing=False, by_day=False, cells=None, no_retake=False, started_at=at)
                did.clear(), naps.clear()
                passed[0] = 0
                with self.subTest(state=state, at=at, label=label, began=began, turns=turns), contextlib.ExitStack() as hold:
                    hold.enter_context(patch.object(job.time, "time", lambda: clock_now() + passed[0]))
                    hold.enter_context(patch.dict(os.environ, {"XPC_SERVICE_NAME": label or "0", **({job.BEGAN_ENV: began} if began else {})}))
                    for name in ("take_owed", "after_phone"):
                        hold.enter_context(patch.object(job, name, lambda *_, name=name, **k: did.append(name)))
                    for name in ("repeat_moved", "older_beside", "gap_fill"):
                        hold.enter_context(patch.object(getattr(job, name), "firing", lambda *_, name=name, **k: did.append(name) or True))
                    for name in ("choose_lock", "choose_unlock", "log_report", "log", "ledger", "newer_app", "pair_waits"):
                        hold.enter_context(patch.object(job, name))
                    hold.enter_context(patch.object(job, "resolve_device", side_effect=lambda *_, **k: did.append(("week", k["retakes"])) or passed.__setitem__(0, 7200 * (turns == [9])) or (None, None, [{"state": state, "detail": "x"}])))
                    hold.enter_context(patch.object(job.time, "sleep", naps.append))
                    self.assertEqual(job.own_firing(schedule, args), job.EXIT_BUSY if state == "busy" else job.EXIT_DEVICE)
                    spare = [("week", {}), "after_phone"]
                    slot = lambda n: ["take_owed", "repeat_moved", *[("week", None)] * n, "repeat_moved", "after_phone"]
                    self.assertEqual(did, spare if turns == [1] else spare + slot(9) if turns == [9] else slot(tries))
                    self.assertEqual(len(naps), 0 if turns == [1] else 8 if turns == [9] else tries - 1)
                    self.assertEqual(bool(getattr(args, "spare", None)), turns == [1])
                    if turns == [9]: self.assertEqual(f"{args.started_at:%H:%M}", clock(2))      # so its phone goes back when that slot's does

    def test_a_spare_start_makes_no_second_try_after_an_abort(self):
        dev, naps = {"platform": "android"}, []
        for spare, waits in ((None, 1), (datetime.datetime(2026, 3, 11, 5, 30), 0)):
            args = argparse.Namespace(only="s26", cells=None, no_retake=True, started_at=datetime.datetime(2026, 3, 11, 4, 0, 5), spare=spare)
            naps.clear()
            with self.subTest(spare=spare), contextlib.ExitStack() as hold:
                for name in ("choose_lock", "choose_unlock", "log_report", "log", "ledger", "open_log", "_unlock", "leave_post", "after_phone"):
                    hold.enter_context(patch.object(job, name))
                hold.enter_context(patch.object(job, "device_lock", return_value=None))
                hold.enter_context(patch.object(job, "resolve_device", return_value=("s26", dev, [])))
                hold.enter_context(patch.object(job, "attempt", return_value=(job.EXIT_ABORTED, "gate", "", [])))
                hold.enter_context(patch.object(job.time, "sleep", naps.append))
                self.assertEqual(job.week_firing(self.SCHEDULE, args, args)[0], job.EXIT_ABORTED)
                self.assertEqual(len(naps), waits)

    def test_the_timer_of_the_day_has_a_word_of_its_own(self):
        hours = {"s26": [{"days": ["wed"], "at": ["08:05", "14:05"], "until": "19:45", "wait_minutes": 5}]}       # 2026-03-11 is a Wednesday
        own = f"{job.firing_label('s26')}.day"
        with patch.object(job, "day_hours", lambda *_: hours):
            self.assertEqual(self.who((8, 5, 6), own, by_day=True), "by day")
            self.assertEqual(self.who((14, 5, 9), own, by_day=True), "by day")
            for words, got in {"no timer": self.who((8, 5, 6), by_day=True), "started again later": self.who((9, 40), own, by_day=True),
                               "a time of the night": self.who((2, 0, 5), own, by_day=True), "a phone without such hours": self.who((8, 5, 6), own, only="pc", by_day=True)}.items():
                self.assertEqual(got, "person", words)
        hours["s26"][0]["days"] = ["thu"]
        with patch.object(job, "day_hours", lambda *_: hours):
            self.assertEqual(self.who((8, 5, 6), own, by_day=True), "person", "not a day of its timer")

        def unreadable(*_):
            raise ValueError("no hours")
        with patch.object(job, "day_hours", unreadable):
            self.assertEqual(self.who((8, 5, 6), own, by_day=True), "person", "hours that cannot be read")

    def test_a_firing_that_starts_itself_anew_keeps_the_time_it_began(self):
        def anew(*_):
            raise InterruptedError
        with tempfile.TemporaryDirectory() as tmp, patch.object(job, "LOG_DIR", tmp), patch.object(job, "bring_forward", lambda: ""), patch.object(job.os, "execv", anew), \
                patch.dict(os.environ), patch.object(job, "_try_lock", lambda *_: None), patch.object(job, "_unlock", lambda *_: None):
            os.environ.pop(job.FORWARD_ENV, None)
            os.environ.pop(job.BEGAN_ENV, None)
            with self.assertRaises(InterruptedError):
                job.begin_on_main()
            began = datetime.datetime.strptime(os.environ[job.BEGAN_ENV], "%Y-%m-%d %H:%M:%S")
        self.assertLess(abs(datetime.datetime.now() - began), datetime.timedelta(minutes=2))

    def test_the_notes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(job, "LOG_DIR", os.path.join(tmp, "logs")), patch.dict(os.environ, {job.BY_ENV: "schedule"}):
            job.note_start("firing", "s26", "2026-03-11 02:00:05")
            job.ledger({"started": "2026-03-11 02:00:07", "ended": "2026-03-11 03:00:00", "device": "s26", "campaign": "", "verdict": "OK", "exit": 0, "reason": "ok"})
            del os.environ[job.BY_ENV]
            job.note_start("line", "s26", "2026-03-11 04:00:00")
            self.assertEqual(pathlib.Path(tmp, "logs", job.STARTED_BY).read_text().splitlines(), [
                "2026-03-11 02:00:05\tfiring\ts26\tschedule", "2026-03-11 02:00:07\tline\ts26\tschedule", "2026-03-11 04:00:00\tline\ts26\tperson"])
            os.environ.pop(job.LINE_ENV, None)

    def test_a_folder_that_takes_nothing_stops_no_night(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            pathlib.Path(tmp, "file").write_text("")
            with patch.object(job, "LOG_DIR", os.path.join(tmp, "file", "logs")), patch.object(job, "log", lambda *_: None):
                job.note_start("firing", "s26")


class Outside(unittest.TestCase):
    """The way to the branch: the real sender as a process of its own, a local bare remote."""

    def setUp(self):
        import test_heartbeat
        self.box = test_heartbeat.Checkout()
        self.box.setUp()
        self.addCleanup(self.box.doCleanups)
        self.box.keys(run_lines_from="2026-03-01")
        self.box.check_ended(test_heartbeat.ago(minutes=5))
        self.night, self.week = f"{DAY}\tlab phone\tschedule\tcomplete\t57", f"{DAY}\tcloud phone\tschedule\tstopped: time limit\t3"

    def here(self, name, *lines):
        (self.box.logs / name).write_text("".join(f"{ln}\n" for ln in (run_lines.HEAD, *lines)))

    def there(self, name):
        return self.box.run_git(self.box.origin, "show", f"refs/heads/heartbeat:{name}")

    def log(self):
        return (self.box.logs / "heartbeat.log").read_text()

    def test_both_files_go_out_after_the_heartbeat_in_a_commit_of_their_own(self):
        self.here(run_lines.NIGHTS, self.night)
        self.here(run_lines.CLOUD_WEEK, self.week)
        self.assertEqual(self.box.send()[0], 0)
        self.assertEqual((self.there(run_lines.NIGHTS), self.there(run_lines.CLOUD_WEEK)), (f"{run_lines.HEAD}\n{self.night}", f"{run_lines.HEAD}\n{self.week}"))
        self.assertEqual(self.box.run_git(self.box.origin, "log", "--format=%s", "refs/heads/heartbeat").split("\n"), ["Runs", "Heartbeat", "Heartbeat"])
        self.assertNotEqual(self.box.outside()["check_ended"], "-")
        self.assertIn("lines: sent: 1 in runs-nights.tsv, 1 in runs-cloud-week.tsv", self.log())
        self.box.send()
        self.assertEqual(self.box.commits(), 3)      # nothing new, no commit

    def test_two_runs_of_the_week_that_end_on_one_day_are_two_lines(self):
        again = f"{DAY}\tcloud phone\tschedule\tcomplete\t24"
        self.here(run_lines.CLOUD_WEEK, self.week, again)
        self.here(run_lines.NIGHTS, self.night, self.night.replace("57", "99"))      # a night is one line a day
        self.box.send()
        self.assertEqual(self.there(run_lines.CLOUD_WEEK), f"{run_lines.HEAD}\n{self.week}\n{again}")
        self.assertEqual(self.there(run_lines.NIGHTS), f"{run_lines.HEAD}\n{self.night}")
        self.box.send()
        self.assertEqual(self.box.commits(), 3)

    def test_a_line_that_stands_is_never_changed_and_an_odd_one_stays_here(self):
        self.here(run_lines.NIGHTS, self.night)
        self.box.send()
        other = f"{DAY}\tMac\tschedule\tcomplete\t9"
        self.here(run_lines.NIGHTS, self.night.replace("57", "99"), "Somebody freed the phone", other)
        self.box.send()
        self.assertEqual(self.there(run_lines.NIGHTS), f"{run_lines.HEAD}\n{self.night}\n{other}")
        self.assertIn("runs-nights.tsv: 1 of another form", self.log())

    def test_a_refused_push_of_the_lines_leaves_the_heartbeat_out(self):
        self.here(run_lines.NIGHTS, self.night)
        self.box.at_push(f'if git show "$b:{run_lines.NIGHTS}" >/dev/null 2>&1; then echo "refused: made up" >&2; exit 1; fi')
        self.assertEqual(self.box.send()[0], 0)
        self.assertEqual(self.box.run_git(self.box.origin, "ls-tree", "--name-only", "refs/heads/heartbeat"), heartbeat.FILE)
        self.assertNotEqual(self.box.outside()["check_ended"], "-")
        self.assertRegex(self.log(), r"\tsent: check_ended .*\n.*\tlines: not sent: the push was refused: refused: made up")

    def test_a_program_that_breaks_costs_the_lines_alone(self):
        self.here(run_lines.CLOUD_WEEK, self.week)
        with patch.object(heartbeat.subprocess, "run", side_effect=lambda cmd, *a, real=subprocess.run, **k: real(
                [sys.executable, "-c", "raise SystemExit('made up')"] if "--write" in cmd else cmd, *a, **k)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(heartbeat.main(["--send"]), 0)
        self.assertEqual(self.there(run_lines.CLOUD_WEEK).split("\n")[1:], [self.week])      # the other file does not wait for it
        self.assertIn("made up", self.log())

    def test_whatever_breaks_in_the_sender_itself_is_a_line_in_its_log(self):
        self.here(run_lines.NIGHTS, self.night)
        with patch.object(run_lines, "added", side_effect=RuntimeError("made up")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(heartbeat.main(["--send"]), 0)
        self.assertNotEqual(self.box.outside()["check_ended"], "-")
        self.assertIn("lines: not sent: RuntimeError: made up", self.log())

    def test_never_beside_a_timing_run(self):
        self.here(run_lines.NIGHTS, self.night)
        clock, slept = self.box.clock()
        with clock, patch.object(heartbeat, "timing_run", lambda: True), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(heartbeat.main(["--send"]), 0)
        self.assertNotEqual(self.box.outside()["check_ended"], "-")
        self.assertIn("lines: not sent: no free moment", self.log())
        self.assertEqual(self.box.run_git(self.box.origin, "ls-tree", "--name-only", "refs/heads/heartbeat"), heartbeat.FILE)

    def test_off_without_a_first_day(self):
        self.here(run_lines.NIGHTS, self.night)
        self.box.keys()
        self.box.send()
        self.assertEqual((self.box.commits(), "lines" in self.log()), (2, False))


@unittest.skipUnless((ROOT / "results/raw/2026-12-23-dashboard-v1-s26-a-android").is_dir(), "the records are not in this checkout")
class RealRecords(unittest.TestCase):
    def test_the_rows_of_a_real_list_are_counted_from_its_records(self):
        name = "2026-12-23-dashboard-v1-s26-a-android"
        nights = object.__new__(run_lines.Nights)
        nights.job, nights.night = job, night
        session = json.loads((ROOT / "results/raw" / name / "SESSION.json").read_text())
        # the list as it stands today: three rows of that night are left out on this phone since their faster files took their place
        self.assertEqual(len(nights.numbers(name, session)), 15)
        self.assertEqual(nights.numbers(name, dict(session, admitted=False)), set())


if __name__ == "__main__":
    unittest.main()

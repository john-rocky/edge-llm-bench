#!/usr/bin/env python3
"""scripts/week_news.py over made-up weeks: a folder that stands for the bucket, a stand-in for Cloud Storage and for gcloud, and the morning
check itself with the news in its sheet. Where the checkout has ./bench cloud-week, its own runs on its stand-in cloud are read too. No
account, no network.

    python3 scripts/test_week_news.py [-k name]
"""
import contextlib
import datetime
import io
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qsl, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import week_news  # noqa: E402

H, DAY = 3600, 86400
BEGIN = datetime.datetime(2026, 3, 1, 12, 17).timestamp()       # a Sunday
PROGRAM = os.path.join(HERE, "week_news.py")
TEXT = ["Engine v2 (before: v1) on Phone A, 1 March 2026. With 1,024 tokens in, 256 tokens out: M1 on the Phone A, CPU: decode Engine 31.5 and Rival 61.25 tokens per second.",
        "Slower: Engine v2 is 12 % slower in decode than v1 with M1 on the Phone A, CPU: 36 to 31.5 tokens per second, side by side.",
        "Faster: Engine v2 is 9 % faster in prompt speed than v1 with M1 on the Phone A, GPU: 2,000 to 2,180 tokens per second, side by side.",
        "New versions: Rival r9 (before: r8).", "No number for 1 row: Rival with M2 on the Phone A, GPU: the program stopped with an error."]


def at(day, clock="08:30"):
    """The time `clock` on the day so many days after the first week began."""
    d = datetime.datetime.fromtimestamp(BEGIN) + datetime.timedelta(days=day)
    return d.replace(hour=int(clock[:2]), minute=int(clock[3:])).timestamp()


class Files:
    """The week's folder of a bucket, as scripts/cloud_week/week.py leaves it."""

    def __init__(self, path):
        self.path = path

    def put(self, name, data):
        path = os.path.join(self.path, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data if isinstance(data, bytes) else json.dumps(data).encode())
        return path

    def claim(self, run, begun, kind="week", due=None, devices=("a-1", "b-2")):
        self.put(f"state/{run}/claim.json", {"kind": kind, "epoch": round(begun), "due": due and round(due), "devices": list(devices), "limit": 10, "nonce": "x"})

    def end(self, run, ended, code=0, numbers=True, stopped=False):
        self.put(f"state/{run}/end.json", {"code": code, "numbers": numbers, "stopped": stopped, "ended": round(ended), "states": {}})

    def results(self, run, day="2026-03-01", device="a-1", lines=(), changed=0, undecided=0, state="complete", why="", lost=(), paid=4.5, written=None, page=True, text=True, small=True):
        """A device that is closed, with its packed results folder, and the page of the run. `written`: the short text and
        changes.json as a program wrote them. `text` False: it wrote none. `small` False: they lie in that folder alone, as an
        older program left them. What is there under page/<run> stays."""
        there = text
        folder = f"{day}-cloud-week-{device}-{run}-android"
        self.put(f"state/{run}/device-{device}.json", {"state": state, "why": why, "lost": list(lost), "folders": [folder] if state != "failed" else [],
                                                       "line": f"{device}: {state}, 3 of 4 rows have a number, 54.2 minutes, {paid:.2f} dollars"})
        if state != "failed":
            packed = io.BytesIO()
            text = "\n".join([*lines, f"page/{run}.html"]) if len(lines) > 1 else f"{lines[0] if lines else 'nothing changed.'} page/{run}.html"
            text, changes = written or (text + "\n", json.dumps({"cells": [{}] * changed, "open": [{}] * undecided}))
            for name, data, wanted in (("html", "<!doctype html>", page), ("txt", text.replace("page/", "https://storage.example/b/week/page/"), there and small),
                                       ("json", json.dumps({**json.loads(changes), "sittings": [folder]}), there and small)):
                if wanted and not os.path.exists(os.path.join(self.path, f"page/{run}.{name}")):
                    self.put(f"page/{run}.{name}", data.encode())
            with tarfile.open(fileobj=packed, mode="w:gz") as tar:
                top = tarfile.TarInfo(folder)
                top.type, top.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(top)
                for name, data in (("SESSION.json", "{}"), ("app-path-android/x.json", "{}"),
                                   ("changes.json", changes), ("digest.txt", text)):
                    if name in ("changes.json", "digest.txt") and not there:
                        continue
                    info = tarfile.TarInfo(f"{folder}/{name}")
                    info.size = len(data.encode())
                    tar.addfile(info, io.BytesIO(data.encode()))
            self.put(f"raw/{folder}.tar.gz", packed.getvalue())
        return folder

    def week(self, run, begun, hours=2, code=0, **more):
        """A whole week: begun, measured, over."""
        self.claim(run, begun, due=more.pop("due", None))
        self.results(run, **more)
        self.end(run, begun + hours * H, code=code)

    def lease(self, run, until, n=1):
        self.put(f"state/{run}/lease/{n:05d}.json", {"holder": "x", "until": round(until)})


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="week-news-")
        self.addCleanup(folder.cleanup)
        self.top = folder.name
        self.files = Files(os.path.join(self.top, "bucket"))
        self.sheets = os.path.join(self.top, "morning")
        os.makedirs(self.sheets)

    def say(self, now, s=None, timer=False, older=None):
        """What the sheet of that time gets, read from the folder. Whatever the state of the week, it is at most seven lines."""
        facts = {}
        week_news.collect(week_news.Folder(self.files.path), now, facts)
        lines, calls = week_news.say(facts, now, s, timer, week_news.told_in(self.sheets, now), older)
        self.assertLessEqual(len(lines) + len(calls), 7)
        self.assertEqual(sum(ln.startswith("the cloud week") for ln in lines), 1, lines)
        self.assertLessEqual(len(calls), 2)
        for _, _, _, step, mark, _ in calls:
            self.assertRegex(step, r"^(cd \S+ && \S+|launchctl \S+|ssh \S+)", "a command to type")
            self.assertNotRegex(step, r"<\w+>|\.\.\.")
            self.assertTrue(mark)
        return lines, calls

    def sheet(self, now, lines):
        """An earlier sheet, as night_report.py renders its lines."""
        with open(os.path.join(self.sheets, f"{datetime.datetime.fromtimestamp(now):%F}.md"), "w", encoding="utf-8") as fh:
            fh.write("# The night\n\n## 2. Ran\n\n" + "".join(f"- {x}\n" for x in lines))


class Over(Case):
    def test_the_week_is_over_and_its_text_is_told_once(self):
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)
        lines, calls = self.say(at(1))
        self.assertEqual(lines[0], "the cloud week: run 0001 is over since 03-01 14:17, complete; the next one is due 03-08 12:17; 3 numbers changed, 4.50 of 10 dollars")
        self.assertEqual(lines[1], f"run 0001: {TEXT[0]}")
        self.assertEqual(lines[2:5], TEXT[1:4])
        self.assertTrue(lines[5].startswith(TEXT[4] + " Page: ") and lines[5].endswith("page/0001.html"), lines[5])
        self.assertEqual((len(lines), calls), (6, []))
        self.sheet(at(1), lines)
        self.assertEqual(self.say(at(1, "11:00"))[0], lines, "the same day's sheet is written anew, with the text")
        lines, _ = self.say(at(2))
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("3 numbers changed, 4.50 of 10 dollars; its text is in the sheet of 03-02", lines[0])

    def test_a_morning_without_a_sheet_or_without_the_text_loses_nothing(self):
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)
        self.sheet(at(1), ["the cloud week: run 0001 is over since 03-01 14:17, complete; the text of run 0001 was not read (no answer in time), the next morning asks again"])
        self.sheet(at(-30), ["run 0001: a text of a bucket that is gone."])
        self.assertEqual(len(self.say(at(2))[0]), 6, "the sheet of the first morning did not hold it")

    def test_a_quiet_week_is_one_line_more(self):
        self.files.week("0001", BEGIN, undecided=2, lines=["Engine v2 on Phone A, 1 March 2026: nothing changed (4 comparisons with an older version)."])
        lines, _ = self.say(at(1))
        self.assertIn("; no numbers changed, 2 not decided yet, ", lines[0])
        self.assertRegex(lines[1], r"^run 0001: Engine v2 .* older version\)\. Page: \S+/page/0001\.html$")
        self.assertEqual(len(lines), 2)

    def test_what_is_missing_stands_with_its_reason(self):
        self.files.claim("0001", BEGIN)
        self.files.results("0001", device="a-1", lines=TEXT, changed=1)
        self.files.results("0001", device="b-2", state="failed", why="no phone came: not over after 78 minutes")
        self.files.end("0001", BEGIN + H, code=1)
        lines, calls = self.say(at(1))
        self.assertIn("a part is missing: b-2 has no number (no phone came: not over after 78 minutes); the next one", lines[0])
        self.assertIn("; 1 number changed,", lines[0])
        self.assertEqual(calls, [])

    def test_the_device_that_was_closed_last_has_the_whole_text(self):
        self.files.claim("0001", BEGIN)
        for n, (device, lines) in enumerate((("b-2", ["of one."]), ("a-1", ["of both."]))):
            self.files.results("0001", device=device, lines=lines)
            os.utime(os.path.join(self.files.path, f"state/0001/device-{device}.json"), (BEGIN + n, BEGIN + n))
        self.files.end("0001", BEGIN + H)
        lines, _ = self.say(at(1))
        self.assertIn("run 0001: of both.", lines[1], "the one under page/ is of the start that closed the first one")
        self.assertIn(", 9.00 of 10 dollars", lines[0])
        shutil.rmtree(os.path.join(self.files.path, "raw"))
        self.assertIn("run 0001: of one.", self.say(at(1))[0][1], "better than none")

    def test_the_small_files_are_enough(self):
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)
        with_all = self.say(at(1))
        shutil.rmtree(os.path.join(self.files.path, "raw"))
        self.assertEqual(self.say(at(1)), with_all)
        self.files = Files(os.path.join(self.top, "older"))
        self.files.week("0001", BEGIN, lines=TEXT, changed=3, small=False)
        lines, calls = self.say(at(1))
        self.assertEqual(([ln.split(" Page: ")[0] for ln in lines], calls), ([ln.split(" Page: ")[0] for ln in with_all[0]], []), "an older program left them in the results alone")

    def test_a_damaged_results_folder(self):
        self.files.claim("0001", BEGIN)
        self.files.results("0001", device="a-1", lines=["whole."], small=False)
        cut = self.files.results("0001", device="b-2", lines=["cut off."], small=False)
        path = os.path.join(self.files.path, f"raw/{cut}.tar.gz")
        with open(path, "rb") as fh:
            data = fh.read()
        self.files.put(f"raw/{cut}.tar.gz", data[:len(data) // 2])
        self.files.end("0001", BEGIN + H)
        os.utime(os.path.join(self.files.path, "state/0001/device-b-2.json"), (BEGIN * 2, BEGIN * 2))
        self.assertIn("run 0001: whole.", self.say(at(1))[0][1], "the other device's folder has it too")
        half = io.BytesIO()
        with tarfile.open(fileobj=half, mode="w:gz") as tar:
            info = tarfile.TarInfo(f"{cut}/digest.txt")
            info.size = 5
            tar.addfile(info, io.BytesIO(b"half."))
        self.files.put(f"raw/{cut}.tar.gz", half.getvalue())
        self.assertIn("run 0001: whole.", self.say(at(1))[0][1], "a text without its numbers")
        os.remove(os.path.join(self.files.path, "raw", next(n for n in os.listdir(os.path.join(self.files.path, "raw")) if "a-1" in n)))
        lines, calls = self.say(at(1))
        self.assertEqual((len(lines), [c[0] for c in calls]), (1, ["cloud:page"]))
        self.assertIn("complete; the next one is due 03-08 12:17; the results of run 0001 hold no text", lines[0])

    def test_a_run_without_its_page_or_its_text_is_a_call(self):
        """It says complete, and nobody would learn what it found. One call for a run, whichever of the two is not there."""
        for page, text, lacks in ((False, True, "page"), (True, False, "text"), (False, False, "page and text")):
            self.files = Files(os.path.join(self.top, lacks))
            self.files.week("0001", BEGIN, lines=TEXT, changed=3, page=page, text=text)
            lines, calls = self.say(at(1))
            self.assertIn("run 0001 is over since 03-01 14:17, complete;", lines[0])
            (name, person, what, step, mark, then), = calls
            self.assertEqual((name, person, mark), ("cloud:page", True, "run 0001"))
            self.assertTrue(what.startswith(f"the cloud week has results without their {lacks}: run 0001 of 03-01 12:17"), what)
            self.assertEqual("told to nobody" in what, not text)
            self.assertIn(" --fetch /tmp/cloud-week && ./bench page --results /tmp/cloud-week && ", step)
            self.assertEqual(len(lines), 6 if text else 1)
            if text:
                self.assertTrue(lines[-1].endswith(" Its page is not there."), lines[-1])
                self.assertNotIn("0001.html", "".join(lines))
        self.files = Files(os.path.join(self.top, "whole"))
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)
        self.assertEqual(self.say(at(1))[1], [])

    def test_a_list_cut_by_the_limit_three_weeks_in_a_row_is_a_call(self):
        def weeks(*codes):
            self.files = Files(os.path.join(self.top, "".join(map(str, codes))))
            for n, code in enumerate(codes):
                self.files.week(f"000{n + 1}", BEGIN + 7 * n * DAY, day=str(at(7 * n)), due=BEGIN + 7 * n * DAY, code=code)
            return self.say(at(7 * len(codes) - 6))
        self.assertEqual(weeks(3, 3)[1], [])
        lines, calls = weeks(3, 3, 3)
        self.assertIn("run 0003 is over since 03-15 14:17, the limit cut its list;", lines[0])
        (name, person, what, step, mark, then), = calls
        self.assertEqual((name, person, mark), ("cloud:cut", True, "the limit"))
        self.assertTrue(what.startswith("the cloud week was cut by its limit 3 weeks in a row, the last one run 0003 of 03-15 12:17: "), what)
        self.assertTrue(step.endswith("./bench cloud-week --dry-run") and '"dollars_per_week"' in then)
        self.assertEqual(weeks(3, 3, 0, 3)[1], [], "a whole week begins the count again")
        self.assertIn("4 weeks in a row", weeks(3, 3, 3, 3)[1][0][2])
        self.assertEqual(weeks(0, 3, 3, 3)[1][0][0], "cloud:cut")
        weeks(3, 3, 3)
        self.files.end("0002", BEGIN + 7 * DAY + H, code=3, stopped=True)
        self.assertEqual(self.say(at(15))[1], [], "one ended with --stop is not cut by the limit")

    def test_a_part_missing_three_weeks_in_a_row_is_a_call(self):
        for n in range(4):
            run, begun = f"000{n + 1}", BEGIN + 7 * n * DAY
            self.files.claim(run, begun, due=begun)
            self.files.results(run, day=str(n), lines=TEXT)
            self.files.results(run, day=str(n), device="b-2", state="failed", why="no phone came")
            self.files.end(run, begun + H, code=1)
            lines, calls = self.say(at(7 * n + 1))
            self.assertIn("a part is missing: b-2 has no number (no phone came)", lines[0])
            self.assertEqual([c[0] for c in calls], ["cloud:part"] if n > 1 else [])
        _, _, what, step, mark, _ = calls[0]
        self.assertEqual(what, "the cloud week ended without a part 4 weeks in a row, the last one run 0004 of 03-22 12:17, a part is missing: b-2 has no number (no phone came)")
        self.assertTrue(step.endswith("/state/0004/device-*.json"), step)
        self.assertEqual(mark, "a part")

    def test_two_runs_a_week_are_paid(self):
        """The dashboard job's own weekly run on rented phones goes on beside the new week: a line while both ran in seven days."""
        self.files.week("0001", BEGIN)
        lines, calls = self.say(at(1), older=at(-2, "02:10"))
        self.assertEqual(calls, [])
        self.assertTrue(lines[-1].startswith("two runs a week on rented phones are paid: the dashboard job's own (begun 02-27 02:10) and run 0001 of the cloud week (begun 03-01 12:17)"), lines)
        self.assertIn('"ddp_weekly": false in ops/autopilot/switch.local.json', lines[-1])
        self.assertEqual(len(self.say(at(1))[0]), 2)
        self.assertEqual(len(self.say(at(6), older=at(-2, "02:10"))[0]), 2, "the older one was more than seven days ago")
        self.assertEqual(len(self.say(at(8), older=at(6, "02:10"))[0]), 2, "the new one was")
        self.files = Files(os.path.join(self.top, "none"))
        self.assertEqual(len(self.say(at(1), older=at(0))[0]), 1, "there is no new one yet")

    def test_the_text_gives_way_where_seven_lines_do_not_hold_it_all(self):
        for n in range(3):
            self.files.week(f"000{n + 1}", BEGIN + 7 * n * DAY, day=str(n), due=BEGIN + 7 * n * DAY, code=3, lines=TEXT, page=n < 2)
        lines, calls = self.say(at(15), older=at(14))
        self.assertEqual((len(lines), sorted(c[0] for c in calls)), (5, ["cloud:cut", "cloud:page"]))
        self.assertTrue(lines[1].startswith("run 0003: ") and lines[-2].endswith("Its page is not there.") and lines[-1].startswith("two runs a week"), lines)

    def test_a_run_for_a_new_release_and_a_first_try(self):
        """What a release run found is news, whatever week it is; what `--first` measured is not."""
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)
        self.sheet(at(1), self.say(at(1))[0])
        self.files.claim("fabc123", at(2, "10:00"), kind="release")
        self.files.results("fabc123", day="2026-03-03", lines=["Engine v3 (before: v2)."], changed=2, paid=2)
        self.files.end("fabc123", at(2, "11:00"))
        self.files.claim("0002", at(2, "12:00"), kind="first")
        self.files.results("0002", day="2026-03-03", lines=["a first try."])
        self.files.end("0002", at(2, "13:00"))
        lines, _ = self.say(at(3))
        self.sheet(at(3), lines)
        self.assertEqual(self.say(at(4))[0], ["the cloud week: run 0001 is over since 03-01 14:17, complete; the next one is due 03-08 12:17"], "told, and not this week's")
        self.assertIn("run 0001 is over since 03-01 14:17, complete; the next one is due 03-08 12:17; run fabc123: 2 numbers changed, 2.00 of 10 dollars", lines[0])
        self.assertTrue(lines[1].startswith("run fabc123: Engine v3 (before: v2)."), lines)
        self.assertEqual(len(lines), 2)

    def test_two_archives_are_unpacked_at_once(self):
        """Into a folder that is not there yet: both threads find it missing before either of them makes it."""
        there = [self.files.results("0001", device=device) for device in ("a-1", "b-2")]
        copy, makedirs, both = os.path.join(self.top, "copy"), os.makedirs, threading.Barrier(2)

        def meet(name, mode=0o777, exist_ok=False):
            if name == os.path.join(copy, "raw") and not exist_ok:      # tarfile makes a missing folder this way
                both.wait(60)
            return makedirs(name, mode, exist_ok)
        with mock.patch.object(os, "makedirs", meet):
            self.assertEqual(week_news.fetch(week_news.Folder(self.files.path), copy), 4)
        self.assertEqual(sorted(os.listdir(os.path.join(copy, "raw"))), sorted(there))


    def test_the_lines_of_the_runs_go_into_the_file(self):
        lines = ["2026-03-01\tcloud phone\tschedule\tcomplete\t24", "2026-03-08\tcloud phone\tperson\tstopped: a part is missing\t20"]
        for n, line in enumerate(lines):
            self.files.week(f"000{n + 1}", BEGIN + 7 * n * DAY)
            self.files.put(f"state/000{n + 1}/line.tsv", f"{line}\n".encode())
        self.files.week("0003", BEGIN + 14 * DAY)       # a run of an older program left none
        path = os.path.join(self.top, "logs", "runs-cloud-week.tsv")
        run = [sys.executable, PROGRAM, "--folder", self.files.path, "--now", f"{datetime.datetime.fromtimestamp(at(15)):%Y-%m-%d %H:%M:%S}",
               "--json", "--lines", path]
        for _ in range(2):      # a line that stands is not added again
            subprocess.run(run, check=True, capture_output=True, timeout=60)
            with open(path) as fh:
                self.assertEqual(fh.read().splitlines(), ["day\tmachine\tstarted_by\tended\trows", *lines])
        self.files.put("state/0003/line.tsv", b"anything else\n")
        subprocess.run(run, check=True, capture_output=True, timeout=60)
        with open(path) as fh:
            self.assertEqual(len(fh.read().splitlines()), 3, "only a line of the form goes in")
        self.files.put("state/0003/line.tsv", b"2026-03-08\tcloud phone\tschedule\tcomplete\t24\n")    # a second run of that day
        subprocess.run(run, check=True, capture_output=True, timeout=60)
        with open(path) as fh:
            self.assertEqual(fh.read().splitlines()[1:], [*lines, "2026-03-08\tcloud phone\tschedule\tcomplete\t24"])


class Begins(Case):
    def test_a_week_that_never_began_is_a_call(self):
        """Two weeks in a row began by the clock: three hours after its time the third one is missed."""
        self.files.week("0001", BEGIN)
        self.files.week("0002", BEGIN + 7 * DAY + 600, due=BEGIN + 7 * DAY)
        self.assertIn("run 0002 is over since", self.say(at(14, "12:20"))[0][0])
        lines, calls = self.say(at(14, "14:00"))
        self.assertIn("the cloud week has not begun: the next one was due 03-15 12:27; the last one, run 0002, began 03-08 12:27. A person is called when it has not begun by 03-15 15:27", lines[0])
        self.assertEqual(calls, [])
        lines, calls = self.say(at(15))
        self.assertIn("the cloud week has not begun: the next one was due 03-15 12:27; the last one, run 0002, began 03-08 12:27;", lines[0])
        name, person, what, step, mark, then = calls[0]
        self.assertEqual((name, person, mark), ("cloud:begin", True, "due 2026-03-15"))
        self.assertIn("was due 03-15 12:27 and no daily start began it", what)
        self.assertRegex(step, r"^cd \S+ && gh workflow enable weekly-phones\.yml && gh workflow run weekly-phones\.yml$", "one that was switched off does not start")
        self.assertIn("gh run list", then)

    def test_the_day_may_come_half_a_day_later_after_a_week_begun_by_hand(self):
        """One begun by hand at 12:17, the daily start is at 23:00: it begins on the evening of the seventh day at the latest."""
        self.files.week("0001", BEGIN)
        self.assertEqual(self.say(at(7, "23:30"))[1], [], "it may still come")
        self.assertEqual([c[0] for c in self.say(at(8))[1]], ["cloud:begin"], "fifteen hours after its time no daily start can still begin it")

    def test_the_days_between_two_weeks_are_those_of_its_settings(self):
        self.files.week("0001", BEGIN)
        self.files.week("0002", BEGIN + 3 * DAY, due=BEGIN + 3 * DAY)
        self.assertIn("due 03-07 12:17", self.say(at(4))[0][0])

    def test_the_first_week(self):
        """A bucket without a week is a line. With the day of the first one in the settings, a first week that never began is a call."""
        self.assertEqual(self.say(at(9)), (["the cloud week: the bucket holds none yet"], []))
        first = {"first": "2026-03-02 12:17"}
        self.assertEqual(self.say(at(0), first), (["the cloud week: the bucket holds none yet, the first one is due 03-02 12:17"], []))
        self.assertEqual(self.say(at(1, "13:00"), first)[1], [])
        lines, calls = self.say(at(2), first)
        self.assertEqual(lines, ["the cloud week has not begun: the first one was due 03-02 12:17 and the bucket holds none"])
        self.assertEqual([c[0] for c in calls], ["cloud:begin"])
        self.assertEqual(self.say(at(1, "23:59"), {"first": "2026-03-02"})[1], [], "a day without an hour: the whole day, and three hours")
        self.assertEqual(len(self.say(at(2), {"first": "2026-03-02"})[1]), 1)
        self.files.week("0001", at(1, "12:17"))
        self.assertEqual(self.say(at(2), first)[1], [], "it began")

    def test_whose_command_it_is(self):
        self.files.week("0001", BEGIN)
        step = lambda **more: self.say(at(9), **more)[1][0][3]      # noqa: E731
        self.assertEqual(step(s={"start": "ssh host ./week"}, timer=True), "ssh host ./week")
        self.assertEqual(step(timer=True), "launchctl kickstart gui/$(id -u)/com.edge-llm-bench.cloud-week")

    def test_a_week_without_a_number_is_tried_again(self):
        """Twice, by the next daily starts. After the third nothing comes before the next week, so it is a call."""
        def none(run, day):
            self.files.claim(run, at(day, "12:17"))
            self.files.results(run, device="a-1", state="failed", why="the platform refused the job: HTTP 403 billing is off")
            self.files.end(run, at(day, "12:40"), code=4, numbers=False)
        none("0001", 0)
        lines, calls = self.say(at(0, "13:00"))
        self.assertIn("without a number: a-1 has no number (the platform refused the job: HTTP 403 billing is off); the next try is due 03-01 18:17", lines[0])
        self.assertEqual(calls, [])
        self.assertEqual(self.say(at(1))[1], [], "the next daily start is at 12:17")
        self.assertEqual([c[0] for c in self.say(at(2))[1]], ["cloud:begin"], "a day later nobody tried")
        none("0002", 1)
        self.assertEqual(self.say(at(2))[1], [])
        none("0003", 2)
        lines, calls = self.say(at(3))
        self.assertIn("3 tries in a row that gave no number", lines[0])
        self.assertEqual((calls[0][0], calls[0][4]), ("cloud:none", "run 0003"))
        self.assertIn("HTTP 403 billing is off", calls[0][2])
        self.assertTrue(calls[0][3].endswith(" --fetch /tmp/cloud-week && tail -n +1 /tmp/cloud-week/state/0003/jobs/*.end.json"), calls[0][3])
        self.assertEqual([c[0] for c in self.say(at(10))[1]], ["cloud:begin"], "and the week after that never began")

    def test_no_name_of_the_account_leaves_with_a_call(self):
        for n in range(3):
            self.files.claim(f"000{n + 1}", at(n, "12:17"))
            self.files.results(f"000{n + 1}", state="failed", why="HTTP 403 Permission denied on resource projects/made-up-1/locations/global for x.y@made-up.example")
            self.files.end(f"000{n + 1}", at(n, "12:40"), code=4, numbers=False)
        lines, calls = self.say(at(3))
        for words in (lines[0], calls[0][2]):
            self.assertIn("denied on resource projects/<project>/locations/global for <account>)", words)

    def test_a_run_ended_with_stop_uses_up_its_week(self):
        self.files.claim("0001", BEGIN)
        self.files.end("0001", BEGIN + H, code=4, numbers=False, stopped=True)
        lines, calls = self.say(at(1))
        self.assertEqual((lines, calls), (["the cloud week: run 0001 is over since 03-01 13:17, stopped with --stop; the next one is due 03-08 12:17"], []))


class UnderWay(Case):
    def test_under_way_cut_off_and_left_alone(self):
        self.files.claim("0001", BEGIN)
        self.assertIn("run 0001, begun 03-01 12:17, is not finished; nobody works on it", self.say(BEGIN + 60)[0][0], "no lease yet: a start that broke at once")
        for n, what in ((1, ("a.1.sent", "a.1.made", "a.1.end", "a.2.sent", "b.1.sent", "b.1.end", "c.1.sent", "c.1.made")),):
            for name in what:
                self.files.put(f"state/0001/jobs/a-1-{name}.json", {})
        self.files.lease("0001", BEGIN + 900, 1)
        self.files.lease("0001", BEGIN + 1800, 2)
        self.assertEqual(self.say(BEGIN + 1000), (["the cloud week: run 0001 is under way since 03-01 12:17, 1 of 3 jobs over"], []))
        lines, calls = self.say(at(1))
        self.assertEqual(lines, ["the cloud week: run 0001, begun 03-01 12:17, is not finished, 1 of 3 jobs over; nobody works on it since 03-01 12:47, the next daily start goes on with it"])
        self.assertEqual(calls, [])
        lines, calls = self.say(at(2))
        self.assertIn("nobody works on it since 03-01 12:47, and no daily start went on with it", lines[0])
        self.assertEqual((calls[0][0], calls[0][4]), ("cloud:stands", "run 0001"))

    def test_taken_up_every_day_and_never_over(self):
        """Each daily start goes on with it and stops at the same place: somebody has worked on it every day."""
        self.files.claim("0001", BEGIN)
        for day in range(3):
            self.files.lease("0001", BEGIN + day * DAY + 1800, day + 1)
            lines, calls = self.say(at(day + 1))
            self.assertEqual([c[0] for c in calls], ["cloud:stands"] if day == 2 else [])
        self.assertIn("nobody works on it since 03-03 12:47, though a daily start goes on with it every day", lines[0])
        self.files.lease("0001", at(3) + 60, 4)
        self.assertEqual(self.say(at(3))[1], [], "somebody works on it now")

    def test_the_week_before_is_still_told(self):
        """The sheet of the first morning was not written, and the next week runs already."""
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)
        self.files.claim("0002", BEGIN + 7 * DAY, due=BEGIN + 7 * DAY)
        self.files.lease("0002", BEGIN + 7 * DAY + 900)
        lines, _ = self.say(BEGIN + 7 * DAY + 60)
        self.assertEqual(lines[0], "the cloud week: run 0002 is under way since 03-08 12:17; run 0001: 3 numbers changed, 4.50 of 10 dollars")
        self.assertEqual(len(lines), 6)

    def test_seven_lines_with_a_text_and_a_call(self):
        self.files.week("0001", BEGIN, lines=[*TEXT, "a sixth line."], changed=3)
        lines, calls = self.say(at(9))
        self.assertEqual((len(lines), len(calls)), (6, 1))
        lines, calls = self.say(at(1))
        self.assertEqual((len(lines), len(calls)), (6, 0), "five lines of it, with room for more")


class Storage(BaseHTTPRequestHandler):
    """Cloud Storage's three reads over the files of a folder, two names a page. `server.way`: what it does in their place."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def answer(self, status, body=b"{}"):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        server, parts = self.server, urlsplit(self.path)
        query, way = dict(parse_qsl(parts.query)), server.way
        server.asked.append((self.path, self.headers.get("Authorization")))
        if way == "hang" or (way == "slow text" and "page%2F" in self.path) or (way == "slow state" and "claim.json" in self.path):
            server.stop.wait(30)
            return None
        if isinstance(way, int):
            return self.answer(way, b'{"error": {"message": "made-up-devicerun says no"}}')
        if way == "garbage":
            return self.answer(200, b"<html>a hotel's sign-in page</html>")
        top, root = "/storage/v1/b/made-up-devicerun/o", "edge-llm-bench/week/"
        if not parts.path.startswith(top):
            return self.answer(404)
        if name := unquote(parts.path[len(top) + 1:]):
            try:
                with open(os.path.join(server.folder, name.removeprefix(root)), "rb") as fh:
                    return self.answer(200, fh.read())
            except OSError:
                return self.answer(404)
        names = sorted(root + os.path.relpath(os.path.join(d, f), server.folder) for d, _, files in os.walk(server.folder) for f in files)
        found, prefix = [], query["prefix"]
        for n in (n for n in names if n.startswith(prefix)):
            head, cut, _ = n[len(prefix):].partition("/")
            one = ("prefixes", prefix + head + "/") if query.get("delimiter") and cut else ("items", n)
            found += [one] if one not in found else []
        start = int(query.get("pageToken") or 0)
        doc = {"nextPageToken": str(start + 2)} if len(found) > start + 2 else {}
        for key, n in found[start:start + 2]:
            doc.setdefault(key, []).append(n if key == "prefixes" else {"name": n, "timeCreated": "2026-03-01T03:17:00.000Z"})
        return self.answer(200, json.dumps(doc).encode())


class Program(Case):
    """The program and the sheet's call of it, with the key, the network and the bucket in every state."""

    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Storage)
        self.server.daemon_threads = True
        self.server.folder, self.server.way, self.server.asked, self.server.stop = self.files.path, None, [], threading.Event()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop.set)
        self.bin = os.path.join(self.top, "bin")
        os.makedirs(self.bin)
        self.gcloud('case "$*" in "auth print-access-token") echo made-up-key;; "config get-value project") echo made-up;; *) exit 9;; esac')
        self.env = {**os.environ, "PATH": f"{self.bin}:/usr/bin:/bin", "BENCH_STORAGE_ENDPOINT": f"http://127.0.0.1:{self.server.server_port}"}
        self.env.pop("CI", None)
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)

    def gcloud(self, script):
        path = os.path.join(self.bin, "gcloud")
        with open(path, "w") as fh:
            fh.write(f"#!/bin/sh\n{script}\n")
        os.chmod(path, 0o755)

    def ask(self, *flags, **env):
        """(what it printed, how long it took)"""
        begun = time.monotonic()
        p = subprocess.run([sys.executable, PROGRAM, "--now", f"{datetime.datetime.fromtimestamp(at(1)):%F %T}", *flags], env={**self.env, **env},
                           capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertNotIn("made-up-key", p.stdout)
        return p.stdout.splitlines(), time.monotonic() - begun

    def not_read(self, words, *flags, **env):
        lines, seconds = self.ask(*flags, **env)
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], "^the cloud week: not read, " + words)
        self.assertNotIn("made-up", lines[0], "no name of the account")
        return seconds

    def test_with_the_key_of_this_computer(self):
        lines, _ = self.ask()
        self.assertEqual((lines[0], lines[1:5]), ("the cloud week: run 0001 is over since 03-01 14:17, complete; the next one is due 03-08 12:17; 3 numbers changed, 4.50 of 10 dollars",
                                                  [f"run 0001: {TEXT[0]}", *TEXT[1:4]]))
        self.assertEqual(lines[5], f"{TEXT[4]} Page: https://storage.cloud.google.com/made-up-devicerun/edge-llm-bench/week/page/0001.html")
        self.assertEqual({key for _, key in self.server.asked}, {"Bearer made-up-key"})

    def test_a_copy_of_the_results(self):
        folder = self.files.results("0001", lines=["a text."])
        self.files.claim("0001", BEGIN)
        self.files.put("state/0001/jobs/a.1.end.json", b"{}")
        copy = os.path.join(self.top, "copy")
        said = subprocess.run([sys.executable, PROGRAM, "--fetch", copy], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual((said.returncode, said.stdout), (0, f"5 files of the week are in {copy}\n"), said.stderr)
        for name in (f"raw/{folder}/SESSION.json", "state/0001/jobs/a.1.end.json", "state/0001/claim.json"):
            self.assertTrue(os.path.isfile(os.path.join(copy, name)), name)
        self.server.way = 403
        said = subprocess.run([sys.executable, PROGRAM, "--fetch", copy], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(said.returncode, 1)
        self.assertRegex(said.stderr, r"^not fetched: .*\(HTTP 403\)")

    def test_many_runs_come_in_pages(self):
        for n in range(2, 12):
            self.files.week(f"{n:04d}", BEGIN - (12 - n) * 7 * DAY)
        self.files.week("0012", BEGIN + 60, lines=["the newest."])
        self.assertIn("run 0012: the newest.", self.ask()[0][1])

    def test_no_key(self):
        self.gcloud('echo "ERROR: (gcloud.auth.print-access-token) There was a problem refreshing your current auth tokens" >&2; exit 1')
        self.not_read(r"no sign-in on this computer \(ERROR: .* tokens\); type: gcloud auth login$")
        self.gcloud('echo "ERROR: the token of [x.y@made-up.example] was revoked" >&2; exit 1')
        self.not_read(r"no sign-in on this computer \(ERROR: the token of \[<account>\] was revoked\); type: gcloud auth login$")
        self.gcloud('case "$2" in print-access-token) echo "ERROR: log in again" >&2;; *) echo "ERROR: no default credentials" >&2;; esac; exit 1')
        self.not_read(r"no sign-in on this computer \(ERROR: log in again\); type: gcloud auth login$")
        os.remove(os.path.join(self.bin, "gcloud"))
        self.not_read("this computer has no gcloud$", PATH=self.bin)

    def test_the_second_key(self):
        """gcloud's own sign-in is over, the application-default one is not: run_ddp.py takes it too."""
        self.gcloud('case "$*" in "auth application-default print-access-token") echo made-up-key;; "config get-value project") echo made-up;; *) exit 1;; esac')
        self.assertEqual(len(self.ask()[0]), 6)

    def test_no_right_no_bucket_no_network(self):
        self.server.way = 403
        self.not_read(r"the list of the bucket was refused \(HTTP 403\); the key of this computer has no right to it$")
        self.server.way = 404
        self.not_read("there is no such bucket$")
        self.server.way = "garbage"
        self.not_read(r"the bucket holds something this program does not know \(JSONDecodeError")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.not_read(r"no answer from the bucket \(ConnectionRefusedError\)$", BENCH_STORAGE_ENDPOINT=f"http://127.0.0.1:{s.getsockname()[1]}")

    def test_whatever_hangs_it_ends_in_time(self):
        self.server.way = "hang"
        self.assertLess(self.not_read("no answer", "--seconds", "2"), 12)
        mark = os.path.join(self.top, "child")
        self.gcloud(f'(sleep 30) & echo $! > {mark}.pid; wait')
        self.assertLess(self.not_read("(gcloud gave )?no answer in time$", "--seconds", "2"), 12)
        self.assertGone(f"{mark}.pid")

    def assertGone(self, path):
        with open(path) as fh:
            pid = int(fh.read())
        for _ in range(30):
            if not running(pid):
                return
            time.sleep(0.1)
        self.fail("what gcloud started still runs")

    def test_a_slow_network_costs_the_text_and_not_the_state(self):
        self.server.way = "slow text"
        lines, seconds = self.ask("--seconds", "3")
        self.assertLess(seconds, 12, "the bucket would take 30")
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"run 0001 is over since 03-01 14:17, complete; .*; the text of run 0001 was not read \(no answer.*\), the next morning asks again$")

    def test_not_into_a_public_log(self):
        self.not_read("this log may be public$", CI="true")
        self.assertEqual(self.server.asked, [])

    # ------------------------------------------------------------ the sheet's question
    def probes(self, given=None, agent=None):
        return mock.Mock(given=given, agent=lambda label: agent)

    def sheet_gets(self, now, wait=0.0, **more):
        """(lines, findings, how long the sheet waited for them), when it wants them `wait` seconds after it asked."""
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(week_news, "OWN_SWITCH", ("bench",)):     # a file every checkout has
            answer = week_news.ask(datetime.datetime.fromtimestamp(now), self.probes(**more), self.sheets)
        time.sleep(wait)
        begun = time.monotonic()
        return (*answer(), time.monotonic() - begun)

    def test_a_checkout_without_a_switch_file_of_its_own_asks_nobody(self):
        """A clone that somebody only tries has no week there, and gcloud is not theirs to be started."""
        with mock.patch.object(week_news, "OWN_SWITCH", ("ops", "autopilot", "no-such.local.json")), mock.patch.object(week_news.subprocess, "Popen") as started:
            self.assertEqual(week_news.ask(datetime.datetime.fromtimestamp(at(1)), self.probes(), self.sheets)(), ([], []))
        started.assert_not_called()

    def test_the_sheet_gets_lines_and_findings(self):
        lines, findings, _ = self.sheet_gets(at(1))
        self.assertEqual((len(lines), findings), (6, []))
        lines, findings, _ = self.sheet_gets(at(10), agent={"Label": "x"})
        self.assertEqual((len(findings), len(findings[0]), findings[0][:2]), (1, 6, ("cloud:begin", True)))
        self.assertIn("launchctl kickstart", findings[0][3])

    def test_a_slow_sign_in_runs_beside_the_sheets_own_work(self):
        """A sign-in may take longer than the sheet waits, so it begins before the sheet's own work."""
        self.gcloud('sleep 5.5; case "$*" in "auth print-access-token") echo made-up-key;; "config get-value project") echo made-up;; *) exit 9;; esac')
        lines, _, seconds = self.sheet_gets(at(1), wait=4)
        self.assertEqual(len(lines), 6, lines)
        self.assertLess(seconds, week_news.WAIT_S)

    def test_the_sheet_waits_five_seconds_at_most(self):
        self.server.way = "slow text"
        lines, _, seconds = self.sheet_gets(at(1))
        self.assertRegex(lines[0], "run 0001 is over since .*; the text of run 0001 was not read", "what has come is said")
        self.assertLess(seconds, week_news.WAIT_S + 1)
        self.server.way = "slow state"
        self.assertEqual(self.sheet_gets(at(1))[0], ["the cloud week: not read, no answer in time"], "said by the program itself: no thread holds it back")
        mark = os.path.join(self.top, "child")
        self.gcloud(f'(sleep 30) & echo $! > {mark}.pid; wait')
        lines, findings, seconds = self.sheet_gets(at(1))
        self.assertEqual((lines, findings), (["the cloud week: not read, no answer in time"], []))
        self.assertLess(seconds, week_news.WAIT_S + 1)
        self.assertGone(f"{mark}.pid")
        with mock.patch.object(week_news.subprocess, "Popen", side_effect=OSError("no more processes")):
            self.assertEqual(self.sheet_gets(at(1))[0], ["the cloud week: not read, the question could not be asked (OSError)"])

    def morning(self, day):
        """The sheet of that day -> the mark of its call, or None."""
        lines, findings, _ = self.sheet_gets(at(day))
        self.sheet(at(day), lines)
        self.assertLessEqual(len(findings), 1)
        self.assertLessEqual(len(lines) + len(findings), 7)
        self.called = findings[0] if findings else None
        return self.called and self.called[4]

    def test_a_week_that_stays_unread_is_a_call_on_the_third_morning(self):
        self.gcloud('echo "ERROR: log in again" >&2; exit 1')
        self.assertEqual([self.morning(day) for day in (1, 2)], [None, None])
        self.assertEqual(self.morning(3), "sign-in")
        name, person, what, step, _, then = self.called
        self.assertEqual((name, person), ("cloud:unread", True))
        self.assertEqual(what, "the cloud week was not read on 3 mornings in a row, and one that never begins would go unseen: "
                         "no sign-in on this computer (ERROR: log in again); type: gcloud auth login")
        self.assertRegex(step, r"^cd \S+ && gcloud auth login && python3 scripts/week_news\.py$")
        self.assertTrue(then)
        self.assertEqual(self.morning(3), "sign-in", "the same day's sheet is written anew and is no fourth morning")
        self.assertIn("on 3 mornings", self.called[2])
        self.assertEqual(self.morning(4), "sign-in", "the same mark: it is not told again")
        self.assertIn("on 4 mornings", self.called[2])
        self.server.way, good = 403, 'case "$2" in print-access-token) echo made-up-key;; *) echo made-up;; esac'
        self.gcloud(good)
        self.assertEqual(self.morning(5), "right; sign-in", "another cause is told, beside the one that was")
        self.assertIn("gcloud auth list", self.called[3])
        self.gcloud('echo "ERROR: log in again" >&2; exit 1')
        self.assertEqual(self.morning(6), "right; sign-in", "and neither again")

    def test_a_good_morning_begins_the_count_again(self):
        good = 'case "$2" in print-access-token) echo made-up-key;; *) echo made-up;; esac'
        said = []
        for day in range(1, 7):
            self.gcloud(good if day == 3 else "exit 1")
            said.append(self.morning(day))
        self.assertEqual(said, [None, None, None, None, None, "sign-in"])

    def test_every_reason_has_a_command(self):
        """Whatever keeps the week unread, for three mornings: its own word, and one whole command."""
        for way, script, mark, command in ((404, None, "bucket", "gcloud config get-value project"), ("garbage", None, "content", "python3 scripts/week_news.py"),
                                           (500, None, "no answer", "--seconds 60"), (None, "gone", "gcloud", "python3 scripts/week_news.py")):
            self.server.way = way
            if script == "gone":
                os.remove(os.path.join(self.bin, "gcloud"))
                self.env["PATH"] = self.bin
            lines, _, _ = self.sheet_gets(at(9))
            for day in (7, 8):
                self.sheet(at(day), lines)
            finding = self.sheet_gets(at(9))[1][0]
            self.assertEqual(finding[4], mark, lines)
            self.assertRegex(finding[3], r"^cd \S+ && .*" + command)

    def test_a_rehearsal_asks_no_bucket(self):
        self.assertEqual(self.sheet_gets(at(1), given={})[:2], ([], []))
        self.assertEqual(len(self.sheet_gets(at(1), given={"cloud_bucket": self.files.path})[0]), 6)
        self.assertEqual(self.server.asked, [])

    def test_whatever_comes_back_the_sheet_gets_its_line(self):
        program = os.path.join(self.top, "week_news.py")
        for answer in ("  ", "{", "[]", '{"lines": 1, "findings": []}', '{"lines": []}'):
            with open(program, "w") as fh:
                fh.write(f"print({answer!r})\n")
            with mock.patch.object(week_news, "__file__", program):
                lines, findings, _ = self.sheet_gets(at(1))
            self.assertEqual((len(lines), findings), (1, []), answer)
            self.assertTrue(lines[0].startswith("the cloud week: not read, " + ("its answer has another form" if answer.strip() else "no answer in its time")), lines)


def running(pid):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return not os.path.isdir("/proc")


class Sheet(Case):
    """scripts/night_report.py with the news in it: the program itself, over the made-up week of its own selftest."""

    def world(self):
        import night_report_selftest as selftest
        tmp = os.path.join(self.top, "checkout")
        os.makedirs(tmp)
        for name in ("scripts", "android", "models"):
            os.symlink(os.path.join(selftest.REPO, name), os.path.join(tmp, name))
        with mock.patch.object(sys, "path", [os.path.join(tmp, "scripts"), *(p for p in sys.path if os.path.abspath(p or ".") != HERE)]):
            for name in ("night_report", "week_news", "dashboard_job", "dashboard_post", "hold_eta"):
                sys.modules.pop(name, None)
            import night_report
        self.addCleanup(sys.modules.pop, "night_report", None)
        week = selftest.Week(night_report, files=3)
        week.given["cloud_bucket"] = self.files.path
        week.write("ops/local-paths.json", json.dumps({"morning_call": f"cat >> {self.top}/called"}))
        return selftest, night_report, week

    def called(self):
        with contextlib.suppress(OSError), open(os.path.join(self.top, "called"), encoding="utf-8") as fh:
            return fh.read()
        return ""

    def test_the_morning(self):
        selftest, nr, week = self.world()
        begun = selftest.at(-1, "12:17").timestamp()        # the Sunday before that week's first night
        self.assertEqual(begun, BEGIN)
        self.files.week("0001", BEGIN, lines=TEXT, changed=3)

        def morning(day):
            """That morning's sheet, whole."""
            if day < 3:
                week.night(day, f"r{day + 1}")
            else:
                week.choice(selftest.at(day, "02:00"), None, p1=("done", "admitted"))
            rc, out = week.main_run(selftest.at(day))
            self.assertEqual(rc, 0, out)
            with open(week.saved(f"{selftest.at(day):%F}.md"), encoding="utf-8") as fh:
                return fh.read()
        sheet = morning(0)
        ran = sheet.split("## 2. Ran")[1].split("## 3.")[0]
        for line in ("- the cloud week: run 0001 is over since 03-01 14:17, complete;", f"- run 0001: {TEXT[0]}", *(f"- {x}" for x in TEXT[1:])):
            self.assertIn(line, ran)
        self.assertNotIn("cloud", self.called())
        sheet = morning(1)
        self.assertNotIn(TEXT[1], sheet, "the text stands in one sheet")
        self.assertIn("its text is in the sheet of 03-02", sheet)
        for day in range(2, 6):
            morning(day)
        self.assertNotIn("cloud", self.called())
        morning(7)          # no sheet on the seventh day; the week was due 12:17 that day and a late start may still come
        self.assertIn("the cloud week has not begun: the next one was due 03-08 12:17", self.called())
        self.assertIn("Type: cd ", self.called())
        self.assertNotIn("tokens per second", self.called(), "no number leaves with a call")
        self.assertNotIn(TEXT[1][:20], self.called())
        before = self.called()
        sheet = morning(8)
        self.assertEqual(self.called().count("cloud week has not begun"), before.count("cloud week has not begun"), "told once")
        self.assertRegex(sheet, r"\*\*a person\*\* \(told 03-09\): the cloud week has not begun: the next one was due 03-08 12:17 and no daily start began it")

    def test_a_week_that_stays_unread(self):
        """The bucket holds what nobody can read, for eight mornings with a good one in between: one call, on the third in a row."""
        selftest, nr, week = self.world()
        calls = []
        for day in range(8):
            self.files.put("state/0001/claim.json", b"{" if day != 2 else json.dumps({"kind": "first", "epoch": BEGIN}).encode())
            week.choice(selftest.at(day, "02:00"), None, p1=("done", "admitted"))
            rc, out = week.main_run(selftest.at(day))
            self.assertEqual(rc, 0, out)
            calls.append(self.called().count("the cloud week was not read on 3 mornings in a row"))
            self.assertEqual(self.called().count("the cloud week was not read"), calls[-1], "told once")
        self.assertEqual(calls, [0, 0, 0, 0, 0, 1, 1, 1])
        with open(week.saved(f"{selftest.at(7):%F}.md"), encoding="utf-8") as fh:
            self.assertRegex(fh.read(), r"\*\*a person\*\* \(told 03-07\): the cloud week was not read on 5 mornings in a row")

    def test_the_older_run_on_rented_phones_is_named(self):
        """From the job's own ledger: a unit of the platform, begun in the last seven days, while the switch lets it begin."""
        selftest, nr, week = self.world()
        self.files.week("0001", BEGIN)
        schedule = {"devices": {"lab": {"platform": "ddp"}, "p1": {"platform": "android"}}}
        row = lambda day, key, verdict="OK", campaign="results/raw/x": "\t".join(        # noqa: E731
            [f"{selftest.at(day, '02:10'):%F %T}", f"{selftest.at(day, '03:00'):%F %T}", key, campaign, verdict, "ok", "0", "50", "1"])
        week.write("logs/dashboard-job/ledger.tsv", "\n".join(["head", row(-9, "lab"), row(-2, "lab", "DEVICE"), row(-1, "p1"), row(-1, "lab", "CONFIG", ""),
                                                                row(0, "lab", "NOTHING")]) + "\n")
        self.assertEqual(nr.older_cloud_runs(schedule, selftest.at(0)), [], "the switch does not let it begin")
        week.write("ops/autopilot/switch.json", '{"ddp_weekly": true}')
        self.assertEqual(nr.older_cloud_runs(schedule, selftest.at(0)), [selftest.at(-2, "02:10")], "a phone of its own, one refused before it began and one of last week are not paid")
        said = lambda: [x for x in week.facts(selftest.at(0))["ran"] if x.startswith("two runs a week")]       # noqa: E731
        with mock.patch.object(nr, "older_cloud_runs", lambda *_: [selftest.at(-1, "02:10"), selftest.at(-2, "02:10")]):
            self.assertRegex(said()[0], r"the dashboard job's own \(begun 03-01 02:10\) and run 0001 of the cloud week \(begun 03-01 12:17\)")
        self.assertEqual(said(), [])

    def test_this_computers_own_timer_told_it_already(self):
        """One week, one call: the log of the timer here says more than the bucket does."""
        selftest, nr, week = self.world()
        self.files.week("0001", BEGIN - 7 * DAY)
        found = [nr.Finding("cloud:start", True, "the timer did not start it", "cd /x && y", "start")]
        with mock.patch.object(nr, "cloud_week", lambda now, probes: ("the cloud week: x", found)):
            self.assertEqual([i for i in week.calls(selftest.at(3)) if i.startswith("cloud:")], ["cloud:start"])
        self.assertEqual([i for i in week.calls(selftest.at(3)) if i.startswith("cloud:")], ["cloud:begin"])
        self.files.week("0002", BEGIN + DAY, page=False)
        with mock.patch.object(nr, "cloud_week", lambda now, probes: ("the cloud week: x", found)):
            self.assertEqual(sorted(i for i in week.calls(selftest.at(3)) if i.startswith("cloud:")), ["cloud:page", "cloud:start"], "that one its log does not say")

    def test_a_checkout_without_the_module(self):
        selftest, nr, week = self.world()
        with mock.patch.object(nr, "week_news", None):
            self.assertFalse([x for x in week.facts(selftest.at(0))["ran"] if "cloud week" in x])


@unittest.skipUnless(os.path.isfile(os.path.join(HERE, "cloud_week", "fake_cloud.py")), "this checkout has no ./bench cloud-week")
class Real(unittest.TestCase):
    """The weeks of ./bench cloud-week itself, on its own stand-in cloud: the made-up folders above are only as good as this."""

    def setUp(self):
        sys.path.insert(0, os.path.join(HERE, "cloud_week"))
        self.addCleanup(sys.path.remove, os.path.join(HERE, "cloud_week"))
        import test_week
        self.t = test_week.WeekTest("test_a_week_then_nothing_then_the_next_week")
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        self.fake = self.t.fake
        # its gcloud says one word to every question, the project's name too: the stand-in's one bucket goes by the name that makes
        self.t.settings(bucket="gs://made-up-token-devicerun")
        storage = self.fake.storage
        self.fake.storage = lambda method, path, *rest: storage(method, path.replace("/b/made-up-token-devicerun/", "/b/made-up-bucket/"), *rest)
        # four launches a row, as the weekly list has them: a change needs three that count
        self.t.write_list([row.replace("runs=1", "runs=4") for row in self.t.lines("my.cells")])

    def ask(self):
        now = datetime.datetime.fromtimestamp(self.fake.now())
        env = {**os.environ, "PATH": f"{self.fake.tools}:{os.environ['PATH']}", "BENCH_STORAGE_ENDPOINT": self.fake.url}
        env.pop("CI", None)
        p = subprocess.run([sys.executable, PROGRAM, "--now", f"{now:%F %T}"], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertLessEqual(len(p.stdout.splitlines()), 9)
        return p.stdout

    def week(self):
        return self.fake.week(self.t.folder / "cloud-week.json")

    def test_from_the_first_week_to_one_that_never_begins(self):
        self.assertEqual(self.ask(), "the cloud week: the bucket holds none yet\n")
        self.week()
        said = self.ask()
        self.assertRegex(said, r"^the cloud week: run 0001 is over since .*, complete; the next one is due .*; no numbers changed, \d+\.\d\d of \d+ dollars\nrun 0001: LiteRT-LM v0\.21\.0 ")
        self.assertRegex(said, r" Page: https://\S+/edge-llm-bench/week/page/0001\.html\n$")
        self.assertIn("edge-llm-bench/week/page/0001.html", self.fake.objects, "the page is where the link says")
        self.fake.ahead += 7 * DAY - H                                   # the scheduler comes an hour early
        self.t.index(litert=["v0.22.0"])
        self.fake.litert("v0.22.0", 401.25, 21.75, pinned=False)         # a new release, and it is slower on the CPU
        self.fake.litert("v0.22.0-pregpu", 2001.25, 81.75, pinned=False)
        self.week()
        said = self.ask()
        self.assertRegex(said, r"; (no numbers|\d+ numbers?) changed, [1-9]\d* not decided yet, .*\nrun 0002: ")
        self.assertRegex(said, r"(\n|run 0002: )LiteRT-LM v0\.21\.0 on Galaxy S26 \(cloud\) and Pixel 9 \(cloud\), .* LiteRT-LM v0\.21\.0 31\.8 and ")
        self.assertRegex(said, r"\nNew versions: LiteRT-LM v0\.22\.0 \(before: v0\.21\.0\)\.")
        self.assertRegex(said, r"(\n|run 0002: )Not decided( yet)?: ")
        self.fake.ahead += 7 * DAY + 4 * H
        said = self.ask()
        self.assertRegex(said, r"^the cloud week has not begun: the next one was due ")
        self.assertIn("\na person is needed: the cloud week has not begun", said, "two weeks in a row began at the same hour")

    def test_the_folder_of_a_copy_is_there_before_an_archive_is_unpacked(self):
        folder, seen = os.path.join(str(self.t.folder), "copy"), []

        class Store:
            def files(self, top):
                return [f"{top}{n}.json" for n in range(3)]

            def read(self, name):
                seen.append(os.path.isdir(os.path.join(folder, "raw")))
                return b"{}"
        self.assertEqual((week_news.fetch(Store(), folder), seen), (6, [True] * 6))

    def test_the_page_from_a_copy(self):
        """What a call says to type when a run has no page, whole."""
        self.week()
        copy = os.path.join(str(self.t.folder), "copy")
        env = {**os.environ, "PATH": f"{self.fake.tools}:{os.environ['PATH']}", "BENCH_STORAGE_ENDPOINT": self.fake.url}
        for command in ([sys.executable, PROGRAM, "--fetch", copy], ["./bench", "page", "--results", copy], ["./bench", "digest", "--results", copy]):
            p = subprocess.run(command, env=env, cwd=os.path.dirname(HERE), capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, (command, p.stdout[-600:], p.stderr[-600:]))
        self.assertTrue(os.path.isfile(os.path.join(copy, "page", "index.html")))
        with open(os.path.join(copy, "page", "digest.txt"), encoding="utf-8") as fh:
            self.assertIn("LiteRT-LM", fh.read())

    def test_under_way_and_killed(self):
        self.fake.behave["cpu"] = 25
        process = self.fake.start(self.t.folder / "cloud-week.json")
        try:
            self.t.wait_for(lambda: self.t.state("made.json"))
            self.assertRegex(self.ask(), r"^the cloud week: run 0001 is under way since \S+ \S+, \d of \d jobs over\n$")
        finally:
            process.kill()
            process.communicate()
        self.fake.ahead += H
        self.assertIn("nobody works on it since", self.ask())
        self.assertNotIn("a person is needed", self.ask())
        self.fake.ahead += 28 * H
        self.assertIn("a person is needed: the cloud week does not get on: run 0001", self.ask())

    def test_no_phone_gives_a_number(self):
        self.fake.behave.update(cpu="fail", gpu="fail")
        self.week()
        self.assertRegex(self.ask(), r"without a number: m1q-36 has no number \(.+\); tokay-35 has no number \(.+\); the next try is due ")

    def test_a_change_as_the_digest_writes_it(self):
        """The text and the count of a real ./bench digest over a results folder in which a new version is a fifth slower, two weeks in a row: between days it takes two nights a side."""
        sys.path.insert(0, os.path.join(HERE, "history_page"))
        self.addCleanup(sys.path.remove, os.path.join(HERE, "history_page"))
        import test_history_page
        top = tempfile.TemporaryDirectory(prefix="week-news-")
        self.addCleanup(top.cleanup)
        files, page = Files(os.path.join(top.name, "bucket")), test_history_page.HistoryPage("test_a_slowdown_of_8_percent_is_reported")
        self.addCleanup(page.doCleanups)
        page.setUp()
        page.results.weeks(["v0.21.0"] * 6 + ["v0.22.0"] * 2, **{"v0.22.0": (80.0, 1000.0)})
        text, changes = page.digest("--link", "page/0003.html")
        self.assertTrue(changes["changed"])
        written = [text, json.dumps(changes)]
        files.week("0003", BEGIN, written=written)
        facts = {}
        week_news.collect(week_news.Folder(files.path), at(1), facts)
        lines, _ = week_news.say(facts, at(1))
        self.assertRegex(lines[0], r"; [1-9]\d* numbers? changed")
        self.assertEqual(len(lines) - 1, len([ln for ln in written[0].splitlines() if ln != "page/0003.html"]), "every line of it, and no line that holds only the page's name")
        self.assertRegex("\n".join(lines), r"\n(run 0003: )?Lower: LiteRT-LM decode .* 80\.0 tokens per second with v0\.22\.0 ")
        self.assertEqual("\n".join(lines).count("page/0003.html"), 1)

    def test_the_rules_are_those_of_the_week(self):
        import settings
        import week
        self.assertEqual((week_news.DAY, week_news.SLACK, week_news.AGAIN_S, week_news.MORE_TRIES, week_news.DAYS),
                         (week.DAY, week.SLACK, week.AGAIN_S, week.MORE_TRIES, settings.DEFAULTS["days_between_runs"]))


if __name__ == "__main__":
    unittest.main()

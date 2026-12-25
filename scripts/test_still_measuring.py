#!/usr/bin/env python3
"""The two steps of .github/workflows/still-measuring.yml, run as they stand in the file against a small web server in the place of
GitHub: when the run is red, what it says, and what the red job is called. No network.

  python3 scripts/test_still_measuring.py
"""
import contextlib
import csv
import datetime
import http.server
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest.mock import patch
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/still-measuring.yml").read_text(encoding="utf-8")
SCRIPT, VERDICT = (textwrap.dedent(text) for text in re.findall(r"^        run: \|\n((?:(?: {10}.*)?\n)+)", WORKFLOW, re.M))
JAPAN = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime(2027, 1, 20, 13, 7, tzinfo=JAPAN)
REPORT = "`./bench night-report` on the computer that measures"
W_SENTENCE = "Something waits for a person (the morning check last ended "      # how it begins
NOT_DONE = "This shows on one day in seven at most: a green look tomorrow does not mean that it is done."
SCHEDULE = {"devices": {
    "mac": {"platform": "mac", "display": "The Mac", "identifier": "M-1"},
    "one": {"platform": "android", "display": "Phone One", "identifier": "P-1"},
    "two": {"platform": "iphone", "display": "Phone Two", "identifier": "P-2"},
    "lab": {"platform": "ddp", "display": "Lab Phone", "identifier": "L-1 (lab)", "interval_days": 6},
    "hand": {"platform": "iphone", "display": "Hand Phone", "identifier": "H-1", "auto": False}}}


def value(name):
    return re.search(rf"^  {name}: ([^#\n]+)", WORKFLOW, re.M).group(1).strip()


def ago(hours):
    return (NOW - datetime.timedelta(hours=hours)).isoformat()


def heartbeat(check=4.6, night=7.6, call="-", **other):
    return json.dumps({"form": 1, "check_ended": check if isinstance(check, str) else ago(check), "call_sent": call,
                       "night_started": night if isinstance(night, str) else ago(night), **other})


def records(ages, form="%Y-%m-%dT%H:%M:%SZ"):
    """ages: {device: hours since its newest record}"""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["timestamp", "device", "decode_tps"])
    for device, age in ages.items():
        for older in (0, 400):   # the newest one counts, wherever it stands in the file
            time = (NOW - datetime.timedelta(hours=age + older)).astimezone(datetime.timezone.utc)
            writer.writerow([time.strftime(form), device, "98.76"])
    return out.getvalue()


ALIVE = {"P-1": 5, "P-2": 30, "L-1 (lab)": 100}
STOPPED = {"P-1": 60, "P-2": 70, "L-1 (lab)": 100}


class Server(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        world, url = self.server.world, urllib.parse.urlsplit(self.path)
        path = url.path.removeprefix("/repos/somebody/bench/contents/")
        branch = urllib.parse.parse_qs(url.query).get("ref", ["main"])[0]
        world["asked"].append(self.headers["Authorization"])
        text = world["files"].get((branch, path))
        if world["refuse"].get(path, 0) > 0:
            world["refuse"][path] -= 1
            self.send_error(503)
        elif text is None:
            self.send_error(404)
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(text.encode())

    def log_message(self, *_):
        pass


class Look(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def look(self, beat, ages=ALIVE, form="%Y-%m-%dT%H:%M:%SZ", refuse=None, now=NOW.isoformat(), paused=""):
        """-> (the sentences that make it red, the warnings, everything it printed)"""
        world = self.server.world = {"refuse": dict(refuse or {}), "asked": [], "files": {
            tuple(value("HEARTBEAT").split()): beat, ("main", "ops/dashboard-v1/schedule.json"): json.dumps(SCHEDULE),
            ("main", "results/summary/device-runs.csv"): ages if ages is None or isinstance(ages, str) else records(ages, form)}}
        script = SCRIPT.replace("TRIES, WAIT = 4, 30 ", "TRIES, WAIT = 4, 0 ")
        self.assertNotEqual(script, SCRIPT)
        with tempfile.NamedTemporaryFile("r", encoding="utf-8") as output:
            first = self.step(script, {
                "HEARTBEAT": value("HEARTBEAT"), "HOURS": value("HOURS"), "NOW": now, "PAUSED_UNTIL": paused, "TOKEN": "t0ken",
                "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "GITHUB_REPOSITORY": "somebody/bench",
                "GITHUB_OUTPUT": output.name})
            outputs = dict(line.split("=", 1) for line in output.read().splitlines())
        self.assertEqual((first.returncode, sorted(outputs)), (0, ["name", "red"]), first.stdout)
        self.assertEqual(set(world["asked"]), {"Bearer t0ken"})
        self.name = outputs["name"]
        second = self.step(VERDICT, {"RED": outputs["red"]})
        printed = first.stdout + second.stdout
        for word in ("98.76", "t0ken"):   # no speed and no token in a public log
            self.assertNotIn(word, printed)
        red = re.findall(r"^::error title=[^:]*::(.*)$", printed, re.M)
        self.assertEqual(second.returncode, 1 if red else 0, printed)
        self.assertEqual("\nOK: " in printed, not red)
        self.assertEqual(re.findall(r"^RED: (.*)$", printed, re.M), red)      # the first job's log says it as well
        self.assertEqual(self.name.count("; ") + 1, max(len(red), 1), self.name)
        return red, re.findall(r"^::warning title=[^:]*::(.*)$", printed, re.M), printed

    def step(self, script, env):
        run = subprocess.run([sys.executable, "-c", script], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env={"PATH": os.environ["PATH"], **env})
        self.assertNotIn("Traceback", run.stdout)
        return run

    def one(self, pattern, *args, **kwargs):
        """Red with this one sentence. -> everything it printed"""
        red, _, printed = self.look(*args, **kwargs)
        self.assertEqual(len(red), 1, printed)
        self.assertRegex(red[0], pattern)
        return printed

    def green(self, *args, **kwargs):
        red, warned, printed = self.look(*args, **kwargs)
        self.assertEqual((red, warned), ([], []))
        return printed

    def test_47_hours_is_green_and_49_is_red(self):
        self.green(heartbeat(47, 47), STOPPED)
        self.assertEqual(self.look(heartbeat(49, 52), STOPPED)[0], [
            "The computer that measures gives no sign of life: its morning check last ended 2027-01-18 03:07 UTC (49 hours ago), a night "
            "last started 2027-01-18 00:07 UTC (52 hours ago), and the newest record on main is from Phone One, 2027-01-17 16:07 UTC (60 "
            "hours ago). First look whether it is on, awake and signed in; if it runs, type `gh auth status` there. If that is fine, run "
            f"{REPORT}: the check that sends the sign may not load."])

    def test_only_the_sign_of_life_does_not_come_out(self):
        self.assertEqual(self.look(heartbeat(49, 52), {**STOPPED, "P-2": 23})[0], [
            "The computer that measures runs, only its sign of life does not come out: the newest record on main is from Phone Two, "
            "2027-01-19 05:07 UTC (23 hours ago), but by that sign the morning check last ended 2027-01-18 03:07 UTC (49 hours ago) and a "
            "night last started 2027-01-18 00:07 UTC (52 hours ago). First run `python3 scripts/heartbeat.py --show` on the computer that "
            "measures: it says why. The usual cause is the sign-in: `gh auth status`. If that is fine, run "
            f"{REPORT}: the check that sends the sign may not load."])
        self.one("gives no sign of life: ", heartbeat(49, 52), {**STOPPED, "P-2": 25})

    def test_only_one_of_the_two_stopped(self):
        self.one(r"^The nights go on \(one last started .* \(8 hours ago\)\), but the morning check last ended .* \(49 hours ago\): first run ",
                 heartbeat(check=49))
        self.one(r"^The morning check goes on \(it last ended .* \(5 hours ago\)\), but a night last started .* \(49 hours ago\): first run ",
                 heartbeat(night=49))

    def test_never(self):
        show = r"; the newest record on main is from Phone One, .* If it is on: first run `python3 scripts/heartbeat\.py --show` on the computer that "
        self.one(r"^There is no heartbeat\.json on the branch heartbeat; the newest record on main is from Phone One, .* Either the sign of life was "
                 r"never switched on, or the branch was deleted\. First run `python3 scripts/heartbeat\.py --show` on the computer that measures\.$", None)
        self.one(r"measures; if nobody can, the computer itself is stopped\.$", None, STOPPED)
        self.one(r"^No night has reported yet: heartbeat\.json on the branch heartbeat holds no time" + show, heartbeat("-", "-"))
        self.one("its morning check never ended, a night last started ", heartbeat("-", 49), STOPPED)
        self.one("its morning check last ended .*, a night never started, ", heartbeat(49, "-"), STOPPED)
        self.one("the morning check never ended: first run ", heartbeat("-"))

    def test_the_letter_of_the_call(self):
        self.green(heartbeat(call="Y"))
        self.one(r"^The morning check needed a person and could not send its call \(it last ended ", heartbeat(call="N"))
        self.one(rf"^{re.escape(W_SENTENCE)}", heartbeat(call="W"))
        self.assertEqual(len(self.look(heartbeat(49, 49, call="N"))[0]), 2)

    def test_one_look_at_the_letter_w_is_enough_and_green_is_not_done(self):
        """The letter shows on one day in seven at most."""
        self.one(f"first run {REPORT} and do what it asks for", heartbeat(call="W"))
        self.one(re.escape(NOT_DONE), heartbeat(call="W"))
        self.assertIn(f"OK: the computer that measures is alive. Whether something waits for a person there, only {REPORT} says.\n",
                      self.green(heartbeat(call="-")))

    def test_the_red_job_is_called_by_what_is_wrong(self):
        silent = {"P-1": 150, "P-2": 150, "L-1 (lab)": 160}
        for name, look in (
                ("the computer that measures is alive", {"beat": heartbeat()}),
                ("a planned pause", {"beat": heartbeat(200, 200), "paused": "2027-01-21"}),
                ("the planned pause does not count", {"beat": heartbeat(), "paused": "next week"}),
                ("the records on main could not be read", {"beat": heartbeat(), "ages": None}),
                ("there is no file from the computer on the branch heartbeat", {"beat": None}),
                ("there is no file from the computer on the branch heartbeat, and no new record for 60 hours", {"beat": None, "ages": STOPPED}),
                ("no night has reported yet", {"beat": heartbeat("-", "-")}),
                ("no night has reported yet", {"beat": heartbeat(night="-")}),
                ("no morning check has reported yet", {"beat": heartbeat(check="-")}),
                ("a trial of the mail", {"beat": heartbeat(), "paused": "trial"}),
                ("a trial of the mail; there is no file from the computer on the branch heartbeat", {"beat": None, "paused": "Trial "}),
                ("a trial of the mail; no sign of life from the computer for 48 hours",
                 {"beat": heartbeat(49, 49), "ages": STOPPED, "paused": "trial"}),
                ("no sign of life from the computer for 48 hours, but new records", {"beat": heartbeat(49, 49)}),
                ("no sign of life from the computer for 48 hours", {"beat": heartbeat(49, 49), "ages": STOPPED}),
                ("no morning check for 48 hours", {"beat": heartbeat(check=49)}),
                ("no night has started for 48 hours", {"beat": heartbeat(night=49)}),
                ("no new record for 6 days", {"beat": heartbeat(), "ages": silent}),
                ("no phone has a new record for 7 days", {"beat": heartbeat(), "ages": {"M-1": 2, "P-1": 170, "P-2": 170}}),
                ("a call to a person could not be sent", {"beat": heartbeat(call="N")}),
                ("something waits for a person", {"beat": heartbeat(call="W")}),
                ("the sign of life could not be read", {"beat": "no json"}),
                ("no morning check for 48 hours; a call to a person could not be sent", {"beat": heartbeat(check=49, call="N")})):
            with self.subTest(name):
                self.look(**look)
                self.assertEqual(self.name, name)
        # no answer from the first job: the second is red all the same
        broken = self.step(VERDICT, {"RED": ""})
        self.assertEqual(broken.returncode, 1)
        self.assertIn("::The look itself broke before it had an answer: first read the log", broken.stdout)

    def test_a_trial_is_red_and_hides_nothing(self):
        self.one("^This run is red on purpose: a trial, to see whether GitHub's mail about a red run arrives. ", heartbeat(), paused="trial")
        self.assertRegex(self.look(heartbeat(49, 49), STOPPED, paused="trial")[0][1], "gives no sign of life")

    def test_a_file_that_cannot_be_read_is_not_called_old(self):
        whole = json.loads(heartbeat())
        lacks = [json.dumps({k: v for k, v in whole.items() if k != name}) for name in whole]
        for beat in ("", "no json", "[]", "{}", *lacks, heartbeat(form=2), heartbeat(call="maybe"), heartbeat("yesterday"),
                     heartbeat(check=5).replace(f'"{ago(5)}"', "5"), heartbeat(check=-1.5), heartbeat(night=-1.5)):
            with self.subTest(beat):
                self.one(r"^The sign of life of the computer that measures could not be read \(heartbeat\.json on the branch heartbeat: .+\); the "
                         r"newest record on main is from Phone One, .* First open that file on GitHub, then ", beat)
        self.green(heartbeat(check=-0.5))   # half an hour ahead: two clocks

    def test_a_file_cannot_write_a_line_of_the_log(self):
        red, warned, _ = self.look(heartbeat("x\n::warning title=x::planted"))
        self.assertEqual((len(red), warned), (1, []))

    def test_a_read_that_fails_is_tried_again(self):
        file, summary = value("HEARTBEAT").split()[1], "results/summary/device-runs.csv"
        self.green(heartbeat(), refuse={file: 3, summary: 3})
        self.one("could not be read .*HTTPError: HTTP Error 503", heartbeat(), refuse={file: 4})
        self.one("^The records on main could not be read .*HTTPError: HTTP Error 503", heartbeat(), refuse={summary: 4})

    def test_the_records_cannot_be_read(self):
        for ages in (None, "timestamp,phone\n2027-01-20T00:00:00Z,P-1\n", "timestamp,device\nyesterday,P-1\n"):
            with self.subTest(ages):
                self.one("^The records on main could not be read ", heartbeat(), ages)
        self.assertRegex(self.look(heartbeat(49, 49), None)[0][1], "gives no sign of life: .* and the records on main could not be read")

    def test_no_records_for_six_days(self):
        """A pause of the results is no alarm; one longer than any so far is."""
        self.green(heartbeat(), {"P-1": 143, "P-2": 150, "L-1 (lab)": 160})
        self.assertEqual(self.look(heartbeat(), {"P-1": 145, "P-2": 150, "L-1 (lab)": 160})[0], [
            "The computer that measures gives its signs, but no device brings new records: the newest record on main is from Phone One, "
            f"2027-01-14 03:07 UTC (6 days ago). First run {REPORT} and see why the results do not reach main."])
        self.one("no device brings new records: no device has a record on main", heartbeat(), {"X-9": 1})

    def test_all_phones_silent_and_the_mac_goes_on(self):
        self.assertEqual(self.look(heartbeat(), {"M-1": 2, "P-1": 167, "P-2": 180})[0], [])
        gone = {"M-1": 2, "P-1": 169, "P-2": 180, "L-1 (lab)": 100}
        self.assertEqual(self.look(heartbeat(), gone)[0], [
            "No phone gives a number any more: the newest record of a phone on main is from Phone One, 2027-01-13 03:07 UTC (7 days ago), while "
            f"the newest record on main is from The Mac, 2027-01-20 02:07 UTC (2 hours ago). First run {REPORT}: it says whether the phones "
            "answer. If they do not, look at what they share, the hub and its cable; if they do, see what it says about their nights."])
        for one in ("P-1", "P-2"):          # one phone that still measures is enough, an Android phone or an iPhone
            self.assertEqual(self.look(heartbeat(), {**gone, one: 1})[0], [])
        # neither the phone that is used by hand nor one in a lab stands for them
        self.assertEqual(len(self.look(heartbeat(), {**gone, "L-1 (lab)": 1, "H-1": 1})[0]), 1)
        self.green(heartbeat(), {"M-1": 2, "L-1 (lab)": 100})             # a computer that never had a phone
        # another fault is said beside it, and one that explains it in its place
        for name, beat in (("a call to a person could not be sent; no phone has a new record for 7 days", heartbeat(call="N")),
                           ("the sign of life could not be read; no phone has a new record for 7 days", "no json"),
                           ("no night has started for 48 hours", heartbeat(night=49))):
            with self.subTest(name):
                self.look(beat, gone)
                self.assertEqual(self.name, name)
        self.look(heartbeat(), {**gone, "M-1": 145, "L-1 (lab)": 160})
        self.assertEqual(self.name, "no new record for 6 days")

    def test_the_phones_answer_and_their_nights_give_no_number(self):
        """Every sign is there: the check ran, a night started, no call was needed. Only the numbers are missing."""
        self.look(heartbeat(4.6, 7.6, call="-"), {"M-1": 2, "P-1": 170, "P-2": 170})
        self.assertEqual(self.name, "no phone has a new record for 7 days")

    def test_the_morning_check_cannot_write_its_letter(self):
        """It would have called a person about the phones. The letter stays as it was, or the check does not come to its end any more."""
        for name, beat in (("no phone has a new record for 7 days", heartbeat(call="Y")),
                           ("no morning check for 48 hours; no phone has a new record for 7 days", heartbeat(check=170, call="-"))):
            with self.subTest(name):
                self.look(beat, {"M-1": 2, "P-1": 170, "P-2": 170})
                self.assertEqual(self.name, name)

    def test_what_waits_for_a_person_and_the_phones_are_silent(self):
        """The letter comes from the third day on, the line of the phones after a week: in between the name says so of the phones too."""
        waits = "something waits for a person"
        for age, name in ((71, waits), (75, f"{waits}, and no phone has a new record for 75 hours"), (167, f"{waits}, and no phone has a new record for 167 hours"),
                          (169, f"{waits}; no phone has a new record for 7 days")):
            with self.subTest(age):
                red, _, _ = self.look(heartbeat(call="W"), {"M-1": 2, "P-1": age, "P-2": age + 5})
                self.assertEqual(self.name, name)
                self.assertEqual("The newest record of a phone on main is from Phone One, " in red[0], 72 < age < 168)
        self.look(heartbeat(call="W"), {"M-1": 2, "P-1": 100, "P-2": 100}, paused="2027-01-21")
        self.assertEqual(self.name, waits)

    def test_a_month(self):
        """One look a day; on the third day something happens. -> {what the red job is called: the first day it is called so}"""
        def month(computer=True, phones=True, paused=""):
            named = {}
            for day in (*range(1, 15), 20, 30):
                gone = 24 * max(day - 3, 0)          # hours since the morning of the third day
                beat = 5 if computer else 5 + gone
                self.look(heartbeat(beat, beat + 3), {"M-1": 2 if computer else 2 + gone, "P-1": 9 if phones else 9 + gone, "P-2": 30 if phones else 30 + gone},
                          paused=paused)
                named.setdefault(self.name, day)
            return named
        alive = "the computer that measures is alive"
        self.assertEqual(month(), {alive: 1})
        self.assertEqual(month(phones=False), {alive: 1, "no phone has a new record for 7 days": 10})
        self.assertEqual(list(month(computer=False, phones=False).values()), [1, 5])
        self.assertEqual(month(phones=False, paused="2027-01-30"), {"a planned pause": 1})

    def test_one_phone_silent_for_a_week_is_named(self):
        self.green(heartbeat(), {**ALIVE, "P-1": 7 * 24 - 1, "L-1 (lab)": 8 * 24 - 1})
        red, warned, _ = self.look(heartbeat(), {**ALIVE, "P-1": 7 * 24 + 1})
        self.assertEqual((red, warned), ([], [
            f"Phone One has no new record on main since 2027-01-13 03:07 UTC (7 days ago): first see what {REPORT} says about it."]))
        self.assertRegex(self.look(heartbeat(), {**ALIVE, "L-1 (lab)": 8 * 24 + 1})[1][0], "^Lab Phone has no new record")
        red, warned, _ = self.look(heartbeat(49, 49), {**STOPPED, "P-1": 7 * 24 + 1})   # and in a red run too
        self.assertEqual((len(red), len(warned)), (1, 1))

    def test_whose_records_count(self):
        # a phone used by hand, a device the schedule does not know, a record from a wrong clock
        printed = self.one("from Phone Two, ", heartbeat(), {"P-1": -30, "P-2": 150, "L-1 (lab)": 160, "H-1": 1, "X-9": 1})
        self.assertIn("left out: 1 records dated after ", printed)
        self.assertNotIn("Hand Phone", printed)
        self.assertIn("Lab Phone: no record on main yet", self.green(heartbeat(), {"P-1": 5, "P-2": 5}))

    def test_a_planned_pause(self):
        long = {"P-1": 150, "P-2": 150, "L-1 (lab)": 160}
        for beat in (heartbeat(200, 200), heartbeat(200), heartbeat(night=200), heartbeat()):
            with self.subTest(beat):
                printed = self.green(beat, long, paused="2027-01-21")
                self.assertIn("paused until 2027-01-21 00:00 UTC: ages do not count\n", printed)
                self.assertIn("OK: a planned pause", printed)
        # what is no age counts in a pause too
        self.one("could not send its call", heartbeat(5, 200, call="N"), long, paused="2027-01-21")
        self.one(rf"^{re.escape(W_SENTENCE)}", heartbeat(5, 200, call="W"), long, paused="2027-01-21")
        self.one("^There is no ", None, long, paused="2027-01-21")
        self.green(heartbeat("-", "-"), long, paused="2027-01-21")
        # a call from before the pause waits until it is over
        for call in "NW":
            with self.subTest(call):
                self.green(heartbeat(200, 200, call=call), long, paused="2027-01-21")
                self.green(heartbeat(49, 5, call=call), long, paused="2027-01-21")
                self.assertEqual(len(self.look(heartbeat(200, 200, call=call), long, paused="2027-01-20")[0]), 2)
        # a rest longer than a week: red until a phone has a new record, also when the nights are back
        self.look(heartbeat(), {"M-1": 2, "P-1": 300, "P-2": 300}, paused="2027-01-20")
        self.assertEqual(self.name, "no phone has a new record for 7 days")
        self.assertEqual(self.look(heartbeat(), {"M-1": 2, "P-1": 5, "P-2": 300}, paused="2027-01-20")[0], [])
        # from its day on the ages count again
        self.one("gives no sign of life", heartbeat(200, 200), STOPPED, paused="2027-01-20")
        self.green(heartbeat(), paused="2027-01-02")

    def test_a_pause_without_a_near_end_does_not_count(self):
        self.green(heartbeat(200, 200), STOPPED, paused="2027-02-03")
        for paused in ("2027-02-04", "2072-01-21", "next week", "x\n::warning title=x::planted"):
            with self.subTest(paused):
                red, warned, _ = self.look(heartbeat(200, 200), STOPPED, paused=paused)
                self.assertEqual((len(red), warned), (2, []))
                self.assertRegex(red[0], "^The pause does not count ")
                self.one("^The pause does not count ", heartbeat(), paused=paused)

    def test_the_other_ways_to_write_a_time(self):
        for form in ("%Y-%m-%dT%H:%M:%S.123456+00:00", "%Y-%m-%dT%H:%M:%S"):
            self.assertEqual([bool(self.look(heartbeat(), {"P-1": age}, form)[0]) for age in (143, 145)], [False, True])
        self.one("gives no sign of life", heartbeat(), now="2027-01-25T00:00Z")


class ThisRepository(unittest.TestCase):
    def test_the_letter_w_gives_one_sentence(self):
        files = {value("HEARTBEAT").split()[1]: heartbeat(call="W"), "ops/dashboard-v1/schedule.json": json.dumps(SCHEDULE),
                 "results/summary/device-runs.csv": records(ALIVE)}

        def read(request, timeout):
            path = urllib.parse.urlsplit(request.full_url).path.split("/contents/", 1)[1]
            return io.BytesIO(files[path].encode())

        with tempfile.NamedTemporaryFile("r", encoding="utf-8") as output:
            env = {"GITHUB_OUTPUT": output.name, "HEARTBEAT": value("HEARTBEAT"), "HOURS": value("HOURS"), "NOW": NOW.isoformat(),
                   "PAUSED_UNTIL": "", "TOKEN": "test", "GITHUB_API_URL": "https://example.com", "GITHUB_REPOSITORY": "somebody/bench"}
            with patch.dict(os.environ, env), patch("urllib.request.urlopen", side_effect=read), contextlib.redirect_stdout(io.StringIO()):
                exec(SCRIPT, {})
            outputs = dict(line.split("=", 1) for line in output.read().splitlines())
        said = json.loads(outputs["red"])
        self.assertEqual((len(said), said[0].startswith(W_SENTENCE)), (1, True))
        with patch.dict(os.environ, {"RED": outputs["red"]}), contextlib.redirect_stdout(io.StringIO()) as printed:
            with self.assertRaises(SystemExit) as end:
                exec(VERDICT, {})
        self.assertEqual(end.exception.code, 1)
        self.assertTrue(printed.getvalue().rstrip().endswith("::" + said[0]))

    def test_its_own_records_and_schedule(self):
        """The columns and keys the look reads are those of the files here."""
        schedule = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))["devices"]
        self.assertTrue(all({"display", "identifier"} <= set(device) for device in schedule.values()))
        with open(ROOT / "results/summary/device-runs.csv", encoding="utf-8", newline="") as fh:
            seen = {row["device"] for row in csv.DictReader(fh) if datetime.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))}
        self.assertGreater(len(seen & {device["identifier"] for device in schedule.values()}), 3)

    def test_the_workflow_can_be_loaded(self):
        """A second ": " in a value without quotes makes the whole file unreadable for GitHub, and nothing would run."""
        outside = re.sub(r"^        run: \|\n(?:(?: {10}.*)?\n)+", "", WORKFLOW, flags=re.M)
        values = [re.sub(r"(^|\s)#.*", "", line) for line in outside.splitlines()]
        self.assertEqual([v for v in values if re.match(r"""\s*(?:- )?[\w-]+: +[^'"\s].*: """, v)], [])

    def test_the_workflow(self):
        self.assertEqual(re.findall(r'cron: "([^"]+)"', WORKFLOW), ["7 4 * * *", "7 12 * * *"])
        self.assertEqual(re.findall(r"^permissions:\n((?:  .*\n)+)", WORKFLOW, re.M), ["  contents: read\n"])
        self.assertNotIn("secrets.", WORKFLOW)
        self.assertNotIn("uses:", WORKFLOW)
        self.assertNotIn("${{", SCRIPT + VERDICT)   # what a person types comes in as a variable, never as code
        # the second job runs when the first broke too, and is called by the first one's answer
        self.assertIn("    outputs:\n      name: ${{ steps.look.outputs.name }}\n      red: ${{ steps.look.outputs.red }}\n", WORKFLOW)
        self.assertIn("    name: ${{ needs.look.outputs.name || 'the look itself broke' }}\n    needs: look\n    if: ${{ always() }}\n", WORKFLOW)
        self.assertIn("          RED: ${{ needs.look.outputs.red }}\n", WORKFLOW)
        self.assertIn("          NOW: ${{ inputs.now }}\n          PAUSED_UNTIL: ${{ inputs.trial && 'trial' || vars.WATCH_PAUSED_UNTIL }}\n", WORKFLOW)
        self.assertIn("      trial:\n        description: Red on purpose, to see whether GitHub's mail arrives\n        type: boolean\n"
                      "        default: false\n", WORKFLOW)


if __name__ == "__main__":
    unittest.main()

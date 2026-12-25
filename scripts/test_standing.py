#!/usr/bin/env python3
"""scripts/standing.py over made-up lists, logs and answers of launchctl, and the morning check itself with its lines. No launchd, no device.

    python3 scripts/test_standing.py [-k name]
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import standing  # noqa: E402

NOW = datetime.datetime(2026, 3, 9, 8, 30)
H = 3600


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="standing-")
        self.addCleanup(folder.cleanup)
        self.top = folder.name
        self.loaded, self.hours = {}, {}
        for name, value in (("LOCAL_PATHS", os.path.join(self.top, "local-paths.json")),):
            p = mock.patch.object(standing, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, name, text, age=0.0, now=NOW):
        path = os.path.join(self.top, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.utime(path, (now.timestamp() - age * H,) * 2)
        return path

    def program(self, n, age=1.0, pid=None, code=0, hours=26, loaded=True, log=True):
        """One entry of the list, with its log written `age` hours ago and launchd's answer."""
        if loaded:
            self.loaded[f"com.example.p{n}"] = [pid, code]
        entry = {"label": f"com.example.p{n}", "name": f"program {n}"}
        return {**entry, "log": self.write(f"p{n}.log", "x", age), "hours": hours} if log else entry

    def look(self, now=NOW, **lists):
        """What the sheet gets; every finding is a command to type or names a file, and has all its parts."""
        self.write("local-paths.json", json.dumps({f"morning_{k}": v for k, v in lists.items()}))
        lines, found = standing.look(now, {"agents_list": self.loaded, "running_hours": self.hours}, self.top)
        for name, person, what, step, mark, then in found:
            self.assertTrue(name and person is True and what and mark and then)
            self.assertRegex(step, r"^(launchctl \S|for l in \S|cd \S|no command: look at /)")
            self.assertNotRegex(step, r"<\w+>|\.\.\.")
        return lines, found

    def sheet(self, day, lines):
        self.write(f"{day}.md", "# x\n\n" + "".join(f"- {x}\n" for x in lines))


class Programs(Case):
    def test_all_is_well_in_one_line(self):
        lines, found = self.look(programs=[self.program(1), self.program(2, log=False), self.program(3, pid=77, code=75)])
        self.assertEqual((lines, found), (["the programs that feed the bench: 3 of 3 are well"], []))

    def test_what_launchd_does_not_know_is_one_call(self):
        listed = [self.program(1), self.program(2, loaded=False), self.program(3, loaded=False, age=900)]
        lines, found = self.look(programs=listed)
        self.assertEqual(lines, ["the programs that feed the bench: 1 of 3 are well; program 2 is not loaded, program 3 is not loaded"])
        (name, _, what, step, mark, then), = found
        self.assertEqual((name, mark), ("feeds:loaded", "com.example.p2; com.example.p3"))
        self.assertEqual(what, "launchd does not know 2 programs that feed the bench, so they never run: program 2, program 3")
        self.assertIn("for l in com.example.p2 com.example.p3; do launchctl enable", step)
        self.assertEqual(subprocess.run(["bash", "-n", "-c", step]).returncode, 0)
        self.assertIn("goes out of \"morning_programs\"", then)
        self.assertIn("1 program that feeds the bench, so it never runs: program 2", self.look(programs=listed[:2])[1][0][2])

    def test_an_error_two_mornings_in_a_row_is_a_call(self):
        listed = [self.program(1, code=1), self.program(2)]
        lines, found = self.look(programs=listed)
        self.assertEqual((lines, found), (["the programs that feed the bench: 1 of 2 are well; program 1 ended with 1"], []))
        self.sheet("2026-03-09", lines)
        self.assertEqual(self.look(programs=listed)[1], [], "the sheet of today is written anew")
        self.sheet("2026-03-08", lines)
        (name, _, what, step, mark, _), = self.look(programs=listed)[1]
        self.assertEqual((name, step, mark), ("feeds:com.example.p1", "launchctl kickstart gui/$(id -u)/com.example.p1", "end"))
        self.assertIn("ended with an error on two mornings in a row, the last time with 1", what)
        self.loaded["com.example.p1"] = [None, 0]
        self.assertEqual(self.look(programs=listed)[1], [], "it ended well since")
        self.loaded["com.example.p1"] = [12, 1]
        self.assertEqual(self.look(programs=listed)[1], [], "it runs now; how the run before ended is over")
        self.loaded["com.example.p1"] = [None, -15]
        self.sheet("2026-03-07", lines)
        self.sheet("2026-03-08", ["the programs that feed the bench: 2 of 2 are well"])
        self.assertEqual(self.look(programs=listed)[1], [], "yesterday it was well")

    def test_a_log_older_than_its_rhythm_is_a_call(self):
        listed = [self.program(1, age=26.5), self.program(2, age=25.5), self.program(3, age=100, hours=200)]
        lines, found = self.look(programs=listed)
        self.assertEqual(lines, ["the programs that feed the bench: 2 of 3 are well; program 1 wrote its log last 03-08 06:00"])
        (name, _, what, step, mark, then), = found
        self.assertEqual((name, step, mark), ("feeds:com.example.p1", "launchctl kickstart gui/$(id -u)/com.example.p1", "log"))
        self.assertIn("may be silent for 26 hours", what)
        self.assertIn(listed[0]["log"], then)
        self.loaded["com.example.p1"] = [55, 0]
        self.assertEqual(self.look(programs=listed)[1][0][3], "launchctl kickstart -k gui/$(id -u)/com.example.p1", "one that hangs is ended first")
        os.remove(listed[0]["log"])
        lines, found = self.look(programs=listed)
        self.assertIn("program 1 never wrote its log", lines[0])
        self.assertEqual(len(found), 1)

    def test_a_run_that_does_not_end_is_a_call(self):
        """launchd starts no second run beside it, so the program stands still although it runs."""
        listed = [{**self.program(1, pid=55, log=False), "longest": 6}, self.program(2, pid=66, log=False)]
        self.hours = {55: 5.9, 66: 900.0}
        self.assertEqual(self.look(programs=listed), (["the programs that feed the bench: 2 of 2 are well"], []), "one without the word may run for ever")
        self.hours[55] = 31.0
        lines, found = self.look(programs=listed)
        self.assertEqual(lines, ["the programs that feed the bench: 1 of 2 are well; program 1 hangs"])
        (name, _, what, step, mark, _), = found
        self.assertEqual((name, step, mark), ("feeds:com.example.p1", "launchctl kickstart -k gui/$(id -u)/com.example.p1", "hangs"))
        self.assertIn("takes 31 hours by now, 6 at most", what)
        self.loaded["com.example.p1"] = [None, 0]
        self.assertEqual(self.look(programs=listed)[1], [], "it is over")

    def test_how_long_a_process_runs(self):
        for said, hours in (("   05:30\n", 330 / 3600), ("02:00:00\n", 2), ("3-04:00:00\n", 76), ("", None)):
            with mock.patch.object(standing.subprocess, "run", lambda *_, **__: mock.Mock(stdout=said)):
                self.assertEqual(standing.running(1), hours)
        self.assertLess(standing.running(os.getpid()), 1)

    def test_launchctl_says_nothing(self):
        self.loaded = None
        self.assertEqual(self.look(programs=[{"label": "a"}]), (["the programs that feed the bench: not read, launchctl gave no answer"], []))

    def test_the_answer_of_launchctl(self):
        said = "PID\tStatus\tLabel\n-\t0\tcom.example.a\n4114\t75\tcom.example.b\n-\t-15\tcom.example.c\n"
        with mock.patch.object(standing.subprocess, "run", lambda *_, **__: mock.Mock(stdout=said)):
            self.assertEqual(standing.agents(), {"com.example.a": (None, 0), "com.example.b": (4114, 75), "com.example.c": (None, -15)})
        with mock.patch.object(standing.subprocess, "run", mock.Mock(side_effect=FileNotFoundError)):
            self.assertIsNone(standing.agents())


class Dates(Case):
    def test_all_is_far_away_in_one_line(self):
        ends = [{"name": "the B", "date": "2026-09-01", "do": "x"}, {"name": "the A", "date": "2026-03-31", "do": "x"}]
        self.assertEqual(self.look(dates=ends), (["2 things with an end date: the next one is the A, 2026-03-31, in 22 days"], []))

    def test_told_at_21_days_at_7_and_on_the_day(self):
        ends = [{"name": "The app's signing", "date": "2026-03-31", "do": "build it again"}]
        marks = {}
        for left in range(23, -3, -1):
            now = datetime.datetime(2026, 3, 31, 8, 30) - datetime.timedelta(days=left)
            lines, found = self.look(now=now, dates=ends)
            self.assertEqual(len(lines), 1)
            marks[left] = found and found[0][4]
        self.assertEqual([marks[n] for n in (23, 22, 21, 20, 8, 7, 1, 0, -1, -2)], [[], [], "21 days", "21 days", "21 days", "7 days", "7 days", "over", "over", "over"])
        self.assertEqual(found[0][:3], ("date:the-app-s-signing", True, "The app's signing ended on 2026-03-31"))
        self.assertIn("The app's signing ended; none is ahead", lines[0])
        self.assertTrue(found[0][3].startswith("no command: look at /") and found[0][5].startswith("build it again; then the new day"))
        found = self.look(now=datetime.datetime(2026, 3, 30, 8, 30), dates=[{**ends[0], "step": "cd /x && ./build"}])[1]
        self.assertEqual((found[0][2], found[0][3]), ("The app's signing ends on 2026-03-31, in 1 day", "cd /x && ./build"))


class Lists(Case):
    def test_without_lists_there_is_no_line(self):
        self.assertEqual(self.look(), ([], []))
        os.remove(os.path.join(self.top, "local-paths.json"))
        self.assertEqual(standing.look(NOW, {}, self.top), ([], []))

    def test_a_list_with_a_slip_is_a_call(self):
        """A day nobody can read would never come."""
        lines, found = self.look(dates=[{"name": "x", "date": "31.3.2026", "do": "y"}], programs=[self.program(1), {"name": "no label"}])
        self.assertEqual([f[0] for f in found], ["feeds:morning_programs", "feeds:morning_dates"])
        self.assertEqual(len(lines), 2)
        self.assertTrue(all("is not in its form" in ln for ln in lines), lines)

    def test_as_a_program(self):
        p = subprocess.run([sys.executable, os.path.join(HERE, "standing.py")], capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr), (0, ""))


class Sheet(Case):
    """scripts/night_report.py with these lines in it, over the made-up week of its own selftest."""

    def test_the_sheet_and_its_calls(self):
        import night_report
        import night_report_selftest as selftest
        with tempfile.TemporaryDirectory(prefix="standing-") as top:
            root = os.path.join(top, "checkout")
            os.makedirs(root)
            for name in ("scripts", "android", "models", "methodology"):
                os.symlink(os.path.join(selftest.REPO, name), os.path.join(root, name))
            code = "\n".join(["import sys, json, os", f"sys.path.insert(0, {os.path.join(root, 'scripts')!r})", "import standing, night_report as nr, night_report_selftest as st",
                              "week = st.Week(nr, files=3)", f"os.environ['HOME'] = {top!r}",
                              f"week.write('ops/local-paths.json', json.dumps({{'morning_call': 'cat >> {top}/called',",
                              "    'morning_programs': [{'label': 'com.example.a', 'name': 'the A'}, {'label': 'com.example.b', 'name': 'the B'}],",
                              "    'morning_dates': [{'name': 'the signing', 'date': '2026-03-24', 'do': 'build it again'}]}))",
                              "for day in range(4):",
                              "    week.given['agents_list'] = {'com.example.a': [None, 0], **({} if day == 1 else {'com.example.b': [None, 0]})}",
                              "    week.choice(st.at(day, '02:00'), None, p1=('done', 'admitted'))", "    rc, out = week.main_run(st.at(day))",
                              "    assert rc == 0, out", "    print(open(week.saved(f'{st.at(day):%F}.md')).read(), '=====')"])
            p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr[-2000:])
            sheets = p.stdout.split("=====")
            self.assertIn("- the programs that feed the bench: 2 of 2 are well\n", sheets[0])
            self.assertIn("- the programs that feed the bench: 1 of 2 are well; the B is not loaded\n", sheets[1])
            self.assertIn("- 1 thing with an end date: the next one is the signing, 2026-03-24, in 22 days\n", sheets[0])
            with open(os.path.join(top, "called"), encoding="utf-8") as fh:
                called = fh.read()
            self.assertEqual(called.count("launchd does not know 1 program"), 1)
            self.assertEqual(called.count("the signing ends on 2026-03-24, in 21 days"), 1)
            self.assertEqual(called.count("the signing ends"), 1, "not again the next day")
            self.assertTrue(callable(night_report.beside_job.look), "no other name of the check hides it")


if __name__ == "__main__":
    unittest.main()

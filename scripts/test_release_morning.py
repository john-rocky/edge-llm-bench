"""Offline checks of the release mornings (scripts/release_morning.py): whole firings of the Linux machine against
test_linux_week's stand-ins, and the Windows PC's choice of lists with its measurement replaced by the sessions it writes."""
import argparse
import contextlib
import csv
import datetime
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import changed
import dashboard_job as job
import dashboard_plists
import linux_week
import release_morning
import repeat_moved
import run_windows_matrix as rwm
import test_linux_week
import version_trigger
import windows_week

ROOT = Path(__file__).resolve().parents[1]
MEASURE = windows_week.Week.measure
REAL = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_text())
LINUX, PC = "linux-cpu", "winpc"
with (ROOT / "results/summary/device-runs.csv").open(encoding="utf-8") as summary:
    COLUMNS = next(csv.reader(summary))


def at(day, clock):
    """A local time in the week of Monday 2027-01-04 (day 0) or after it."""
    return datetime.datetime.combine(datetime.date(2027, 1, 4) + datetime.timedelta(days=day),
                                     datetime.time.fromisoformat(clock)).astimezone()


def switched(on, schedule=REAL):
    """The real schedule with both machines' switch set."""
    schedule = json.loads(json.dumps(schedule))
    for key in (LINUX, PC):
        schedule["devices"][key]["release_mornings"]["on"] = on
    return schedule


def firings(schedule, key):
    """[(minutes since the week's Monday 00:00, whether it is the release morning's agent)] of both agents of a machine."""
    out = [(job.split_time(t), False) for t in job.slot_times(schedule, key)] + [(job.split_time(t), True) for t in job.release_mornings(schedule, key)]
    return sorted((day * 1440 + hour * 60 + minute, morning) for (day, hour, minute), morning in out)


def side_by_side(root, key, dev, cells, speed):
    """What the summary has of the machine's admitted sessions: four launches of each row that a session ran. speed: a function of the
    row, the release beside the pinned one (None: the pinned one) and the campaign's name -> tok/s."""
    out, program = [], "-win-cpu-x64" if key == PC else ""
    for folder, session in release_morning.admitted(key):
        ran = {tag for tags in (session.get("releases") or {}).values() for tag in tags}
        for c in repeat_moved.load_cells(folder / "rows.cells" if key == PC else root / cells):
            tag = c["opts"].get("beside")
            if c["runtime"] != "llama.cpp" or tag and tag not in ran:
                continue
            for i in range(4):
                name = f"{c.get('base_arm', c['arm'])}_{c['model_id'].replace('/', '_')}_{c['task']}" + (f"__beside{tag}" if tag else "")
                start = datetime.datetime.fromisoformat(session["started"]).astimezone(datetime.timezone.utc) + datetime.timedelta(minutes=i)
                fast = f"{speed(c, tag, folder.name) * (1 + i / 1000):.4f}"
                out.append(dict(dict.fromkeys(COLUMNS, ""), source=f"results/raw/{folder.name}/{name}_{i}.jsonl", campaign=f"results/raw/{folder.name}",
                                platform=c["platform"], device=dev["identifier"], runtime=c.get("base_arm", c["arm"]), engine_version=(tag or "b1") + program,
                                model_id=c["model_id"], model_file=c["opts"]["file"], task=c["task"], context_tokens=c["context_tokens"], cold_run="True",
                                first_ever="False", timestamp=f"{start:%FT%TZ}", decode_tps=fast, prefill_tps=fast))
    return out


class SwitchTest(unittest.TestCase):
    def test_off_changes_no_firing(self):
        self.assertEqual([REAL["devices"][key]["release_mornings"]["on"] for key in (LINUX, PC)], [True, True])
        template = Path(dashboard_plists.TEMPLATE).read_text()
        off, on = (dashboard_plists.render(switched(v), template, "/r", "/h") for v in (False, True))
        more = {f"{job.firing_label(key)}.release" for key in (LINUX, PC)}
        self.assertEqual(set(on) - set(off), more)
        files = f"{job.firing_label(PC)}.files"
        self.assertEqual({label: on[label] for label in off if label != files}, {k: v for k, v in off.items() if k != files})    # the weekly agents stay byte for byte
        evenings = [[e["Weekday"] for e in plistlib.loads(v[files].encode())["StartCalendarInterval"]] for v in (off, on)]
        self.assertEqual([sorted(e) for e in evenings], [[1, 4], [0, 1, 2, 3, 4, 5, 6]])     # before Tuesday and Friday; before every morning
        drawn = plistlib.loads(on[f"{job.firing_label(PC)}.release"].encode())
        self.assertIn("dashboard-job auto --only winpc --release-morning", " ".join(drawn["ProgramArguments"]))
        self.assertEqual([(e["Weekday"], e["Hour"], e["Minute"]) for e in drawn["StartCalendarInterval"]],
                         [(d, 8, 30) for d in (1, 3, 4, 6, 0)])          # launchd's Sunday is 0; Tuesday and Friday are the PC's own

    def test_bench_hands_the_words_of_every_agent_to_the_job(self):
        """The job alone knows its options: one that ./bench did not know ended a release morning before it began."""
        loader = importlib.machinery.SourceFileLoader("bench_front", str(ROOT / "bench"))
        front = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_front", loader))
        with patch.object(sys, "path", list(sys.path)):
            loader.exec_module(front)
        agents = {label: (only or "auto", ["auto", *shlex.split(args)]) for label, only, _, args, _, _ in dashboard_plists.all_firings(switched(True))}
        self.assertEqual(agents[f"{job.firing_label(PC)}.release"], (PC, ["auto", "--only", PC, "--release-morning"]))
        for label, (name, words) in agents.items():
            with self.subTest(label), patch.object(sys, "argv", ["bench", "dashboard-job", *words]), patch.object(front, "run_firing") as begun, \
                    contextlib.redirect_stderr(io.StringIO()):
                front.main()
                self.assertEqual((begun.call_args[0][0][2:], begun.call_args[0][1]), (words, name))

    def test_the_mornings_are_the_other_weekdays_at_the_same_hour(self):
        self.assertEqual(job.release_mornings(switched(True), LINUX), [f"{d} 05:30" for d in ("mon", "tue", "wed", "thu", "sat")])
        self.assertEqual(job.release_mornings(switched(False), LINUX), [])
        self.assertEqual(job.release_mornings(switched(True), "s26"), [])

    def test_the_schedule_check(self):
        job.check_slots(switched(True))
        for key, value in ((LINUX, {"on": "yes"}), (LINUX, True), (LINUX, {}), (LINUX, {"on": True, "wait_minutes": "45"}), ("s26", {"on": False}),
                           (LINUX, {"on": True, "models": ["a"]}), (PC, {"on": True, "models": []}), (PC, {"on": True, "models": "a"}), (PC, {"on": True, "models": [1]})):
            schedule = switched(True)
            schedule["devices"][key]["release_mornings"] = value
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, f"devices.{key}.release_mornings"):
                job.check_slots(schedule)
        for hours in ("05:30", {"from": "05:30", "until": "09:30"}, {"weekday": "fri", "from": "5:30", "until": "09:30"}, {"weekday": "fri", "from": "09:30", "until": "05:30"},
                      {"weekday": "friday", "from": "05:30", "until": "09:30"}, {"weekday": "fri", "from": "05:30"}, {"weekday": "fri", "from": "05:30", "until": "09:30", "only": "x"}):
            schedule = switched(True)
            schedule["devices"][LINUX]["clear_hours"] = [hours]
            with self.subTest(hours=hours), self.assertRaisesRegex(ValueError, f"devices.{LINUX}.clear_hours"):
                job.check_slots(schedule)
        schedule = switched(True)
        schedule["slots"] = [s for s in schedule["slots"] if s.get("only") != LINUX]
        with self.assertRaisesRegex(ValueError, "weekday slot"):
            job.check_slots(schedule)


class CommandTest(unittest.TestCase):
    def main(self, *words):
        """dashboard_job.py with these arguments -> what the machine's module was called with."""
        module = types.SimpleNamespace(firing=lambda schedule, key, dev, args: (key, args.release_morning))
        with patch.object(sys, "argv", ["dashboard_job.py", *words]), patch.object(job, "host_runner", lambda platform: module), \
                contextlib.redirect_stderr(io.StringIO()):
            return job.main()

    def test_the_option_goes_with_a_timed_firing_of_one_machine_alone(self):
        self.assertEqual(self.main("auto", "--only", PC, "--release-morning"), (PC, True))
        self.assertEqual(self.main("auto", "--only", LINUX), (LINUX, False))
        for words in ((PC,), ("auto",), ("auto", "--only", "s26"), ("auto", "--only", PC, "--part", "chat")):
            with self.subTest(words), self.assertRaises(SystemExit):
                self.main(*words, "--release-morning")


class LinuxTest(test_linux_week.Home):
    """The pin is b1; ops/linux-engines.json and the list name what a release step wrote there."""

    def setUp(self):
        super().setUp()
        self.schedule["slots"] = [s for s in REAL["slots"] if s.get("only") in (LINUX, None)]
        self.entry = self.schedule["devices"][LINUX]
        self.entry["release_mornings"] = {"on": True, "wait_minutes": 45}
        self.entry["clear_hours"] = REAL["devices"][LINUX]["clear_hours"]
        self.clears("clear-host")
        (self.root / "matrices").mkdir(exist_ok=True)
        (self.root / "android").mkdir(exist_ok=True)
        self.engines("b1")
        self.speed, self.limit = lambda c, tag, campaign: 100.0, 5.0        # no release changes anything, and one session can judge that
        self.use(patch.object(job.render_dashboard, "ROOT", str(self.root)))
        self.use(patch.object(job, "load_rows", lambda *paths: [] if paths else side_by_side(self.root, LINUX, self.entry, "matrices/list.cells", self.speed)))
        self.use(patch.object(changed, "place_limit", lambda *where: self.limit))
        self.use(patch.object(changed, "known", lambda *where: True))           # these places have a count of their own
        self.at = at(4, "05:30")
        self.result(tag="b1")
        self.assertTrue(self.fire("--timer")[1]["campaign"])        # Friday's list, on b1
        self.queue()
        self.counted = 0

    def engines(self, pin, *new, registered=None):
        row = f"linux llama.cpp org/a native-benchmark-1024x256 runs=4 context-tokens=2048 file=a.gguf revision={'a' * 40}"
        (self.root / "matrices/list.cells").write_text("\n".join([row, *(f"{row} beside={tag}" for tag in new)]) + "\n")
        (self.root / "android/engine-pins.json").write_text(json.dumps({"android_pins": {"llama.cpp": pin, "litert-lm": "v1.0.0"}}))
        tags = [pin, *new] if registered is None else registered
        (self.root / "ops/linux-engines.json").write_text(json.dumps({"llama.cpp": {t: {} for t in tags}, "litert-lm": {"v1.0.0": {}}}))

    def morning(self, day, clock="05:30", **result):
        """The release morning's firing of that day -> (exit code, its ledger line)."""
        self.at = at(day, clock)
        self.result(**{"new": True, "tag": "b1", "campaign": f"{self.at:%F}-dashboard-v1-linux-cpu-0530-linux", **result})
        return self.fire("--timer", "--release-morning")

    def entered(self):
        return len(self.calls("enter")) // 2

    def session(self, line):
        return json.loads((self.root / line["campaign"] / "SESSION.json").read_text())

    def test_without_a_new_release_a_morning_says_so_and_is_no_sitting(self):
        code, line = self.morning(5)
        self.assertEqual((code, line["verdict"], line["exit"], line["reason"]), (0, "NOTHING", "0", "no release waits for a morning"))
        self.assertEqual((self.entered(), self.calls("free")), (0, []))

    def test_a_new_release_is_measured_on_the_next_morning_once(self):
        self.engines("b1", "b2")
        code, line = self.morning(5)
        self.assertEqual((code, line["verdict"], line["campaign"]), (0, "OK", "results/raw/2027-01-09-dashboard-v1-linux-cpu-0530-linux"))
        self.assertIn("on a release morning (llama.cpp b2)", line["reason"])
        session = self.session(line)
        self.assertEqual((session["releases"], session["release_morning"]), ({"llama.cpp": ["b1", "b2"]}, {"llama.cpp": ["b2"]}))
        self.assertEqual(self.calls("free"), [["free", "2027-01-09T05:30", "2027-01-09T08:15"]])       # 45 minutes and the list's 120
        self.assertEqual(self.entered(), 1)
        for day in (7, 8, 9, 10):
            self.assertEqual(self.morning(day)[1]["verdict"], "NOTHING")
        self.assertEqual(self.entered(), 1)
        # the next week's own list runs on its Friday as ever
        self.at = at(11, "05:30")
        self.result(tag="b1", campaign="2027-01-15-dashboard-v1-linux-cpu-0530-linux")
        self.assertTrue(self.fire("--timer")[1]["campaign"])

    def slower(self, c, tag, campaign):
        return 90.0 if tag else 100.0

    def test_a_release_that_moved_is_measured_once_more_on_the_next_morning(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertTrue(self.morning(5)[1]["campaign"])                         # Saturday
        code, line = self.morning(7)                                            # Monday, a new week
        self.assertEqual((code, line["verdict"]), (0, "OK"))
        self.assertIn("on a release morning (llama.cpp b2 once more)", line["reason"])
        session = self.session(line)
        self.assertEqual((session["release_again"], "release_morning" in session), ({"llama.cpp": ["b2"]}, False))
        for call in self.calls("enter")[-2:]:                                   # the fetch and the measurement: the row that moved alone
            self.assertIn("--again llama.cpp:org/a:native-benchmark-1024x256,llama.cpp:org/a:native-benchmark-1024x256:b2", " ".join(call))
        left_out = job.regression_watch.retake_sitting_dirs(str(self.root))      # whoever counts the week's lists leaves this one out
        self.assertEqual([Path(name).name for name in left_out], [Path(line["campaign"]).name])
        entered = self.entered()
        self.assertEqual([self.morning(day)[1]["reason"] for day in (8, 9, 10)], ["no release waits for a morning"] * 3)
        self.assertEqual(self.entered(), entered)
        # it was no list of the week: Friday measures the whole one
        self.at = at(11, "05:30")
        self.result(tag="b1", campaign=f"{at(11, '05:30'):%F}-dashboard-v1-linux-cpu-0530-linux")
        line = self.fire("--timer")[1]
        self.assertTrue(line["campaign"])
        self.assertNotIn("--again", " ".join(self.calls("enter")[-1]))
        self.assertNotIn("release_again", self.session(line))

    def test_the_other_engines_row_of_that_model_runs_with_what_moved(self):
        self.engines("b1", "b2")
        path = self.root / "matrices/list.cells"
        form = "linux litert-lm org/{0} {1} backend=cpu runs=4 context-tokens=2048 file={0}.litertlm revision=" + "a" * 40
        path.write_text(path.read_text() + "".join(form.format(*x) + "\n" for x in (("a", "native-benchmark-1024x256"), ("a", "short-chat"),
                                                                                    ("b", "native-benchmark-1024x256"))))
        self.speed = self.slower
        self.morning(5)
        self.assertTrue(self.morning(7)[1]["campaign"])
        named = "llama.cpp:org/a:native-benchmark-1024x256"
        self.assertRegex(" ".join(self.calls("enter")[-1]), f"--again {named},{named}:b2,litert-lm:org/a:native-benchmark-1024x256( |$)")

    def test_a_small_change_that_one_session_can_judge_waits_for_the_weekday(self):
        self.engines("b1", "b2")
        self.speed = lambda c, tag, campaign: 98.0 if tag else 100.0
        self.assertTrue(self.morning(5)[1]["campaign"])
        self.assertEqual(self.morning(7)[1]["reason"], "no release waits for a morning")
        self.limit = changed.DOUBLED        # where one version alone has doubled, one session judges nothing
        self.assertIn("(llama.cpp b2 once more)", self.morning(8)[1]["reason"])

    def test_a_place_without_a_count_of_its_own_takes_the_second_morning(self):
        """However little the release changed there, and however little one version alone does on other devices."""
        self.engines("b1", "b2")
        self.assertTrue(self.morning(5)[1]["campaign"])
        self.assertEqual(self.morning(7)[1]["reason"], "no release waits for a morning")
        self.use(patch.object(changed, "known", lambda *where: False))
        self.assertIn("(llama.cpp b2 once more)", self.morning(8)[1]["reason"])

    def test_a_release_has_one_second_morning(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertTrue(self.morning(5)[1]["campaign"])
        self.speed = lambda c, tag, campaign: 90.0 if tag and f"{at(5, '05:30'):%F}" in campaign else 100.0      # the second session does not show it
        self.assertTrue(self.morning(7)[1]["campaign"])
        self.assertEqual([self.morning(day)[1]["verdict"] for day in (8, 9, 10)], ["NOTHING"] * 3)

    def test_the_week_takes_no_third_morning_for_it(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertEqual(self.morning(7, state="stopped")[1]["verdict"], "ABORTED")
        self.queue()
        self.assertTrue(self.morning(8)[1]["campaign"])
        self.queue()
        code, line = self.morning(9)
        self.assertEqual((code, line["verdict"]), (0, "NOTHING"))
        self.assertIn(f"the machine was taken on 2 mornings of this week ({at(7, '05:30'):%F}, {at(8, '05:30'):%F}): llama.cpp b2 once more waits", line["reason"])

    def test_the_tries_for_the_first_session_are_not_counted_for_the_second(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        for day in (5, 7):
            self.queue(free=(1, "booked"))
            self.assertIn("llama.cpp b2, morning", self.morning(day)[1]["reason"])
        self.queue()
        self.assertTrue(self.morning(8)[1]["campaign"])
        self.queue(free=(1, "booked"))
        self.assertIn("llama.cpp b2 once more, morning 1 of 3", self.morning(9)[1]["reason"])

    def test_a_new_release_and_one_that_moved_share_a_morning(self):
        self.engines("b1", "b2")
        self.speed = lambda c, tag, campaign: 90.0 if tag == "b2" else 100.0
        self.assertTrue(self.morning(5)[1]["campaign"])
        self.engines("b1", "b2", "b3")
        code, line = self.morning(7)
        self.assertIn("on a release morning (llama.cpp b3)", line["reason"])
        self.assertNotIn("--again", " ".join(self.calls("enter")[-1]))          # the whole list has both: b2 has its second session
        self.assertEqual(self.morning(8)[1]["reason"], "no release waits for a morning")

    def test_a_list_of_what_moved_measures_no_release_that_waits(self):
        self.engines("b1", "b2")
        self.speed = lambda c, tag, campaign: 90.0 if tag == "b2" else 100.0
        self.assertTrue(self.morning(7)[1]["campaign"])                 # Monday: llama.cpp's morning of the week
        self.engines("b1", "b2", "b3")
        line = self.morning(8)[1]
        self.assertIn("(llama.cpp b2 once more)", line["reason"])
        self.assertEqual(self.session(line)["releases"], {"llama.cpp": ["b1", "b2"]})
        self.assertIn("on a release morning (llama.cpp b3)", self.morning(14)[1]["reason"])

    def test_the_slot_of_a_week_that_has_its_list_takes_what_moved(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertTrue(self.morning(7)[1]["campaign"])         # Monday: the week's list
        for day in (8, 9, 10):
            self.queue(free=(1, "booked"))
            self.morning(day)
        self.queue()
        self.at = at(11, "05:30")
        self.result(new=True, tag="b1", campaign=f"{at(11, '05:30'):%F}-dashboard-v1-linux-cpu-0530-linux")
        self.assertIn("llama.cpp b2 once more was tried on 3 mornings", self.fire("--timer")[1]["reason"])
        (self.logs / f"{LINUX}-release.json").unlink()
        self.assertIn("(llama.cpp b2 once more)", self.fire("--timer")[1]["reason"])

    def test_by_hand_what_moved_is_measured_once_more(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertTrue(self.morning(7)[1]["campaign"])
        self.at = at(8, "12:00")
        self.result(new=True, tag="b1")
        line = self.fire()[1]
        self.assertEqual((line["verdict"], self.session(line)["release_again"]), ("OK", {"llama.cpp": ["b2"]}))
        self.assertIn("--again", " ".join(self.calls("enter")[-1]))

    def test_records_that_cannot_be_read_cost_no_morning(self):
        self.engines("b1", "b2")
        def unread(*paths):
            if paths:
                return []
            raise OSError("no such file")

        with patch.object(job, "load_rows", unread):
            self.assertTrue(self.morning(5)[1]["campaign"])
            self.assertEqual(self.morning(7)[1]["reason"], "no release waits for a morning")
        self.assertIn("WARN what moved on linux-cpu could not be read: OSError: no such file", self.out.getvalue())

    def test_a_pair_that_stands_in_no_list_of_the_machine_has_no_morning(self):
        pinned = f"linux llama.cpp org/z native-benchmark-1024x256 runs=4 context-tokens=2048 file=z.gguf revision={'a' * 40}"
        (_, cell), = repeat_moved.pair_cells([(pinned, f"{pinned} beside=b2")])
        wanted = [("matrices/list.cells", None, cell, f"{pinned} beside=b2", pinned)]       # a phone's pair without a place in its week
        with patch.object(repeat_moved, "wanted_pairs", lambda *args: wanted):
            self.assertEqual(self.morning(5)[1]["reason"], "no release waits for a morning")

    def test_a_release_that_became_the_pin_waits_for_the_weekday(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertTrue(self.morning(5)[1]["campaign"])
        self.engines("b2")
        self.assertEqual(self.morning(7)[1]["reason"], "no release waits for a morning")

    def test_a_morning_for_what_moved_whose_firing_died_goes_on_as_one(self):
        self.engines("b1", "b2")
        self.speed = self.slower
        self.assertTrue(self.morning(5)[1]["campaign"])
        with patch.object(linux_week.Firing, "wait", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.morning(7)
        job._unlock(".job.lock.linux-cpu")
        self.queue(measure=["done"])
        line = self.fire("--timer", "--release-morning")[1]
        self.assertEqual(self.entered(), 0)
        self.assertIn("on a release morning (llama.cpp b2 once more)", line["reason"])
        self.assertEqual(self.session(line)["release_again"], {"llama.cpp": ["b2"]})

    def test_a_morning_in_the_week_before_its_weekday_is_that_weeks_list(self):
        self.engines("b1", "b2")
        self.assertTrue(self.morning(8)[1]["campaign"])         # Tuesday
        self.at = at(11, "05:30")
        self.assertIn("nothing due: this week's list is 2027-01-12-", self.fire("--timer")[1]["reason"])

    def test_the_weekday_measures_again_what_the_morning_left_without_a_number(self):
        self.engines("b1", "b2")
        line = self.morning(8, rows=14)[1]
        self.assertIn("1 without a number", line["reason"])
        self.assertIn("the list is measured again Fri 2027-01-15 05:30", line["reason"])
        self.assertEqual(self.morning(9)[1]["verdict"], "NOTHING")
        self.queue()
        self.at = at(11, "05:30")
        self.result(tag="b1", new=True, campaign="2027-01-15-dashboard-v1-linux-cpu-0530-linux")
        line = self.fire("--timer")[1]
        self.assertTrue(line["campaign"])
        self.assertNotIn("release_morning", self.session(line))

    def test_a_moved_pin_is_a_new_release_and_one_measured_beside_it_is_not(self):
        self.engines("b3")
        self.assertIn("(llama.cpp b3)", self.morning(5, tag="b3", new=False)[1]["reason"])
        self.engines("b3", "b4")
        self.queue()
        self.assertIn("(llama.cpp b4)", self.morning(8, tag="b3")[1]["reason"])
        self.engines("b4")
        self.assertEqual(self.morning(9)[1]["reason"], "no release waits for a morning")

    def test_a_release_without_a_linux_file_waits(self):
        self.engines("b1", "b2", registered=["b1"])
        self.assertEqual(self.morning(5)[1]["reason"], "no release waits for a morning")

    def clears(self, command):
        path = self.root / "ops/local-paths.json"
        paths = {k: v for k, v in json.loads(path.read_text()).items() if k != "linux_clear"}
        path.write_text(json.dumps({**paths, **({"linux_clear": command} if command else {})}))

    def rows(self, *, clear=0, program=0, late=0, end=None):
        """The two rows entered last, run in a home of their own `late` minutes after the firing, the second one `end` minutes after it
        -> (what they did, their exit codes, the marks)."""
        fetch, measure = [re.sub(r"cd \$HOME/.*?(--fetch-only|--cpu '[^']*')", "(echo work >> $HOME/did; exit $program)", call[-1]) for call in self.calls("enter")[-2:]]
        for old in (self.host / "bench-linux/out").glob("*.uncleared*"):
            old.unlink()
        (self.host / "did").write_text("")
        clock = [int(self.at.timestamp()) + minutes * 60 + 20 for minutes in (late, late if end is None else end)]
        script = (f"date() {{ echo $clock; }}; clock={clock[0]}; program={program}; "
                  f"clear-host() {{ echo $1 >> $HOME/did; echo in use; [ $1 = stop ] || return {clear}; }}; ({fetch}) > /dev/null; echo $?; clock={clock[1]}; ({measure}) > /dev/null; echo $?")
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**os.environ, "HOME": str(self.host)})
        self.assertEqual(done.stderr, "")
        return (self.host / "did").read_text().split(), [int(n) for n in done.stdout.split()], [p.read_text() for p in (self.host / "bench-linux/out").glob("*.uncleared*")]

    def test_the_first_row_of_a_release_morning_clears_the_machine(self):
        """For the time to 08:15 that is left when the row begins; without it nothing is fetched. (The queue does not begin the second row then.)"""
        self.engines("b1", "b2")
        self.assertTrue(self.morning(5)[1]["campaign"])
        for given, did, codes in ((dict(), ["164", "work", "work", "stop"], [0, 0]), (dict(program=7), ["164", "work", "stop", "work", "stop"], [7, 7]),
                                  (dict(clear=3), ["164"], [3]), (dict(late=44), ["120", "work", "work", "stop"], [0, 0]), (dict(late=45), [], [1])):       # an end after the hours: the weekday's test
            with self.subTest(**given):
                got = self.rows(**given)
                self.assertEqual((got[0][:len(did)], got[1][:len(codes)], got[2]), (did, codes, []))
                self.assertEqual(got[0].count("work"), did.count("work") or 1)

    def test_a_release_morning_that_no_longer_fits_measures_nothing(self):
        self.engines("b1", "b2")
        self.assertEqual(self.morning(5, "05:46")[1]["reason"], "the machine may not be cleared for a release morning at this hour (clear_hours of ops/dashboard-v1/schedule.json)")
        self.assertEqual((self.entered(), self.calls("free")), (0, []))
        line = self.morning(5, "05:45", campaign="2027-01-09-dashboard-v1-linux-cpu-0545-linux")[1]
        self.assertTrue(line["campaign"], line)

    def test_the_weekday_list_runs_whether_the_machine_is_cleared_or_not(self):
        """Its two rows as they were entered: cleared to 09:30 at most, and nothing of somebody else's is stopped."""
        self.at = at(11, "05:30")
        self.result(tag="b1")
        self.assertEqual(self.fire("--timer")[0], 0)
        for given, did, code, marks in ((dict(), ["239", "work", "work", "stop"], 0, []), (dict(program=7), ["239", "work", "stop", "work", "stop"], 7, []),
                                        (dict(program=4), ["239", "work", "work"], 4, []),   # another list is at work there
                                        (dict(clear=3), ["239", "work", "work"], 0, ["in use\nexit 3\n"]), (dict(clear=3, program=7), ["239", "work", "work"], 7, ["in use\nexit 3\n"]),
                                        (dict(clear=127), ["239", "work", "work"], 0, ["in use\nexit 127\n"]), (dict(late=119), ["120", "work", "work", "stop"], 0, []),
                                        (dict(late=120), ["work", "work"], 0, ["its hours are over\nexit 1\n"]), (dict(end=239), ["239", "work", "work", "stop"], 0, []),
                                        (dict(end=240), ["239", "work", "work"], 0, ["its hours were over before it ended\n"]),
                                        (dict(end=240, program=7, clear=3), ["239", "work", "work"], 7, ["in use\nexit 3\n"])):
            with self.subTest(**given):
                self.assertEqual(self.rows(**given), (did, [code] * 2, marks))

    def test_only_the_hours_of_the_schedule_are_cleared(self):
        """The hours of the real schedule: Friday, Sunday while the week has no whole list; at any other time the list runs, and its line says it."""
        for day, clock, words, rows, cleared in ((11, "05:30", ["--timer"], 15, True), (16, "05:30", [], 15, False), (25, "07:00", [], 15, True), (32, "07:01", [], 15, False),
                                                 (39, "05:29", [], 15, False), (46, "05:30", ["--timer"], 14, True), (48, "05:30", ["--timer"], 15, True),
                                                 (53, "05:30", ["--timer"], 15, True), (55, "05:30", [], 15, False)):
            with self.subTest(day=day, clock=clock):
                self.at = at(day, clock)
                if day == 55:       # a whole list on Friday, and a person starts one more for a new release
                    self.engines("b1", "b2")
                self.queue()
                self.result(tag="b1", rows=rows, new=day == 55)
                line = self.fire(*words)[1]
                self.assertTrue(line["campaign"], line)
                self.assertEqual(["clear-host" in call[-1] for call in self.calls("enter")], [cleared] * 2)
                self.assertEqual("; the machine was not cleared for this list (outside the hours of the schedule)" in line["reason"], not cleared)

    def test_a_list_whose_firing_died_is_still_measured(self):
        """Friday's firing ends while the second row waits; Sunday's goes on with that row, for as long as without the command."""
        self.clears("echo >> clear.txt")
        for day, clock, again, measure, campaign, waited in ((11, "05:30", (13, "05:30"), ["waiting"] * 9 + ["running", "done"], True, ""),
                                                             (18, "05:30", (18, "07:10"), ["waiting"] * 9 + ["running", "done"], True, ""),
                                                             (25, "05:30", (27, "05:30"), ["waiting"], False, "within 240 minutes")):
            with self.subTest(day=day, again=again):
                self.at = at(day, clock)
                self.queue()
                self.result(tag="b1")
                (self.host / "clear.txt").write_text("")
                with patch.object(linux_week.Firing, "wait", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    self.fire("--timer")
                job._unlock(".job.lock.linux-cpu")
                self.queue(measure=measure)
                self.at = at(*again)
                line = self.fire("--timer")[1]
                self.assertEqual((bool(line["campaign"]), self.entered()), (campaign, 0), line)
                self.assertIn(waited, line["reason"])
                self.assertEqual((self.host / "clear.txt").read_text(), "")        # what holds the machine on Sunday is not Friday's

    def test_a_release_morning_whose_firing_died_is_not_measured_later(self):
        self.engines("b1", "b2")
        with patch.object(linux_week.Firing, "wait", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.morning(5)
        job._unlock(".job.lock.linux-cpu")
        self.queue(measure=["waiting"])
        self.assertIn("did not give the machine within 0 minutes", self.morning(7)[1]["reason"])

    def test_a_list_waits_until_it_no_longer_fits_into_the_hours(self):
        self.queue(fetch=["done"], measure=["waiting"])
        for day, clock, command, wait, waits in ((11, "05:30", "clear-host", 240, 120), (18, "06:30", "clear-host", 240, 60), (25, "05:30", "clear-host", 30, 30),
                                                 (32, "05:30", "", 240, 240), (37, "05:30", "clear-host", 240, 240)):
            with self.subTest(day=day, clock=clock, command=command, wait=wait):
                self.clears(command)
                self.entry["wait_minutes"], self.at = wait, at(day, clock)
                (self.logs / "linux-week.json").unlink(missing_ok=True)      # no failure of the week before counts
                self.assertIn(f"did not give the machine within {waits} minutes", self.fire()[1]["reason"])


    def test_a_refusal_stands_in_the_line(self):
        """Its list waits as long as without the command, and taking it back stops nothing."""
        self.clears("echo >> clear.txt")
        said = "the machine was not cleared for this list (kept by another 06:00-08:10 exit 3)"
        for day, queue, code, words in ((11, {}, 0, "ok: 15 of 15 rows"), (18, dict(measure=["waiting"]), 3, "the queue did not give the machine within 240 minutes")):
            with self.subTest(day=day):
                self.at = at(day, "05:30")
                self.queue(**queue)
                self.result(tag="b1")
                (self.host / "clear.txt").write_text("")
                (self.host / f"bench-linux/out/{self.at:%F}-dashboard-v1-linux-cpu-0530-linux.uncleared").write_text("kept by (another)\n06:00-08:10\nexit 3\n")
                got, line = self.fire("--timer")
                self.assertEqual(got, code, line)
                self.assertIn(words, line["reason"])
                self.assertIn(said, line["reason"])
                self.assertEqual(line["reason"].index(said) > line["reason"].index(words), code == 0)      # a reason stands at the end, where the morning report reads it
                self.assertEqual((self.host / "clear.txt").read_text(), "")

    def test_a_rehearsal_clears_nothing(self):
        self.at = at(5, "14:00")
        self.fire("--rehearse")
        self.assertEqual(len(self.calls("enter")), 2)
        self.assertFalse([call for call in self.calls("enter") if "clear-host" in call[-1]])

    def test_a_list_taken_back_gives_the_machine_back(self):
        self.clears("echo >> clear.txt")
        self.engines("b1", "b2")
        for day, fetch, said in ((5, "done", ["stop"]), (7, "waiting", []), (8, "failed", [])):
            with self.subTest(fetch=fetch):
                (self.host / "clear.txt").write_text("")
                self.queue(fetch=[fetch], measure=["waiting"])
                self.assertIn("nothing is left entered", self.morning(day)[1]["reason"])
                self.assertEqual((self.host / "clear.txt").read_text().split(), said)

    def test_nothing_clears_the_machine(self):
        self.clears("")
        self.engines("b1", "b2")
        for day in (5, 7, 8, 9):
            code, line = self.morning(day)
            self.assertEqual((code, line["verdict"], line["reason"]), (
                0, "NOTHING", "not switched on: nothing clears the machine (ops/local-paths.json has no linux_clear)"))
        self.assertEqual((self.entered(), self.calls("free")), (0, []))
        self.assertFalse((self.logs / "linux-cpu-release.json").exists())       # none of them was a try
        self.at = at(11, "05:30")
        self.result(tag="b1", new=True, campaign="2027-01-15-dashboard-v1-linux-cpu-0530-linux")
        self.assertTrue(self.fire("--timer")[1]["campaign"])                    # the weekday measures it
        self.assertTrue(self.calls("enter")[0][-1].startswith("cd "))

    def test_the_machine_is_taken_on_two_mornings_a_week_at_most(self):
        self.engines("b1", "b2")
        self.queue(free=[1, "booked"])
        self.assertIn("morning 1 of 3", self.morning(7)[1]["reason"])           # not free: not taken
        self.engines("b1", "b3")                                                # a newer one, with three tries of its own
        for day in (8, 9):
            self.queue()
            self.assertEqual(self.morning(day, state="stopped")[1]["verdict"], "ABORTED")
        self.queue()
        code, line = self.morning(10)
        self.assertEqual((code, line["verdict"], line["reason"]), (0, "NOTHING", "the machine was taken on 2 mornings of this week (2027-01-12, 2027-01-13): "
                         "llama.cpp b3 waits for the weekday, Fri 2027-01-15 05:30, or a morning of the next week"))
        self.assertEqual(self.entered(), 0)
        self.assertTrue(self.morning(14)[1]["campaign"])                        # the next Monday

    def test_the_machines_own_slots_are_not_counted_with_them(self):
        self.at = at(11, "05:30")
        self.result(tag="b1", campaign="2027-01-15-dashboard-v1-linux-cpu-0530-linux")
        self.assertTrue(self.fire("--timer")[1]["campaign"])                    # Friday's list, before the release
        note = self.logs / "linux-cpu-release.json"
        note.write_text(json.dumps({"taken": ["2027-01-12", "2027-01-13"]}))
        self.engines("b1", "b2")
        self.queue()
        self.assertIn("the machine was taken on 2 mornings of this week", self.morning(12)[1]["reason"])
        self.at = at(13, "05:30")                                              # Sunday is a slot of its own
        self.result(tag="b1", new=True, campaign="2027-01-17-dashboard-v1-linux-cpu-0530-linux")
        self.assertTrue(self.fire("--timer")[1]["campaign"])
        self.assertEqual(json.loads(note.read_text())["taken"], ["2027-01-12", "2027-01-13"])

    def test_an_engine_has_one_morning_a_week(self):
        self.engines("b1", "b2")
        self.assertTrue(self.morning(7)[1]["campaign"])
        self.engines("b1", "b5")
        self.assertIn("llama.cpp b5: llama.cpp had this week's morning on 2027-01-11", self.morning(8)[1]["reason"])
        self.at = at(11, "05:30")        # its Friday: the week has its list, and the machine is not taken again
        line = self.fire("--timer")[1]
        self.assertEqual((line["verdict"], self.entered()), ("NOTHING", 1))
        self.queue()
        self.assertIn("(llama.cpp b5)", self.morning(14, tag="b1")[1]["reason"])       # the next Monday

    def test_a_list_that_was_never_measured_waits_for_its_weekday(self):
        for path in (self.root / "results/raw").glob("*/SESSION.json"):
            path.unlink()
        self.engines("b1", "b2")
        self.assertEqual(self.morning(5)[1]["reason"], "no release waits for a morning")

    def test_an_older_session_is_read_by_its_records(self):
        path = next((self.root / "results/raw").glob("*/SESSION.json"))
        session = json.loads(path.read_text())
        del session["releases"]
        path.write_text(json.dumps(session))
        self.engines("b1", "b2")
        self.assertEqual(self.morning(5)[1]["reason"], "no release waits for a morning")       # its record names no engine: not known
        (path.parent / "x.jsonl").write_text(json.dumps(dict(runtime="llama.cpp", engineVersion="b1-win-cpu-x64")) + "\n")
        self.assertIn("(llama.cpp b2)", self.morning(7)[1]["reason"])

    def test_a_machine_that_is_not_free_is_tried_on_three_mornings(self):
        self.engines("b1", "b2")
        self.queue(free=[1, "booked 06:00-08:00: a timing"])
        for day, n, following in ((5, 1, "Sun 2027-01-10 05:30"), (7, 2, "Tue 2027-01-12 05:30")):
            code, line = self.morning(day)
            self.assertEqual((code, line["verdict"]), (0, "NOTHING"))
            self.assertIn(f"llama.cpp b2, morning {n} of 3: the machine is not free until 08:15 (booked 06:00-08:00: a timing); nothing was entered; "
                          f"the next try by itself {following}", line["reason"])
        code, line = self.morning(8)
        self.assertEqual((code, line["verdict"]), (job.EXIT_BUSY, "BUSY"))
        self.assertRegex(line["reason"], r"was not measured on 3 mornings \(2027-01-09, 2027-01-11, 2027-01-12\): .*; the weekday slot of Fri 2027-01-15 05:30 "
                                         r"measures it, or sooner by a person: \./bench dashboard-job linux-cpu$")
        self.queue()        # free now: it is the weekday's all the same, and that is no failure
        code, line = self.morning(9)
        self.assertEqual((code, line["verdict"]), (0, "NOTHING"))
        self.assertIn("was tried on 3 mornings: it waits for the weekday, Fri 2027-01-15 05:30", line["reason"])
        self.assertEqual(self.entered(), 0)
        self.at = at(11, "05:30")
        self.result(tag="b1", new=True, campaign="2027-01-15-dashboard-v1-linux-cpu-0530-linux")
        self.assertTrue(self.fire("--timer")[1]["campaign"])
        self.engines("b1", "b6")        # the next release has mornings of its own
        self.queue()
        self.assertIn("(llama.cpp b6)", self.morning(12)[1]["reason"])

    def test_the_sunday_slot_checks_the_bookings_before_it_takes_a_release(self):
        self.engines("b1", "b2")
        self.queue(free=[1, "booked"])
        self.at = at(6, "05:30")
        self.assertIn("morning 1 of 3", self.fire("--timer")[1]["reason"])
        self.assertEqual(self.entered(), 0)

    def test_the_bookings_cannot_be_read(self):
        self.engines("b1", "b2")
        self.queue(free=[2, "usage: queue enter | state | withdraw"])
        self.assertIn("could not be read (usage: queue enter", self.morning(5)[1]["reason"])
        self.assertEqual(self.entered(), 0)

    def test_the_queue_does_not_give_the_machine_in_its_hours(self):
        self.engines("b1", "b2")
        self.queue(measure=["waiting"])
        code, line = self.morning(5)
        self.assertEqual((code, line["verdict"]), (0, "NOTHING"))
        self.assertIn("the queue did not give the machine within 45 minutes; nothing is left entered", line["reason"])

    def test_a_failed_morning_costs_the_week_none_of_its_tries(self):
        self.engines("b1", "b2")
        for day, verdict in ((5, "ABORTED"), (7, "ABORTED"), (8, "ABORTED")):
            self.queue()
            code, line = self.morning(day, state="stopped")
            self.assertEqual((code, line["verdict"]), (job.EXIT_ABORTED, verdict))
            self.assertEqual("by a person: ./bench" in line["reason"], day == 8)
        self.assertFalse(json.loads((self.logs / "linux-week.json").read_text()).get("failures"))
        self.queue()
        self.at = at(11, "05:30")
        self.result(tag="b1", new=True, campaign="2027-01-15-dashboard-v1-linux-cpu-0530-linux")
        self.assertTrue(self.fire("--timer")[1]["campaign"])

    def test_a_week_that_waits_for_a_person_has_no_mornings(self):
        self.engines("b1", "b2")
        (self.logs / "linux-week.json").write_text(json.dumps(dict(failures=dict(machine=3), since="2027-01-08")))
        code, line = self.morning(5)
        self.assertEqual((code, line["verdict"], line["reason"]), (0, "NOTHING", "not tried: waits for a person since 2027-01-08 (machine)"))

    def test_a_firing_this_host_slept_through_takes_no_hours(self):
        self.engines("b1", "b2")
        self.assertIn("too late: this firing was due Sat 05:30; llama.cpp b2 waits for Sun 2027-01-10 05:30", self.morning(5, "06:31")[1]["reason"])
        self.assertEqual((self.entered(), self.calls("free")), (0, []))
        self.assertFalse((self.logs / "linux-cpu-release.json").exists())       # no try was made
        self.queue(fetch=["gone", "done"], measure=["gone", "running", "done"])
        self.assertTrue(self.morning(5, "05:45")[1]["campaign"])       # the last minute at which the list fits into the clear_hours

    def test_a_morning_that_was_cut_goes_on_the_next_day(self):
        self.engines("b1", "b2")
        self.at = at(5, "05:30")
        self.result(tag="b1", new=True, campaign="2027-01-09-dashboard-v1-linux-cpu-0530-linux")
        with patch.object(linux_week.Firing, "wait", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.fire("--timer", "--release-morning")
        job._unlock(".job.lock.linux-cpu")
        self.queue(measure=["done"])
        self.at = at(7, "05:30")
        line = self.fire("--timer", "--release-morning")[1]
        self.assertEqual(self.session(line)["release_morning"], {"llama.cpp": ["b2"]})
        self.assertEqual(self.entered(), 0)

    def test_a_morning_leaves_a_weekday_list_in_the_queue_alone(self):
        self.engines("b1", "b2")
        (self.logs / "linux-week.json").write_text(json.dumps(dict(campaign="2027-01-08-x-linux", names=dict(fetch="f", measure="m"))))
        self.queue(measure=["waiting"])
        self.assertIn("a list of the weekday, is still in the queue", self.morning(5)[1]["reason"])

    def test_by_hand_the_release_is_measured_without_that_check(self):
        self.engines("b1", "b2")
        self.at = at(5, "14:00")
        self.result(tag="b1", new=True)
        line = self.fire()[1]
        self.assertTrue(line["campaign"])
        self.assertEqual(self.calls("free"), [])

    def test_the_switch_is_off(self):
        self.entry["release_mornings"]["on"] = False
        self.engines("b1", "b2")
        self.assertIn("the release mornings of this machine are off", self.morning(5)[1]["reason"])
        self.at = at(6, "05:30")
        line = self.fire("--timer")[1]
        self.assertEqual((line["verdict"], line["reason"]), ("OK", "nothing due: this week's list is 2027-01-08-dashboard-v1-linux-cpu-0530-linux"))
        self.assertEqual(self.entered(), 0)

    def test_a_dry_run_notes_nothing(self):
        self.engines("b1", "b2")
        self.queue(free=[1, "booked"])
        self.at = at(5, "05:30")
        before = sorted(str(p) for p in self.temp.rglob("*"))
        self.fire("--timer", "--release-morning", "--dry-run")
        self.assertEqual(sorted(str(p) for p in self.temp.rglob("*")), before)

    def test_a_release_on_each_weekday(self):
        """Lines on main at 18:00 of each day: the hours to the start of the list that names the release, the switch off and on."""
        self.assertEqual(waits(self, LINUX), HOURS[LINUX])

    def test_the_second_session_of_a_release_that_moved_on_each_weekday(self):
        self.speed = lambda c, tag, campaign: 90.0 if tag else 100.0
        self.assertEqual(waits(self, LINUX, sessions=2, switch=(True,)), SECOND[LINUX])


def pc_hours(day):
    """The hours the PC's timetable sees on a release morning."""
    return f"{at(day, '08:30'):%FT%R} {at(day, '12:30'):%FT%R}"


class PcTest(test_linux_week.Quiet):
    """The PC's firing up to its measurement; what the PC then leaves is a SESSION.json per list."""

    def setUp(self):
        super().setUp()
        self.root = self.temp
        self.logs = self.root / "logs/dashboard-job"
        for name in ("results/raw", "matrices", "windows", "ops"):
            (self.root / name).mkdir(parents=True)
        self.schedule = switched(True)
        self.dev = self.schedule["devices"][PC]
        self.parts = {p["tag"]: p["cells"] for p in self.dev["parts"]}
        self.hold = self.root / "pc-hold"
        self.facts = dict(ssh="pc", root="r", models="m", label="l", hold=str(self.hold), booked=["sh", "-c", f'echo "$0 $1" >> {self.root}/calls'],
                          book=["sh", "-c", f'echo "$0 $*" >> {self.root}/timetable'])
        self.use(patch.multiple(job, ROOT=str(self.root), LOG_DIR=str(self.logs), SUMMARY_CSV=str(self.root / "none.csv"), _LOG=None))
        self.use(patch.multiple(windows_week, ROOT=self.root, host_facts=lambda key: self.facts))
        self.use(patch.object(rwm, "PINS_PATH", self.root / "windows/engine-pins.json"))
        self.use(patch.object(rwm, "load_litert_pins", lambda: json.loads(rwm.PINS_PATH.read_text())["litert-lm"]))
        self.use(patch.object(rwm, "load_pins", lambda: json.loads(rwm.PINS_PATH.read_text())["llama.cpp"]))
        self.use(patch.object(job, "device_sessions", self.device_sessions))
        self.use(patch.object(windows_week.Week, "measure", self.measure))
        self.use(patch.object(windows_week.datetime, "datetime", self.clock()))
        self.cuts, self.lists, self.left, self.sent, self.files = (), [], {}, {}, []
        self.speed = lambda c, tag, campaign: 100.0         # no release changes anything, and one session can judge that
        self.use(patch.object(job.render_dashboard, "ROOT", str(self.root)))
        self.use(patch.object(job, "load_rows", lambda: side_by_side(self.root, PC, self.dev, None, self.speed)))
        self.use(patch.object(changed, "place_limit", lambda *where: 5.0))
        self.use(patch.object(changed, "known", lambda *where: True))
        self.engines("b1")
        self.at = at(1, "08:30")
        self.assertEqual(self.fire()[1]["verdict"], "OK")       # Tuesday's lists, on b1
        self.assertCountEqual(self.lists, ["chat", "task"])     # which one is first changes from week to week
        self.lists.clear()

    def clock(self):
        test = self

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return test.at if tz else test.at.replace(tzinfo=None)
        return Clock

    def engines(self, pin, *new, registered=None):
        rows = {"task": ["windows llama.cpp org/a native-benchmark-1024x256 runs=2 file=a.gguf",
                         "windows litert-lm org/a native-benchmark-1024x256 backend=cpu regime=warm runs=2 file=a.litertlm context-tokens=2048"],
                "chat": ["windows llama.cpp org/a short-chat backend=gpu runs=3 file=a.gguf context-tokens=2048",
                         "windows litert-lm org/a short-chat backend=gpu runs=3 file=a.litertlm context-tokens=2048"]}
        for tag, cells in self.parts.items():
            llama = [f"{rows[tag][0]} beside={t}" for t in new]
            (self.root / cells).write_text("\n".join([*rows[tag], *llama]) + "\n")
        tags = [pin, *new] if registered is None else registered
        (self.root / "windows/engine-pins.json").write_text(json.dumps({
            "windows_pins": {"llama.cpp": pin, "litert-lm": "v1.0.0"}, "litert-lm": {"v1.0.0": {}},
            "llama.cpp": {f"{t}-{f}": {"tag": t, "flavor": f, "llama_server_files": {"llama-server.exe": "0"}} for t in tags for f in ("cpu", "vulkan")}}))

    def device_sessions(self, schedule, rows, admitted, skip=()):
        found = [(datetime.datetime.fromisoformat(s["ended"]).astimezone(), f"results/raw/{folder.name}") for folder, s in release_morning.admitted(PC)
                 if not repeat_moved.is_campaign(folder.name)]          # as the real one, which the test of the campaign's name asks
        return {PC: sorted(found, reverse=True)}

    def measure(self, runs, date, release, start_by, stop_at, files=""):
        """In place of Week.measure: each list that is not cut leaves its session."""
        week = sys._getframe(1).f_locals["self"]
        if files:
            self.files.append(files)
            return 0
        state = week.new_state(runs, date, release)
        for run in state["runs"]:
            self.lists.append(run["tag"])
            if run["tag"] in self.cuts:
                continue
            rows, later = windows_week.rows_sent(run)
            self.sent[run["tag"]] = rows
            folder = self.root / run["campaign"]
            folder.mkdir()
            (folder / "rows.cells").write_text("\n".join(rows) + "\n")
            (folder / "SESSION.json").write_text(json.dumps(dict(
                device_key=PC, cells=run["cells"], admitted=True, started=f"{self.at:%F %T}", ended=f"{self.at:%F %T}", releases=windows_week.releases_of(rows),
                carries=run["carries"], gate_deferred=[dict(cell="x", verdict="y", row=r) for r in [*self.left.get(run["tag"], []), *later]],
                **({"release_morning": state["release_morning"]} if state.get("release_morning") else {}),
                **({"release_again": run["again"]} if run.get("again") else {}))))
        week.line(0, "measured", "a campaign")
        return 0

    def fire(self, *words):
        only = "--release-morning" in words
        args = argparse.Namespace(device=PC if "by hand" in words else "auto", only=PC, no_post=True, dry_run=False, cells=None, part=None, suffix=None,
                                  release_by=None, release_morning=only, evening_send="evening" in words)
        code = windows_week.firing(self.schedule, PC, self.dev, args)
        lines = [ln.split("\t") for ln in (self.logs / "ledger.tsv").read_text().splitlines()]
        return code, dict(zip(lines[0], lines[-1]))

    def morning(self, day, clock="08:30"):
        self.at = at(day, clock)
        return self.fire("--release-morning")

    def test_the_log_campaign_and_pc_folder_keep_the_starting_day(self):
        self.at = at(8, "23:59").replace(second=59)
        start = self.at
        self.models()
        run = windows_week.Week.run
        new_state = windows_week.Week.new_state
        remote = []

        def after_midnight(week):
            self.at += datetime.timedelta(seconds=2)
            return run(week)

        def state(week, *args):
            got = new_state(week, *args)
            remote.append(week.remote(got))
            return got

        with patch.multiple(windows_week.Week, run=after_midnight, new_state=state), \
                patch.object(windows_week.ex, "root", return_value=self.facts["root"]):
            code, line = self.fire("by hand")
        self.assertEqual((code, line["verdict"]), (0, "OK"), line)
        self.assertTrue((self.logs / f"{start:%F}-{PC}.log").is_file())
        self.assertTrue(remote[0].endswith(f"\\week-{start:%Y%m%d-%H%M%S}"), remote)
        campaigns = [path.name for path, _ in release_morning.admitted(PC) if path.name.startswith(f"{start:%F}-")]
        self.assertTrue(campaigns)
        self.assertFalse(any(path.name.startswith(f"{self.at:%F}-") for path, _ in release_morning.admitted(PC)))

    def booking_calls(self):
        path = self.root / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_a_new_release_is_measured_on_the_next_morning_once(self):
        self.assertEqual(self.morning(2)[1]["reason"], "no release waits for a morning")
        self.engines("b1", "b2")
        code, line = self.morning(3)
        self.assertEqual((code, line["verdict"], self.lists), (0, "OK", ["task", "chat"]))      # the first screen's task in front
        self.assertEqual(self.booking_calls(), ["2027-01-07T08:30 2027-01-07T12:30"])
        self.assertEqual([s["release_morning"] for _, s in release_morning.admitted(PC)[-2:]], [{"llama.cpp": ["b2"]}] * 2)
        self.lists.clear()
        self.assertEqual([self.morning(day)[1]["verdict"] for day in (5, 6, 7)], ["NOTHING"] * 3)
        self.at = at(4, "08:30")
        self.assertIn("nothing pending this week", self.fire()[1]["reason"])
        self.assertEqual(self.lists, [])

    def models(self, *new, names=("Qwen3-0.6B", "gemma-4-E2B-it", "gemma-4-E4B-it", "Qwen3-4B"), runs="runs=4"):
        """Both lists with these models on both engines, and the lines of a llama.cpp release -> {tag: its rows}."""
        form = {"task": ("native-benchmark-1024x256 runs=3", "native-benchmark-1024x256 backend=gpu regime=warm runs=3 context-tokens=2048"),
                "chat": ("short-chat runs=3 context-tokens=2048", "short-chat backend=gpu runs=4 context-tokens=2048")}
        out = {}
        for tag, cells in self.parts.items():
            rows = []
            for name in names:
                line = f"windows llama.cpp unsloth/{name}-GGUF {form[tag][0]} file=a.gguf"
                rows += [line, *(f"{line.replace('runs=3', runs)} beside={t}" for t in new)]
                rows.append(f"windows litert-lm litert-community/{name}{'-litert-lm' if 'gemma' in name else ''} {form[tag][1]} file=a.litertlm")
            (self.root / cells).write_text("\n".join(rows) + "\n")
            out[tag] = rows
        return out

    def test_the_first_morning_runs_the_releases_rows_of_three_models_in_both_lists(self):
        self.engines("b1", "b2")
        lists = self.models("b2")
        self.assertEqual(self.morning(7)[1]["verdict"], "OK")       # Monday, before the week's Tuesday
        first = dict(self.sent)
        for tag, rows in lists.items():
            self.assertEqual(first[tag], [r for r in rows if "llama.cpp" in r and "Qwen3-4B" not in r])
            self.assertEqual(sum("beside=b2" in r for r in first[tag]), 3)
        self.lists.clear()
        self.sent.clear()
        self.at = at(8, "08:30")
        self.fire()
        # the weekday takes all the others, and the week has each row once
        self.assertEqual((self.lists, len(self.sent["rerun"])), (["rerun"], 12))
        self.assertEqual(sorted([*first["task"], *first["chat"], *self.sent["rerun"]]), sorted([*lists["task"], *lists["chat"]]))
        self.at = at(11, "08:30")
        self.assertIn("nothing pending this week", self.fire()[1]["reason"])
        self.assertEqual(self.morning(12)[1]["reason"], "no release waits for a morning")

    def test_after_the_weeks_lists_only_the_releases_rows_are_left(self):
        self.models()
        self.at = at(8, "08:30")
        self.fire()
        self.lists.clear()
        self.engines("b1", "b2")
        lists = self.models("b2")
        self.morning(10)            # Thursday
        self.assertEqual([len(self.sent[tag]) for tag in ("task", "chat")], [6, 6])
        self.lists.clear()
        self.at = at(11, "08:30")
        self.fire()
        self.assertEqual((self.lists, sorted(self.sent["rerun"])), (["rerun"], sorted(r for tag in lists for r in lists[tag] if "Qwen3-4B-GGUF" in r)))

    def slower(self, *names):
        """A release that is slower with these models, and not with the others."""
        self.speed = lambda c, tag, campaign: 90.0 if tag and any(name in c["model_id"] for name in names) else 100.0

    def test_the_rows_a_release_moved_are_measured_once_more_on_the_next_morning(self):
        self.engines("b1", "b2")
        lists = self.models("b2", runs="runs=3")
        self.slower("gemma-4-E2B-it")
        self.morning(9)                                         # Wednesday
        self.assertEqual(self.lists, ["task", "chat"])
        self.lists.clear()
        self.assertEqual(self.morning(10)[1]["verdict"], "OK")
        moved = [r for tag in ("task", "chat") for r in lists[tag] if "gemma-4-E2B-it" in r]          # both engines' rows
        self.assertEqual((self.lists, sorted(self.sent["repeat"])), (["repeat"], sorted(moved)))
        self.assertEqual([(r.split()[1], " beside=b2" in r) for r in self.sent["repeat"]],
                         [("llama.cpp", False), ("llama.cpp", True), ("litert-lm", False)] * 2)
        folder, session = release_morning.admitted(PC)[-1]
        self.assertEqual((session["release_again"], "release_morning" in session), ({"llama.cpp": ["b2"]}, False))
        self.assertTrue(repeat_moved.is_campaign(f"results/raw/{folder.name}"), folder.name)         # no session of the week
        self.assertTrue(repeat_moved.is_list(session["cells"]), session["cells"])
        self.lists.clear()
        self.assertEqual(self.morning(12)[1]["reason"], "no release waits for a morning")
        self.assertEqual(self.lists, [])

    def test_the_weekdays_slot_takes_the_rows_that_moved_behind_its_own(self):
        self.at = at(8, "08:30")
        self.models()
        self.fire()
        self.engines("b1", "b2")
        lists = self.models("b2", runs="runs=3")
        self.slower("gemma-4-E2B-it", "Qwen3-4B")
        self.morning(10)                                        # Thursday
        self.lists.clear()
        self.at = at(11, "08:30")
        self.fire()                                             # Friday: Qwen3 4B, which the morning left, then what moved
        self.assertEqual((self.lists, len(self.sent["rerun"]), len(self.sent["repeat"])), (["rerun", "repeat"], 4, 6))
        self.assertTrue(all("gemma-4-E2B-it" in r for r in self.sent["repeat"]))
        self.assertEqual(self.booking_calls(), [pc_hours(10)])       # its own hours ask nobody
        self.lists.clear()
        self.assertEqual((self.morning(12)[1]["verdict"], self.lists), ("NOTHING", []))
        self.at = at(15, "08:30")                               # Tuesday's whole lists hold every pair, so none is added to them
        self.fire()
        self.assertCountEqual(self.lists, ["chat", "task"])
        self.assertEqual(sum(map(len, lists.values())), len(self.sent["task"]) + len(self.sent["chat"]))

    def test_what_moved_most_is_measured_when_the_hours_do_not_hold_all(self):
        self.engines("b1", "b2")
        self.models("b2", runs="runs=3")
        share = {"Qwen3-0.6B": 96.0, "gemma-4-E2B-it": 70.0, "gemma-4-E4B-it": 90.0}
        self.speed = lambda c, tag, campaign: next((v for name, v in share.items() if name in c["model_id"]), 100.0) if tag else 100.0
        self.morning(9)
        reckoned = lambda each: patch.object(windows_week.Week, "minutes", lambda week, runs, **_: [each] * sum(len(windows_week.rows_sent(r)[0]) for r in runs))
        # nine rows of a list fit: the three of each task for the model that moved most, then those of one task of the next
        for each, sent in ((25, ["gemma-4-E2B-it"] * 6 + ["gemma-4-E4B-it"] * 3), (200, ["gemma-4-E2B-it"] * 3)):
            with self.subTest(each=each), reckoned(each):
                self.morning(10)
                self.assertEqual([next(name for name in share if name in r) for r in self.sent["repeat"]], sent)
                self.assertIn("no time for all that moved, left to the weekday's list: ", self.out.getvalue())
                folder, _ = release_morning.admitted(PC)[-1]
                (folder / "SESSION.json").unlink()                      # as if it had not run, for the next round
                (self.logs / f"{PC}-release.json").unlink(missing_ok=True)
        self.morning(10)
        self.assertEqual(len(self.sent["repeat"]), 18)                  # rows that were never measured have no minutes: all are sent

    def test_a_list_of_what_moved_that_was_not_reached_is_tried_again(self):
        self.at = at(8, "08:30")
        self.fire()                                             # Tuesday: the week's lists, so that Friday has nothing of its own
        self.engines("b1", "b2")
        self.slower("org/a")
        self.morning(9)
        self.cuts = ("repeat",)
        self.morning(10)
        self.cuts = ()
        self.lists.clear()
        self.at = at(11, "08:30")
        self.fire()
        self.assertEqual(self.lists, ["repeat"])
        self.assertEqual(self.booking_calls()[-1], pc_hours(11))      # a slot without a list of its own asks first

    def test_a_new_release_goes_before_one_that_moved(self):
        self.engines("b1", "b2")
        self.slower("org/a")
        self.morning(5)                                         # Saturday
        self.engines("b1", "b2", "b3")
        self.speed = lambda c, tag, campaign: 90.0 if tag == "b2" else 100.0
        self.lists.clear()
        code, line = self.morning(7)
        self.assertEqual(self.lists, ["task", "chat"])          # the pinned row, b2 and b3 stand together in them: b2 has its second session
        self.assertEqual(self.morning(9)[1]["reason"], "no release waits for a morning")

    def test_a_release_without_the_three_models_runs_all_its_rows(self):
        self.engines("b1", "b2")
        lists = self.models("b2", names=("Qwen3-4B", "Qwen3-1.7B"))
        self.morning(3)
        self.assertEqual(self.sent["task"], [r for r in lists["task"] if "llama.cpp" in r])

    def test_the_pc_is_taken_on_two_mornings_a_week_at_most(self):
        self.engines("b1", "b2")
        gone = windows_week.End(job.EXIT_DEVICE, "the PC went away", "machine")
        with patch.object(windows_week.Week, "measure", side_effect=gone):
            for day in (7, 9):                                                  # Monday and Wednesday
                self.assertEqual(self.morning(day)[0], job.EXIT_DEVICE)
        code, line = self.morning(10)
        self.assertEqual((code, line["verdict"], self.lists), (0, "NOTHING", []))
        self.assertIn("the machine was taken on 2 mornings of this week (2027-01-11, 2027-01-13): llama.cpp b2 waits", line["reason"])
        self.at = at(11, "08:30")                                               # Friday, a slot of its own
        self.assertEqual((self.fire()[1]["verdict"], len(self.lists)), ("OK", 2))

    def test_the_three_models_are_on_both_real_lists_with_both_engines(self):
        names = REAL["devices"][PC]["release_mornings"]["models"]
        self.assertEqual(len(names), 3)
        for cells in self.parts.values():
            rows = windows_week.windows_rows(ROOT / cells)
            for name in names:
                self.assertEqual({r.split()[1] for r in rows if windows_week.of_models(r, [name])}, {"litert-lm", "llama.cpp"}, (cells, name))

    def test_the_weekday_measures_the_list_that_a_morning_did_not_reach(self):
        self.engines("b1", "b2")
        self.cuts = ("chat",)
        self.morning(3)
        self.lists.clear()
        self.cuts = ()
        self.assertIn("llama.cpp b2 had its morning on 2027-01-07: the weekday measures what that one left out", self.morning(5)[1]["reason"])
        before = len(self.booking_calls())
        self.at = at(8, "08:30")
        self.fire()
        self.assertEqual((self.lists, len(self.booking_calls())), (["chat", "task"], before))        # Tuesday: the week's lists, chat for the release too
        self.assertEqual(self.morning(9)[1]["reason"], "no release waits for a morning")

    def test_the_same_weeks_second_slot_measures_it_when_the_morning_was_before(self):
        self.engines("b1", "b2")
        self.cuts = ("chat",)
        self.morning(3)
        self.lists.clear()
        self.cuts = ()
        self.at = at(4, "08:30")        # Friday
        self.fire()
        self.assertEqual(self.lists, ["chat"])

    def test_rows_the_week_left_out_are_taken_with_the_release(self):
        row = windows_week.windows_rows(self.root / self.parts["chat"])[0]
        for folder, session in release_morning.admitted(PC):
            if session["cells"] == self.parts["chat"]:
                session["gate_deferred"] = [dict(cell="x", verdict="disturbed", row=row)]
                (folder / "SESSION.json").write_text(json.dumps(session))
        self.engines("b1", "b2")
        self.morning(3)
        self.assertEqual(self.lists, ["task", "chat"])
        self.at = at(4, "08:30")
        self.assertIn("nothing pending this week", self.fire()[1]["reason"])

    def test_a_friday_with_rows_left_takes_the_release_in_its_own_hours(self):
        row = windows_week.windows_rows(self.root / self.parts["chat"])[0]
        folder, session = next(x for x in release_morning.admitted(PC) if x[1]["cells"] == self.parts["chat"])
        (folder / "SESSION.json").write_text(json.dumps(dict(session, gate_deferred=[dict(cell="x", verdict="disturbed", row=row)])))
        self.engines("b1", "b2")
        self.at = at(4, "08:30")
        self.fire()
        self.assertEqual((self.lists, self.booking_calls()), (["task", "chat"], []))
        self.assertNotIn("release_morning", release_morning.admitted(PC)[-1][1])

    def test_a_pc_that_is_not_free_is_tried_on_three_mornings(self):
        self.engines("b1", "b2")
        self.hold.write_text("another job until=2027-01-07T10:00\n")
        code, line = self.morning(3)
        self.assertEqual((code, line["verdict"]), (0, "NOTHING"))
        self.assertIn("llama.cpp b2, morning 1 of 3: the PC was not free from 08:30 to 12:30 (held: another job until=2027-01-07T10:00): nothing was sent; "
                      "the next try by itself Fri 2027-01-08 08:30", line["reason"])
        self.assertEqual(self.hold.read_text(), "another job until=2027-01-07T10:00\n")
        self.hold.unlink()
        self.facts["booked"] = ["sh", "-c", "echo another job, 09:00 to 11:00; exit 1"]
        self.assertIn("morning 2 of 3: the PC was not free from 08:30 to 12:30 (booked: another job, 09:00 to 11:00)", self.morning(5)[1]["reason"])
        del self.facts["booked"]
        code, line = self.morning(6)
        self.assertEqual((code, line["verdict"]), (job.EXIT_BUSY, "BUSY"))
        self.assertRegex(line["reason"], r"has no command .*; the weekday slot of Tue 2027-01-12 08:30 measures it, or sooner by a person: \./bench dashboard-job winpc$")
        self.assertEqual((self.lists, (self.logs / "winpc-tries.json").exists()), ([], False))
        self.facts["booked"] = ["true"]
        self.assertIn("was tried on 3 mornings", self.morning(7)[1]["reason"])
        self.at = at(8, "08:30")
        self.fire()
        self.assertEqual(self.lists, ["task", "chat"])

    def test_the_bookings_cannot_be_read(self):
        self.engines("b1", "b2")
        self.facts["booked"] = ["sh", "-c", "echo no such file; exit 2"]
        self.assertIn("whether it is booked could not be read (no such file)", self.morning(3)[1]["reason"])
        self.assertEqual(self.lists, [])

    def test_a_hold_that_comes_in_between_ends_the_morning_at_once(self):
        """On a weekday the firing waits up to an hour for the hold, on a release morning not a minute."""
        def compose(week, *_):
            self.hold.write_text("another job")
        def sleep(seconds):
            slept.append(seconds)
            self.at += datetime.timedelta(seconds=max(1, seconds))
        self.engines("b1", "b2")
        slept = []
        with patch.multiple(windows_week.Week, measure=MEASURE, compose=compose, environment=lambda *_: None), \
                patch.object(windows_week, "time", types.SimpleNamespace(**{**vars(time), "sleep": sleep})):     # its own naps alone
            self.assertIn("morning 1 of 3: the PC was not free until 08:30 (held: another job): nothing was sent", self.morning(3)[1]["reason"])
        self.assertEqual((slept, self.hold.read_text()), ([], "another job"))

    def evening(self, day):
        self.at = at(day, "19:30")
        return self.fire("evening")

    def timetable(self):
        path = self.root / "timetable"
        return path.read_text().splitlines() if path.exists() else []

    def test_a_waiting_release_is_in_the_timetable_the_evening_before(self):
        self.engines("b1", "b2")
        for _ in range(2):
            code, line = self.evening(2)
            self.assertEqual((code, line["verdict"]), (0, "OK"))
        self.assertEqual(self.timetable(), ["booked 2027-01-07T08:30 2027-01-07T12:30 llama.cpp b2"])       # once
        self.assertIn("evening step: booked: Thu 01-07 08:30 to 12:30 for llama.cpp b2", line["reason"])
        self.assertEqual((self.lists, self.files), ([], []))        # the PC was not asked
        self.morning(3)
        self.assertEqual(self.lists, ["task", "chat"])
        self.assertEqual(self.timetable()[1:], ["free 2027-01-07T08:30 2027-01-07T12:30"])
        self.assertIn("nothing to book for Sat 01-09 08:30: no release waits for a morning", self.evening(4)[1]["reason"])
        self.assertEqual(len(self.timetable()), 2)

    def test_a_second_morning_is_in_the_timetable_the_evening_before(self):
        self.engines("b1", "b2")
        self.slower("org/a")
        self.morning(2)
        self.assertIn("evening step: booked: Thu 01-07 08:30 to 12:30 for llama.cpp b2 once more", self.evening(2)[1]["reason"])
        self.assertEqual(self.timetable()[-1], f"booked {pc_hours(3)} llama.cpp b2 once more")
        self.lists.clear()
        self.morning(3)
        self.assertEqual((self.lists, self.timetable()[-1]), (["repeat"], f"free {pc_hours(3)}"))
        self.assertIn("no release waits for a morning", self.evening(4)[1]["reason"])

    def test_the_evening_before_a_slot_still_looks_at_its_files(self):
        self.engines("b1", "b2")
        self.evening(7)
        self.assertEqual((self.files, self.timetable()), (["Tue 01-12 08:30"], []))

    def test_a_release_of_the_night_is_entered_when_the_morning_begins(self):
        self.assertIn("nothing to book", self.evening(2)[1]["reason"])
        self.engines("b1", "b2")
        with patch.object(windows_week.Week, "measure", lambda *_: self.lists.append(self.timetable()) or 0):
            self.morning(3)
        self.assertEqual(self.lists, [["booked 2027-01-07T08:30 2027-01-07T12:30 llama.cpp b2"]])       # it stands there while the list runs
        self.assertEqual(self.timetable()[1:], ["free 2027-01-07T08:30 2027-01-07T12:30"])

    def test_a_morning_that_measured_nothing_leaves_the_timetable_and_the_next_one_enters_it(self):
        self.engines("b1", "b2")
        self.evening(2)
        self.hold.write_text("another job")
        self.assertIn("morning 1 of 3", self.morning(3)[1]["reason"])
        self.evening(4)
        self.assertEqual(self.timetable(), ["booked 2027-01-07T08:30 2027-01-07T12:30 llama.cpp b2", "free 2027-01-07T08:30 2027-01-07T12:30",
                                            "booked 2027-01-09T08:30 2027-01-09T12:30 llama.cpp b2"])
        self.engines("b1")          # the release was taken back in the night
        self.assertEqual(self.morning(5)[1]["reason"], "no release waits for a morning")
        self.assertEqual(self.timetable()[3:], ["free 2027-01-09T08:30 2027-01-09T12:30"])

    def test_hours_that_somebody_has_booked_are_not_entered(self):
        self.engines("b1", "b2")
        self.facts["booked"] = ["sh", "-c", "echo another job, 09:00 to 11:00; exit 1"]
        self.assertIn("not booked for llama.cpp b2: the PC is not free Thu 01-07 from 08:30 to 12:30 (booked: another job, 09:00 to 11:00)", self.evening(2)[1]["reason"])
        self.assertEqual(self.timetable(), [])

    def test_a_morning_runs_without_the_timetable_too(self):
        self.engines("b1", "b2")
        for command, why in ((["sh", "-c", "echo no such file; exit 2"], "exit 2: no such file"), (None, 'no command "book" is named for it')):
            self.facts["book"] = command
            self.assertIn(f"Thu 01-07 08:30 to 12:30 for llama.cpp b2 could not be booked ({why})", self.evening(2)[1]["reason"])
        self.morning(3)
        self.assertEqual((self.lists, self.timetable()), (["task", "chat"], []))

    def test_what_could_not_be_taken_out_is_tried_again(self):
        self.engines("b1", "b2")
        self.evening(2)
        works, self.facts["book"] = self.facts["book"], ["false"]
        self.morning(3)
        self.assertEqual(len(self.timetable()), 1)
        self.facts["book"] = works
        for _ in range(2):
            self.morning(5)
        self.assertEqual(self.timetable()[1:], ["free 2027-01-07T08:30 2027-01-07T12:30"])

    def test_the_hours_stay_while_a_list_is_on_the_pc(self):
        def measure(week, *_):
            week.state_path.write_text("{}")
            raise job.Stopped
        self.engines("b1", "b2")
        with patch.object(windows_week.Week, "measure", measure), self.assertRaises(job.Stopped):
            self.morning(3)
        self.assertEqual(self.timetable(), ["booked 2027-01-07T08:30 2027-01-07T12:30 llama.cpp b2"])

    def test_a_firing_before_the_morning_leaves_its_hours_alone(self):
        self.engines("b1", "b2")
        self.evening(2)
        self.at = at(2, "22:00")
        self.fire("by hand")
        self.assertEqual((self.lists, len(self.timetable())), (["task", "chat"], 1))
        self.morning(3)
        self.assertEqual(self.timetable()[1:], ["free 2027-01-07T08:30 2027-01-07T12:30"])

    def test_a_week_that_waits_for_a_person_books_nothing(self):
        self.engines("b1", "b2")
        (self.logs / "winpc-tries.json").write_text(json.dumps(dict(cause="failed", count=3, since="2027-01-05")))
        self.assertIn("nothing to book for Thu 01-07 08:30: waits for a person since 2027-01-05", self.evening(2)[1]["reason"])
        self.assertEqual(self.timetable(), [])

    def test_a_list_that_was_not_admitted_measured_nothing(self):
        self.engines("b1", "b2")
        folder = self.root / "results/raw/2027-01-06-dashboard-v1-winpc-task-windows"
        folder.mkdir()
        (folder / "SESSION.json").write_text(json.dumps(dict(
            device_key=PC, cells=self.parts["task"], admitted=False, started="2027-01-06 08:30:00", ended="2027-01-06 09:30:00",
            releases={"litert-lm": ["v1.0.0"], "llama.cpp": ["b1", "b2"]}, release_morning={"llama.cpp": ["b2"]})))
        self.morning(3)
        self.assertEqual(self.lists, ["task", "chat"])

    def test_a_release_without_a_windows_program_waits(self):
        self.engines("b1", "b2", registered=["b1"])
        self.assertEqual(self.morning(3)[1]["reason"], "no release waits for a morning")

    def test_a_week_that_waits_for_a_person_has_no_mornings(self):
        self.engines("b1", "b2")
        (self.logs / "winpc-tries.json").write_text(json.dumps(dict(cause="failed", count=3, since="2027-01-05")))
        self.assertIn("waits for a person since 2027-01-05", self.morning(3)[1]["reason"])
        self.assertEqual(self.lists, [])

    def test_by_hand_the_release_is_measured_without_that_check(self):
        self.engines("b1", "b2")
        self.at = at(3, "14:00")
        self.fire("by hand")
        self.assertEqual((self.lists, self.booking_calls()), (["task", "chat"], []))

    def test_the_switch_is_off(self):
        self.schedule = switched(False)
        self.dev = self.schedule["devices"][PC]
        self.engines("b1", "b2")
        self.assertIn("the release mornings of this machine are off", self.morning(3)[1]["reason"])
        self.at = at(4, "08:30")
        self.assertIn("nothing pending this week", self.fire()[1]["reason"])
        self.assertEqual(self.lists, [])

    def test_a_release_on_each_weekday(self):
        self.assertEqual(waits(self, PC), HOURS[PC])

    def test_the_second_session_of_a_release_that_moved_on_each_weekday(self):
        self.speed = lambda c, tag, campaign: 90.0 if tag else 100.0
        self.assertEqual(waits(self, PC, sessions=2, switch=(True,)), SECOND[PC])


class TwinTest(test_linux_week.Quiet):
    """Without a line beside the pinned one on its list a release never comes due on the PC: the release step writes it."""

    def test_the_release_step_writes_the_pcs_lines(self):
        (self.temp / "ops/dashboard-v1").mkdir(parents=True)
        (self.temp / "matrices").mkdir()
        (self.temp / "windows").mkdir()
        rows = ["windows llama.cpp org/a short-chat runs=3 file=a.gguf context-tokens=2048",
                "windows llama.cpp org/a short-chat backend=gpu runs=3 file=a.gguf context-tokens=2048",
                "windows litert-lm org/a short-chat backend=npu runs=3 file=a.litertlm"]
        machine = {"platform": "windows", "release_mornings": {"on": True}}
        pins = {"windows_pins": {"llama.cpp": "b1", "litert-lm": "v1.0.0"},
                "llama.cpp": {"b2-cpu": {"tag": "b2", "flavor": "cpu", "llama_server_files": {"llama-server.exe": "0"}}},
                "litert-lm": {"v1.1.0": {}, "v1.2.0": {"openvino_dir": "openvino"}}}

        def step(runtime, version):
            (self.temp / "ops/dashboard-v1/schedule.json").write_text(json.dumps(
                dict(cells="matrices/a.cells", anchors="matrices/x.cells", devices={PC: machine})))
            (self.temp / "matrices/a.cells").write_text("\n".join(rows) + "\n")
            (self.temp / "windows/engine-pins.json").write_text(json.dumps(pins))
            found = version_trigger.queue_twins(self.temp, runtime, version, "", "2027-01-05", self.temp / "no-logs")[0]["windows"]
            return [ln for ln in (self.temp / "matrices/a.cells").read_text().splitlines() if ln.endswith(f"beside={version}")], found["reasons"]
        self.assertEqual(step("llama.cpp", "b2"), ([f"{rows[0]} beside=b2"], {"no Windows program of b2 for backend gpu in windows/engine-pins.json": 1}))
        self.assertEqual(step("litert-lm", "v1.2.0")[0], [f"{rows[2]} beside=v1.2.0"])
        self.assertEqual(step("litert-lm", "v1.1.0"), ([], {"the v1.1.0 entry in windows/engine-pins.json names no OpenVINO runtime (openvino_dir)": 1}))
        cpu = "windows litert-lm org/a short-chat backend=cpu engine=package file=a.litertlm context-tokens=2048 runs=4 passes=4"
        rows.append(cpu)
        self.assertEqual(step("litert-lm", "v1.2.0")[0], [f"{rows[2]} beside=v1.2.0"])
        pins["windows_pins"]["litert-lm-package"] = "v1.1.0"
        def wheel(tag, digit):
            return dict(tag=tag, engine_version=tag, sha256=digit * 64, library_sha256="b" * 64,
                        artifact=f"{tag}.whl", folder=tag, url=f"https://example.invalid/{tag}.whl", size=123,
                        library="litert-lm.dll", default_threads=4, ynnpack_by_file={"a.litertlm": False})
        pins["litert-lm-package"] = {"v1.1.0": wheel("v1.1.0", "1"), "v1.3.0": wheel("v1.3.0", "1")}
        self.assertEqual(step("litert-lm", "v1.3.0")[0], [])
        fresh = pins["litert-lm-package"]["v1.3.0"] = wheel("v1.3.0", "3")
        del fresh["url"]
        self.assertEqual(step("litert-lm", "v1.3.0")[0], [])
        fresh["url"] = "https://example.invalid/v1.3.0.whl"
        fresh["ynnpack_by_file"].clear()
        self.assertEqual(step("litert-lm", "v1.3.0")[0], [])
        fresh["ynnpack_by_file"]["a.litertlm"] = False
        self.assertEqual(step("litert-lm", "v1.3.0")[0], [f"{cpu} beside=v1.3.0"])
        pins["windows_pins"]["litert-lm"] = "v1.3.0"
        self.assertEqual(step("litert-lm", "v1.3.0")[0], [f"{cpu} beside=v1.3.0"])
        rows.pop()
        # with the mornings off the program on record makes no line: the lines of the other platforms go their way as before
        machine["release_mornings"]["on"] = False
        old = "no beside= support on this platform's runner; this line gets the new release with the pin move"
        off = "the Windows PC's release mornings are off, and its weekday has no time for a second release (ops/dashboard-v1/schedule.json)"
        self.assertEqual(step("llama.cpp", "b2"), ([], {off: 1, old: 1}))       # b2 has a program for the CPU row alone
        machine["release_mornings"]["on"] = True
        del pins["llama.cpp"]["b2-cpu"]["llama_server_files"]
        rows[1] = "windows llama.cpp org/a native-benchmark-1024x256 runs=3 file=a.gguf"
        self.assertEqual(step("llama.cpp", "b2"), ([f"{rows[1]} beside=b2"], {
            "the b2 entry in windows/engine-pins.json names no llama-server (llama_server_files), which a text row runs": 1}))
        pins["windows_pins"]["llama.cpp"] = "b2"
        self.assertEqual(step("llama.cpp", "b2"), ([], {"Windows already runs b2 (windows_pins in windows/engine-pins.json)": 2}))


# {machine: {weekday the lines reach main, 18:00: (hours to the start of its list with the switch off, with it on)}}
HOURS = {
    LINUX: dict(mon=(83.5, 11.5), tue=(59.5, 11.5), wed=(35.5, 11.5), thu=(11.5, 11.5), fri=(155.5, 11.5), sat=(131.5, 11.5), sun=(107.5, 11.5)),
    PC: dict(mon=(14.5, 14.5), tue=(158.5, 14.5), wed=(134.5, 14.5), thu=(110.5, 14.5), fri=(86.5, 14.5), sat=(62.5, 14.5), sun=(38.5, 14.5)),
}


# the same to the second session of a release that moved, with the switch on; without it, it is a week after the first
SECOND = {
    LINUX: dict(mon=(35.5,), tue=(35.5,), wed=(35.5,), thu=(35.5,), fri=(35.5,), sat=(35.5,), sun=(35.5,)),
    PC: dict(mon=(38.5,), tue=(38.5,), wed=(38.5,), thu=(38.5,), fri=(38.5,), sat=(38.5,), sun=(38.5,)),
}


def waits(test, key, sessions=1, switch=(False, True)):
    """Drives the machine's firings, in order, from 18:00 of each weekday until so many sessions name the release."""
    out = {day: () for day in job.WEEKDAYS}
    week, n = 1, 10
    for on in switch:
        for index, day in enumerate(job.WEEKDAYS):
            n, week = n + 1, week + 3       # each case in weeks of its own, after a whole week on the old release
            test.schedule["devices"][key]["release_mornings"]["on"] = on
            test.engines("b1")
            for minute, morning in firings(test.schedule, key):
                if not morning:
                    step(test, key, week * 7 - 7, minute, morning)
            landed = at(week * 7 + index, "18:00")
            own = firings(test.schedule, key)
            for minute, morning in own:
                if minute < index * 1440 + 1080:
                    step(test, key, week * 7, minute, morning)
            test.engines("b1", f"b{n}")
            for minute, morning in [x for x in own if x[0] > index * 1440 + 1080] + [(m + 7 * 1440, morning) for m, morning in own]:
                start = step(test, key, week * 7, minute, morning)
                if len({s["started"][:10] for _, s in release_morning.admitted(key)
                        if f"b{n}" in (s.get("releases") or {}).get("llama.cpp", ())}) >= sessions:
                    out[day] += ((start - landed).total_seconds() / 3600,)
                    break
    return out


def step(test, key, day, minute, morning):
    start = at(day + minute // 1440, f"{minute % 1440 // 60:02d}:{minute % 60:02d}")
    test.at = start
    words = ["--release-morning"] if morning else []
    if key == LINUX:
        test.queue()
        test.result(tag="b1", new=True, campaign=f"{start:%F}-dashboard-v1-linux-cpu-0530-linux")
        test.fire("--timer", *words)
    else:
        test.fire(*words)
    return start


class WhatTheMorningsLack(unittest.TestCase):
    """dashboard_job.release_mornings_off: the switch is on, and something outside the repo is not there."""
    def setUp(self):
        here = tempfile.TemporaryDirectory()
        self.addCleanup(here.cleanup)
        self.at = Path(here.name)
        self.ran, self.tool, self.host = self.at / "ran", self.at / "timetable.sh", self.at / "host.json"
        self.tool.write_text(f"#!/bin/sh\ntouch {self.ran}\n", encoding="utf-8")
        self.tool.chmod(0o755)
        paths = patch.object(job, "LOCAL_PATHS", str(self.at / "local-paths.json"))
        paths.start()
        self.addCleanup(paths.stop)
        self.names({"windows_host": str(self.host)})
        self.entry = {"booked": [str(self.tool), "look"], "book": ["sh", str(self.tool)]}

    def names(self, paths):
        Path(job.LOCAL_PATHS).write_text(json.dumps(paths), encoding="utf-8")

    def lacks(self, entry=None, on=True):
        self.host.write_text(json.dumps({PC: self.entry if entry is None else entry}), encoding="utf-8")
        got = job.release_mornings_off(switched(on))
        self.assertLessEqual(set(got), {PC}, "the PC alone has this file")
        return got.get(PC, "")

    def test_nothing_when_all_is_there_and_nothing_is_started(self):
        self.assertEqual(self.lacks(), "")
        self.assertFalse(self.ran.exists())

    def test_each_thing_by_name(self):
        for change, words in (({"booked": None}, 'no command "booked"'), ({"book": []}, 'no command "book"'), ({"book": "a word"}, 'no command "book"'),
                              ({"booked": [str(self.at / "gone.sh")]}, 'the program of "booked" is not there or cannot be started: '),
                              ({"book": ["sh", str(self.at / "gone.sh")]}, 'a file of the command "book" is not there: ')):
            with self.subTest(change=change):
                got = self.lacks({**self.entry, **change})
                self.assertIn(f"{self.host}, entry {PC}: {words}", got)
                self.assertNotIn(";", got, "the other command is there")
        self.assertEqual(self.lacks({}).count("no command"), 2)
        self.tool.chmod(0o644)
        self.assertIn('the program of "booked" is not there or cannot be started', self.lacks())

    def test_the_file_and_its_entry(self):
        for text, words in ((None, "cannot be read"), ("{", "cannot be read"), ("[]", f"has no entry {PC}"), ('{"other": {}}', f"has no entry {PC}")):
            with self.subTest(text=text):
                self.host.unlink(missing_ok=True)
                if text is not None:
                    self.host.write_text(text, encoding="utf-8")
                self.assertIn(words, job.release_mornings_off(switched(True))[PC])
        self.names({})
        self.assertIn("names no file under windows_host", job.release_mornings_off(switched(True))[PC])

    def test_a_switch_that_is_off_lacks_nothing(self):
        self.assertEqual(self.lacks({}, on=False), "")


class RowsTest(unittest.TestCase):
    def test_what_moved_most_comes_first_and_a_row_stands_once(self):
        form = "linux {0} org/{1} {2} backend={3} runs=4 context-tokens=2048 file={1}.bin revision=" + "a" * 40
        slow, fast, other, engine, chat = lines = [form.format(*x) for x in (
            ("llama.cpp", "a", "native-benchmark-1024x256", "cpu"), ("llama.cpp", "a", "native-benchmark-1024x256", "gpu"),
            ("llama.cpp", "b", "native-benchmark-1024x256", "cpu"), ("litert-lm", "a", "native-benchmark-1024x256", "cpu"),
            ("litert-lm", "a", "short-chat", "cpu"))]
        # a loss stands before a gain in the phones' order (rank); how far a row moved is the last of it
        moved = [types.SimpleNamespace(name=name, old=f"{row}   # pinned", new=f"{row} beside=b2", rank=(1, False, gain, -weight))
                 for name, row, gain, weight in (("other", other, False, 1.2), ("slow", slow, False, 1.5), ("fast", fast, True, 4.0))]
        got = [(d.name, rows) for d, rows in release_morning.again_rows(moved, [*lines, *(d.new for d in moved)])]
        self.assertEqual(got, [("fast", [fast, f"{fast} beside=b2", slow, engine]), ("slow", [f"{slow} beside=b2"]), ("other", [other, f"{other} beside=b2"])])


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main())

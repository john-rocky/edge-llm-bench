"""When a launch may start, what it is kept free of, and what the record says of it: python3 -B next/test_calm.py.
The clock is a made-up one, so nothing here waits. A machine is played by its answers."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import venv
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import places
import releases
import run
import test_run


class Clock:
    """Sleeping moves it on. Everything else is the real module."""
    now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


class Calm(unittest.TestCase):
    setUpClass = classmethod(test_run.Runner.setUpClass.__func__)
    call, folder, records = test_run.Runner.call, test_run.Runner.folder, test_run.Runner.records
    at_once = "--wait", "0"         # how long a machine rests is what these tests ask

    def setUp(self):
        test_run.Runner.setUp(self)
        for key, path in self.models.items(): self.files[key]["bytes"] = path.stat().st_size
        self.clock = Clock()

    def measured(self, platform, *args, launches=2, states=None, code=0, processor="cpu"):
        """The moments at which the launches started, each lasting ten seconds. states: (clock of the machine) -> what it says of itself."""
        starts = []

        def start(*_):
            starts.append(self.clock.now)
            self.clock.now += 10
            return test_run.output(extra="on GPU")._replace(**dict(clock_limit=(.78, .7), ran_on=("0-3", "0-7")) if platform.startswith("android-") else {})

        def as_here(place):
            place.platform = platform

        phone = Mock()
        place = phone.Phone.return_value
        place.platform = platform
        place.facts.return_value = dict(test_run.FACTS)
        place.state.side_effect = lambda: states(self.clock.now - 1000) if states else {}
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, program, prepares: path
        place.start.side_effect = start
        self.engine["programs"] = {platform: dict(self.engine["programs"].get(self.platform) or next(iter(self.engine["programs"].values())))}
        on = ["--on", "SERIAL42"] if platform.startswith("android-") else []
        with patch.dict(sys.modules, phone=phone), patch.object(run, "time", self.clock), patch.object(releases, "platform_here", return_value=platform), \
                patch.object(places.Here, "__init__", as_here), patch.object(places.Here, "facts", place.facts), \
                patch.object(places.Here, "state", place.state), patch.object(places.Here, "start", place.start):
            self.said = self.call("--file", "4", "--processor", processor, "--launches", str(launches), "--wait", "5", *on, *args, code=code)
        return starts

    def test_a_boost_above_the_listed_clocks(self):
        """A desktop processor names 3.8 GHz as its limit and boosts to 4.85. That is its usual state. A lower limit is not."""
        def share(now, listed="3800000 2800000 2200000", boost="1", most="4851471"):
            return places.clock_limit({"boost": boost, **{f"policy{n}/{f}": v for n in (0, 1) for f, v in
                                       (("scaling_max_freq", now if n else "3800000"), ("cpuinfo_max_freq", most), ("scaling_available_frequencies", listed))}})
        self.assertEqual(1, share("3800000"))
        self.assertEqual(.73, share("2800000"))             # one group held down by heat, the supply or a setting
        self.assertEqual(1, share("4851471"))
        self.assertEqual(.78, share("3800000", boost="0"))  # somebody switched the boost off
        self.assertEqual(.78, share("3800000", listed=""))
        self.assertEqual(.78, places.clock_limit({"policy0/scaling_max_freq": "3800000", "policy0/cpuinfo_max_freq": "4851471"}))
        self.assertIsNone(places.clock_limit({"boost": "", "policy0/scaling_max_freq": "", "policy0/cpuinfo_max_freq": ""}))

    def test_rest(self):
        """Default pauses between launches are 120 seconds on phones, 30 on Mac and Windows, and zero on Linux.
        Machine settings and command-line options can override the defaults. Replaying a plan preserves its saved interval."""
        for platform, seconds in (("android-arm64", 120), ("mac-arm64", 30), ("windows-x64", 30), ("linux-x64", 0)):
            with self.subTest(platform=platform):
                began = self.clock.now
                first, second = self.measured(platform)
                # A phone has just read the whole model again, or received it, so there the first launch rests as well.
                self.assertAlmostEqual(began + (seconds if platform.startswith("android-") else 0), first, delta=1)
                self.assertGreaterEqual(second - first - 10, seconds)
                self.assertLess(second - first - 10, seconds + 6)
                self.assertEqual(seconds, test_run.load(self.folder() / "plan.json")["rest"])
        first, second = self.measured("android-arm64", "--rest", "7")
        self.assertAlmostEqual(7, second - first - 10, delta=5)
        self.book["machines"] = {"desk": {"id": "desk", "label": "Desk", "rest": 45}}
        first, second = self.measured("linux-x64")
        self.assertAlmostEqual(45, second - first - 10, delta=5)
        first, second = self.measured("android-arm64", "--rest", "0")
        self.assertEqual(10, second - first)

    def test_plan_and_interrupt(self):
        phone = "android-arm64"
        self.book["machines"] = {"desk": dict(id="desk", rest=45)}
        def once(seconds, sleep=self.clock.sleep):
            if self.clock.now > 1000: raise KeyboardInterrupt
            sleep(seconds)
        with patch.object(self.clock, "sleep", once):
            self.assertEqual(self.measured(phone, "--rest", "7", code=130), [1007])
        old = self.folder()
        doc = test_run.load(old / "plan.json")
        self.assertEqual((7, 2, 1), (doc["rest"], len(doc["rows"][0]["launches"]), len(self.records())))
        self.assertEqual("stopped", test_run.told(old)[-1]["how"])
        for flag, path in [("--again", old), ("--plan", old / "plan.json")]:
            first, second = self.measured(phone, flag, str(path), "--rest", "1")
            self.assertEqual(17, second - first)
            self.assertIn("The plan rests 7 seconds before a launch. --rest is not used here.", self.said)
            self.measured(phone, flag, str(path))
            self.assertNotIn("--rest is not used", self.said)
        del doc["rest"]
        older = self.root / "older.json"
        older.write_text(json.dumps(doc))
        first, second = self.measured(phone, "--plan", str(older))
        self.assertEqual(130, second - first)
        first, second = self.measured(phone, "--plan", str(older), "--rest", "2")       # nobody planned one, so the command says it
        self.assertEqual(12, second - first)

    def test_preparation(self):
        self.engine["processors"]["cpu"] = dict(prepare=True, add=[])
        self.assertEqual([1120, 1250, 1380], self.measured("android-arm64"))
        self.assertEqual(1390, self.clock.now)
        self.assertEqual(3, self.said.lower().count("resting"))
        self.assertIn("until", self.said)
        self.assertEqual([], self.measured("android-arm64", "--dry-run"))
        self.assertEqual([1390], self.measured("android-arm64", "--try", test_run.RID))
        self.assertEqual(1400, self.clock.now)

    def test_missing_clock_and_no_wait(self):
        self.assertEqual([1120], self.measured("android-arm64", launches=1))
        self.assertEqual([1130], self.measured("android-arm64", "--wait", "0", "--rest", "0", launches=1, states=lambda _: dict(clock_limit=.7)))
        self.engine["processors"]["npu"] = []
        self.assertEqual([1440], self.measured("android-arm64", "--wait", "1", "--rest", "0", launches=1, processor="npu",
                                              states=lambda _: dict(clock_limit=.96, warm="Hot.")))
        self.assertIn("5 minutes", self.said)

    def test_persistent_and_new_work(self):
        loads = iter([.10] * 63 + [0])      # a quiet moment on a computer with any number of cores
        starts = self.measured("linux-x64", launches=3, states=lambda t: dict(others=False, busy=next(loads, .10)))
        self.assertEqual([1300, 1310, 1620], starts)
        self.assertIn("10%", self.said)
        self.assertNotIn("busy", self.said.splitlines()[-1])

    def test_busy_timeout(self):
        def closed(host, state, *args, processor="cpu"):
            self.clock.now = 1000
            self.measured(host, "--rest", "0", *args, launches=1, states=state, processor=processor)
            return test_run.told(self.folder())[-1].get("busy_timeout")
        busy = lambda t: dict(others=t <= 300, busy=.8 if t <= 300 else 0)
        self.assertIs(True, closed("linux-x64", busy))   # already quiet after the launch
        with patch.object(places, "gpu_users", side_effect=lambda: (self.clock.now, {"a": self.clock.now / 5})):
            self.assertIs(True, closed("mac-arm64", lambda t: {}, processor="gpu"))
        self.assertFalse(closed("linux-x64", lambda t: dict(warm="Hot.", clock_limit=.7)))
        self.assertFalse(closed("linux-x64", busy, "--wait", "0"))
        self.assertFalse(closed("android-arm64", busy))

    def test_busy_after(self):
        self.measured("linux-x64", "--wait", "0", states=lambda t: dict(others=t == 20, busy=.8 if t == 20 else 0))
        self.assertRegex(self.said.splitlines()[-1], r"busy before or after 1 of 2 launches.*--file 4")
        # Record the thread count used to calculate the CPU load fraction. Phones omit this fraction.
        self.assertEqual([os.cpu_count()] * 2, [r["state"].get("machine_threads") for r in self.records()])
        self.measured("android-arm64", launches=1, states=lambda t: dict(others=False, clock_limit=1.0))
        self.assertNotIn("machine_threads", self.records()[0]["state"])

    def test_mac_gpu(self):
        with patch.object(places, "gpu_users", side_effect=lambda: (self.clock.now, {"a": self.clock.now / 10})) as look:
            self.assertEqual([1000], self.measured("mac-arm64", launches=1))
            self.assertFalse(look.called)
            self.assertEqual([1311, 1352], self.measured("mac-arm64", processor="gpu"))     # a look at the GPU takes a second
            self.assertIn("10% of the GPU", self.said)

    def test_windows_card(self):
        """A launch on a graphics card waits while others use a tenth of it, or hold 800 MiB of its memory."""
        idle, busy = ((lambda part=part: (self.clock.now, {"pid_7_luid_1_eng_0": self.clock.now / part, "pid_8_luid_1_eng_3": self.clock.now / 11})) for part in (11, 10))
        for look, held, waits, said in ((idle, 799, 0, None), (busy, 0, 300, "Other work uses 10% of the GPU."),
                                        (idle, 800, 300, "Other work holds 800 MiB of a graphics card's memory.")):
            self.clock.now = 1000
            with self.subTest(held=held, waits=waits), patch.object(places, "gpu_users", side_effect=look), \
                 patch.object(places, "card_memory", return_value=held):
                start, = self.measured("windows-x64", launches=1, processor="gpu")
                self.assertAlmostEqual(waits, start - 1000, delta=12)
                self.assertEqual([said] if said else [], self.records()[0]["notes"])
                self.assertNotIn("gpu_others", self.records()[0]["state"])
        with patch.object(places, "gpu_users") as look, patch.object(places, "card_memory") as held:
            self.measured("windows-x64", launches=1)
            self.measured("linux-x64", launches=1, processor="gpu")
        look.assert_not_called()
        held.assert_not_called()

    def test_battery_before_each_launch(self):
        def state(t):
            # The first launch waits for the clock. Take its temperature when it starts.
            if t < 10: return dict(clock_limit=.8, battery_c=31)
            return dict(battery_c=28 if t < 20 else 29.5 if 35 <= t < 45 else 29.6)
        starts = self.measured("android-arm64", "--rest", "0", launches=4, states=state)
        self.assertEqual(starts, [1010,1035,1645,2255])
        self.assertIn("10 minutes", self.said)
        for i, record in enumerate(self.records()):
            self.assertEqual(i >= 2, record["state"]["before"].get("battery_warmer", False))
            self.assertEqual(i >= 2, any("Battery" in message for message in record["notes"]))

    def test_battery_without_a_reading(self):
        for platform, initial, later, delay in (("android-arm64", {}, {"battery_c":32}, 0),
                                               ("android-arm64", {"battery_c":28}, {}, 0),
                                               ("ios-arm64", {"battery_c":28}, {"battery_c":32}, 0),
                                               ("android-arm64", {"battery_c":28}, {"battery_c":32}, 5)):
            waited, phone = {}, Mock(platform=platform, processor="gpu")
            phone.state.side_effect = [initial, later, {}]
            start = self.clock.now
            places.ready(phone, 5, waited, clock=self.clock)
            places.ready(phone, 5, waited, clock=self.clock)
            self.assertEqual(self.clock.now - start, delay)

    def test_clocks_of_a_phone(self):
        """The system lowers the highest clock of a warm phone. A launch waits until it is back: at 95 percent for the CPU and at most 20 minutes, at
        the whole for GPU and NPU and at most 5. Then it runs all the same, and its record says where the clock stood."""
        back = lambda share, seconds: lambda now: dict(clock_limit=share if now < seconds else 1.0, warm=None, others=False)
        start, = self.measured("android-arm64", launches=1, states=back(0.9, 700))
        self.assertGreaterEqual(start, 1700)
        self.assertLess(start, 1710)
        self.clock.now = 1000
        start, = self.measured("android-arm64", "--rest", "0", launches=1, states=back(0.96, 700))
        self.assertLess(start, 1010)
        self.clock.now = 1000
        start, = self.measured("android-arm64", "--rest", "0", launches=1, states=back(0.8, 9000))
        self.assertAlmostEqual(1200, start - 1000, delta=10)
        self.assertEqual(.78, self.records()[0]["state"]["before"]["clock_limit"])      # of the cores that the program could use
        self.assertEqual({"clock_limit": .7, "cores": "0-3", "all_cores": "0-7"}, self.records()[0]["state"]["during"])
        self.clock.now = 1000
        start, = self.measured("android-arm64", "--rest", "0", launches=1, states=back(0.96, 9000), processor="gpu")
        self.assertAlmostEqual(300, start - 1000, delta=10)

    def test_a_clock_that_stays_down(self):
        """What a phone or its maker holds down for good is waited for once. A launch then waits until the clock is where it was at its best."""
        share = lambda now: dict(clock_limit=.9 if now < 1300 or now >= 1400 else .7)
        first, second, third, fourth = self.measured("android-arm64", "--rest", "0", launches=4, states=share)
        self.assertAlmostEqual(1200, first - 1000, delta=10)
        self.assertEqual(first + 10, second)
        self.assertEqual(second + 10, third)
        self.assertEqual(third + 10, fourth)
        since = self.clock.now
        first, second = self.measured("android-arm64", "--rest", "50", states=lambda now: share(now + 1000 - since))
        self.assertAlmostEqual(1250, first - since, delta=5)
        self.assertAlmostEqual(1400, second - since, delta=5)
        self.assertIn("The system holds the clock of a group of cores at 70%", self.said)
        self.assertEqual([1, 1], [sum("at 90%" in n for n in r["notes"]) for r in self.records()])      # waited for once, said each time

    def test_a_clock_that_comes_back_slowly(self):
        """Only one that did not move for the whole time is held down for good. Any other is waited for before each launch."""
        rise = lambda now: dict(clock_limit=.75 if now < 200 else .9 if now < 2000 else 1.0)
        first, second = self.measured("android-arm64", "--rest", "0", states=rise, processor="gpu")
        self.assertAlmostEqual(300, first - 1000, delta=5)
        self.assertAlmostEqual(310, second - first, delta=5)
        # What was held down at 70 percent and stood at 90 since then is waited for again when it falls.
        since = self.clock.now
        fall = lambda now: dict(clock_limit=.7 if now + 1000 - since < 1205 else .9 if now + 1000 - since < 1215 else .72 if now + 1000 - since < 1500 else 1.0)
        first, second, third = self.measured("android-arm64", "--rest", "0", launches=3, states=fall)
        self.assertAlmostEqual(1200, first - since, delta=5)
        self.assertAlmostEqual(first + 10, second, delta=1)
        self.assertAlmostEqual(1500, third - since, delta=5)

    def test_two_processors_have_two_limits(self):
        """On Android, a GPU run can wait 5 minutes for a 100% CPU clock limit. A CPU run has its own 20 minutes for 95%."""
        waited, place, said = {}, Mock(platform="android-arm64", processor="gpu"), []
        place.state.side_effect = lambda: dict(clock_limit=.9 if self.clock.now < 1400 else 1.0)
        for processor, at in (("gpu", 1300), ("cpu", 1400)):
            place.processor = processor
            places.ready(place, 5, waited, said.append, self.clock)
            self.assertAlmostEqual(at, self.clock.now, delta=5)
        self.clock.now, waited = 1000, {}
        place.state.side_effect = lambda: dict(clock_limit=.96)
        for _ in range(3):
            for place.processor in ("gpu", "cpu"):
                places.ready(place, 5, waited, said.append, self.clock)
        self.assertAlmostEqual(1300, self.clock.now, delta=5)

    def test_a_clock_that_was_back_for_a_moment(self):
        """The look after a launch found it whole, so it is not held down for good, and the next launch waits for it again."""
        share = lambda now: dict(clock_limit=1.0 if 1205 <= now < 1215 else .8)
        first, second = self.measured("android-arm64", "--rest", "10", states=share)
        self.assertAlmostEqual(1210, first - 1000, delta=5)
        self.assertAlmostEqual(first + 1220, second, delta=10)

    def test_a_clock_just_below(self):
        """Nothing is rounded up to a limit that it did not reach."""
        for most, now, share in ((1000000, 949000, .94), (1000000, 950000, .95), (1000000, 999000, .99), (1000000, 1000000, 1.0), (1700000, 969000, .57)):
            files = {"/x/policy0/cpuinfo_max_freq": str(most), "/x/policy0/scaling_max_freq": str(now)}
            self.assertEqual(share, places.clock_limit(files))

    def test_a_tenth_of_the_cores_in_use(self):
        """An engine on Linux gets one hardware thread for each core. A tenth of these is what others may use beside it."""
        share = lambda now: dict(busy=.015 if now < 100 else .001, others=False)
        for cores, at in (([0], 1100), (None, 1000)):
            with patch.object(places, "cores", return_value=cores and list(cores)), patch.object(os, "cpu_count", return_value=16):
                self.clock.now = 1000
                start, = self.measured("linux-x64", launches=1, states=share)
                self.assertAlmostEqual(at, start, delta=5)

    def test_a_cause_that_comes_late(self):
        """Each cause has its own time, from when it is first seen."""
        state = lambda now: dict(clock_limit=.9 if now < 400 else 1.0, busy=.6 if 340 <= now < 540 else 0, others=340 <= now < 540)
        start, = self.measured("android-arm64", "--rest", "0", launches=1, states=state)
        self.assertGreaterEqual(start, 1540)
        self.assertLess(start, 1550)
        # The time of one that comes back goes on where it stood.
        since = self.clock.now
        def twice(now):
            now += 1000 - since
            work = 60 <= now < 180 or 720 <= now
            return dict(clock_limit=.9 if now < 780 else 1.0, busy=.6 if work else 0, others=work)
        start, = self.measured("android-arm64", "--rest", "0", launches=1, states=twice)
        self.assertAlmostEqual(720 + 180, start - since, delta=10)

    def test_a_little_other_work(self):
        """Other work is waited for. It gets the word "others" only when it is more than half, as before."""
        busy = lambda share, seconds: lambda now: dict(busy=share if now < seconds else 0.01, others=share > 0.5 and now < seconds)
        start, = self.measured("linux-x64", launches=1, states=busy(0.2, 100))
        self.assertGreaterEqual(start, 1100)
        self.clock.now = 1000
        start, = self.measured("mac-arm64", launches=1, states=busy(0.08, 100))
        self.assertLess(start, 1010)
        self.clock.now = 1000
        start, = self.measured("linux-x64", launches=1, states=busy(0.2, 9000))
        self.assertAlmostEqual(300, start - 1000, delta=10)
        before = self.records()[0]["state"]["before"]
        self.assertEqual((0.2, False), (before["busy"], before["others"]))

    def crowded(self, platform, shares, *args, processor="cpu", **more):
        """What a sitting keeps when others use these shares of 16 cores during its launches, one after the other."""
        shares = iter(shares)
        whole = test_run.output(extra="on GPU")
        with patch.object(test_run, "output", lambda **_: whole._replace(busy=next(shares))), patch.object(places.os, "cpu_count", return_value=16):
            self.measured(platform, *args, processor=processor, **more)
        folder = self.folder()
        return [(e["what"], e.get("how"), e.get("why")) for e in test_run.told(folder)], [json.loads(p.read_text()) for p in sorted(folder.glob("0*.json"))]

    def test_other_work_during_a_launch(self):
        why = "Other programs kept 1.0 cores busy during the launch."
        for platform in ("linux-x64", "windows-x64"):
            with self.subTest(platform):
                events, (record,) = self.crowded(platform, [.06, .01], launches=1)
                self.assertIn(("prepared", "ok", why + " It is left out."), events)
                self.assertEqual([("ended", "ok", None)], [e for e in events if e[0] == "ended"])
                self.assertEqual((.01, None, True), (record["state"]["during"]["busy"], record["broken"], record["passes"][0]["counts"]))
                self.assertIn(why + " It is left out.", record["notes"])

    def test_other_work_that_stays(self):
        events, records = self.crowded("windows-x64", [.06, .07, .08, 0], launches=2, code=1)
        self.assertEqual(["crowded", "ok"], [how for what, how, _ in events if what == "ended"])
        self.assertNotIn("crowded", records[0])
        self.assertEqual("Other programs kept 1.3 cores busy during the launch. So did the 2 launches before it.", records[0]["broken"])
        self.assertFalse(any(p["counts"] for p in records[0]["passes"]))
        self.assertIsNone(records[1]["broken"])

    def test_other_work_is_only_told(self):
        for platform, processor, share in (("mac-arm64", "cpu", .5), ("windows-x64", "gpu", .5), ("windows-x64", "cpu", .018), ("windows-x64", "cpu", None)):
            with self.subTest((platform, processor, share)):
                events, (record,) = self.crowded(platform, [share], launches=1, processor=processor)
                self.assertEqual((share, None), (record["state"].get("during", {}).get("busy"), record["broken"]))
                self.assertEqual(["ok"], [how for what, how, _ in events if what == "ended"])

    def test_the_time_of_a_program_is_its_own(self):
        """A program and the one that it starts work on one core each. None of that is other work."""
        child = "import time; t = time.process_time()\nwhile time.process_time() - t < 1: pass"
        code = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}]); exec({child!r})"
        place, looks = places.Here(), iter([(0, 0), (0, 4000)])
        with patch.object(places, "cpu_times", lambda: next(looks)), patch.object(places.os, "cpu_count", return_value=1):
            done = place.start([sys.executable, "-c", code], {}, None, 60)     # the machine says that its one core was busy all the time
        self.assertEqual(0, done.exit)
        self.assertAlmostEqual(2, (1 - done.busy) * (done.ended - done.started), delta=.5)

    def test_the_last_line_of_a_busy_machine(self):
        """When other programs took more than half of the processor beside a launch, the run ends with the command that measures again."""
        self.measured("linux-x64", launches=1, states=lambda now: dict(busy=0.8, others=True))
        line = self.said.rstrip().splitlines()[-1]
        self.assertIn("busy", line)
        self.assertRegex(line, r"python3 \S*run\.py .*--again|python3 \S*run\.py .*--file 4")
        self.measured("linux-x64", launches=1, states=lambda now: dict(busy=0.01, others=False))
        self.assertNotIn("busy", self.said.rstrip().splitlines()[-1])

    def real(self, source, *args, **env):
        """The program is a small one of this test: it says as its reply what it saw."""
        program = self.root / "saw.py"
        program.write_text("import json, os, sys, time\n" + source, encoding="utf-8")
        self.engine["programs"] = {self.platform: dict(program=str(program))}
        self.engine["run"] = [*env.pop("ahead", ()), sys.executable, "-B", "{program}"]
        self.engine["reads"] = dict(reply="stdout")
        self.book["tasks"]["chat"].update(answer=False, numbers=["start_to_end_ms"])
        self.said = io.StringIO()
        with patch.dict(os.environ, env), contextlib.redirect_stdout(self.said), contextlib.redirect_stderr(self.said):
            run.main(["--into", str(self.results), "--wait", "0", "--file", "4", "--processor", "cpu", "--launches", "1", "--replies", "1", *args])
        self.assertTrue(self.results.exists(), self.said.getvalue())
        return self.records()[0]

    def test_the_shell_stays_outside(self):
        """Variables that change an engine do not come in from the shell of the person who measures. One that is asked for does."""
        shell = dict(LLAMA_ARG_THREADS="3", GGML_OPENCL_FA_GMEM="1", OMP_NUM_THREADS="2", KMP_AFFINITY="none", LD_BIND_NOW="1", EXAMPLE_WORD="stays")
        record = self.real("print(json.dumps(sorted(k for k in os.environ if k in %r)))" % sorted([*shell, "EXAMPLE_WORD"]), **shell)
        self.assertEqual(["EXAMPLE_WORD"], json.loads(record["reply"]))

    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux lets a program be tied to cores this way")
    def test_words_that_tie(self):
        """Keep explicit CPU affinity and default to its thread count unless threads is set."""
        chosen = sorted(os.sched_getaffinity(0))[:3]
        self.engine["settings"]["threads"] = ["-t", "{value}"]
        self.book["machines"] = {"desk": dict(id="desk", before=[shutil.which("taskset"), "-c", ",".join(map(str, chosen))])}
        for asked, threads in (((), len(chosen)), (("--fact", "threads=2"), 2)):
            record = self.real("print(json.dumps([sorted(os.sched_getaffinity(0)), sys.argv]))", *asked)
            allowed, _ = json.loads(record["reply"])
            self.assertEqual((chosen, threads), (allowed, record["settings"]["threads"]))
            self.assertNotIn("cores", record["settings"])
        self.engine["defaults"] = [dict(set=dict(before=None))]         # an engine's rule can take the words of the machine away
        self.book["machines"] = {}
        self.assertEqual(len(places.cores()), self.real("print('word')")["settings"]["threads"])
        for words, tied in ((["numactl", "--cpunodebind=0"], True), (["numactl", "-N", "0"], True), (["numactl", "-C0-3"], True), (["/usr/bin/taskset", "f0"], True),
                            (["numactl", "--interleave=all"], False), (["nice", "-n", "5"], False), ([], False)):
            self.assertEqual(tied, places.ties(words), words)
        # Without a word of the system on its cores, the words before the program still say how many threads there are.
        self.engine["defaults"] = [dict(set=dict(before=[shutil.which("taskset"), "-c", ",".join(map(str, chosen))]))]
        with patch.object(places, "cores", return_value=None):
            self.assertEqual(len(chosen), self.real("print('word')")["settings"]["threads"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux lets a program be tied to cores this way")
    def test_a_file_named_like_a_tool(self):
        """Only the words before the program can tie it. A file behind it may be called anything."""
        self.engine["settings"]["cache"] = ["--cache", "{value}"]
        record = self.real("print(json.dumps(sorted(os.sched_getaffinity(0))))", "--fact", "cache=/models/taskset")
        self.assertEqual(places.cores(), json.loads(record["reply"]))
        self.assertEqual(places.listed(places.cores()), record["settings"]["cores"])

    def test_the_share_of_a_container(self):
        """A container or a service can get the time of a few cores only. The smallest of the limits on its group and on those above it counts."""
        two, one = "/sys/fs/cgroup", "/sys/fs/cgroup/cpu"
        for files, share in (({}, None), ({"/proc/self/cgroup": "0::/", two + "/cpu.max": "max 100000"}, None),
                             ({"/proc/self/cgroup": "0::/", two + "/cpu.max": "200000 100000"}, 2),
                             ({"/proc/self/cgroup": "0::/a.slice/b.service", two + "/a.slice/cpu.max": "350000 100000", two + "/a.slice/b.service/cpu.max": "max 100000"}, 3.5),
                             ({"/proc/self/cgroup": "0::/a/b", two + "/a/cpu.max": "50000 100000", two + "/a/b/cpu.max": "400000 100000"}, .5),
                             ({"/proc/self/cgroup": "4:memory:/m\n3:cpu,cpuacct:/a", one + "/a/cpu.cfs_quota_us": "200000", one + "/a/cpu.cfs_period_us": "100000",
                               one + "/cpu.cfs_quota_us": "-1", one + "/cpu.cfs_period_us": "100000"}, 2)):
            topology = {f"/sys/devices/system/cpu/cpu{n}/topology/{k}": str(v) for n in range(16) for k, v in (("physical_package_id", 0), ("core_id", n % 8))}
            seen = {**files, **topology}
            with patch.object(places, "text", side_effect=lambda path: seen.get(Path(path).as_posix(), "")), \
                    patch.object(os, "sched_getaffinity", return_value=set(range(16)), create=True):
                self.assertEqual(share, places.share(), files)
                self.assertEqual(8 if share is None else max(1, int(share)), len(places.cores()))
        with patch.object(places, "share", return_value=.5):
            self.measured("linux-x64", launches=1, code=2)
            self.assertIn("half" if "half" in self.said else "0.5", self.said)
            self.assertEqual([], self.measured("linux-x64", "--dry-run", launches=1))       # a look at the commands is no measurement
        self.measured("linux-x64", launches=1)
        folder = self.folder()
        for asked, code in ((["--plan", str(folder / "plan.json")], 2), (["--plan", str(folder / "plan.json"), "--plan-only"], 0), (["--again", str(folder)], 0)):
            with patch.object(places, "share", return_value=.5):
                self.measured("linux-x64", *asked, code=code)
        with patch.object(places, "share", return_value=2):
            self.measured("linux-x64", "--plan", str(folder / "plan.json"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux lets a program be tied to cores this way")
    def test_a_tool_beside_the_program(self):
        """How many words stand before the program is known, wherever their tool lies."""
        tool = self.root / "numactl"
        tool.write_text(f"#!{sys.executable}\nimport os, sys\nos.execv(sys.argv[2], sys.argv[2:])\n", encoding="utf-8")
        tool.chmod(0o755)
        self.engine["defaults"] = [dict(set=dict(before=[str(tool), "--physcpubind=0"]))]
        self.assertNotIn("cores", self.real("print('word')")["settings"])
        self.engine["defaults"] = []
        self.assertNotIn("cores", self.real("print('word')", ahead=[str(tool), "--physcpubind=0"])["settings"])

    def test_a_small_share_of_a_large_computer(self):
        """Scale the CPU load threshold to the cores available to the process and report even small percentages."""
        with patch.object(places, "cores", return_value=[0]), patch.object(os, "cpu_count", return_value=256):
            self.measured("linux-x64", launches=1, states=lambda now: dict(others=False, busy=.001 if now < 20 else 0))
        self.assertIn("Other work uses 0.1% of the processor.", self.said)
        with patch.object(places, "cores", return_value=[0, 1, 2]), patch.object(os, "cpu_count", return_value=4):
            self.assertEqual(.075, places.most_beside(SimpleNamespace(platform="linux-x64")))
        for platform, threads, most in (("linux-x64", 64, .005), ("windows-x64", 16, .019), ("mac-arm64", 16, .1)):      # three tenths of one core, but on a Mac
            with patch.object(places, "cores", return_value=list(range(threads))), patch.object(os, "cpu_count", return_value=threads):
                self.assertEqual(most, places.most_beside(SimpleNamespace(platform=platform)))
                self.assertEqual(.1, places.most_beside(SimpleNamespace(platform=platform, processor="gpu")))

    def test_a_clock_that_was_back_in_between(self):
        """What a launch on another processor saw counts as well: a clock that was free and fell anew is waited for anew."""
        waited, spent = {}, []
        for processor, rate in (("gpu", .8), ("gpu", .8), ("cpu", 1), ("gpu", .8)):
            begin = self.clock.now
            place = SimpleNamespace(platform="android-arm64", processor=processor, state=lambda: dict(clock_limit=rate))
            places.ready(place, 5, waited, clock=self.clock)
            spent.append(round(self.clock.now - begin))
        self.assertEqual([300, 0, 0, 300], spent)

    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux tells the cores this way")
    def test_a_share_of_a_computer(self):
        """A container with a part of the processor's time gets no more threads than it can run at once."""
        whole, told = places.cores(), places.text
        for quota, wanted in (("200000 100000", whole[:2]), ("50000 100000", whole[:1]), ("max 100000", whole), ("", whole)):
            with patch.object(places, "text", side_effect=lambda path: quota if str(path) == "/sys/fs/cgroup/cpu.max" else told(path)):
                self.assertEqual(wanted, places.cores(), quota)

    @unittest.skipUnless(os.name == "nt", "only Windows starts a package's Python through another program")
    def test_the_program_that_does_the_work(self):
        """The python.exe of a package's folder starts the real one and waits. The memory is that of the one that holds the model."""
        home = self.root / "package"
        venv.create(home)
        place = places.Here()
        done = place.start([str(home / "Scripts" / "python.exe"), "-c",
                            "import sys, time; b = bytearray(200 * 2**20); b[::4096] = b'x' * len(b[::4096]); time.sleep(1.5); print(sys.prefix, sys.executable)"],
                           {}, str(self.root), 60)
        self.assertEqual(0, done.exit, done.err)
        self.assertGreater(done.peak_mb, 200)
        self.assertEqual(2, done.out.decode().count(str(home)), done.out)

    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux lets a program be tied to cores this way")
    def test_one_thread_of_each_core(self):
        """On Linux a program for the CPU gets one hardware thread of each core of one processor. The record says which."""
        allowed = os.sched_getaffinity(0)
        record = self.real("print(json.dumps(sorted(os.sched_getaffinity(0))))")
        got = json.loads(record["reply"])
        self.assertTrue(set(got) <= allowed)
        cores = {(self.word(c, "physical_package_id"), self.word(c, "core_id")) for c in got}
        self.assertEqual(len(got), len(cores), "two threads of one core")
        self.assertEqual(1, len({package for package, _ in cores}), "more than one processor")
        self.assertEqual(got, sorted(self.numbers(record["settings"]["cores"])))

    def word(self, cpu, name):
        return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/{name}").read_text().strip()

    def numbers(self, text):
        """0-3,8 as the system writes such a list."""
        for part in text.split(","):
            low, _, high = part.partition("-")
            yield from range(int(low), int(high or low) + 1)

    def test_topology(self):
        with patch.object(places.os, "sched_getaffinity", return_value={2, 3, 4, 5, 6, 9}, create=True), \
                patch.object(places, "text", side_effect=map(str, [0, 0, 1, 1, 1, 2, 1, 3, 1, 3, 1, 5, ""])):
            self.assertEqual([3, 4, 5, 9], places.cores())
        self.assertEqual(["3-5,9", "0", "0-1", "0,2,4"], list(map(places.listed, ([3, 4, 5, 9], [0], [0, 1], [0, 2, 4]))))
        with patch.object(places, "text", return_value=""):
            self.assertIsNone(places.cores())

    def test_power_failure(self):
        with patch.object(places, "high_power", return_value="Power throttling could not be disabled."):
            rec = self.real("print('word')")
        self.assertIn("Power throttling could not be disabled.", rec["notes"])

    @unittest.skipUnless(os.name == "nt", "Windows power throttling")
    def test_windows(self):
        import ctypes as c
        with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                self.assertIsNone(places.high_power(child))
                state = (c.c_uint32 * 3)(1)
                self.assertTrue(c.windll.kernel32.GetProcessInformation(c.c_void_p(int(child._handle)), 4, state, c.sizeof(state)))
                self.assertEqual((1, 0), (state[1] & 1, state[2] & 1))
            finally:
                child.communicate(b"ok\n")

    def test_package(self):
        folder = self.root / "package"
        venv.EnvBuilder(symlinks=os.name != "nt", with_pip=False).create(folder)
        python = releases.program(dict(python="package", program="python"), folder)
        site = Path(subprocess.check_output([python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip())
        (site / "local_word.py").write_text("word='here'")
        (self.root / "local_word.py").write_text("word='outside'")
        with patch.dict(os.environ, PYTHONPATH=str(self.root), PYTHONHOME="outside"), contextlib.redirect_stderr(io.StringIO()):
            done = places.Here().start([str(python), "-c", "import local_word; print(local_word.word)"], {}, folder, 5)
        self.assertEqual(b"here", done.out.strip(), done.err)

    def test_named_environment(self):
        self.engine["programs"][self.platform]["environment"] = {"OMP_NUM_THREADS": "7"}
        with patch.dict(os.environ, OMP_NUM_THREADS="6", GOMP_CPU_AFFINITY="1", DYLD_TEST="2", PYTHONWARNINGS="ignore"):
            self.call("--file", "4", "--processor", "cpu", "--launches", "2", "--rest", "0")
        for key in ("GOMP_CPU_AFFINITY", "DYLD_TEST", "PYTHONWARNINGS"):
            self.assertEqual(1, self.err.count(key))
        done = places.Here().start([sys.executable, "-c", "import os; print(os.environ['OMP_NUM_THREADS'])"],
                                   dict(OMP_NUM_THREADS="7"), None, 2)
        self.assertEqual(b"7", done.out.strip())

    def test_short_launch(self):
        record = self.real("print('word')")
        self.assertNotIn("memory_steady_mb", record["passes"][0]["values"])
        done = test_run.output()._replace(samples=[(2, 11), (3, 10)])
        with patch.object(places.Here, "start", return_value=done):
            self.call("--file", "4", "--processor", "cpu", "--launches", "1")
        self.assertNotIn("memory_steady_mb", self.records()[0]["passes"][0]["values"])

    def test_window(self):
        done = test_run.output()._replace(samples=[(i / 2, 80 if i in (4, 5, 6, 8) else 300) for i in range(2, 14)])
        with patch.object(places.Here, "start", return_value=done):
            self.call("--file", "4", "--processor", "cpu", "--launches", "1")
        self.assertEqual(80, self.records()[0]["passes"][0]["values"]["memory_steady_mb"]["v"])

    def test_estimated_times(self):
        done = test_run.output()._replace(samples=[(i / 2, 80) for i in range(3, 9)], windows=[])
        numbers = dict(ttft_ms={"v": 500}, decode_tps={"v": 2})
        places.outside(done, numbers, 5, {}, "in a single object")
        self.assertEqual(80, numbers["memory_steady_mb"])

    def test_steady_memory(self):
        """Beside the peak a record has the median memory between the end of loading and the last token, as the older tools have it."""
        record = self.real("""
big = bytearray(300 << 20); big[::4096] = b"x" * len(big[::4096])
if sys.platform == "darwin": time.sleep(.6)
del big
held = bytearray(80 << 20); held[::4096] = b"x" * len(held[::4096])
for n in range(30):
    print("word", n, flush=True); time.sleep(0.1)
""")
        values = {name: v["v"] for p in record["passes"] for name, v in p["values"].items()}
        self.assertGreater(values["memory_mb"], 300)
        self.assertGreater(values["memory_steady_mb"], 80)
        self.assertLess(values["memory_steady_mb"], 200)


if __name__ == "__main__":
    unittest.main()

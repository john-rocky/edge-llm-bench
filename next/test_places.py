"""A set keeps each launch under new names."""
import os
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import places


class Process(unittest.TestCase):
    def test_windows_counters(self):
        def read(handle, info, size):
            info[-8], info[-7] = 90 * places.MIB, 60 * places.MIB
            return 1
        child = SimpleNamespace(_handle=0x100000005)
        with patch.object(places, "os", SimpleNamespace(name="nt")), patch.object(places.c, "windll", create=True) as win:
            win.psapi.GetProcessMemoryInfo.side_effect = read
            self.assertEqual((90, 60), places.resident(child))
            power = win.kernel32.SetProcessInformation
            power.return_value = 0
            self.assertIn("power throttling", places.high_power(child))
            handle, kind, fields, size = power.call_args.args
            self.assertEqual((child._handle, 4, [1, 1, 0], 12), (handle.value, kind, list(fields), size))
            power.side_effect = OSError()
            self.assertIn("power throttling", places.high_power(child))

    def test_apple_footprint(self):
        def read(pid, version, info):
            info[8], info[9] = 100 * places.MIB, 80 * places.MIB
            return 0
        with patch.object(places, "os", SimpleNamespace(name="posix")), patch.object(places.sys, "platform", "darwin"), \
                patch.object(places.c, "CDLL") as lib:
            lib.return_value.proc_pid_rusage.side_effect = read
            self.assertEqual((80, 80), places.resident(Mock(pid=123, args=["python"])))
            self.assertEqual((100, 100), places.resident(Mock(pid=123, args=["/bin/llama_main"])))


class Records(unittest.TestCase):
    def test_taken_output(self):
        for suffix in (".out.txt", ".err.txt", ".tmp", ".json"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as root:
                path = Path(root) / "0001.json"
                taken = path.with_suffix(suffix)
                taken.write_bytes(b"mine")
                with self.assertRaisesRegex(ValueError, "0001.*Move"):
                    places.save_record(path, dict(reply=""), SimpleNamespace(out=b"text", err=b""), None)
                self.assertEqual(taken.read_bytes(), b"mine")


    def test_the_memory_of_a_card(self):
        for told, wanted in (("311\n", 311), ("5\n9000\n", 9000), ("", 0), ("NVIDIA-SMI has failed\n", 0), ("[N/A]\n", 0)):
            with self.subTest(told=told), patch.object(places, "ask", return_value=told):
                self.assertEqual(wanted, places.card_memory())

    def test_the_share_of_a_card(self):
        """A card has several engines that work side by side: the one that others used most says how long the card was in use."""
        name = "pid_{}_luid_0x00000000_0x0000D1F3_phys_0_eng_{}_engtype_3D".format
        first = 0, {name(1, 0): 5, name(2, 0): 7, name(1, 3): 1}
        last = 10, {name(1, 0): 7, name(2, 0): 8, name(1, 3): 3.5, name(3, 3): .1}
        self.assertEqual(30, places.gpu_share(first, last))
        self.assertEqual(100, places.gpu_share((0, {name(1, 0): 0}), (1, {name(1, 0): 1.01})))      # two clocks read one behind the other
        self.assertEqual([0, None, None], [places.gpu_share(*pair) for pair in ((first, (10, first[1])), (first, (10, {})), ((0, {}), last))])

    @unittest.skipUnless(os.name == "nt", "the counters of Windows")
    def test_who_uses_a_card(self):
        """GPU time is cumulative for each live process. Excluding exited processes keeps the completed benchmark out of the follow-up sample."""
        done = places.Here().start([sys.executable, "-c", "print(1)"], {}, None, 60)
        first, last = places.gpu_users(), places.gpu_users()
        self.assertEqual(bool(first[1]), done.gpu_others is not None)
        self.assertTrue(all(places.running(int(name.split("_")[1])) for name in list(last[1])[:50]))
        self.assertLess(last[0] - first[0], 5)
        for name, seconds in last[1].items():
            self.assertRegex(name, r"^pid_\d+_")
            self.assertGreaterEqual(seconds, first[1].get(name, 0))
        if first[1]: self.assertGreaterEqual(places.gpu_share(first, last), 0)

class Clocks(unittest.TestCase):
    """What Linux says of the clock of the processors that a launch on the CPU uses."""
    INFO = "processor\t: 0\nmodel name\t: One\ncpu MHz\t\t: 1200.114\nflags\t\t: a aperfmperf b\n\nprocessor\t: 1\nmodel name\t: One\ncpu MHz\t\t: 2769.5\nflags\t\t: a aperfmperf b"

    def look(self, info, *ticks):
        stat = "\n".join(["cpu  9 9 9 9 9 9 9 9 0 0", *(f"cpu{n} {worked} 0 0 {idle} 0 0 0 0 0 0" for n, (worked, idle) in enumerate(ticks)), "intr 5"])
        return patch.object(places, "text", side_effect=lambda path: info if path == "/proc/cpuinfo" else stat)

    def test_each(self):
        with self.look(self.INFO, (50, 50), (90, 10)):
            self.assertEqual({0: (1200.114, 50, 100), 1: (2769.5, 90, 100)}, places.each_cpu())
        for info in ("", self.INFO.replace("cpu MHz", "BogoMIPS"), self.INFO.replace("aperfmperf ", "")):        # ARM does not say it, nor does a system without /proc
            with self.look(info, (50, 50), (90, 10)): self.assertEqual({}, places.each_cpu())

    def test_only_processors_that_worked(self):
        last = {n: (1000, 0, 0) for n in range(4)}
        now = {0: (1200, 100, 100), 1: (2400, 90, 100), 2: (800, 89, 100), 3: (3000, 100, 100)}
        self.assertEqual(1800, places.clock_at_work(last, now, [0, 1, 2]))
        for cpus in ([], [2], [9], [0, 2, 9]): self.assertIsNone(places.clock_at_work(last, now, cpus))        # one thread alone runs faster than all together can
        self.assertIsNone(places.clock_at_work(now, now, [0]))

    def test_no_processor_to_watch(self):
        """Where the program chose no processors itself (a Mac, Windows, a phone, the GPU) nothing is read and nothing is said."""
        with patch.object(places, "each_cpu") as look, places.clocks(()) as readings: pass
        look.assert_not_called()
        self.assertEqual([], readings)

    def test_each_look_speaks_of_its_own_second(self):
        """A core that began to work late counts from then on, and no thread is left."""
        looks = iter([(1000, 0, 100), (1100, 0, 200), (1200, 100, 300), (1300, 200, 400)])
        threads = places.threading.active_count()
        with patch.object(places, "each_cpu", side_effect=lambda: {0: look} if (look := next(looks, None)) else {}), places.clocks([0]) as readings:
            places.time.sleep(3.6)
        self.assertEqual(([1200, 1300], threads), (readings, places.threading.active_count()))

    def test_what_a_start_hands_on(self):
        """The chosen processors are watched on the CPU alone, and a launch over its time says nothing of its clock."""
        asked = []
        def watch(cpus):
            asked.append(list(cpus))
            return places.nullcontext([1200, 2600, 2600])
        with patch.object(places, "clocks", watch), patch.object(places, "cores", return_value=[0, 2]), patch.object(places, "listed", return_value=None):
            for processor, code, limit, wanted in (("cpu", "pass", 60, (1200, 2600, 2600)), ("gpu", "pass", 60, (1200, 2600, 2600)), ("cpu", "import time; time.sleep(60)", 1, ())):
                here = places.Here(); here.processor, here.platform, here.ahead = processor, "linux-x64", 0
                self.assertEqual(wanted, here.start([sys.executable, "-c", code], {}, None, limit).clock_mhz)
        self.assertEqual([[0, 2], [], [0, 2]], asked)

    def test_range(self):
        self.assertEqual(dict(low=1200, middle=1200, high=2769, steady=.622), places.clock_range([1200.114, 2769.2, 1200.115] * 4))
        self.assertEqual(.992, places.clock_range([2600] * 59 + [1300])["steady"])
        self.assertIsNone(places.clock_range([4680] * 8 + [800]))      # the last second of a short launch
        self.assertEqual(.917, places.clock_range([4680] * 9 + [800])["steady"])
        self.assertIsNone(places.clock_range(()))


if __name__ == "__main__":
    unittest.main()

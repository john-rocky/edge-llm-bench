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

if __name__ == "__main__":
    unittest.main()

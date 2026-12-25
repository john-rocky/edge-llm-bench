#!/usr/bin/env python3
"""What the records say of other programs beside a launch on a Mac: made-up ticks, lists and GPU totals, no Mac needed."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mac_host_busy
from mac_host_busy import annotate_records, beside_runs, between, busy_others, gpu_between, gpu_moment, gpu_use, main, moment
import program_names


class SnapshotTests(unittest.TestCase):
    def test_threshold_and_excluded_process_trees(self):
        ps = """\
 90.0  103  102 /bin/engine-worker
  0.1  102  101 /bin/yardstick
 50.0  101    1 /bin/runner
 35.0  104    1 /bin/excluded
 95.0  105  104 /bin/child
 99.0  106    1 /bin/python3
 80.0  107  106 /bin/ps
 19.9  108    1 /bin/below
 20.0  109    1 /bin/edge
120.4  110    1 /Applications/Other App
"""
        with patch("mac_host_busy.os.getpid", return_value=106), \
             patch("mac_host_busy.subprocess.run", return_value=subprocess.CompletedProcess([], 0, ps)):
            self.assertEqual(busy_others([101, 104]), ["another app:120%", "another app:20%"])

    def test_the_system_and_the_engines_keep_their_names(self):
        ps = "90.0 1 0 /usr/libexec/mds_stores\n60.0 2 0 /x/llama-server\n50.0 3 0 (backupd)\n40.0 4 0 /x/Example App\n"
        with tempfile.TemporaryDirectory() as folder, \
             patch("mac_host_busy.os.getpid", return_value=99), \
             patch("mac_host_busy.subprocess.run", return_value=subprocess.CompletedProcess([], 0, ps)):
            log = Path(folder) / program_names.LOCAL_LOG
            self.assertEqual(busy_others(log=log), ["mds_stores:90%", "llama-server:60%", "(backupd):50%", "another app:40%"])
            self.assertIn("Example App (40.0)", log.read_text())
        for name in ("bash", "(grep)", "NVDisplay.Container", "WindowServer", "kernel_task", "mdworker_shared", "com.apple.Example", "MsMpEng", "TiWorker", "kworker/0:1"):
            self.assertTrue(program_names.known(name), name)
        for name in ("Python", "node", "git", "Example App", "msedge", "Safari"):
            self.assertFalse(program_names.known(name), name)

    def test_a_log_that_cannot_be_written_stops_nothing(self):
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(program_names.hide([("Example App", 30.0)], Path("/no/such/folder/log")), [("another app", 30.0)])
        self.assertIn("not written", said.getvalue())

    def test_the_busiest_programs_of_a_round(self):
        out = program_names.ps_lines(" %CPU   PID COMM\n 90.0    12 /Applications/Example App\n  5.0     1 /sbin/launchd\n")
        self.assertEqual(out, " %CPU   PID COMM\n 90.0     12 another app\n  5.0      1 launchd\n")

    def test_the_lists_of_a_windows_run(self):
        text = ('{\r\n  "before": {"cpuBusyPercent": 3.1, "topProcesses": ["ExampleSync 0.5", "Memory Compression 0.2",\r\n'
                '    "Some Tool 0.1"]},\r\n  "after": {"topProcesses": "ExampleSync 1.25"}, "none": {"topProcesses": []}\r\n}')
        with tempfile.TemporaryDirectory() as folder:
            path, log = Path(folder) / "row_run1.json", Path(folder) / "exact.txt"
            path.write_bytes(text.encode())
            self.assertEqual(program_names.clean_windows_logs(folder, log), 1)
            self.assertEqual(path.read_bytes().decode(), text.replace('"ExampleSync 0.5"', '"another app 0.5"')
                             .replace('"Some Tool 0.1"', '"another app 0.1"').replace('"ExampleSync 1.25"', '"another app 1.25"'))
            self.assertIn("Some Tool (0.1)", log.read_text())
            self.assertEqual(program_names.clean_windows_logs(folder, log), 0)

    def test_idle_reading_is_empty_list(self):
        with patch("mac_host_busy.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "19.9 1 0 idle\n")):
            self.assertEqual(busy_others(), [])

    def test_failed_read_has_no_json_output(self):
        for failure in (OSError("ps unavailable"), subprocess.CalledProcessError(1, "ps"),
                        subprocess.TimeoutExpired("ps", 10), None):
            with self.subTest(failure=failure), \
                 patch("mac_host_busy.subprocess.run", side_effect=failure,
                       return_value=subprocess.CompletedProcess([], 0, "")), \
                 patch.object(sys, "argv", ["mac_host_busy.py", "snapshot", "123"]), \
                 contextlib.redirect_stdout(io.StringIO()) as stdout, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(), 1)
                self.assertEqual(stdout.getvalue(), "")


# pid, parent, processor time, program: this process (106), a runner (101), its engine (102), two others
PS = """\
  106     1   0:01.00 /bin/python3
  101     1   0:01.00 /bin/runner
  102   101   1:00.00 /bin/engine
  200     1   9:00.00 /Applications/Private Name.app/Contents/MacOS/Private Name
  300     1   0:01.00 /bin/shortlived
"""


def ioreg(*clients):
    """What `ioreg -r -c AGXDeviceUserClient` prints, for (client, pid, program, GPU nanoseconds)."""
    return "".join(f"""+-o AGXDeviceUserClient  <class AGXDeviceUserClient, id 0x{client:x}, !registered>
    {{
      "IOUserClientCreator" = "pid {pid}, {name}"
      "AppUsage" = ({{"API"="Metal","accumulatedGPUTime"={spent}}})
    }}
""" for client, pid, name, spent in clients)


class FakeMac:
    """The three things that mac_host_busy asks of cloud_week/quiet_mac.Mac, each call the next of the values given."""
    def __init__(self, ticks=(), gpu=(), use="37"):
        self.stack, self.gpu, self.use = list(ticks), list(gpu), use

    def ticks(self):
        if not self.stack:
            raise OSError("macOS does not say")
        return self.stack.pop(0)

    def say(self, *command):
        if command[0] == "ps":
            return PS
        return f'"PerformanceStatistics" = {{"Device Utilization %"={self.use},"Tiler Utilization %"=1}}' if "IOAccelerator" in command else self.gpu.pop(0)


class WholeMachineTests(unittest.TestCase):
    """Programs that live for a moment keep the processors busy, and the list of programs has none of them: the kernel's own count has."""
    def window(self, ticks, seconds=2.0, own=(None, None)):
        with patch("mac_host_busy._mac", lambda mac=FakeMac(ticks): mac), patch("mac_host_busy.time.monotonic", side_effect=[100.0, 100.0 + seconds]), \
             patch("mac_host_busy.os.getloadavg", return_value=(12.345, 6.0, 3.0), create=True):
            return between(moment(own[0]), moment(own[1]))

    def test_programs_that_no_list_shows_are_counted(self):
        before, after = (1000, 500, 90000, 10), (1000 + 1700, 500 + 690, 90000 + 800, 10 + 10)      # two seconds of 16 cores
        load = self.window((before, after), own=(3.0, 3.0 + 9.0))
        self.assertEqual((load["seconds"], load["busyCores"], load["engineCores"], load["othersCores"]), (2.0, 12.0, 4.5, 7.5))
        self.assertEqual(load["ticks"], {"user": 1700, "system": 690, "idle": 800, "nice": 10})
        self.assertEqual(load["loadAverage"], [12.35, 6.0, 3.0])                                   # beside it, to hold the number against
        # before a launch no engine runs, so everything is somebody else's
        self.assertEqual({k: v for k, v in self.window((before, after)).items() if "Cores" in k}, {"busyCores": 12.0})

    def test_a_counter_that_starts_again_and_an_engine_above_the_whole(self):
        top = 2 ** 32
        load = self.window(((top - 100, 0, top - 1, 0), (100, 0, 2999, 0)), own=(0.0, 1.0))
        self.assertEqual((load["ticks"]["user"], load["ticks"]["idle"], load["busyCores"], load["othersCores"]), (200, 3000, 1.0, 0.5))
        self.assertEqual(self.window(((0, 0, 0, 0), (100, 0, 100, 0)), own=(0.0, 4.0))["othersCores"], 0)      # two clocks never make it negative

    def test_a_system_that_does_not_say_gives_no_number(self):
        self.assertIsNone(self.window(()))
        self.assertIsNone(self.window(((0, 0, 0, 0), (1, 1, 1, 1)), seconds=0))
        with patch("mac_host_busy._mac", side_effect=AttributeError("no such library here")):
            self.assertEqual((mac_host_busy.before_launch(), gpu_use(), gpu_moment()[1]), ({}, None, {}))


class GpuTests(unittest.TestCase):
    def window(self, first, last, seconds=10.0, own=(101,)):
        mac = FakeMac(gpu=[ioreg(*first), ioreg(*last)])
        with patch("mac_host_busy._mac", lambda: mac), patch("mac_host_busy.os.getpid", return_value=106), \
             patch("mac_host_busy.time.monotonic", side_effect=[100.0, 100.0 + seconds]):
            return gpu_between(gpu_moment(own), gpu_moment(own))

    def test_the_time_of_others_without_the_engine_and_without_a_name(self):
        s = 10 ** 9
        first = (1, 102, "engine", 5 * s), (2, 200, "Private Name", 700 * s), (3, 200, "Private Name", 0)
        found = self.window(first, ((1, 102, "engine", 14 * s), (2, 200, "Private Name", 702 * s), (3, 200, "Private Name", s // 2)))
        self.assertEqual(found, {"seconds": 10.0, "othersGpuSeconds": 2.5, "othersGpuPercent": 25.0, "clients": 2, "gone": 0})
        # one that came in between counts from its start, and one that has gone takes nothing off
        found = self.window(first, ((1, 102, "engine", 14 * s), (4, 300, "shortlived", s)))
        self.assertEqual(found, {"seconds": 10.0, "othersGpuSeconds": 1.0, "othersGpuPercent": 10.0, "clients": 1, "gone": 2})
        self.assertEqual(self.window(first, first)["othersGpuSeconds"], 0)
        self.assertIsNone(self.window((), first))
        self.assertIsNone(self.window(first, ()))

    def test_the_use_just_before_the_start(self):
        with patch("mac_host_busy._mac", lambda: FakeMac()):
            self.assertEqual(mac_host_busy.gpu_before_launch(), {"beforeLaunch": {"deviceUtilizationPercent": 37}})

    def test_from_the_look_to_the_record(self):
        """What bench_matrix_mac.sh does: a snapshot, a launch that writes its records, a merge."""
        s = 10 ** 9
        mac = FakeMac(ticks=[(0, 0, 0, 0), (120, 30, 1450, 0)], gpu=[ioreg((1, 102, "engine", s), (2, 200, "Private Name", 7 * s)),
                                                                   ioreg((1, 102, "engine", 9 * s), (2, 200, "Private Name", 8 * s))])
        with tempfile.TemporaryDirectory() as directory, patch("mac_host_busy._mac", lambda: mac), patch("mac_host_busy.time.sleep"), \
             patch("mac_host_busy.os.getloadavg", return_value=(1.0, 1.0, 1.0), create=True), \
             patch("mac_host_busy.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "50.0 200 1 /Applications/Private Name\n")), \
             patch("mac_host_busy.time.monotonic", side_effect=[10.0, 11.0, 12.0, 32.0]):
            output = Path(directory) / "cell.jsonl"
            with patch.object(sys, "argv", ["mac_host_busy.py", "snapshot", "101"]), contextlib.redirect_stdout(io.StringIO()) as look:
                self.assertEqual(main(), 0)
            own = {"pass": {"seconds": 5.0, "othersCores": 0.4}}
            output.write_text('{"id": 0}\n' + json.dumps({"id": 1, "conditions": {"hostLoad": own}}) + '\n{"id": 2}\n', encoding="utf-8")
            with patch.object(sys, "argv", ["mac_host_busy.py", "merge", str(output), look.getvalue(), "--offset", "10", "--exclude", "101"]):
                self.assertEqual(main(), 0)
            old, first, second = (json.loads(line) for line in output.read_text(encoding="utf-8").splitlines())
        self.assertEqual(old, {"id": 0})
        before = {"seconds": 1.0, "busyCores": 1.5, "ticks": {"user": 120, "system": 30, "idle": 1450, "nice": 0}, "loadAverage": [1.0, 1.0, 1.0]}
        gpu = {"beforeLaunch": {"deviceUtilizationPercent": 37}, "launch": {"seconds": 20.0, "othersGpuSeconds": 1.0, "othersGpuPercent": 5.0, "clients": 1, "gone": 0}}
        self.assertEqual(second["conditions"], {"busyOthers": ["another app:50%"], "hostLoad": {"beforeLaunch": before}, "hostGpu": gpu})
        self.assertEqual(first["conditions"], {"busyOthers": ["another app:50%"], "hostLoad": {"beforeLaunch": before, **own}, "hostGpu": gpu})
        self.assertNotIn("Private", json.dumps([first["conditions"][k] for k in ("hostLoad", "hostGpu")]))


@unittest.skipUnless(hasattr(os, "wait4"), "the runner starts its programs as macOS and Linux do")
class ExecuTorchLaunchTests(unittest.TestCase):
    def test_the_launch_says_what_ran_beside_it(self):
        import executorch_mac
        s, ends = 10 ** 9, iter([(0, 0, 0, 0), (100, 0, 1500, 0), (100, 0, 1500, 0), (100 + 10 ** 6, 0, 1500, 0)])
        mac = FakeMac(ticks=ends, gpu=[ioreg((2, 200, "Private Name", 7 * s)), ioreg((2, 200, "Private Name", 8 * s))])
        with tempfile.TemporaryDirectory() as directory, patch("mac_host_busy._mac", lambda: mac), patch("mac_host_busy.time.sleep"):
            code, _, _, timed_out, host = executorch_mac.launch([sys.executable, "-c", "sum(range(10 ** 6))"], Path(directory, "out"), Path(directory, "err"), 60)
        self.assertEqual((code, timed_out), (0, False))
        self.assertEqual(sorted(host["hostLoad"]), ["beforeLaunch", "launch"])
        launch = host["hostLoad"]["launch"]
        self.assertTrue(0 < launch["engineCores"] < launch["othersCores"] < launch["busyCores"], launch)
        self.assertEqual((host["hostGpu"]["launch"]["othersGpuSeconds"], host["hostGpu"]["beforeLaunch"]), (1.0, {"deviceUtilizationPercent": 37}))


class AnnotationTests(unittest.TestCase):
    def test_only_new_lines_updated_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            previous = b'{ "conditions": {"busyOthers": ["old:21%"]}, "id": 1 }\n'
            new = [{"id": 2, "conditions": {"warm": False}, "metrics": {"rate": 42.5}},
                   {"id": 3, "outputSample": "日本語"}]
            before = previous + b"".join((json.dumps(r) + "\n").encode() for r in new)
            output.write_bytes(before)
            output.chmod(0o640)
            real_replace = os.replace

            def check_replace(src, dst):
                self.assertEqual(Path(src).parent, output.parent)
                self.assertEqual(Path(dst), output)
                self.assertEqual(output.read_bytes(), before)
                real_replace(src, dst)

            with patch("bench_common._os.replace", side_effect=check_replace) as replace:
                annotate_records(output, ["other:20%"], len(previous))
                replace.assert_called_once()
            self.assertTrue(output.read_bytes().startswith(previous))
            expected = [dict(r, conditions={**r.get("conditions", {}), "busyOthers": ["other:20%"]}) for r in new]
            self.assertEqual([json.loads(line) for line in output.read_bytes().splitlines()[1:]], expected)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o640)
            self.assertEqual(list(output.parent.iterdir()), [output])

    def test_empty_reading_is_stamped(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            output.write_text('{"id": 1}\n', encoding="utf-8")
            annotate_records(output, [])
            self.assertEqual(json.loads(output.read_text()), {"id": 1, "conditions": {"busyOthers": []}})

    def test_what_the_readings_of_a_comparison_say(self):
        """The readings of a comparison of 2026-12-23, shortened. Two services of macOS were there all along, and only the log had it."""
        def records(task, *looks):
            return [{"runtime": "r", "model": {"id": "m"}, "task": task, "conditions": {"busyOthers": list(others)}} for others in looks]

        head = "Other programs beside the measurements (one look just before each start; only what took 20 % of a core or more):"
        steady = ["PerfPowerServices:150%", "fseventsd:100%"]
        runs = [*records("a", *[[*steady, "renderer:83%", "renderer:32%"]] * 4),  # one look, written into each of its records
                *records("b", steady), *records("c", ["PerfPowerServices:170%", "fseventsd:104%", "renderer:54%"]),
                *records("d", [*steady, "tar:100%"], steady, [*steady, "a name: with, marks:21%"])]  # one look a run
        self.assertEqual(beside_runs(runs), [
            head, "  during the whole comparison: about 2.5 cores, taken by PerfPowerServices (1.5), fseventsd (1.0)",
            "  beside some of them: renderer (up to 1.1 cores, 2 of 4), tar (up to 1.0 cores, 1 of 4), a name: with, marks (up to 0.2 cores, 1 of 4)"])
        # one of seven measurements without it is still the whole comparison, and two measurements are too few to say so
        most = [r for i in range(7) for r in records(str(i), steady[:1] if i else [])]
        self.assertEqual(beside_runs(most), [head, "  during the whole comparison: about 1.5 cores, taken by PerfPowerServices (1.5)"])
        self.assertEqual(beside_runs(most[1:3]), [head, "  beside some of them: PerfPowerServices (up to 1.5 cores, 2 of 2)"])
        for quiet in ([], records("a", [], []), [{"runtime": "r"}], records("a", ["not a reading"])):
            self.assertEqual(beside_runs(quiet), [])

    def test_no_records_is_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            with patch("bench_common._os.replace") as replace:
                annotate_records(output, [])
                self.assertFalse(output.exists())
                output.write_bytes(b'{}\n')
                annotate_records(output, [], 3)
                self.assertEqual(output.read_bytes(), b'{}\n')
                replace.assert_not_called()

    def test_partial_last_line_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            partial = '{"note": "é'.encode("utf-8")[:-1]
            output.write_bytes(b'{}\n' + partial)
            annotate_records(output, [])
            first, tail = output.read_bytes().split(b"\n", 1)
            self.assertEqual(json.loads(first), {"conditions": {"busyOthers": []}})
            self.assertEqual(tail, partial)

    def test_failed_annotation_keeps_original_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            before = b'{}\n{invalid}\n'
            output.write_bytes(before)
            with self.assertRaises(ValueError):
                annotate_records(output, [])
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(list(output.parent.iterdir()), [output])
            before = b'{}\n'
            output.write_bytes(before)
            with patch("bench_common._os.replace", side_effect=OSError("rename failed")):
                with self.assertRaises(OSError):
                    annotate_records(output, [])
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(list(output.parent.iterdir()), [output])


if __name__ == "__main__":
    unittest.main()

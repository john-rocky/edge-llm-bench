#!/usr/bin/env python3
"""What an engine's resident memory was made of on a phone, and when it was highest (run_cell.memory_parts)."""
import glob
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_cell  # noqa: E402

# three stored launches from before the parts and the time of a read were printed
FOLDER = HERE.parent.parent / "results/raw/2026-12-23-dashboard-v1-s26-a-android/app-path-android"
S26 = "litert-lm-gpu_litert-community_Qwen3-0.6B_long-context-1024-gen256__ctx2048_*_run1.log"
# VmHWM and VmRSS of the second one in MiB, every 0.5 s from 1 s after the start; the parts and the times are made up to fit
HILL = [(608, 608), (615, 555)] + [(615, 529)] * 5 + [(615, 524)] * 6 + [(615, 223)]
START = 1798030300.0


def launch(reads=HILL, file=300, parts=True, times=True, lost=(), start=START, output=""):
    """The sampler's lines of a launch with these reads: file = the MiB of RssFile, RssShmem is 1 and RssAnon the rest."""
    lines = [f"BUSY {start:.6f} 1 1 1 1 1 0 - 0 0 0:4"] if times else []
    for n, (mark, now) in enumerate(reads):
        lines += [f"VmHWM:\t  {mark * 1024} kB", f"VmRSS:\t  {now * 1024} kB"]
        if parts:
            pages = min(file, now - 1)
            for name, mib in (("RssAnon", now - pages - 1), ("RssFile", pages), ("RssShmem", 1)):
                lines += [] if name in lost else [f"{name}:\t  {mib * 1024} kB"]
        lines += ["Cpus_allowed_list:\t0-7"] + ([f"BUSY {start + 1 + n / 2:.6f} 1 1 1 1 1 0 5 0 0 0:4"] if times else [])
    return "\n".join(lines + ["===ENGINE_OUTPUT===", "VmRSS:\t  9999999 kB", output, "EXIT_CODE=0"])


def parts(console, *passes):
    return run_cell.memory_parts(console, passes)["memoryParts"]


class MemoryParts(unittest.TestCase):
    def test_a_hill_in_the_load_and_the_steady_window(self):
        got = parts(launch(), (START + 2.2, 400, START + 4), (START + 5, 100, START + 7))
        self.assertEqual(got["atPeak"], {"residentMB": 608, "anonMB": 307, "fileMB": 300, "shmemMB": 1, "atSeconds": 1.0})
        self.assertEqual({k: v for k, v in got["steady"].items() if k != "atSeconds"}, {"residentMB": 524, "anonMB": 223, "fileMB": 300, "shmemMB": 1})
        self.assertEqual((got["peakSeconds"], got["peakDuring"]), ([1.0, 1.5], ["load"]))

    def test_the_window_holds_neither_the_load_nor_the_exit(self):
        reads = [(300, 300)] * 6 + [(700, 700), (700, 690)] + [(700, 200)] * 8
        self.assertEqual(parts(launch(reads), (START + 3.9, 100, START + 4.6))["steady"]["residentMB"], 700)      # of two the higher one
        self.assertEqual(parts(launch(reads), (START + 4.1, 10, START + 4.2))["steady"]["residentMB"], 700)       # none inside: the nearest

    def test_the_window_of_a_benchmark_pass_is_in_the_engines_own_lines(self):
        log = (HERE / "testdata/litert-lm/s26-v0.19.0-gpu-qwen3-0.6b-native-benchmark-1024x256.console.txt").read_text(errors="replace")
        got = parts(launch(start=1793390369.4, output=log.split("===ENGINE_OUTPUT===")[-1]))     # its pass: 1.9 to 6.0 s after that
        self.assertEqual((got["steady"]["residentMB"], got["peakDuring"]), (529, ["load"]))
        got = parts(launch(output='"samples_ns": [ 2000000000, 2000000000 ],'))                  # llama-bench: its last 4 s
        self.assertEqual((got["steady"]["residentMB"], "peakDuring" in got), (524, False))

    def test_a_log_line_inside_llama_benchs_list_costs_the_window_and_not_the_record(self):
        for mixed in ("[ 2000000000,\n0.03.123.456 I llama_perf_context_print: load time = 12 ms\n 2000000000 ]", "[ 2000000000,\n0.03.1 D graph [CPU] reused\n 2 ]",
                      "[ 2000000000, 20", "[ 2000000000 2000000000 ]", "[ [1], 2 ]", "[ null ]"):
            conditions, _ = run_cell.cpu_conditions(launch(output=f'"samples_ns": {mixed},\n"samples_ts": [ 1.5 ]'), "")
            self.assertIsNone(conditions["memoryParts"]["steady"], mixed)
            self.assertEqual((conditions["cpusAllowedList"], conditions["memoryParts"]["atPeak"]["residentMB"]), ("0-7", 608))

    def test_what_the_engine_did_at_the_peak(self):
        passes = (START + 1.7, 400, START + 3.2), (START + 4.4, 500, START + 6)
        for reached, during in ((0, ["load"]), (2, ["load", "prompt"]), (3, ["prompt", "reply"]), (4, ["reply"]), (6, ["rest"]),
                                (7, ["rest", "pass 2 prompt"]), (9, ["pass 2 reply"]), (11, ["exit"])):
            reads = [(500 if n < reached else 600,) * 2 for n in range(13)]
            self.assertEqual(parts(launch(reads), *passes)["peakDuring"], during, reached)
        self.assertEqual(parts(launch(), (START + .4, None, START + 1.2), (START + 5, 100, START + 7))["peakDuring"], ["pass 1", "rest"])
        for unknown in ((), ((None, None, None),), ((START + 1, 100, None),)):
            got = parts(launch(), *unknown)
            self.assertEqual((got["steady"], got["peakSeconds"], "peakDuring" in got), (None, [1.0, 1.5], False))

    def test_what_the_kernel_or_the_log_does_not_give_is_null(self):
        self.assertEqual(parts(launch(parts=False))["atPeak"],
                         {"residentMB": 608, "anonMB": None, "fileMB": None, "shmemMB": None, "atSeconds": 1.0})
        self.assertIsNone(parts(launch(lost=("RssShmem",)))["atPeak"]["shmemMB"])
        got = parts(launch(times=False), (START + 2, 400, START + 4))
        self.assertEqual((got["steady"], got["peakSeconds"], got["atPeak"]["atSeconds"], got["atPeak"]["fileMB"], "peakDuring" in got),
                         (None, None, None, 300, False))
        self.assertEqual(run_cell.memory_parts("===ENGINE_OUTPUT===\nVmHWM: 5 kB\nVmRSS: 5 kB\n"), {})
        cut = launch().replace("VmRSS:\t  568320 kB", "VmRSS:\t  5683")      # a line cut short
        self.assertEqual(parts(cut, (START + 2.2, 400, START + 7))["steady"]["residentMB"], 524)

    def test_real_logs_from_before_the_parts(self):
        got = [parts(pathlib.Path(p).read_text(errors="replace")) for p in sorted(glob.glob(str(FOLDER / S26)))]
        self.assertEqual([round(g["atPeak"]["residentMB"]) for g in got], [546, 609, 554])
        self.assertTrue(all(g["atPeak"]["fileMB"] is None and g["steady"] is None and g["peakSeconds"] is None for g in got))

    def test_the_record_and_a_run_of_two_launches(self):
        self.assertEqual(run_cell.cpu_conditions(launch(), "")[0]["memoryParts"], parts(launch()))
        runs = [{"phase": phase, "console": console, "exitCode": 0, "started": 0, "elapsed": 1, "thermal": (0, "nominal"), "startCapped": False,
                 "cpuCapped": [], "cpuCond": run_cell.cpu_conditions(console, "")[0]}
                for phase, console in (("prefill", launch(file=100)), ("decode", launch([(500, 500)] * 9, file=400)))]
        self.assertEqual(run_cell.two_launch_run(runs)["cpuCond"]["memoryParts"]["atPeak"]["fileMB"], 100)      # the higher peak

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_the_sampler_itself(self):
        """The runner's own shell around a program that maps a file of 64 MiB, takes 96 MiB, gives them back, and then does its pass."""
        with tempfile.TemporaryDirectory(prefix="memory-parts-") as tmp:
            engine = pathlib.Path(tmp, "memory_parts_engine.py")
            engine.write_text("""import mmap, time
f = open(__file__ + ".bin", "rb"); m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)
say = lambda what: print(f"I0000 00:00:{time.time():.6f}   1 engine.cc:1] {what}", flush=True)
n = sum(m[i] for i in range(0, len(m), 4096)); time.sleep(1.5)
a = bytearray(b"x") * (96 << 20); time.sleep(1.5)
del a; say("Running single-turn conversation"); time.sleep(3); say("BenchmarkInfo:"); time.sleep(.5)
""")
            pathlib.Path(str(engine) + ".bin").write_bytes(b"\1" * (64 << 20))
            shell = run_cell.sampler_shell(f"{sys.executable} -B {engine}", engine.name, f"{tmp}/out.txt", env=f"LD_LIBRARY_PATH={tmp}")
            shell = shell.replace(f"cd {run_cell.DEV_DIR} ", f"cd {tmp} ")
            console = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, timeout=120).stdout
        self.assertIn("EXIT_CODE=0", console, console[-600:])
        got = parts(console)
        for name, anon in (("atPeak", 96), ("steady", 0)):
            one = got[name]
            self.assertAlmostEqual(one["anonMB"] + one["fileMB"] + one["shmemMB"], one["residentMB"], delta=1)
            self.assertGreater(one["fileMB"] + one["shmemMB"], 64, got)       # a file in a folder that lies in memory counts as shared
            self.assertTrue(anon <= one["anonMB"] < anon + 40, got)
        self.assertIn("load", got["peakDuring"])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""gpu_memory.py: the sampler's GPU reads run in a real shell against a stand-in /proc, /sys and dumpsys of each
GPU driver, then the record's fields from what they printed.

  python3 android/bench/test_gpu_memory.py        # BENCH_TEST_SH=<mksh>: the phone's shell instead of sh

The stand-ins carry readings taken on the phones: the Pixel 8a's and Pixel 11 Pro's `dumpsys gpu --gpumem` as printed,
the Galaxy S26's sizes of the kgsl-3d0 mappings (their total and resident part) spread over three mappings.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu_memory  # noqa: E402
import run_cell  # noqa: E402
import test_longctx  # noqa: E402

SH = os.environ.get("BENCH_TEST_SH") or shutil.which("mksh") or "sh"
PID = 17856
MIB = 1024 * 1024
PIXEL_11_PRO = """Memory snapshot for GPU 0:
Global total: 6324867072
Proc 1010 total: 194027520
Proc 1439 total: 9723904
Proc 1785 total: 61440
Proc 17856 total: 5914488832
Proc 178561 total: 15302656
"""
PIXEL_8A = """Memory snapshot for GPU 0:
Global total: 2054348800
Proc 552 total: 240955392
Proc 17856 total: 1761710080
Proc 23476 total: 66445312

"""
MALI_DMABUF_KB = 639532
S26_MAPPED_KB, S26_RSS_KB = 1432712, 137572


def smaps(kgsl):
    """/proc/<pid>/smaps with a library, the stack and the given kgsl-3d0 mappings [(size kB, rss kB), ...]."""
    maps = [("/vendor/lib64/libOpenCL.so", 400, 380)] + [("/kgsl-3d0 (deleted)", *k) for k in kgsl] + [("[stack]", 132, 40)]
    return "".join(
        f"7{n:03x}000000-7{n:03x}f00000 rw-s 00000000 00:01 {900 + n}    {path}\n"
        f"Size:           {size:8d} kB\nKernelPageSize:        4 kB\nMMUPageSize:           4 kB\n"
        f"Rss:            {rss:8d} kB\nPss:            {rss:8d} kB\nPss_Dirty:             0 kB\nSwap:                  0 kB\n"
        "VmFlags: rd wr sh mr mw me ms dc de nr dd\n" for n, (path, size, rss) in enumerate(maps))


def dmabuf(inode, kb):
    return f"pos:\t0\nflags:\t02000002\nmnt_id:\t16\nino:\t{inode}\nsize:\t{kb * 1024}\ncount:\t2\nexp_name:\tsystem-uncached\n"


class Phone:
    """A stand-in /proc/<pid>, /sys/class/kgsl and dumpsys; run() = the sampler's loop over the given VmSize looks."""

    def __init__(self, test, kgsl=False, dumpsys="", maps="", fdinfo=()):
        self.root = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, self.root)
        proc = os.path.join(self.root, "proc", str(PID))
        os.makedirs(os.path.join(proc, "fdinfo"))
        self.write("maps", maps)
        for n, text in enumerate(fdinfo):
            self.write(f"fdinfo/{n}", text)
        if kgsl:
            os.makedirs(os.path.join(self.root, "sys/class/kgsl/kgsl-3d0"))
            os.makedirs(os.path.join(self.root, "sys/class/kgsl/kgsl"))
            with open(os.path.join(self.root, "sys/class/kgsl/kgsl/page_alloc"), "w") as fh:
                fh.write("1688391680\n")
        os.makedirs(os.path.join(self.root, "bin"))
        with open(os.path.join(self.root, "dump"), "w") as fh:
            fh.write(dumpsys)
        with open(os.path.join(self.root, "bin/dumpsys"), "w") as fh:
            fh.write(f'#!/bin/sh\necho "$*" >> {self.root}/calls\ncat {self.root}/dump\n')
        os.chmod(os.path.join(self.root, "bin/dumpsys"), 0o755)

    def write(self, name, text):
        with open(os.path.join(self.root, "proc", str(PID), name), "w") as fh:
            fh.write(text)

    def run(self, looks, smaps_at=None):
        """looks = the VmSize (kB) at each of the sampler's looks; smaps_at = the kgsl mappings from look n on."""
        gpu_memory.start("gpu")
        steps = []
        for n, size in enumerate(looks):
            self.write(f"status.{n}", f"Name:\tlitert_lm_main\nVmPeak:\t 99999999 kB\nVmSize:\t{size:9d} kB\n"
                                      "VmHWM:\t  800000 kB\nVmRSS:\t  790000 kB\n")
            if smaps_at and n in smaps_at:
                self.write(f"smaps.{n}", smaps(smaps_at[n]))
        steps = " ".join(str(n) for n in range(len(looks)))
        d = f"/proc/{PID}"
        shell = gpu_memory.with_reads(
            f"epid={PID}; sleep() {{ :; }}; for n in {steps}; do cat {d}/status.$n > {d}/status; "
            f"[ -e {d}/smaps.$n ] && cat {d}/smaps.$n > {d}/smaps; "
            f"grep -E 'VmRSS|VmHWM' /proc/$epid/status; sleep 0.5; done; echo ===ENGINE_OUTPUT===; echo text")
        shell = shell.replace("/proc/", self.root + "/proc/").replace("/sys/class/", self.root + "/sys/class/")
        env = dict(os.environ, PATH=os.path.join(self.root, "bin") + os.pathsep + os.environ["PATH"])
        done = subprocess.run([SH, "-c", shell], capture_output=True, text=True, env=env, timeout=60)
        self.stderr = done.stderr
        return done.stdout

    def calls(self):
        path = os.path.join(self.root, "calls")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return fh.read().splitlines()


def record(console):
    rec = {"metrics": {}, "conditions": {}, "provenance": {}}
    gpu_memory.into_record(rec, console)
    return rec["metrics"], rec["conditions"]["gpuMemory"], rec["provenance"].get("gpuMemoryBasis")


class Reads(unittest.TestCase):
    def test_powervr(self):
        phone = Phone(self, dumpsys=PIXEL_11_PRO, maps="7a00-7b00 rw-s 0 00:05 812  /dev/dri/renderD128\n" * 3)
        console = phone.run([9000000, 15000000] + [16000000] * 6)
        self.assertEqual(phone.stderr, "")
        metrics, cond, basis = record(console)
        self.assertEqual(metrics, {"memoryPeakGpuMB": 5914488832 / MIB, "memoryGpuNotInResidentMB": 5914488832 / MIB})
        self.assertEqual((cond["counter"], cond["reads"]), ("dumpsys-gpu-gpumem", {"change": 3, "settled": 1}))
        self.assertEqual((cond["inResidentMB"], cond["wholePhoneMB"]), (0.0, 6031.86))
        self.assertIn("gpu_mem_total", basis)
        # the quiet looks started no process
        self.assertEqual(phone.calls(), ["-t 2 gpu --gpumem"] * 4)

    def test_mali_dmabufs_are_the_part_outside_vmrss(self):
        # one dma-buf open twice counts once; a plain file's fdinfo has no size
        fds = [dmabuf(71, 600000), dmabuf(72, MALI_DMABUF_KB - 600000), dmabuf(71, 600000), "pos:\t0\nflags:\t02\nmnt_id:\t9\nino:\t5\n"]
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n", fdinfo=fds)
        metrics, cond, _ = record(phone.run([12000000, 16300000, 16300100, 16300200]))
        self.assertEqual(phone.stderr, "")
        self.assertEqual(metrics["memoryPeakGpuMB"], 1761710080 / MIB)
        self.assertEqual(metrics["memoryGpuNotInResidentMB"], MALI_DMABUF_KB / 1024)
        self.assertEqual((cond["dmabufMB"], cond["inResidentMB"]), (624.54, 1055.55))

    def test_adreno_mappings(self):
        part = [(1000000, 100000), (432000, 37000)]
        full = part + [(S26_MAPPED_KB - 1432000, S26_RSS_KB - 137000)]
        phone = Phone(self, kgsl=True)
        console = phone.run([13000000, 14300000, 16372400, 16372776, 16372780, 16372780], {0: [], 1: part, 2: full})
        self.assertEqual(phone.stderr, "")
        metrics, cond, basis = record(console)
        self.assertEqual(metrics["memoryPeakGpuMB"], S26_MAPPED_KB / 1024)
        self.assertEqual(metrics["memoryGpuNotInResidentMB"], (S26_MAPPED_KB - S26_RSS_KB) / 1024)
        self.assertEqual((cond["counter"], cond["reads"], cond["inResidentMB"], cond["wholePhoneMB"]),
                         ("kgsl-mappings", {"change": 3, "settled": 1}, 134.35, 1610.18))
        self.assertIn("kgsl-3d0", basis)
        self.assertEqual(phone.calls(), [])  # the GPU service has no per-process total on this driver

    def test_adreno_dmabufs_are_added(self):
        phone = Phone(self, kgsl=True, fdinfo=[dmabuf(9, 2048)])
        metrics, cond, _ = record(phone.run([9000000, 9000000], {0: [(4096, 1024)]}))
        self.assertEqual(metrics, {"memoryPeakGpuMB": 6.0, "memoryGpuNotInResidentMB": 5.0})
        self.assertEqual((cond["steadyMB"], cond["dmabufMB"]), (6.0, 2.0))

    def test_slow_growth_is_not_lost(self):
        # under STEP_KB at each look, over it since the last read
        phone = Phone(self, dumpsys=PIXEL_11_PRO)
        _, cond, _ = record(phone.run([9000000, 9000000, 9003000, 9006000, 9006000, 9006000]))
        self.assertEqual(cond["reads"], {"change": 2, "settled": 2})

    def test_steady_is_where_the_launch_stayed(self):
        """A quiet look in the middle of the load, or while the engine frees its memory, is not the steady state."""
        lines = ["GPUMEM 1 change start gpuservice 10.0", "GPUMEM 1 change proc 900", "GPUMEM 1 change end 10.1", "VmRSS: 1 kB",
                 "GPUMEM 2 settled start gpuservice 10.5", "GPUMEM 2 settled proc 900", "GPUMEM 2 settled dmabuf 0",
                 "GPUMEM 2 settled node /dev/mali", "GPUMEM 2 settled end 10.75", "VmRSS: 1 kB",
                 "GPUMEM 3 change start gpuservice 11.0", "GPUMEM 3 change proc 800", "GPUMEM 3 change end 11.1", "VmRSS: 1 kB",
                 "GPUMEM 4 settled start gpuservice 11.5", "GPUMEM 4 settled proc 700", "GPUMEM 4 settled dmabuf 200",
                 "GPUMEM 4 settled node /dev/mali", "GPUMEM 4 settled end 11.6"] + ["VmRSS: 1 kB"] * 9
        gpu_memory.start("gpu")
        metrics, cond, _ = record("\n".join(lines + ["===ENGINE_OUTPUT===", "GPUMEM 5 change start x 1", "VmRSS: 1 kB"]))
        self.assertEqual(metrics, {"memoryPeakGpuMB": 900 / MIB, "memoryGpuNotInResidentMB": 200 / MIB})
        self.assertEqual((cond["readSeconds"], cond["reads"]), (0.55, {"change": 2, "settled": 2}))

    def test_two_launches_in_one_console(self):
        one = "===LAUNCH 1/2 prefill===\nGPUMEM 1 change start kgsl -\nGPUMEM 1 change mapped 2048 0\nGPUMEM 1 change end -\n"
        two = "===LAUNCH 2/2 decode===\nGPUMEM 1 change start kgsl -\nGPUMEM 1 change mapped 1024 0\nGPUMEM 1 change end -\n"
        gpu_memory.start("gpu")
        metrics, cond, _ = record(one + "===ENGINE_OUTPUT===\nx\n" + two)
        self.assertEqual(metrics, {"memoryPeakGpuMB": 2.0})  # no settled read: what VmRSS holds is not known
        self.assertNotIn("readSeconds", cond)  # a shell without EPOCHREALTIME


class Absent(unittest.TestCase):
    """No number without a reading, and the reason in its place."""

    def reason(self, phone, looks=(9000000, 9000000), **kw):
        metrics, cond, basis = record(phone.run(list(looks), **kw))
        self.assertEqual((metrics, basis), ({}, None))
        return cond["absent"]

    def test_no_line_for_the_process(self):
        phone = Phone(self, dumpsys="Memory snapshot for GPU 0:\nGlobal total: 464887808\nProc 1010 total: 193810432\n")
        self.assertEqual(self.reason(phone), "dumpsys gpu --gpumem gave no total for the engine's process")

    def test_the_service_says_why(self):
        phone = Phone(self, dumpsys="Failed to initialize GPU memory eBPF\n")
        self.assertIn("Failed to initialize GPU memory eBPF", self.reason(phone))

    def test_smaps_closed(self):
        self.assertIn("no kgsl-3d0 mapping", self.reason(Phone(self, kgsl=True)))

    def test_engine_gone_before_the_first_look(self):
        gpu_memory.start("gpu")
        self.assertIn("no read", record("===ENGINE_OUTPUT===\nerror\nEXIT_CODE=1\n")[1]["absent"])

    def test_switched_off(self):
        os.environ["BENCH_GPU_MEMORY"] = "0"
        self.addCleanup(os.environ.pop, "BENCH_GPU_MEMORY")
        gpu_memory.start("gpu")
        shell = run_cell.sampler_shell("./x", "x", "/tmp/o")
        self.assertEqual(gpu_memory.with_reads(shell), shell)
        self.assertIn("BENCH_GPU_MEMORY=0", record("")[1]["absent"])

    def test_unknown_driver_leaves_the_overlap_out(self):
        phone = Phone(self, dumpsys=PIXEL_11_PRO, maps="")
        metrics, cond, _ = record(phone.run([9000000, 9000000]))
        self.assertEqual(list(metrics), ["memoryPeakGpuMB"])
        self.assertNotIn("inResidentMB", cond)


class Runner(unittest.TestCase):
    def test_goes_into_the_runners_loop_once(self):
        gpu_memory.start("gpu")
        for sockets in (False, True):
            shell = run_cell.sampler_shell("./x", "x", "/tmp/o", sockets=sockets)
            changed = gpu_memory.with_reads(shell)
            self.assertEqual(changed.replace(gpu_memory.TICK, "", 1), shell)
            self.assertLess(changed.index("epid=$(pgrep"), changed.index(gpu_memory.TICK))
            self.assertEqual(subprocess.run([SH, "-n", "-c", changed], capture_output=True).returncode, 0)

    def test_other_loop_is_left_alone(self):
        gpu_memory.start("gpu")
        self.assertEqual(gpu_memory.with_reads("while :; do sleep 1; done"), "while :; do sleep 1; done")
        self.assertIn("another form", record("")[1]["absent"])

    def test_every_iterations_record_has_the_launchs_figures(self):
        """Through run_cell.main: the long-context tasks write two records of one launch."""
        reads = """CPUPOLICY policy0 1000 0
GPUMEM 1 change start gpuservice 10.0
GPUMEM 1 change phone 900000000
GPUMEM 1 change proc 524288000
GPUMEM 1 change end 10.1
VmRSS: 1 kB
GPUMEM 2 settled start gpuservice 11.0
GPUMEM 2 settled phone 900000000
GPUMEM 2 settled proc 419430400
GPUMEM 2 settled dmabuf 104857600
GPUMEM 2 settled node /dev/mali
GPUMEM 2 settled end 11.1
VmRSS: 1 kB
===ENGINE_OUTPUT===
"""
        case = test_longctx.LongContextTests("run")
        self.addCleanup(case.doCleanups)
        code, rows = case.run_mocked_cell(reads + test_longctx.TWO)
        self.assertEqual((code, len(rows)), (0, 2))
        for row in rows:
            self.assertEqual({k: row["metrics"].get(k) for k in gpu_memory.METRICS},
                             {"memoryPeakGpuMB": 500.0, "memoryGpuNotInResidentMB": 100.0})
            self.assertEqual(row["conditions"]["gpuMemory"]["reads"], {"change": 1, "settled": 1})
            self.assertIn("gpumem", row["provenance"]["gpuMemoryBasis"])

    def test_a_runner_without_the_reads_says_so(self):
        for backend, want in (("gpu", {"gpuMemory": {"absent": "why"}}), ("cpu", {}), (None, {})):
            rec = {"conditions": {}}
            gpu_memory.not_read(rec, backend, "why")
            self.assertEqual(rec["conditions"], want)

    def test_cpu_and_npu_launches_stay_as_they_are(self):
        for backend in (None, "cpu", "npu", "xnnpack", "qnn"):
            gpu_memory.start(backend)
            self.assertEqual(gpu_memory.with_reads("sleep 0.5; done; "), "sleep 0.5; done; ")
            rec = {"metrics": {}, "conditions": {}, "provenance": {}}
            gpu_memory.into_record(rec, "")
            self.assertEqual(rec, {"metrics": {}, "conditions": {}, "provenance": {}})


if __name__ == "__main__":
    unittest.main(verbosity=2)

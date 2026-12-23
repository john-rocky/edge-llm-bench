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
from unittest.mock import patch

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
# what dumpsys prints when a service does not answer in the time -t gives it
TIMED_OUT = """
*** SERVICE 'gpu' DUMP TIMEOUT (2000ms) EXPIRED ***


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


PLAIN_FD = "pos:\t0\nflags:\t02\nmnt_id:\t9\nino:\t5\n"


def dmabuf(inode, kb):
    return f"pos:\t0\nflags:\t02000002\nmnt_id:\t16\nino:\t{inode}\nsize:\t{kb * 1024}\ncount:\t2\nexp_name:\tsystem-uncached\n"


class Phone:
    """A stand-in /proc/<pid>, /sys/class/kgsl, dumpsys and getprop; run() = the sampler's loop over the given VmSize
    looks. dumpsys = what each call prints, the last one from then on; ENDED: the engine ends while that call runs."""
    ENDED = object()

    def __init__(self, test, kgsl=False, dumpsys="", maps="", fdinfo=(PLAIN_FD,), egl=""):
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
        answers = [dumpsys] if isinstance(dumpsys, str) else dumpsys
        for n, text in enumerate(answers, 1):
            with open(os.path.join(self.root, f"dump.{n}"), "w") as fh:
                fh.write("" if text is self.ENDED else text)
            if text is self.ENDED:
                open(os.path.join(self.root, f"ended.{n}"), "w").close()
        self.tool("dumpsys", f'''echo "$*" >> {self.root}/calls
n=0; while read -r line; do n=$((n+1)); done < {self.root}/calls
[ $n -gt {len(answers)} ] && n={len(answers)}
[ -e {self.root}/ended.$n ] && echo "State: Z (zombie)" > {proc}/status
cat {self.root}/dump.$n''')
        self.tool("getprop", f'[ "$1" = ro.hardware.egl ] && echo "{egl}"')

    def tool(self, name, body):
        path = os.path.join(self.root, "bin", name)
        with open(path, "w") as fh:
            fh.write(f"#!/bin/sh\n{body}\n")
        os.chmod(path, 0o755)

    def write(self, name, text):
        with open(os.path.join(self.root, "proc", str(PID), name), "w") as fh:
            fh.write(text)

    def run(self, looks, smaps_at=None):
        """looks = the VmSize (kB) at each of the sampler's looks; smaps_at = the kgsl mappings from look n on, None:
        smaps cannot be opened any more."""
        gpu_memory.start("gpu")
        steps = []
        for n, size in enumerate(looks):
            self.write(f"status.{n}", f"Name:\tlitert_lm_main\nVmPeak:\t 99999999 kB\nVmSize:\t{size:9d} kB\n"
                                      "VmHWM:\t  800000 kB\nVmRSS:\t  790000 kB\n")
            if smaps_at and n in smaps_at:
                self.write(f"smaps.{n}", "" if smaps_at[n] is None else smaps(smaps_at[n]))
        steps = " ".join(str(n) for n in range(len(looks)))
        d = f"/proc/{PID}"
        shell = gpu_memory.with_reads(
            f"epid={PID}; sleep() {{ :; }}; for n in {steps}; do cat {d}/status.$n > {d}/status; "
            f"[ -e {d}/smaps.$n ] && cat {d}/smaps.$n > {d}/smaps; [ -s {d}/smaps ] || rm -f {d}/smaps; "
            f"grep -E 'VmRSS|VmHWM' /proc/$epid/status; sleep 0.5; done; echo ===ENGINE_OUTPUT===; echo text")
        shell = shell.replace("/proc/", self.root + "/proc/").replace("/sys/class/", self.root + "/sys/class/")
        env = dict(os.environ, PATH=os.path.join(self.root, "bin") + os.pathsep + os.environ["PATH"])
        done = subprocess.run([SH, "-c", shell], capture_output=True, text=True, env=env, timeout=60)
        self.stderr = done.stderr
        # as the phone prints it: a record keeps 120 characters of what was said, and the folder's name can be as long
        return done.stdout.replace(str(self.root), "")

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


class SwitchedOn(unittest.TestCase):
    def setUp(self):
        on = patch.dict(os.environ, BENCH_GPU_MEMORY="1")
        on.start()
        self.addCleanup(on.stop)


def counts(change, settled, failed=0, left_out=0):
    return {"change": change, "settled": settled, "failed": failed, "leftOut": left_out}


class Reads(SwitchedOn):
    def test_powervr(self):
        phone = Phone(self, dumpsys=PIXEL_11_PRO, egl="powervr", maps="7a00-7b00 rw-s 0 00:05 812  /dev/dri/renderD128\n" * 3)
        console = phone.run([9000000, 15000000] + [16000000] * 6)
        self.assertEqual(phone.stderr, "")
        metrics, cond, basis = record(console)
        self.assertEqual(metrics, {"memoryPeakGpuMB": 5914488832 / MIB, "memoryGpuNotInResidentMB": 5914488832 / MIB})
        self.assertEqual((cond["counter"], cond["reads"]), ("dumpsys-gpu-gpumem", counts(3, 1)))
        self.assertEqual((cond["driver"], cond["inResidentMB"], cond["wholePhoneMB"]), ("powervr", 0.0, 6031.86))
        self.assertIn("gpu_mem_total", basis)
        # the quiet looks started no process
        self.assertEqual(phone.calls(), ["-t 2 gpu --gpumem"] * 4)

    def test_mali_dmabufs_are_the_part_outside_vmrss(self):
        # one dma-buf open twice counts once; a plain file's fdinfo has no size
        fds = [dmabuf(71, 600000), dmabuf(72, MALI_DMABUF_KB - 600000), dmabuf(71, 600000), PLAIN_FD]
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n", fdinfo=fds)
        metrics, cond, _ = record(phone.run([12000000, 16300000, 16300100, 16300200]))
        self.assertEqual(phone.stderr, "")
        self.assertEqual(metrics["memoryPeakGpuMB"], 1761710080 / MIB)
        self.assertEqual(metrics["memoryGpuNotInResidentMB"], MALI_DMABUF_KB / 1024)
        self.assertEqual((cond["driver"], cond["dmabufMB"], cond["inResidentMB"]), ("mali", 624.54, 1055.55))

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
                         ("kgsl-mappings", counts(3, 1), 134.35, 1610.18))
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
        self.assertEqual(cond["reads"], counts(2, 2))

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
        self.assertEqual((cond["readSeconds"], cond["reads"]), (0.55, counts(2, 2)))

    def test_two_launches_in_one_console(self):
        def launch(n, mapped, dmabufs="GPUMEM 1 settled dmabuf 0\n"):
            return (f"===LAUNCH {n}/2 x===\nGPUMEM 1 settled start kgsl -\nGPUMEM 1 settled mapped {mapped} 0\n{dmabufs}"
                    "GPUMEM 1 settled end -\n===ENGINE_OUTPUT===\nx\n")
        gpu_memory.start("gpu")
        metrics, cond, _ = record(launch(1, 2048) + launch(2, 1024))
        self.assertEqual((metrics["memoryPeakGpuMB"], cond["reads"]), (2.0, counts(0, 2)))
        self.assertNotIn("readSeconds", cond)  # a shell without EPOCHREALTIME
        # a number needs both launches: one failed, or one with no read
        for console in (launch(1, 2048) + launch(2, 1024, ""), launch(1, 2048, "") + launch(2, 1024),
                        launch(1, 2048) + "===LAUNCH 2/2 x===\n===ENGINE_OUTPUT===\n",
                        "===LAUNCH 1/2 x===\n" + launch(2, 1024)):
            metrics, cond, basis = record(console)
            self.assertEqual((metrics, basis), ({}, None))
            self.assertRegex(cond["absent"], "no good read|no read")

    def test_a_failed_read_before_the_quiet_one_is_counted(self):
        phone = Phone(self, dumpsys=[TIMED_OUT, PIXEL_8A], maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        metrics, cond, _ = record(phone.run([12000000, 16300000, 16300000, 16300000]))
        self.assertEqual(metrics["memoryPeakGpuMB"], 1761710080 / MIB)
        self.assertEqual(cond["reads"], counts(1, 1, failed=1))

    def test_a_process_that_ends_during_a_read_is_no_failed_read(self):
        phone = Phone(self, dumpsys=[PIXEL_8A, PIXEL_8A, Phone.ENDED], maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        console = phone.run([16300000, 16300000, 16300000, 900000])
        self.assertIn("GPUMEM 3 change gone", console)
        metrics, cond, _ = record(console)
        self.assertEqual((metrics["memoryPeakGpuMB"], cond["reads"]), (1761710080 / MIB, counts(1, 1)))

    def test_a_long_load_still_gets_its_quiet_read(self):
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        metrics, cond, _ = record(phone.run([9000000 + 5120 * n for n in range(1, 61)] + [9307200] * 5))
        self.assertEqual(metrics["memoryPeakGpuMB"], 1761710080 / MIB)
        self.assertEqual(cond["reads"], counts(30, 1, left_out=30))
        self.assertEqual(len(phone.calls()), 31)

    def test_memory_given_back_after_the_limit_is_not_left_out(self):
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        metrics, cond, _ = record(phone.run([9000000 + 5120 * n for n in range(1, 31)] + [9153600] * 3 + [900000]))
        self.assertEqual((metrics["memoryPeakGpuMB"], cond["reads"]), (1761710080 / MIB, counts(30, 1)))


class Absent(SwitchedOn):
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

    def test_no_kgsl_mapping(self):
        self.assertIn("no kgsl-3d0 mapping", self.reason(Phone(self, kgsl=True), smaps_at={0: []}))

    def test_smaps_closed(self):
        self.assertIn("0 good, 2 failed", self.reason(Phone(self, kgsl=True)))

    def test_only_the_load_was_read(self):
        """One answer while the engine loads, then none: the load's value is not the peak, and not a settled read."""
        phone = Phone(self, dumpsys=[PIXEL_8A, TIMED_OUT], maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        console = phone.run([9000000, 12000000, 16300000, 16300000, 16300000])
        metrics, cond, basis = record(console)
        self.assertEqual((metrics, basis), ({}, None))
        self.assertEqual(cond["reads"], counts(1, 0, failed=3))
        self.assertIn("no good read while the engine's memory stood still: 1 good, 3 failed (*** SERVICE 'gpu' DUMP TIMEOUT",
                      cond["absent"])

    def test_smaps_closes_after_the_load(self):
        phone = Phone(self, kgsl=True)
        metrics, cond, _ = record(phone.run([9000000, 12000000, 16300000, 16300000], {0: [(4096, 1024)], 1: None}))
        self.assertEqual((metrics, cond["reads"]), ({}, counts(1, 0, failed=3)))
        self.assertIn("smaps cannot be read", cond["absent"])

    def test_a_quiet_look_in_the_load_does_not_stand_for_the_launch(self):
        phone = Phone(self, dumpsys=[PIXEL_8A, PIXEL_8A, TIMED_OUT], maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        metrics, cond, _ = record(phone.run([9000000, 9000000, 16300000, 16300000, 16300000]))
        self.assertEqual((metrics, cond["reads"]), ({}, counts(1, 1, failed=2)))
        self.assertIn("no good read after the engine's memory had moved again", cond["absent"])

    def test_memory_that_never_stands_still(self):
        """VmSize moves by 5 MB at each of 60 looks: the reads end at the limit, and the record says so."""
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        metrics, cond, _ = record(phone.run([9000000 + 5120 * n for n in range(1, 61)]))
        self.assertEqual(len(phone.calls()), gpu_memory.CHANGE_LIMIT)
        self.assertEqual((metrics, cond["reads"]), ({}, counts(30, 0, left_out=30)))
        self.assertIn("30 left out at the limit of 30 while VmSize moves and 40 in all", cond["absent"])

    def test_memory_that_moves_at_every_other_look(self):
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n")
        metrics, cond, _ = record(phone.run([9000000 + 5120 * (n // 2) for n in range(2, 122)]))
        self.assertEqual(len(phone.calls()), gpu_memory.READ_LIMIT)
        self.assertEqual((metrics, cond["reads"]["failed"]), ({}, 0))
        self.assertIn("left out at the limit", cond["absent"])

    def test_engine_gone_before_the_first_look(self):
        gpu_memory.start("gpu")
        self.assertIn("no read", record("===ENGINE_OUTPUT===\nerror\nEXIT_CODE=1\n")[1]["absent"])

    def test_off_unless_asked_for(self):
        shell = run_cell.sampler_shell("./x", "x", "/tmp/o")
        for value in (None, "0", ""):
            os.environ.pop("BENCH_GPU_MEMORY", None)
            if value is not None:
                os.environ["BENCH_GPU_MEMORY"] = value
            gpu_memory.start("gpu")
            self.assertEqual(gpu_memory.with_reads(shell), shell)
            self.assertEqual(record("")[0], {})
            self.assertIn("switched off", record("")[1]["absent"])

    def test_a_driver_not_measured_leaves_the_overlap_out(self):
        """/dev/dri/renderD* is a node of several drivers: only the one that says powervr counts as PowerVR."""
        render = "7a00-7b00 rw-s 0 00:05 812  /dev/dri/renderD128\n"
        for maps, egl, name in ((render, "xclipse", "not known (/dev/dri/renderD, ro.hardware.egl xclipse)"),
                                (render, "", "not known (/dev/dri/renderD)"),
                                ("", "powervr", "not known (no GPU device node mapped)")):
            metrics, cond, _ = record(Phone(self, dumpsys=PIXEL_11_PRO, maps=maps, egl=egl).run([9000000, 9000000]))
            self.assertEqual(metrics, {"memoryPeakGpuMB": 5914488832 / MIB})
            self.assertEqual(cond["driver"], name)
            self.assertNotIn("inResidentMB", cond)
            self.assertIn("not been measured on this GPU driver", cond["notInResidentAbsent"])

    def test_dmabufs_that_cannot_be_read_leave_the_overlap_out(self):
        phone = Phone(self, dumpsys=PIXEL_8A, maps="7a00-7b00 ---p 0 00:05 812  /dev/mali0\n", fdinfo=())
        metrics, cond, _ = record(phone.run([9000000, 9000000]))
        self.assertEqual(metrics, {"memoryPeakGpuMB": 1761710080 / MIB})
        self.assertIn("dma-bufs could not be read", cond["notInResidentAbsent"])


class Runner(SwitchedOn):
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
        # two passes of one reply's length, as a launch of today makes them
        two = test_longctx.TWO.replace(test_longctx.iteration(1986, 93, 35.0), test_longctx.iteration(1986, 256, 35.0))
        self.assertNotEqual(two, test_longctx.TWO)
        code, rows = case.run_mocked_cell(reads + two)
        self.assertEqual((code, len(rows)), (0, 2))
        for row in rows:
            self.assertEqual({k: row["metrics"].get(k) for k in gpu_memory.METRICS},
                             {"memoryPeakGpuMB": 500.0, "memoryGpuNotInResidentMB": 100.0})
            self.assertEqual(row["conditions"]["gpuMemory"]["reads"], counts(1, 1))
            self.assertIn("gpumem", row["provenance"]["gpuMemoryBasis"])

    def test_the_answer_of_the_plan_holds(self):
        """Records of a lab run are written later: what the run was started with decides, not the switch of that time."""
        for switch, read in (("0", True), ("1", False)):
            os.environ["BENCH_GPU_MEMORY"] = switch
            gpu_memory.start("gpu", read=read)
            self.assertIn("no read" if read else "switched off", record("")[1]["absent"])

    def test_cpu_and_npu_launches_stay_as_they_are(self):
        for backend in (None, "cpu", "npu", "xnnpack", "qnn"):
            gpu_memory.start(backend)
            self.assertEqual(gpu_memory.with_reads("sleep 0.5; done; "), "sleep 0.5; done; ")
            rec = {"metrics": {}, "conditions": {}, "provenance": {}}
            gpu_memory.into_record(rec, "")
            self.assertEqual(rec, {"metrics": {}, "conditions": {}, "provenance": {}})


if __name__ == "__main__":
    unittest.main(verbosity=2)

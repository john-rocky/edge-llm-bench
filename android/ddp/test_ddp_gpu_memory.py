#!/usr/bin/env python3
"""BENCH_GPU_MEMORY=1 on a lab phone: the plan names the rows, ddp_cell.sh reads them with android/bench/gpu_memory.py's own
shell text, record.py writes the figures and the summary shows them behind the counter's name. No phone, no network.

  python3 android/ddp/test_ddp_gpu_memory.py           # the plan, the wrapper and the records on a stand-in phone
  python3 android/ddp/test_ddp_gpu_memory.py --write   # copies gpu_memory.TICK into ddp_cell.sh's GPU_TICK
"""
import contextlib
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(ROOT, "android", "bench"), os.path.join(ROOT, "scripts")]
import build_summary  # noqa: E402
import gpu_memory  # noqa: E402
import record  # noqa: E402
import run_cell  # noqa: E402
import run_ddp  # noqa: E402

TAG = "v0.0.1-test"
FIXTURE = os.path.join(ROOT, "android", "bench", "testdata", "litert-lm", "pixel8a-v0.21.0-gpu-qwen3-0.6b-short-chat.console.txt")
ROW = "android litert-lm org/model {task} backend={backend} engine-build=" + TAG + " file={file} runs={runs} cooldown=0{more}\n"

TOOLS = {
    "getprop": '#!/bin/sh\n[ "$1" = ro.hardware.egl ] && echo powervr || echo "stand-in $1"\n',
    "settings": "#!/bin/sh\necho 0\n",
    "logcat": "#!/bin/sh\nexit 0\n",
    "taskset": '#!/bin/sh\nshift\nexec "$@"\n',
    "timeout": '#!/bin/sh\nshift 3\nexec "$@"\n',
    # the number of this launch's engine, which may need a while to start; it takes the number back when it ends
    "pgrep": '#!/bin/sh\nn=0\nuntil [ -s "$PHONE/pid" ] || [ $n -ge 900 ]; do sleep 0.1; n=$((n + 1)); done\ncat "$PHONE/pid"\n',
    # 500 MiB at the first answer of a launch, 400 MiB from the second on
    "dumpsys": """#!/bin/sh
[ "$1" = -t ] && shift 2
case "$1" in
  gpu) [ -e "$PHONE/asked" ] && n=419430400 || n=524288000
       : > "$PHONE/asked"
       echo "Memory snapshot for GPU 0:"; echo "Global total: 900000000"; echo "Proc $(cat "$PHONE/pid") total: $n" ;;
  thermalservice) echo "Thermal Status: 0" ;;
  battery) printf '  level: 100\\n  status: 2\\n  USB powered: true\\n  temperature: 316\\n' ;;
  power) echo "  mWakefulness=Awake" ;;
esac
""",
}
# maps a DRM render node, as an engine on that driver does, and holds still until the sampler's log says that it has been looked at. So a slow
# computer takes longer and changes nothing
ENGINE = """#!/usr/bin/env python3
import glob, mmap, os, sys, time
phone = os.environ["PHONE"]
looked = " settled end " if os.environ["GPU_READ"] and "--backend=gpu" in sys.argv else "VmRSS"

def times():
    count = 0
    for path in glob.glob(f"{phone}/data/local/tmp/llmbench/ddp-out/**/*.log", recursive=True):
        with open(path, errors="replace") as fh:
            count += fh.read().count(looked)
    return count

before = times()
if os.path.exists(f"{phone}/asked"):
    os.remove(f"{phone}/asked")
with open(f"{phone}/dev/dri/renderD128", "r+b") as fh:
    node = mmap.mmap(fh.fileno(), 4096)
with open(f"{phone}/pid.new", "w") as fh:
    fh.write(str(os.getpid()))
os.rename(f"{phone}/pid.new", f"{phone}/pid")
end = time.time() + 90
while times() == before and time.time() < end:
    time.sleep(0.1)
os.remove(f"{phone}/pid")
print(open(f"{phone}/engine-output").read(), end="")
"""


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)
    return path


def sampler(cell, args, read):
    """The shell text run_cell.py would send for a row's first command, with or without the reads."""
    at = dict(a.split("=", 1) for a in args)
    shell = run_cell.sampler_shell(cell["command"], cell["binname"], f"{run_cell.DEV_DIR}/run_out.txt", cell["env"],
                                   "" if at["--mask"] == "none" else f"taskset {at['--mask']} ",
                                   f"timeout -k 5 {at['--timeout']} ")
    return shell.replace(gpu_memory.LOOP_END, gpu_memory.TICK + gpu_memory.LOOP_END) if read else shell


class Lab(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ddp-gpu-memory-")
        self.addCleanup(shutil.rmtree, self.root)
        build = os.path.join(self.root, "bin", TAG)
        for name, text in (("litert_lm_advanced_main", ENGINE), ("litert_lm_main", "unused\n"), ("libFake.so", "library\n")):
            write(os.path.join(build, name), text, 0o755)
        sha = {name: run_cell.sha256_file(os.path.join(build, name)) for name in os.listdir(build)}
        self.pins = {"android_pins": {"litert-lm": TAG}, "litert-lm": {TAG: {
            "litert_lm_main_sha256": sha["litert_lm_main"], "litert_lm_advanced_main_sha256": sha["litert_lm_advanced_main"],
            "so_files": {"libFake.so": sha["libFake.so"]}}}}
        for name in ("one.litertlm", "two.litertlm"):
            write(os.path.join(self.root, name), f"weights of {name}\n")

    def patched(self):
        def fake_model(model_id, filename, dry_run):
            path = os.path.join(self.root, filename)
            return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(run_cell, "load_pins", return_value=self.pins))
        stack.enter_context(patch.object(run_ddp, "model_file", fake_model))
        return stack

    def plan(self, rows, switch):
        cells = write(os.path.join(self.root, "lab.cells"), "".join(rows))
        args = Namespace(bin_dir=os.path.join(self.root, "bin"), job_timeout=3600, jobs_per_session=8, dry_run=True,
                         bucket="gs://bucket", project="project", all_runtimes=True)
        with self.patched(), patch.dict(os.environ), contextlib.redirect_stderr(io.StringIO()):
            os.environ.pop("BENCH_GPU_MEMORY", None)
            if switch is not None:
                os.environ["BENCH_GPU_MEMORY"] = switch
            return run_ddp.plan(cells, "akita-35", "gpu-memory-test-android", args)

    def printed(self, args):
        return subprocess.run(["sh", run_ddp.WRAPPER, "--print_shell=1", *args], capture_output=True, text=True).stdout.rstrip("\n")


def row(backend="gpu", file="one.litertlm", more="", task="short-chat", runs=1):
    return ROW.format(backend=backend, file=file, more=more, task=task, runs=runs)


ROWS = [row(), row("cpu"), row(more=" pair=p"), row(file="two.litertlm", more=" pair=p")]


class Plan(Lab):
    def test_the_wrapper_holds_the_runners_text(self):
        with open(run_ddp.WRAPPER) as fh:
            line = next(s for s in fh if s.startswith("GPU_TICK="))
        got = subprocess.run(["sh", "-c", line + "printf '%s' \"$GPU_TICK\""], capture_output=True, text=True).stdout
        self.assertEqual(got, gpu_memory.TICK, "run android/ddp/test_ddp_gpu_memory.py --write")

    def test_off_changes_nothing(self):
        for switch in (None, "0", ""):
            plan = self.plan(ROWS, switch)
            self.assertEqual(len(plan["jobs"]), 3)
            for j in plan["jobs"]:
                self.assertNotIn("gpu_memory", " ".join(j["args"]))
                self.assertFalse(any("gpuMemory" in c for c in j.get("cells", [j])))
            j = plan["jobs"][0]
            self.assertEqual(self.printed(j["args"]), sampler(j, j["args"][:-1], False))

    def test_on_names_the_gpu_rows(self):
        plan = self.plan(ROWS, "1")
        named = [[a for a in j["args"] if a.startswith("--gpu_memory=")] for j in plan["jobs"]]
        self.assertEqual(named, [["--gpu_memory=a"], [], ["--gpu_memory=a,b"]])
        body = plan["sessions"][0]["request"]["sessionConfig"]["jobConfigs"]
        self.assertEqual([b["action"]["androidNativeBinary"]["args"] for b in body], [j["args"] for j in plan["jobs"]])
        gpu, cpu, _ = plan["jobs"]
        self.assertEqual(self.printed(gpu["args"]), sampler(gpu, gpu["args"][:-1], True))
        self.assertEqual(self.printed(cpu["args"]), sampler(cpu, cpu["args"][:-1], False))
        # the command split at its spaces, as the platform may hand it over
        self.assertEqual(self.printed(gpu["args"][:-1] + gpu["args"][-1].split(" ")), self.printed(gpu["args"]))


class Route(Lab):
    """The wrapper on this host in a stand-in phone's folder, then record.py on what it kept."""

    def setUp(self):
        if not os.path.isdir("/proc/self/fdinfo"):
            self.skipTest("the reads need Linux's /proc")
        super().setUp()

    def run_job(self, job):
        phone = os.path.join(self.root, f"phone-{job['index']}")
        for name, text in TOOLS.items():
            write(os.path.join(phone, "tools", name), text, 0o755)
        write(os.path.join(phone, "dev", "dri", "renderD128"), " " * 4096)
        with open(FIXTURE) as fh:
            text = fh.read().split("===ENGINE_OUTPUT===\n", 1)[1]
        write(os.path.join(phone, "engine-output"), text[:text.rindex("EXIT_CODE=")])
        dev = phone + run_cell.DEV_DIR
        for f in job["push"]:
            for part in f.get("files") or [f]:
                dest = part["device"].replace(run_cell.DEV_DIR, dev, 1)
                if part.get("text") is not None:
                    write(dest, part["text"].replace(run_cell.DEV_DIR, dev))
                else:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.copy(part["local"], dest)
        argv = [re.sub(r"^--(thermal_wait|cpucap_wait|budget|wait_total)=.*", r"--\1=0", a).replace(run_cell.DEV_DIR, dev)
                for a in job["args"]]
        env = dict(os.environ, PHONE=phone, PATH=os.path.join(phone, "tools") + os.pathsep + os.environ["PATH"],
                   GPU_READ="1" if any(a.startswith("--gpu_memory=") for a in argv) else "")
        done = subprocess.run(["sh", run_ddp.WRAPPER, *argv], capture_output=True, text=True, timeout=900, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        campaign = os.path.join(self.root, f"campaign-{job['index']}")
        art = os.path.join(campaign, "ddp", "session-x", job["displayName"], "execution-x", "artifacts",
                           record.OUTPUT_DIR.lstrip("/"))
        shutil.copytree(os.path.join(dev, "ddp-out"), art)
        for name in glob.glob(os.path.join(art, "*.txt")) + glob.glob(os.path.join(art, "*.sh")):
            with open(name) as fh:
                kept = fh.read()
            write(name, kept.replace(dev, run_cell.DEV_DIR))
        out = os.path.join(campaign, "app-path-android")
        os.makedirs(out)
        session = {"name": "sessions/session-x", "sessionReport": {"jobReports": [{
            "id": "job-x", "displayName": job["displayName"], "executionReports": [{
                "id": "execution-x", "displayName": "execution-x", "result": {"resultType": "PASSED"}}]}]}}
        # the saved plan decides, whatever the switch says when the records are written
        with self.patched(), patch.dict(os.environ, BENCH_GPU_MEMORY="0"):
            _, notes = record.write_session(json.loads(json.dumps({"jobs": [job]})), session, campaign, out)
        found = {}
        for path in sorted(glob.glob(os.path.join(out, "*.json"))):
            with open(path) as fh:
                found[path] = json.load(fh)
        self.assertTrue(found, (notes, done.stdout[-500:], done.stderr[-500:]))
        return found

    def check_read(self, rec):
        cond = rec["conditions"].get("gpuMemory")
        self.assertEqual({k: rec["metrics"].get(k) for k in gpu_memory.METRICS},
                         {"memoryPeakGpuMB": 500.0, "memoryGpuNotInResidentMB": 400.0}, cond)
        self.assertEqual((cond["counter"], cond["driver"], cond["reads"]["failed"]), ("dumpsys-gpu-gpumem", "powervr", 0))

    def summary(self, path, rec):
        line = build_summary.as_csv_row(build_summary.device_row(path, rec, {}, campaign="c"))
        return [line[k] for k in ("gpu_mem_counter", "gpu_mem_peak_mb", "gpu_mem_not_resident_mb")]


class Records(Route):
    def test_gpu_rows_carry_the_figures(self):
        plan = self.plan(ROWS, "1")
        for path, rec in self.run_job(plan["jobs"][0]).items():
            self.check_read(rec)
            self.assertEqual(self.summary(path, rec), ["dumpsys-gpu-gpumem", "500.0", "400.0"])
        both = self.run_job(plan["jobs"][2]).values()
        self.assertEqual(sorted(r["conditions"]["ddp"]["pairSide"] for r in both), ["a", "a", "b", "b"])   # each pass has a record
        for rec in both:
            self.check_read(rec)

    def test_cpu_rows_and_a_gpu_row_not_read(self):
        for rec in self.run_job(self.plan(ROWS, "1")["jobs"][1]).values():
            self.assertNotIn("gpuMemory", rec["conditions"])
        shutil.rmtree(os.path.join(self.root, "phone-1"), ignore_errors=True)
        for path, rec in self.run_job(self.plan([row()], None)["jobs"][0]).items():
            self.assertNotIn("memoryPeakGpuMB", rec["metrics"])
            self.assertIn("switched off", rec["conditions"]["gpuMemory"]["absent"])
            self.assertEqual(self.summary(path, rec), ["", "", ""])


class Turns(Route):
    """Rows of any backend in one job: only those on the GPU are read."""
    ROWS = [row("cpu", more=" turns=t", runs=2), row(more=" turns=t", runs=2), row(file="two.litertlm", more=" turns=t", runs=2)]

    def test_only_the_gpu_rows_are_read(self):
        job, = self.plan(self.ROWS, "1")["jobs"]
        self.assertEqual([a for a in job["args"] if a.startswith("--gpu_memory=")], ["--gpu_memory=b,c"])
        stored, = run_ddp.stored_plan({"jobs": [job]})["jobs"]
        self.assertEqual([c.get("gpuMemory") for c in stored["cells"]], [None, True, True])
        by_row = {}
        for rec in self.run_job(job).values():
            by_row.setdefault(rec["conditions"]["ddp"]["turnsRow"], []).append(rec)
        self.assertEqual({k: len(v) for k, v in sorted(by_row.items())}, {k: 4 for k in "abc"})
        for rec in by_row["a"]:
            self.assertNotIn("gpuMemory", rec["conditions"])
        for rec in by_row["b"] + by_row["c"]:
            self.check_read(rec)

    def test_off_changes_nothing(self):
        job, = self.plan(self.ROWS, None)["jobs"]
        self.assertNotIn("gpu_memory", " ".join(job["args"]))
        for rec in self.run_job(job).values():
            self.assertNotIn("memoryPeakGpuMB", rec["metrics"])


class Summary(unittest.TestCase):
    def test_no_number_without_its_counter(self):
        names = build_summary.DEVICE_FIELDS
        at = names.index("gpu_mem_counter")
        self.assertEqual(names[at:at + 3], ["gpu_mem_counter", "gpu_mem_peak_mb", "gpu_mem_not_resident_mb"])
        rec = {"runtime": "litert-lm-gpu", "device": {"systemName": "Android"}, "model": {"id": "org/model"}}
        path = os.path.join(ROOT, "results", "raw", "c", "app-path-android", "x.json")
        for metrics, cond, want in (
                ({"memoryPeakGpuMB": 500.0}, {}, [None, None, None]),
                ({"decodeTokensPerSecond": 1.0}, {"gpuMemory": {"counter": "kgsl-mappings", "absent": "why"}}, [None, None, None]),
                ({"memoryPeakGpuMB": 500.0}, {"gpuMemory": {"counter": "kgsl-mappings"}}, ["kgsl-mappings", 500.0, None])):
            line = build_summary.device_row(path, {**rec, "metrics": metrics, "conditions": cond}, {}, campaign="c")
            self.assertEqual([line[k] for k in names[at:at + 3]], want)


def write_tick():
    with open(run_ddp.WRAPPER) as fh:
        lines = fh.read().split("\n")
    n = next(i for i, s in enumerate(lines) if s.startswith("GPU_TICK="))
    lines[n] = "GPU_TICK='" + gpu_memory.TICK.replace("'", "'\\''") + "'"
    with open(run_ddp.WRAPPER, "w") as fh:
        fh.write("\n".join(lines))


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        write_tick()
    else:
        unittest.main(verbosity=2)

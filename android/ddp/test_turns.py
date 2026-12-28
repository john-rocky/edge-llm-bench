#!/usr/bin/env python3
"""Rows in turns on a lab's phone: the order of the launches (turns.legs, held_legs), what the plan hands to the unit, ddp_cell.sh's wait
for the clock on a stand-in phone, and the start of a run in its record. No phone, no network.

  python3 android/ddp/test_turns.py
"""
import collections
import contextlib
import glob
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
import record  # noqa: E402
import render_leaderboard as judge  # noqa: E402
import run_cell  # noqa: E402
import run_ddp  # noqa: E402
import turns  # noqa: E402

TASK = "native-benchmark-1024x256"
# the clock ceilings of the stand-in, kHz: maximum, where the lab holds it, and what a launch on the CPU leaves
POLICIES = {"policy0": (3628800, 3187200, 3187200, "0 1 2 3 4 5"), "policy6": (4742400, 3398400, 2227200, "6 7")}
# the stand-in's time stands still but for its sleep: a launch takes some seconds of it, and a wait costs the test nothing
TOOLS = {
    "date": '#!/bin/sh\ncase "$1" in\n  +%s) cat "$PHONE/now" ;;\n  +%s%N) echo "$(cat "$PHONE/now")000000000" ;;\n  *) exec /bin/date "$@" ;;\nesac\n',
    "ceiling": '#!/bin/sh\ncp "$PHONE/cpufreq/policy6/$1" "$PHONE/ceiling.new" && mv "$PHONE/ceiling.new" "$PHONE/cpufreq/policy6/scaling_max_freq"\n',
    "sample-wait": '#!/bin/sh\necho ready > "$PHONE/sampled"\nexec /bin/sleep 0.02\n',
    "sleep": """#!/bin/sh
[ "${1%.*}" -gt 0 ] || exec /bin/sleep 0.02
until mkdir "$PHONE/lock" 2>/dev/null; do /bin/sleep 0.01; done
now=$(($(cat "$PHONE/now") + ${1%.*}))
echo "$now" > "$PHONE/now.new"
mv "$PHONE/now.new" "$PHONE/now"
echo "$now after a sleep of $1 s" >> "$PHONE/log"
[ "$now" -lt "$(cat "$PHONE/back")" ] || ceiling rest
rmdir "$PHONE/lock"
""",
    "getprop": '#!/bin/sh\necho "stand-in $1"\n',
    "settings": "#!/bin/sh\necho 0\n",
    "logcat": "#!/bin/sh\nexit 0\n",
    # the engine may run on every processor of the stand-in phone, however many this host has
    "grep": """#!/bin/sh
PATH=/usr/bin:/bin
case "$*" in
  *Cpus_allowed_list*) grep "$@" | sed 's/^\\(Cpus_allowed_list:\\).*/\\1 0-7/' ;;
  *) exec grep "$@" ;;
esac
""",
    "taskset": '#!/bin/sh\nshift\nexec "$@"\n',
    "timeout": '#!/bin/sh\nshift 3\nexec "$@"\n',
    "dumpsys": """#!/bin/sh
case "$1" in
  thermalservice) echo "Thermal Status: ${HEAT:-0}" ;;
  battery) printf '  level: 100\\n  status: 2\\n  USB powered: true\\n  temperature: 316\\n' ;;
  power) echo "  mWakefulness=Awake" ;;
esac
""",
}
# every engine: on the CPU it lowers the clock's ceiling, which is back $COOL s later; it takes 10 s and prints its speeds
ENGINE = """#!/bin/sh
read -r ready < "$PHONE/sampled"
echo "$(cat "$PHONE/now") ${0##*/} $*" >> "$PHONE/log"
case "$*" in
  *--backend=gpu*|*"--device GPU"*) ;;
  *) until mkdir "$PHONE/lock" 2>/dev/null; do /bin/sleep 0.01; done
     echo $(($(cat "$PHONE/now") + COOL)) > "$PHONE/back"
     ceiling after
     rmdir "$PHONE/lock" ;;
esac
sleep 10
case "$*" in
  *"-n 0 "*) echo '[{"n_prompt":1024,"n_gen":0,"n_depth":0,"avg_ts":61.5,"stddev_ts":0,"n_threads":4}]' ;;
  *"-p 0 "*) echo '[{"n_prompt":0,"n_gen":256,"n_depth":1024,"avg_ts":21.5,"stddev_ts":0,"n_threads":4}]' ;;
  *) cat "$PHONE/engine-output" ;;
esac
"""
BLOCK = """BenchmarkInfo:
  Time to first token: 5.0 sec.
  Prefill Turn 1: Processed 1024 tokens in 5.0s duration.
    Prefill Speed: 120.5 tokens/sec.
  Decode Turn 1: Processed 256 tokens in 5.0s duration.
    Decode Speed: 41.0 tokens/sec.
"""


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)
    return path


def read(path):
    with open(path) as fh:
        return fh.read()


def cell(arm, runs=4, task=TASK, model="m"):
    runtime, _, backend = arm.rpartition("-")
    return {"arm": arm, "runtime": runtime, "backend": {"cpu": None if runtime == "llama.cpp" else "cpu"}.get(backend, backend),
            "modelId": f"{runtime}/{model}", "task": task, "runs": runs, "binname": "llama-bench" if runtime == "llama.cpp" else runtime,
            "engineBuild": "b1-snapdragon" if arm == "llama.cpp-gpu" else None}


def more(row, **change):
    return {**row, **change}


L, G = cell("litert-lm-cpu"), cell("litert-lm-gpu")             # LiteRT-LM's first launch does not count: one more
C, D = cell("llama.cpp-cpu", 3), cell("llama.cpp-gpu", 3)
E = cell("executorch-xnnpack", 3)


class Order(unittest.TestCase):
    def order(self, *rows, legs=turns.held_legs):
        """The launches as letters, a bar between two rounds: the rows are a, b, c ..."""
        done, out = legs(rows), ""
        self.assertEqual(collections.Counter(i for _, i in done), {i: row["runs"] for i, row in enumerate(rows)})
        for n, (number, i) in enumerate(done):
            self.assertIn(number - (done[n - 1][0] if n else 0), (0, 1))
            out += "|" * bool(n and done[n - 1][0] != number) + turns.LETTERS[i]
        self.check(rows, done, legs is turns.held_legs)
        return out

    def check(self, rows, done, held):
        """Of any two rows of one task on the CPU: their launches that count stand in turns, as the judge asks; and on a held phone, where a
        launch on the GPU runs between two of a round, both have launches of one runtime with one model right before them."""
        what = [None if turns.on_cpu(rows[i]) else (rows[i]["arm"], rows[i]["modelId"], rows[i]["task"]) for _, i in done]
        at = {i: [n for n, (_, x) in enumerate(done) if x == i][turns.first_builds(row):] for i, row in enumerate(rows)}
        for a, one in enumerate(rows):
            for b, other in enumerate(rows[:a]):
                if one["task"] != other["task"] or not (turns.on_cpu(one) and turns.on_cpu(other)):
                    continue
                if min(len(at[a]), len(at[b])) > 1:
                    self.assertTrue(judge._in_turns({"launches": at[a]}, {"launches": at[b]}), (one["arm"], other["arm"], done))
                for p, q in map(sorted, zip(at[a], at[b])):
                    if held and any(what[p + 1:q]):
                        self.assertTrue(what[p - 1] and what[p - 1] == what[q - 1], (what, p, q))

    def test_a_launch_on_the_gpu_before_each_on_the_cpu(self):
        self.assertEqual(self.order(L, C, G, D), "a|cbca|dadb|cbca|d")
        # two files of one model on the GPU
        self.assertEqual(self.order(L, C, G, G, D), "acd|dbca|eaeb|cbda|dce")
        # a llama.cpp program whose first launch does not count either
        self.assertEqual(self.order(L, C, G, more(D, runs=4, binname="llama-cli")), "ad|cbca|dadb|cbca|d")

    def test_a_new_release_runs_beside_the_old_one(self):
        """Each row on the CPU that both versions run starts once more."""
        new = more(L, runs=5)
        self.assertEqual(self.order(new, new, C, G, G, D), "ab|dcebea|fafbfc|dcdbea|eadb")
        self.assertEqual(self.order(L, more(C, runs=4), more(C, runs=4), G, D, D), "ad|ecfbfa|dadbdc|ecebfa|bc")

    def test_in_turns_on_every_phone(self):
        """The judge's turns, whatever the numbers of launches: the odd launch comes last."""
        def plain(rows):
            return turns.legs([row["runs"] for row in rows], [turns.first_builds(row) for row in rows])
        self.assertEqual(self.order(L, C, G, D, legs=plain), "ac|dcba|abcd|dcba")
        new = more(L, runs=5)
        self.assertEqual(self.order(new, new, C, legs=plain), "ab|cba|abc|cba|ab")
        self.assertEqual(self.order(L, more(C, runs=4), more(C, runs=4), legs=plain), "a|cba|abc|cba|bc")
        self.assertEqual(self.order(new, new, more(C, runs=4), more(C, runs=4), legs=plain), "ab|dcba|abcd|dcba|abcd")
        self.assertEqual(self.order(more(L, runs=3), C, legs=plain), "a|ba|ab|b")

    def test_too_few_launches_on_the_gpu(self):
        self.assertEqual(self.order(L, C, G), "a|cbca|cacb|ba")
        self.assertEqual(self.order(L, C, E, G, D), "ad|dcdbda|eaebec|cba")
        self.assertEqual(self.order(L, C), "a|ba|ab|ba")
        self.assertEqual(self.order(L, G), "ab|ba|ba|ba")
        self.assertEqual(self.order(L), "a|a|a|a")

    def test_without_the_cpu_as_on_every_phone(self):
        for rows in ([G, D], [G, G, D], [D]):
            self.assertEqual(turns.held_legs(rows), turns.legs([row["runs"] for row in rows], [turns.first_builds(row) for row in rows]))

    def test_one_task_after_the_other(self):
        chat = [more(row, task="native-benchmark-20x128") for row in (L, C, G, D)]
        self.assertEqual(self.order(L, C, G, D, *chat), "a|cbca|dadb|cbca|d|e|gfge|hehf|gfge|h")


class Lab(unittest.TestCase):
    """Plans with builds and files made here; the phones of devices.json."""
    ROWS = [f"android litert-lm org/L {TASK} backend=cpu regime=warm file=q.litertlm runs=4 cooldown=0 turns=t",
            f"android llama.cpp org/G {TASK} file=q.gguf runs=3 cooldown=0 turns=t",
            f"android litert-lm org/L {TASK} backend=gpu regime=warm file=q.litertlm runs=4 cooldown=0 turns=t",
            f"android llama.cpp org/G {TASK} backend=gpu engine-build=b1-snapdragon file=q.gguf runs=3 cooldown=0 turns=t"]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.pins = {"android_pins": {"litert-lm": "v1", "llama.cpp": "b1"}, "litert-lm": {}, "llama.cpp": {}}
        for name in ("litert_lm_main", "litert_lm_advanced_main"):
            write(os.path.join(self.root, "bin", "v1", name), ENGINE)
        self.pins["litert-lm"]["v1"] = {"engine_version": "v1", "so_files": {}, **{
            f"{name}_sha256": run_cell.sha256_file(os.path.join(self.root, "bin", "v1", name)) for name in ("litert_lm_main", "litert_lm_advanced_main")}}
        for tag, sub in (("b1", ""), ("b1-snapdragon", "bin")):
            base = os.path.join(self.root, "bin", f"llama-{tag}", sub)
            for name in ("llama-cli", "llama-bench"):
                write(os.path.join(base, name), ENGINE + f"# {tag}\n")
            self.pins["llama.cpp"][tag] = {"so_files": {}, "script_settings": {"threads": 4, "GGML_HEXAGON_OPPOLL": None}, **{
                f"{name.replace('-', '_')}_sha256": run_cell.sha256_file(os.path.join(base, name)) for name in ("llama-cli", "llama-bench")}}

    @contextlib.contextmanager
    def patched(self):
        def model_file(model_id, filename, dry_run, **_):
            path = write(os.path.join(self.root, "models", filename), f"weights of {filename}\n")
            return {"local": path, "bytes": os.path.getsize(path), "sha256": run_cell.sha256_file(path)}
        with patch.object(run_cell, "load_pins", return_value=self.pins), patch.object(run_ddp, "model_file", model_file):
            yield

    def plan(self, rows, device="m1q-36"):
        cells = write(os.path.join(self.root, "list.cells"), "\n".join(rows) + "\n")
        args = Namespace(bin_dir=os.path.join(self.root, "bin"), job_timeout=3600, jobs_per_session=1, dry_run=True, litert_only=False,
                         engine_build=None, files=None, bucket="gs://b", project="p")
        with self.patched():
            return run_ddp.plan(cells, device, "test-android", args)["jobs"][0]


class Plan(Lab):
    def test_a_phone_that_is_held(self):
        job = self.plan(self.ROWS)
        self.assertEqual("".join(leg[-1] for leg in job["legs"]), "acbcadadbcbcad")
        self.assertLessEqual({"--clock_wait=120", "--clock_total=315", "--clock_rows=a,b", "--clock_held=0:3187200,6:3398400",
                              f"--wait_total={turns.WAIT_TOTAL}", "--cpucap_wait=0"}, set(job["args"]))
        self.assertEqual(job["estimate"]["clockWaitSeconds"], 315)       # 45 s for each of the seven launches on the CPU
        with patch.object(run_ddp, "device_entry", lambda key, real=run_ddp.device_entry: {**real(key), "clockHeld": None}):
            plain = self.plan(self.ROWS)
        self.assertEqual("".join(leg[-1] for leg in plain["legs"]), "acdcbaabcddcba", "each row's launches, and none more")
        self.assertEqual(plain["estimate"]["jobSeconds"], job["estimate"]["jobSeconds"], "the order alone takes no more time")
        self.assertGreaterEqual(job["executionTimeout"], 1.5 * job["estimate"]["jobSeconds"] + turns.WAIT_TOTAL + 315 + run_ddp.PULL_MARGIN,
                                "the time limit holds the waits")

    def test_every_other_phone_as_before(self):
        for device in ("pa3q-36", "tokay-35", "akita-35"):
            job = self.plan(self.ROWS, device)
            self.assertFalse([a for a in job["args"] if a.startswith("--clock")], device)
            self.assertIn(f"--wait_total={turns.WAIT_TOTAL}", job["args"])
            self.assertNotIn("clockWaitSeconds", job["estimate"])
            self.assertEqual([leg.split(":") for leg in job["legs"]],
                             [[str(r), turns.LETTERS[i]] for r, i in turns.legs([c["runs"] for c in job["cells"]], [turns.first_builds(c) for c in job["cells"]])])

    def test_no_row_on_the_cpu_no_wait(self):
        job = self.plan(self.ROWS[2:])
        self.assertFalse([a for a in job["args"] if a.startswith("--clock")])


class Unit(Lab):
    """ddp_cell.sh on this host in a stand-in phone's folder, then record.py on what it kept."""

    def run_job(self, job, cool, warm=None, held=None, top=None, heat=0, **change):
        """warm = (the ceiling of the big cores at the start, the seconds until it is back); held = where the lab holds it now; top = their
        maximum."""
        phone = os.path.join(self.root, "phone")
        for name, text in TOOLS.items():
            write(os.path.join(phone, "tools", name), text, 0o755)
        os.mkfifo(os.path.join(phone, "sampled"))
        for name, (most, rest, after, cpus) in POLICIES.items():
            most, rest = (top or most, held or rest) if name == "policy6" else (most, rest)
            now = warm[0] if warm and name == "policy6" else rest
            for key, value in (("cpuinfo_max_freq", most), ("scaling_max_freq", now), ("rest", rest), ("after", after), ("related_cpus", cpus)):
                write(os.path.join(phone, "cpufreq", name, key), f"{value}\n")
        for name, text in (("engine-output", BLOCK * 2), ("now", "1797984000\n"), ("back", f"{1797984000 + (warm or (0, 0))[1]}\n")):
            write(os.path.join(phone, name), text)
        dev = phone + run_cell.DEV_DIR
        for f in job["push"]:
            dest = f["device"].replace(run_cell.DEV_DIR, dev, 1)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy(turns.local_file(f, os.path.join(self.root, "upload"), run_cell.DEV_DIR), dest)
            if f["kind"] == "turns":
                write(dest, f["text"].replace(run_cell.DEV_DIR, dev))
        wrapper = read(run_ddp.WRAPPER).replace("CPUFREQ=/sys/devices/system/cpu/cpufreq", f"CPUFREQ={phone}/cpufreq")
        self.assertIn(f"{phone}/cpufreq", wrapper)
        # Take the first sample before the engine changes the ceiling. The sampler's waits do not move the clock.
        sample = "sleep 1; epid="
        self.assertIn(sample, wrapper)
        wrapper = wrapper.replace(sample, "sample-wait; epid=")
        argv = [next((f"--{k}={v}" for k, v in change.items() if a.startswith(f"--{k}=")), a).replace(run_cell.DEV_DIR, dev) for a in job["args"]]
        env = dict(os.environ, PHONE=phone, COOL=str(cool), HEAT=str(heat), PATH=os.path.join(phone, "tools") + os.pathsep + os.environ["PATH"])
        done = subprocess.run(["sh", write(os.path.join(phone, "wrapper.sh"), wrapper), *argv], capture_output=True, text=True, timeout=240, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        campaign = os.path.join(self.root, "campaign")
        art = os.path.join(campaign, "ddp", "session-x", job["displayName"], "execution-x", "artifacts", record.OUTPUT_DIR.lstrip("/"))
        shutil.copytree(os.path.join(dev, "ddp-out"), art)
        prov = os.path.join(art, "provenance.txt")
        write(prov, read(prov).replace(dev, run_cell.DEV_DIR))
        out = os.path.join(campaign, "app-path-android")
        os.makedirs(out)
        session = {"name": "sessions/session-x", "sessionReport": {"jobReports": [{
            "id": "job-x", "displayName": job["displayName"], "executionReports": [{
                "id": "execution-x", "displayName": "execution-x", "result": {"resultType": "PASSED"}}]}]}}
        with self.patched():
            _, notes = record.write_session(run_ddp.stored_plan({"jobs": [job]}), session, campaign, out)
        found = [json.loads(read(path)) for path in glob.glob(os.path.join(out, "*.json"))]
        self.assertEqual(len(found), sum(c["runs"] for c in job["cells"]), (notes, done.stdout[-800:]))
        return sorted(found, key=lambda rec: int(rec["conditions"]["ddp"]["turnsLeg"]))

    @staticmethod
    def starts(rec):
        return rec["conditions"]["cpuMaxFreqMHz"]["policy6"]["start"]

    def test_native_prompt_turns(self):
        row = self.ROWS[0]
        job = self.plan([row, row + " native-prompt=text"])
        flat, text = job["cells"]
        self.assertEqual(flat["modelDevice"], text["modelDevice"])
        self.assertNotEqual(flat["stem"], text["stem"])
        self.assertIn("--model_path=" + flat["modelDevice"] + " ", flat["command"])
        link = flat["modelDevice"] + "_prompt-text.litertlm"
        self.assertIn("--model_path=" + link + " ", text["command"])
        records = self.run_job(job, 50, budget=9000)
        self.assertTrue(os.path.samefile(self.root + "/phone" + link, self.root + "/phone" + flat["modelDevice"]))
        for cell, mode in ((flat, None), (text, "text")):
            runs = [r for r in records if r["runtime"] == cell["arm"]]
            self.assertEqual(len(runs), cell["runs"])
            self.assertEqual({r["conditions"].get("nativePrompt") for r in runs}, {mode})

    def test_every_launch_on_the_cpu_starts_with_the_clock_back(self):
        # the phone came warm from another job: its first launch waits until the clock is where the lab has held it so far
        recs = self.run_job(self.plan(self.ROWS), 50, warm=(2745600, 100), budget=9000)
        rows = "".join(rec["conditions"]["ddp"]["turnsRow"] for rec in recs)
        self.assertEqual(rows, "acbcadadbcbcad")
        self.assertEqual([rec["conditions"]["ddp"]["afterRow"] for rec in recs], [None, *rows[:-1]])
        cpu = [rec for rec in recs if rec["conditions"]["ddp"]["turnsRow"] in "ab"]
        self.assertEqual([self.starts(rec) for rec in cpu], [3398.4] * 7)
        self.assertTrue(all(rec["conditions"]["ddp"]["clockBack"] for rec in cpu))
        waits = [rec["conditions"]["ddp"]["clockWaitSeconds"] for rec in cpu]
        self.assertEqual(waits[0], 100)
        # of the 50 s a launch on the GPU took 10 s, or 20 s where it has two programs, and the launch on the CPU itself 10 s
        self.assertEqual(waits[1:], [30, 30, 20, 20, 30, 30], "what the stand-in phone did:\n" + read(os.path.join(self.root, "phone", "log")))
        self.assertFalse([rec for rec in recs if rec not in cpu and "clockBack" in rec["conditions"]["ddp"]], "a launch on the GPU does not wait")
        for rec in cpu:
            flags = [flag for flag in rec["conditions"]["protocolFlags"] if flag.startswith("second-program")]
            if rec["runtime"].startswith("litert-lm"):
                self.assertEqual(flags, [])
                continue
            # the reply's program follows the prompt's at once, on the clock that the prompt left: the run starts where the first one did
            first, second = rec["conditions"]["launches"]
            self.assertEqual(second["cooldownBeforeSeconds"], 0)
            self.assertEqual([launch["cpuMaxFreqMHz"]["policy6"]["start"] for launch in (first, second)], [3398.4, 2227.2])
            self.assertEqual(rec["conditions"]["cpuMaxFreqMHz"]["policy6"]["min"], 2227.2)
            self.assertEqual(flags, ["second-program-clock-34-percent-lower"])

    def test_a_lab_that_holds_the_clock_lower_than_before(self):
        """One wait in vain, and from then on the launches are compared start with start."""
        recs = self.run_job(self.plan(self.ROWS), 40, held=2745600, budget=9000)
        cpu = [rec for rec in recs if rec["conditions"]["ddp"]["turnsRow"] in "ab"]
        self.assertEqual([self.starts(rec) for rec in cpu], [2745.6] * 7)
        self.assertEqual([rec["conditions"]["ddp"]["clockBack"] for rec in cpu], [False] + [True] * 6)
        waits = [rec["conditions"]["ddp"]["clockWaitSeconds"] for rec in cpu]
        self.assertEqual((waits[0], max(waits[1:]) <= 20), (120, True), waits)

    def test_a_phone_that_cannot_reach_the_held_clock(self):
        """Another model behind the same name: it waits for nothing that is above its own maximum."""
        recs = self.run_job(self.plan(self.ROWS), 0, held=2300000, top=2300000, budget=9000)
        cpu = [rec for rec in recs if rec["conditions"]["ddp"]["turnsRow"] in "ab"]
        self.assertEqual([(rec["conditions"]["ddp"]["clockWaitSeconds"], rec["conditions"]["ddp"]["clockBack"]) for rec in cpu], [(0, True)] * 7)

    def test_the_wait_ends(self):
        # a phone that is never cool uses up its waits for that at the first launch: the clock has its own
        recs = self.run_job(self.plan(self.ROWS), 9000, heat=1, budget=9000)
        cpu = [rec["conditions"]["ddp"] for rec in recs if rec["conditions"]["ddp"]["turnsRow"] in "ab"]
        waits = [ddp["clockWaitSeconds"] for ddp in cpu]
        self.assertEqual([ddp["clockBack"] for ddp in cpu], [True] + [False] * 6)
        self.assertEqual([("clock-not-back-at-start" in rec["conditions"]["protocolFlags"]) for rec in recs],
                         [rec["conditions"]["ddp"].get("clockBack") is False for rec in recs])
        self.assertEqual(waits, [0, 120, 120, 75, 0, 0, 0], "one wait takes 120 s at most, all of the job 45 s for each launch on the CPU")


class Start(unittest.TestCase):
    """record.one_start: two programs of one run that follow each other at once start where the first one does."""

    def launch(self, small, big, thermal=(0, "nominal"), waited=False, cpus="0-7"):
        return {"thermal": thermal, "startCapped": waited, "cpuCond": {"cpusAllowedList": cpus, "cpuMaxFreqMHz": {
            "policy0": {"start": small, "min": small, "hw": 3600, "cpus": "0-5"}, "policy6": {"start": big, "min": big, "hw": 4700, "cpus": "6-7"}}}}

    def merged(self, first, second):
        cond = json.loads(json.dumps(first["cpuCond"]))
        for name, value in cond["cpuMaxFreqMHz"].items():
            value.update(start=min(value["start"], second["cpuCond"]["cpuMaxFreqMHz"][name]["start"]))
        return record.one_start({"cpuCond": cond, "thermal": second["thermal"], "startCapped": True, "rssMB": 1}, [first, second])

    def test_the_first_program_gives_the_start(self):
        run, flags = self.merged(self.launch(3000, 3400), self.launch(2900, 3000, (1, "fair"), True))
        self.assertEqual([value["start"] for value in run["cpuCond"]["cpuMaxFreqMHz"].values()], [3000, 3400])
        self.assertEqual((run["thermal"], run["startCapped"], run["rssMB"], flags), ((0, "nominal"), False, 1, []))

    def test_more_than_15_percent_lower_is_said(self):
        self.assertEqual(self.merged(self.launch(3000, 3400), self.launch(3000, 2890))[1], [])         # 15.0
        self.assertEqual(self.merged(self.launch(3000, 3400), self.launch(3000, 2856))[1], ["second-program-clock-16-percent-lower"])
        self.assertEqual(self.merged(self.launch(3000, 3400), self.launch(2000, 3400))[1], ["second-program-clock-33-percent-lower"])
        # cores that the engine did not run on
        self.assertEqual(self.merged(self.launch(3000, 3400, cpus="6-7"), self.launch(2000, 3400, cpus="6-7"))[1], [])

    def test_a_record_without_clocks(self):
        bare = {"thermal": (0, "nominal"), "startCapped": False, "cpuCond": {}}
        self.assertEqual(record.one_start({"cpuCond": {}}, [bare, bare]), ({"cpuCond": {}, "thermal": (0, "nominal"), "startCapped": False}, []))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Offline checks of the same-state-rule on the lab phones (methodology/fairness-rules.md): what a job of LiteRT-LM and of
llama.cpp pushes and runs, and the two records of each launch. No Google API, no phone, no engine.

  python3 android/ddp/test_two_pass_ddp.py
"""
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from unittest.mock import patch

os.environ.pop("BENCH_TWO_PASS", None)  # the default form is what this file checks
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "bench")]
import record  # noqa: E402
import run_cell as cell  # noqa: E402
import run_ddp  # noqa: E402
from test_two_pass import REPLY, answer, litert_console, llama_console  # noqa: E402

LITERT, LLAMA, SIDE = "v0.21.0-fixture", "b99999", "b99999-snapdragon"
CELLS = f"""android litert-lm org/m short-chat backend=cpu file=m.litertlm context-tokens=2048 runs=2
android litert-lm org/m short-chat backend=gpu file=m.litertlm context-tokens=2048 runs=1
android llama.cpp org/Qwen3-GGUF short-chat file=q.gguf context-tokens=2048 runs=2
android llama.cpp org/gemma-4-GGUF long-context-1024-gen256 file=g.gguf context-tokens=2048 engine-build={SIDE} backend=gpu runs=1
android llama.cpp org/Qwen3-GGUF native-benchmark-1024x256 file=q.gguf context-tokens=2048 runs=1
"""
STATE = """gate_thermal_waited=0
gate_thermal_timed_out=0
gate_cpucap_waited=0
gate_cpucap_timed_out=0
start_epoch=1797200000
start_ns=1797200000000000000
start_thermal=Thermal Status: 0
start_wakefulness=mWakefulness=Awake
start_stay_on=3
start_battery_begin
  level: 95
  status: 2
  temperature: 300
start_battery_end
end_epoch=1797200150
end_ns=1797200150000000000
end_thermal=Thermal Status: 0
end_battery_begin
  level: 95
  status: 2
  temperature: 305
end_battery_end
"""
PROPS = ("ro.product.model: SM-S942U1\nro.product.device: m1q\nro.build.fingerprint: samsung/m1q/m1q:16/X/1:user/release-keys\n"
         "ro.serialno: FAKE1234\nro.build.version.release: 16\nro.build.version.security_patch: 2026-11-01\nro.soc.model: SM8850\n")


class LabPhones(unittest.TestCase):
    def setUp(self):
        for table in (cell.phone_settings.LLAMA_CPU, cell.phone_settings.LLAMA_GPU):
            plain = patch.dict(table, clear=True)     # but for the case that has a table of its own
            plain.start()
            self.addCleanup(plain.stop)
        tmp = tempfile.TemporaryDirectory(prefix="two-pass-ddp-")
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        sha = {}
        for path in [f"{LITERT}/litert_lm_main", f"{LITERT}/litert_lm_advanced_main", f"{LITERT}/libLiteRt.so",
                     *(f"llama-{LLAMA}/{n}" for n in ("llama-cli", "llama-bench", "llama-server", "libllama-server-impl.so")),
                     *(f"llama-{SIDE}/bin/{n}" for n in ("llama-cli", "llama-bench", "llama-server")),
                     f"llama-{SIDE}/lib/libllama-server-impl.so", "models/m.litertlm", "models/q.gguf", "models/g.gguf"]:
            (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / path).write_text(path)
            sha[path] = cell.sha256_file(str(self.tmp / path))
        self.pins = copy.deepcopy(cell.load_pins())
        self.pins["android_pins"].update({"litert-lm": LITERT, "llama.cpp": LLAMA})
        self.pins["litert-lm"][LITERT] = {"litert_lm_main_sha256": sha[f"{LITERT}/litert_lm_main"],
                                          "litert_lm_advanced_main_sha256": sha[f"{LITERT}/litert_lm_advanced_main"],
                                          "so_files": {"libLiteRt.so": sha[f"{LITERT}/libLiteRt.so"]}}
        for tag, sub in ((LLAMA, ""), (SIDE, "bin/")):
            self.pins["llama.cpp"][tag] = {f"llama_{t}_sha256": sha[f"llama-{tag}/{sub}llama-{t}"]
                                           for t in ("cli", "bench", "server")}
        self.pins["llama.cpp"][SIDE]["so_files"] = {
            "libllama-server-impl.so": sha[f"llama-{SIDE}/lib/libllama-server-impl.so"]}
        self.pins["llama.cpp"][SIDE]["script_settings"] = {"threads": 4, "GGML_HEXAGON_OPPOLL": None}

    def plan(self, cells=CELLS):
        path = self.tmp / "two-pass.cells"
        path.write_text(cells)

        def model(_, filename, __):
            local = str(self.tmp / "models" / filename)
            return {"local": local, "bytes": os.path.getsize(local), "sha256": cell.sha256_file(local)}
        args = Namespace(bin_dir=str(self.tmp), job_timeout=3600, jobs_per_session=8, dry_run=True, bucket="b", project="p",
                         all_runtimes=True)
        with patch.object(cell, "load_pins", lambda serial=None: copy.deepcopy(self.pins)), \
             patch.object(run_ddp, "model_file", model):
            return run_ddp.plan(str(path), "m1q-36", "two-pass-android", args)["jobs"]

    def records(self, job, consoles):
        """The records of a job whose launches printed `consoles`."""
        unit = self.tmp / job["stem"]
        out = unit / "artifacts" / record.OUTPUT_DIR.lstrip("/")
        out.mkdir(parents=True)
        (out / "provenance.txt").write_text(PROPS + "sha256:\n" + "".join(
            f"{f['sha256']}  {f['device']}\n" for f in job["push"]))
        for i, console in enumerate(consoles, 1):
            (out / f"run{i}.log").write_text(console)
            (out / f"run{i}.state").write_text(STATE.replace("17972000", f"17972{i}00"))
        folder = self.tmp / (job["stem"] + "-records")
        folder.mkdir()
        meta = {"sessionId": "s", "jobId": "j", "jobDisplayName": job["displayName"], "executionId": "e", "resultType": "PASSED",
                "ddpSessionDir": "ddp/s/j/e", **dict.fromkeys(("jobStartTime", "jobEndTime", "executionStartTime",
                                                              "executionEndTime"), "2026-12-23T00:00:00Z")}
        with patch.object(cell, "load_pins", lambda serial=None: copy.deepcopy(self.pins)):
            written, notes = record.records_for_execution(job, str(unit), str(folder), meta)
        return written, notes, [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]

    def test_native_program_and_flags_agree_with_the_attached_phone(self):
        for regime, program in (("cold", "et_native_bench"), ("warm", "et_native_warm")):
            task = "native-benchmark-1024x256"
            opts = {"file": "Qwen3-0.6B-x.pte", "regime": regime, "backend": "xnnpack"}
            self.assertEqual(run_ddp.executorch_runner({"task": task, "opts": opts}), program)
            et = {"native": (1024, 256), "runner": "et_native_bench"}
            plan = cell.settings("ddp-et", cell, opts["file"], task, "", program, et, 256, "xnnpack", False, warm=regime == "warm")
            self.assertEqual(plan.record, cell.settings("android", cell, "executorch", "xnnpack", opts["file"], task,
                                                        None, None, None, 2048, regime=regime).record)

    def test_turns_use_each_engines_mask(self):
        def mask(runtime, phone, default):
            return "" if runtime == "litert-lm" else "f0"

        with patch.object(cell.phone_settings, "cpu_mask", side_effect=mask):
            job, = self.plan("android litert-lm o/m short-chat backend=cpu file=m.litertlm turns=a\n"
                             "android llama.cpp o/q short-chat file=q.gguf turns=a\n")
        self.assertEqual([c["mask"] for c in job["cells"]], ["", "f0"])
        script = self.tmp / "turns.sh"
        script.write_text(next(f["text"] for f in job["push"] if f["kind"] == "turns"))
        args = [a for a in job["args"] if not a.startswith("--turns=")]
        shown = subprocess.check_output(["sh", run_ddp.WRAPPER, "--print_shell=1", *args, f"--turns={script}"], text=True)
        self.assertEqual(["taskset f0 " in line for line in shown.splitlines()], [False, True])

    def test_a_job_carries_the_command_of_an_attached_phone_and_what_it_needs(self):
        jobs = self.plan()
        self.assertEqual([(j["runtime"], j["backend"], j.get("twoPass"), j.get("secondPassRest")) for j in jobs],
                         [("litert-lm", "cpu", True, 120), ("litert-lm", "gpu", True, 0), ("llama.cpp", None, True, 120),
                          ("llama.cpp", "gpu", True, 0), ("llama.cpp", None, None, None)])
        for j in jobs[:4]:
            args = dict(a[2:].split("=", 1) for a in j["args"])
            command = args["command"]
            self.assertEqual(int(args["timeout"]), j["perRunTimeout"])
            self.assertGreaterEqual(j["perRunTimeout"], 60 + j["secondPassRest"])
            # one launch more where the first builds the engine's caches on the clean unit
            self.assertEqual(int(args["runs"]), int(j["cell"]["opts"]["runs"])
                             + (j["runtime"] == "litert-lm" or j["backend"] == "gpu"))
            devices = {f["device"] for f in j["push"]}
            if j["runtime"] == "litert-lm":
                self.assertIn(" --num_iterations=2", command)
                self.assertNotIn("--sampler", command)
                self.assertEqual("--sleep_between_iterations=120s" in command, j["backend"] == "cpu")
                continue
            self.assertEqual(args["binname"], "llama-server")
            words = command.split()
            self.assertEqual(words[:2], ["sh", f"{cell.DEV_DIR}/llama_two_pass.sh"])
            home = cell.DEV_DIR if words[5] == "." else words[5]
            for path in (words[2], f"{home}/llama-server", f"{cell.DEV_DIR}/llama_two_pass.sh"):
                self.assertIn(path, devices)
        # a llama-bench row runs no server and gets none
        self.assertFalse([f for f in jobs[4]["push"] if "llama-server" == os.path.basename(f["device"])
                          or f["name"].endswith((".http", ".sh"))])

    def test_a_phone_with_a_llama_file_of_its_own_gets_it_in_the_lab(self):
        with patch.dict(cell.phone_settings.LLAMA_CPU, {"SM-S942Q": {"file": "snapdragon", "ubatch": None}}, clear=True):
            jobs = [j for j in self.plan() if j["runtime"] == "llama.cpp" and not j["backend"]]
        self.assertEqual([j["engineBuild"] for j in jobs], [SIDE] * 2)
        for j in jobs:
            command = next(a for a in j["args"] if a.startswith("--command="))
            self.assertIn(f"/engines/{SIDE}/bin", command)
            self.assertIn(" -ngl 0 --device none", command)
            self.assertFalse([f["device"] for f in j["push"] if f["kind"] == "engine" and "/engines/" not in f["device"]])

    def test_a_build_whose_server_is_not_pinned_stops_the_plan(self):
        del self.pins["llama.cpp"][LLAMA]["llama_server_sha256"]
        with self.assertRaisesRegex(SystemExit, "no llama_server_sha256"):
            self.plan()
        self.plan(CELLS.splitlines()[-1] + "\n")  # llama-bench needs no server

    def test_each_launch_gives_two_records_and_the_second_counts(self):
        jobs = self.plan()
        for job, console, rates in ((jobs[0], litert_console(), [60.0, 55.0]),
                                    (jobs[2], llama_console(answer(reply=40.0), answer(reply=36.0)), [40.0, 36.0])):
            count = 3 if job["runtime"] == "litert-lm" else 2
            written, notes, rows = self.records(job, [console] * count)
            self.assertEqual([clean for _, clean in written], [True] * count, notes)
            self.assertIn(f"decode={rates[1]}", notes[0])
            self.assertEqual([r["metrics"]["decodeTokensPerSecond"] for r in rows], rates * count)
            self.assertEqual([r["metrics"]["coldRun"] for r in rows], [True, False] * count)
            self.assertEqual({r["conditions"]["countedPass"] for r in rows}, {2})
            self.assertEqual({r["conditions"]["restBeforeSecondPassSeconds"] for r in rows}, {120})
            self.assertTrue(all(r["metrics"]["harnessStamp"].endswith("+two-pass") for r in rows))
            # what an order on a phone's CPU asks a record for: the form, the cores and, in the command, the threads
            self.assertEqual({(r["conditions"]["cpuSetupForm"], r["conditions"]["cpuAffinity"]) for r in rows}, {(cell.CPU_SETUP_FORM, "none")})
            self.assertEqual({" -t 4 " in f"{r['conditions']['engineCommand']} " for r in rows}, {job["runtime"] == "llama.cpp"})
            self.assertEqual({(self.tmp / (job["stem"] + "-records") / r["provenance"]["decodedText"]).read_text() for r in rows},
                             {REPLY})
            self.assertEqual(len({r["id"] for r in rows}), 2 * count)
            self.assertEqual(["startToFirstWordMS" in r["metrics"] for r in rows], [True, False] * count)
            # a unit arrives clean: LiteRT-LM's first launch builds its caches, and neither of its passes is a run of the cell
            for said in ([r["conditions"]["launchFirstEver"] for r in rows], [r["metrics"].get("firstEver", False) for r in rows]):
                self.assertEqual(said, [True, True] + [False] * 4 if job["runtime"] == "litert-lm" else [False] * 4)
            if job["runtime"] == "llama.cpp":
                pushed = {f["name"]: f["sha256"] for f in job["push"]}
                self.assertEqual(rows[0]["provenance"]["twoPassScriptSha256"], pushed["llama_two_pass.sh"])
                self.assertEqual(rows[0]["provenance"]["requestSha256"], pushed["short-chat.http"])
                self.assertEqual(rows[0]["engineVersion"], LLAMA)

    def test_a_benchmark_row_names_its_cores_and_its_command_too(self):
        job, = self.plan("android litert-lm org/m native-benchmark-1024x256 backend=cpu file=m.litertlm context-tokens=2048 runs=1\n")
        _, _, rows = self.records(job, [litert_console(rates=((480.0, 60.0),), steps=()).replace("Processed 20 tokens", "Processed 1024 tokens")
                                        .replace("Processed 128 tokens", "Processed 256 tokens")] * 2)
        self.assertTrue(rows)
        for r in rows:
            c = r["conditions"]
            self.assertEqual((c["cpuSetupForm"], c["cpuAffinity"]), (cell.CPU_SETUP_FORM, "none"))
            self.assertIn("litert_lm_advanced_main", c["engineCommand"])

    def test_a_side_build_says_in_the_servers_log_which_device_it_ran_on(self):
        job = self.plan()[3]
        lines = ("0.01 I llama_model_load_from_file_impl: using device GPUOpenCL (QUALCOMM Adreno(TM) 840) - 0 MiB free\n"
                 "0.02 I load_tensors: offloaded 36/36 layers to GPU\n0.03 I load_tensors:      OpenCL model buffer size =  2000.00 MiB\n")
        console = llama_console(answer(1000, 256), answer(1000, 256), rest=0, log=lines)
        written, notes, rows = self.records(job, [console] * 2)
        self.assertEqual([clean for _, clean in written], [True, True], notes)
        self.assertEqual(len(rows[1]["conditions"]["backendRegistered"]), 3)
        self.assertIs(rows[1]["conditions"]["thinking"], False)
        os.rename(self.tmp / job["stem"], self.tmp / "read")
        os.rename(self.tmp / (job["stem"] + "-records"), self.tmp / "read-records")
        written, _, rows = self.records(job, [console.replace(lines, "")] * 2)
        self.assertEqual([clean for _, clean in written], [False, False])
        self.assertIn("backend-not-registered", rows[1]["conditions"]["protocolFlags"])

    def test_both_records_say_which_file_the_cpu_part_was(self):
        own, other = (f"{folder}/libggml-cpu-android_armv9.2_2.so" for folder in (cell.DEV_DIR, f"{cell.DEV_DIR}/engines/b1/lib"))
        written, notes, rows = self.records(self.plan()[2], [
            llama_console(answer(), answer(), log=f"load_backend: loaded CPU backend from {part}\n") for part in (own, other)])
        # another build's part tells something about the number, the run itself is a clean one
        self.assertEqual([clean for _, clean in written], [True, True], notes)
        self.assertEqual([r["conditions"]["engineParts"] for r in rows], [[f"CPU {own}"]] * 2 + [[f"CPU {other}"]] * 2)
        self.assertEqual([r["conditions"].get("protocolFlags", []) for r in rows], [[]] * 2 + [["engine-part-of-another-build-b1"]] * 2)

    def test_a_launch_without_its_second_pass_is_no_clean_run(self):
        job = self.plan()[2]
        gone = llama_console(answer(), None, why="the server ended in pass 2", code=1)
        written, _, rows = self.records(job, [gone])
        self.assertEqual([clean for _, clean in written], [False, False])  # and the launch that left no log
        self.assertEqual(len(rows), 2)
        self.assertNotIn("decodeTokensPerSecond", rows[1]["metrics"])
        self.assertIn("two-pass-launch-failed", rows[1]["conditions"]["protocolFlags"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

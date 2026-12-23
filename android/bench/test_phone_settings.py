#!/usr/bin/env python3
"""phone_settings: the cores, the threads and the start of a launch on a phone, in the commands and in the records. Every device
function is a stand-in: no phone, no adb."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phone_settings  # noqa: E402
import run_campaign as campaign  # noqa: E402
import run_cell as cell  # noqa: E402

sys.path.insert(0, os.path.join(cell.ROOT, "scripts"))
import device_ids  # noqa: E402
import hold_eta  # noqa: E402
import render_leaderboard  # noqa: E402

S26, PIXEL_8A, PIXEL_11_PRO = "SM-S942Q", "Pixel 8a", "Pixel 11 Pro"
LONG, SHORT, NATIVE = "long-context-1024-gen256", "short-chat", "native-benchmark-1024x256"
QWEN, GEMMA = "/d/models/own_Qwen3-0.6B-ET1.5.1.pte", "/d/models/own_gemma-4-E2B-it-ET1.5.1.pte"


def row(runtime, backend=None, task=LONG, file="m.gguf", **opts):
    return {"runtime": runtime, "model_id": "o/m", "task": task, "row": "",
            "opts": {"file": file, "context-tokens": "2048", **({"backend": backend} if backend else {}), **opts}}


def bench(cmd):
    """llama-bench's answer to one of the row's two launches."""
    p, g, d = (0, 256, 1024) if " -d 1024 " in cmd else (1024, 0, 0)
    return json.dumps([{"n_prompt": p, "n_gen": g, "n_depth": d, "avg_ts": 50.0, "stddev_ts": 0.5, "samples_ts": [50.0, 50.0]}]) + "\n"


class Commands(unittest.TestCase):
    def test_executorch_gets_four_threads_from_every_program_on_the_cpu(self):
        for task, model in ((SHORT, QWEN), (LONG, QWEN), (LONG, GEMMA), (NATIVE, QWEN)):
            command = cell.engine_command("executorch", "xnnpack", model, task, "/p.txt", 128, None, 2048)[0]
            self.assertEqual(command.count(" --cpu_threads=4"), 1, command)
            self.assertNotIn("--cpu_threads", cell.engine_command("executorch", "vulkan", model, task, "/p.txt", 128, None, 2048)[0])

    def test_llama_cpp_gets_four_threads_and_the_other_two_their_own(self):
        for task in (SHORT, LONG, NATIVE):
            for two_pass in (False, True):
                self.assertIn(" -t 4 ", cell.engine_command("llama.cpp", None, "/m.gguf", task, "/p.txt", 128, None, 2048,
                                                            two_pass=two_pass and task != NATIVE)[0])
        for runtime, model in (("litert-lm", "/m.litertlm"), ("onnxruntime-genai", "/m")):
            self.assertNotRegex(cell.engine_command(runtime, "cpu", model, LONG, "/p.txt", 256, None, 2048)[0], r"thread| -t ")

    def test_ubatch_reaches_every_llama_cpp_tool_of_the_plain_file_and_no_other_row(self):
        for task in (SHORT, LONG, NATIVE):
            old, new = (campaign.planned_command(row("llama.cpp", task=task, **opts))[0] for opts in ({}, {"ubatch": "60"}))
            self.assertNotIn("-ub", old)
            self.assertEqual(new, old.replace(" -t 4 ", " -t 4 -ub 60 "), task)
            self.assertEqual(new.count(" -ub 60 "), 1, new)
        for phase in cell.LLAMA_BENCH_PHASES:       # a protocol row's two launches
            self.assertIn(" -t 4 -ub 60 ", cell.engine_command("llama.cpp", None, "/m.gguf", NATIVE, None, None, None, None,
                                                               bench_phase=phase, ubatch=60)[0])
        beside = {"engine-build": "b13642", "beside": "b13642"}      # the plain file of a newer release, in its own folder
        old, new = (campaign.planned_command(row("llama.cpp", task=LONG, **beside, **opts))[0] for opts in ({}, {"ubatch": "60"}))
        self.assertEqual(new, old.replace(" -t 4 ", " -t 4 -ub 60 "))
        self.assertIn("/engines/b13642/bin", new)
        for runtime, opts in (("llama.cpp", {"engine-build": "b13368-snapdragon"}), ("litert-lm", {"backend": "cpu"}),
                              ("llama.cpp", {"engine-build": "b13368-snapdragon", "backend": "gpu"})):
            with self.assertRaises(SystemExit):
                campaign.planned_command(row(runtime, task=NATIVE, ubatch="60", **opts))

    def test_the_checker_takes_ubatch_on_a_row_the_runner_takes(self):
        import validate_cells
        head = "android llama.cpp o/m native-benchmark-1024x256 file=m-Q4_K_M.gguf ubatch="
        for line, red in ((head + "60", 0), (head + "0", 1), (head + "60 engine-build=b13368-snapdragon", 1),
                          (head + "60 engine-build=b13368-snapdragon backend=gpu", 1),
                          ("android litert-lm o/m native-benchmark-1024x256 backend=cpu file=m.litertlm ubatch=60", 1)):
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "x.cells"
                path.write_text(line + "\n")
                self.assertEqual(sum("ubatch=" in e for e in validate_cells.validate_file(str(path))[0]), red, line)

    def test_a_phones_mask_is_for_every_engine_that_does_not_set_its_cores(self):
        rows = [row("llama.cpp"), row("executorch", "xnnpack", file="Qwen3-0.6B.pte"), row("onnxruntime-genai", "cpu", file="a/b")]
        litert = [row("litert-lm", backend, file="m.litertlm") for backend in ("cpu", "gpu")]
        with patch.object(campaign, "CPU_MASK", "f0"):
            for phone in (PIXEL_8A, S26, None):
                for one in rows:
                    self.assertIn(" taskset f0 ", campaign.planned_command(one, phone=phone)[0])
            for one in litert:
                self.assertNotIn("taskset", campaign.planned_command(one, phone=PIXEL_8A)[0])
                # nothing sets LiteRT-LM's cores there: a mask found for that phone holds for it too
                self.assertIn(" taskset f0 ", campaign.planned_command(one, phone=S26)[0])
        with patch.object(campaign, "CPU_MASK", ""):
            for one in rows + litert:
                self.assertNotIn("taskset", campaign.planned_command(one, phone=S26)[0])

    def test_without_a_mask_from_the_caller_a_phone_gets_its_own(self):
        for phone, want in ((S26, ""), (PIXEL_8A, "f0"), (PIXEL_11_PRO, ""), ("SM-S942B", ""), ("Some Phone", ""), (None, "")):
            self.assertEqual(phone_settings.cpu_mask("llama.cpp", phone), want, phone)
            self.assertEqual(phone_settings.cpu_mask("litert-lm", phone), "", phone)
            self.assertEqual(phone_settings.cpu_mask("llama.cpp", phone, "ff"), "ff", phone)
            with patch.object(campaign, "CPU_MASK", None):
                command = campaign.planned_command(row("llama.cpp"), phone=phone)[0]
            self.assertEqual(" taskset f0 " in command, want == "f0", command)
            self.assertEqual("taskset" in command, bool(want), command)

    def test_the_printed_line_tells_a_known_phone_from_an_unknown_one(self):
        for runtime, phone, want in (("llama.cpp", PIXEL_8A, "taskset f0, as this bench measures this phone"), ("llama.cpp", S26, "no mask, as this bench measures"),
                                     ("llama.cpp", "SM-S942B", "no mask, because this bench has not measured this phone"),
                                     ("litert-lm", PIXEL_8A, "no mask, LiteRT-LM sets its own cores")):
            self.assertIn(want, phone_settings.mask_words(runtime, phone))

    def test_the_masks_of_our_phones(self):
        with open(phone_settings.SCHEDULE, encoding="utf-8") as fh:
            devices = json.load(fh)["devices"]
        self.assertEqual({key: dev["cpu_mask"] for key, dev in devices.items() if "cpu_mask" in dev},
                         {"s26": "", "pixel8a": "f0", "pixel11pro": ""})
        self.assertLessEqual(set(phone_settings.LITERT_SETS_ITS_CORES), {dev["identifier"] for dev in devices.values()})

    def test_a_plan_finds_its_phone_by_the_serial(self):
        with patch.object(device_ids, "load", return_value={"pixel8a": {"serial": "MADE-UP-8A"}}):
            self.assertEqual(phone_settings.phone_of("MADE-UP-8A"), PIXEL_8A)
            self.assertIsNone(phone_settings.phone_of("ANOTHER"))
        self.assertIsNone(phone_settings.phone_of(None))

    def test_only_an_anchor_row_on_the_cpu_waits_less(self):
        def passed(one):
            with patch.object(campaign.subprocess, "call", return_value=0) as call, tempfile.TemporaryDirectory() as tmp, \
                    patch("builtins.print"):
                campaign.run_cell_once(one, tmp, 1)
            cmd = call.call_args.args[0]
            return cmd[cmd.index("--clock-wait") + 1] if "--clock-wait" in cmd else None
        self.assertEqual(passed(row("llama.cpp", anchor="1")), str(phone_settings.ANCHOR_CLOCK_WAIT))
        self.assertIsNone(passed(row("llama.cpp")))
        self.assertIsNone(passed(row("litert-lm", "gpu", anchor="1")))

    def test_the_same_numbers_stand_where_they_are_read(self):
        # the start an order asks for
        self.assertAlmostEqual(1 - phone_settings.CLOCK_BACK, render_leaderboard.START_DROP / 100)


class Records(unittest.TestCase):
    """run_cell.main with stand-ins for the phone: the launch and the records it leaves."""

    def run_main(self, args, console=bench, phone=S26, mask="", temperatures=(27.5,), ceilings=({},), env=()):
        tmp = tempfile.TemporaryDirectory(prefix="phone-settings-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        model = folder / "model.gguf"
        model.write_bytes(b"offline fixture")
        temps, caps, clock = list(temperatures), list(ceilings), [1_000_000.0]

        def sleep(seconds):
            clock[0] += seconds

        def battery(_serial):
            return {"batteryLevel": 0.9, "batteryState": "charging", "temperatureC": temps.pop(0) if len(temps) > 1 else temps[0]}

        def launch(cmd, *_, **__):
            return "===ENGINE_OUTPUT===\n" + (console(cmd) if callable(console) else console) + "EXIT_CODE=0\n", 0, 371.0

        argv = ["run_cell", "--model-id", "fixture/model", "--runs", "1", "--file", str(model), "--out", str(folder),
                "--serial", "NEVER-CONNECT", *args]
        with patch.object(sys, "argv", argv), patch.dict(os.environ), patch.object(cell, "CPU_MASK", mask), \
             patch.object(cell, "ensure_model", return_value=("/fixture/model.gguf", str(model))), \
             patch.object(cell, "push_prompt", return_value=("/fixture/prompt", 128)), \
             patch.object(cell, "push_two_pass", return_value={}), \
             patch.object(cell, "observed_engine", return_value=("b13368", "fixture-sha")), \
             patch.object(cell, "adb", return_value="present"), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": phone}), \
             patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
             patch.object(cell, "screen_conditions", return_value={"screen": "on-usb", "screenSource": "measured"}), \
             patch.object(cell, "battery", side_effect=battery), \
             patch.object(cell, "cpu_policies", side_effect=lambda _: caps.pop(0) if len(caps) > 1 else caps[0]), \
             patch.object(cell.time, "sleep", side_effect=sleep), patch.object(cell.time, "time", side_effect=lambda: clock[0]), \
             patch.object(cell, "run_once", side_effect=launch) as run, patch("builtins.print"):
            for name in ("BENCH_SESSION_DEADLINE", "CPUCAP_WAIT"):
                os.environ.pop(name, None)
            os.environ.update(env)
            with patch.object(cell, "CPUCAP_WAIT", int(dict(env).get("CPUCAP_WAIT", 300))):
                cell.main()
        rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
        return rows, run.call_args_list, folder

    def test_the_launch_and_its_record_have_the_mask_of_the_engine(self):
        for args, phone, want in ((["--runtime", "llama.cpp", "--task", SHORT], PIXEL_8A, "f0"),
                                  (["--runtime", "llama.cpp", "--task", NATIVE], PIXEL_8A, "f0"),
                                  (["--runtime", "litert-lm", "--backend", "cpu", "--task", SHORT], PIXEL_8A, ""),
                                  (["--runtime", "litert-lm", "--backend", "gpu", "--task", LONG], PIXEL_8A, ""),
                                  (["--runtime", "litert-lm", "--backend", "cpu", "--task", SHORT], S26, "f0")):
            rows, runs, _ = self.run_main(args, phone=phone, mask="f0")
            self.assertEqual({r.kwargs["mask"] for r in runs}, {want}, (args, phone))
            self.assertEqual({r["conditions"]["cpuAffinity"] for r in rows}, {"taskset f0" if want else "none"}, (args, phone))
        for phone, want in ((PIXEL_8A, "f0"), (S26, ""), ("Some Phone", "")):   # nobody sets BENCH_CPU_MASK
            rows, runs, _ = self.run_main(["--runtime", "llama.cpp", "--task", SHORT], phone=phone, mask=None)
            self.assertEqual({r.kwargs["mask"] for r in runs}, {want}, phone)
            self.assertEqual({r["conditions"]["cpuAffinity"] for r in rows}, {"taskset f0" if want else "none"}, phone)

    def test_the_record_says_ubatch(self):
        for task in (NATIVE, SHORT):
            for more, want in (([], None), (["--ubatch", "60"], 60)):
                rows, _, _ = self.run_main(["--runtime", "llama.cpp", "--task", task, *more], phone=PIXEL_8A, mask="f0")
                self.assertEqual({r["conditions"].get("ubatch") for r in rows}, {want}, (task, more))

    def test_a_cpu_launch_waits_for_the_clock(self):
        args = ["--runtime", "llama.cpp", "--task", NATIVE]
        low, full = ({"policy0": {"hw": 3628800, "max": now}} for now in (2400000, 3628800))
        near = {"policy0": {"hw": 3628800, "max": 3456000}, "policy6": {"hw": 4742400, "max": 4512000}}  # both 95 %

        def waits(**kw):
            (one,), _, folder = self.run_main(kw.pop("args", args), **kw)
            return [x["clockWait"] for x in one["conditions"]["launches"]], one["conditions"].get("protocolFlags") or [], folder
        # each of llama-bench's two launches waits for itself
        got, flags, _ = waits(ceilings=[low] * 40 + [full, low, full])
        self.assertEqual([x["waitedSeconds"] for x in got], [400.0, 10.0])
        self.assertEqual((got[0]["limitSeconds"], got[0]["timedOut"], flags), (1200, False, []))
        # a phone that never comes back: the launch runs after 20 minutes and says so
        got, flags, folder = waits(ceilings=[low])
        self.assertEqual(got[0], {"waitedSeconds": 1200.0, "limitSeconds": 1200, "timedOut": True})
        self.assertEqual(flags, ["cpu-capped-at-start"])
        self.assertIn("cpu cap gate timeout after 1200s", (folder / "THERMAL_GATE.txt").read_text())
        # 95 % of each maximum is back; an anchor row waits less; the environment's limit holds for all
        self.assertEqual(waits(ceilings=[near])[0][0]["waitedSeconds"], 0.0)
        self.assertEqual(waits(ceilings=[low], args=args + ["--clock-wait", "240"])[0][0]["waitedSeconds"], 240.0)
        self.assertEqual(waits(ceilings=[low], env={"CPUCAP_WAIT": "20"})[0][0]["waitedSeconds"], 20.0)

    def test_a_gpu_launch_waits_as_before(self):
        with patch.object(cell, "wait_cpu_uncapped", return_value=False) as wait:
            rows, _, _ = self.run_main(["--runtime", "litert-lm", "--backend", "gpu", "--task", SHORT])
        self.assertEqual({c.args[2:] for c in wait.call_args_list}, {(300, 1.0)})
        self.assertTrue(rows and all("clockWait" not in r["conditions"] for r in rows))

    def test_the_wait_is_in_both_records_of_a_launch_of_two_passes(self):
        rows, _, _ = self.run_main(["--runtime", "llama.cpp", "--task", LONG, "--context-tokens", "2048"])
        self.assertEqual([r["conditions"]["clockWait"]["waitedSeconds"] for r in rows], [0.0, 0.0])

    def test_the_batterys_temperature_is_in_every_record(self):
        (one,), _, _ = self.run_main(["--runtime", "llama.cpp", "--task", NATIVE], temperatures=(31.0, 32.5, 34.0))
        c = one["conditions"]
        self.assertEqual((c["batteryTemperatureInitialC"], c["batteryTemperatureFinalC"]), (31.0, 34.0))
        self.assertEqual([x["batteryTemperatureInitialC"] for x in c["launches"]], [31.0, 32.5])


if __name__ == "__main__":
    unittest.main()

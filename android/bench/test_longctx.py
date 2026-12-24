#!/usr/bin/env python3
"""Offline long-context contracts; all device functions are mocked, never adb."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

# the form before the same-state-rule, which BENCH_TWO_PASS=0 still runs; test_two_pass.py checks the default
os.environ["BENCH_TWO_PASS"] = "0"
import device_probe
import parsers
import run_campaign as campaign
import run_cell as cell

ROOT = Path(cell.ROOT)
TASK = "long-context-2048-gen256"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def iteration(p, g, rate):
    return (f"BenchmarkInfo:\n  Time to first token: 1.2 s\n"
            f"  Prefill Turn 1: Processed {p} tokens in 1s duration.\n"
            f"    Prefill Speed: {p}.0 tokens/sec.\n"
            f"  Decode Turn 1: Processed {g} tokens in 1s duration.\n"
            f"    Decode Speed: {rate} tokens/sec.\n")


REPLY = ("On-device AI lets a phone answer offline: the model runs locally, so private text "
         "never reaches a cloud server and replies keep coming without a network.")
OFF_TASK = ("Please share the document you want summarised and the questions you have about it, "
            "and I will answer each of them in order.")


def turn(text):
    """advanced_main's preamble to one iteration: the turn's log line, then the decoded text
    (the runner's text check reads it; on by default for this path)."""
    return f"I0000 00:00:1.000000 1 litert_lm_lib.cc:868] Running single-turn conversation\n{text}\n"


TWO = ("executor_settings:\nmax_tokens: 4096\n" + turn(REPLY) + iteration(1986, 256, 31.0)
       + turn(REPLY) + iteration(1986, 93, 35.0))


class LongContextTests(unittest.TestCase):
    def test_two_iterations_do_not_sum_counts_or_reuse_last_rate(self):
        samples, check = parsers.context_prompt_results(TWO, 4096, 256)
        self.assertEqual([s["generatedTokenCount"] for s in samples], [256, 93])
        self.assertEqual([s["promptTokenCount"] for s in samples], [1986, 1986])
        self.assertEqual([s["decodeTokensPerSecond"] for s in samples], [31.0, 35.0])
        self.assertEqual(check["protocolFlags"], [])

    def test_stored_three_iteration_log(self):
        path = ROOT / "results/raw/2026-09-18-dashboard-longctx-v1-m4max-mac/cli-crosscheck/gemma-4-e2b_cpu_ctx8192_p2.log"
        samples = parsers.parse_litert_iterations(path.read_text())
        self.assertEqual(len(samples), 3)
        self.assertEqual([s["promptTokenCount"] for s in samples], [2048] * 3)
        self.assertEqual([s["generatedTokenCount"] for s in samples], [256] * 3)
        self.assertGreater(len(set(s["decodeTokensPerSecond"] for s in samples)), 1)

    def test_invalid_missing_witness_and_budget_fail_closed(self):
        for text, ctx, flag in [
            (TWO + "Invalid decode and sample result\n", 4096, "invalid-decode"),
            (TWO.replace("max_tokens: 4096", ""), 4096, "allocation-witness-missing"),
            (TWO, 8192, "allocation-witness-mismatch"),
            (TWO.replace("Processed 256", "Processed 257"), 4096, "iteration-1-output-budget-exceeded"),
        ]:
            self.assertIn(flag, parsers.context_prompt_results(text, ctx, 256)[1]["protocolFlags"])
        self.assertTrue(parsers.context_prompt_results("crash before metrics", 4096, 256)[1]["protocolFlags"])

    def test_prompt_and_native_commands(self):
        short = ("./litert_lm_advanced_main --backend={backend} --model_path=MODEL --input_prompt_file=PROMPT "
                 "--max_output_tokens=128 --num_iterations=1 --async=false --benchmark --benchmark_prefill_tokens=0 "
                 "--benchmark_decode_tokens=0 --use_session=false --speculative_decoding=off")
        for backend in ("cpu", "gpu"):
            self.assertEqual(cell.engine_command("litert-lm", backend, "MODEL", "short-chat", "PROMPT", 128, None, None),
                             (short.format(backend=backend), "litert_lm_advanced_main", "engine-default", "bundle-default"))
        frozen = [
            (("llama.cpp", None, "short-chat", None),
             ("./llama-cli -m MODEL -t 4 -c 4096 -f PROMPT -n 128 --temp 0 --top-p 1 -st --spec-type none",
              "llama-cli", "greedy", 4096)),
            (("litert-lm", "gpu", "native-benchmark-128x256", 4096),
             ("./litert_lm_advanced_main --backend=gpu --model_path=MODEL --benchmark "
              "--benchmark_prefill_tokens=128 --benchmark_decode_tokens=256 --async=false "
              "--max_num_tokens=4096 --speculative_decoding=off", "litert_lm_advanced_main", "engine-default", 4096)),
            (("llama.cpp", None, "native-benchmark-128x256", 4096),
             ("./llama-bench -m MODEL -t 4 -p 128 -n 256 -r 2 -o json", "llama-bench",
              "n/a (llama-bench)", 256)),  # the largest test's n_ctx: max(-p 128, -n 256)
        ]
        for (runtime, backend, task, ctx), expected in frozen:
            self.assertEqual(cell.engine_command(runtime, backend, "MODEL", task, "PROMPT", 128, None, ctx), expected)
        side = cell.engine_command("litert-lm", "cpu", "MODEL", "short-chat", "PROMPT", 128, 600, None,
                                   engine_dir="/side", ynnpack=True)
        self.assertEqual(side[0], short.format(backend="cpu").replace("./", "/side/").replace("=128", "=600")
                         .replace(" --speculative_decoding=off", " --enable_ynnpack=true --speculative_decoding=off"))
        # A literal dashboard row with its real device paths.
        _, dashboard, _ = campaign.parse_cells(ROOT / "matrices/dashboard-text-v1-android-a.cells")
        row = next(c for c in dashboard if c["opts"].get("backend") == "gpu")
        model = f"{cell.DEV_DIR}/models/{row['model_id'].replace('/', '_')}_{row['opts']['file']}"
        prompt = f"{cell.DEV_DIR}/prompts/short-chat.txt"
        command, binary, _, note = cell.engine_command(row["runtime"], "gpu", model, row["task"], prompt, 128, None, None)
        self.assertEqual(command, f"./litert_lm_advanced_main --backend=gpu --model_path={model} "
                                  f"--input_prompt_file={prompt} --max_output_tokens=128 --num_iterations=1 "
                                  "--async=false --benchmark --benchmark_prefill_tokens=0 "
                                  "--benchmark_decode_tokens=0 --use_session=false --speculative_decoding=off")
        self.assertEqual((binary, note), ("litert_lm_advanced_main", "bundle-default"))

    def test_advanced_prompt_command_keeps_real_input(self):
        command, binary, sampler, _ = cell.engine_command("litert-lm", "cpu", "MODEL", TASK, "PROMPT", 256, None, 4096)
        self.assertEqual(binary, "litert_lm_advanced_main")
        self.assertEqual(sampler, "engine-default")
        for flag in ("--num_iterations=2", "--benchmark_prefill_tokens=0", "--benchmark_decode_tokens=0",
                     "--input_prompt_file=PROMPT", "--max_num_tokens=4096", "--max_output_tokens=256", "--use_session=false"):
            self.assertIn(flag, command)

    def test_native_warm_appends_iterations_and_cold_stays_frozen(self):
        # --regime warm (2026-12-12): the frozen cold native command above, --num_iterations=2 appended;
        # the default and an explicit cold build the frozen bytes
        args = ("litert-lm", "gpu", "MODEL", "native-benchmark-128x256", "PROMPT", 128, None, 4096)
        cold = cell.engine_command(*args)
        self.assertEqual(cell.engine_command(*args, regime="cold"), cold)
        warm = cell.engine_command(*args, regime="warm")
        off = " --speculative_decoding=off"
        self.assertEqual(warm[0], cold[0].removesuffix(off) + " --num_iterations=2" + off)
        self.assertEqual(warm[1:], cold[1:])
        for runtime, backend, task in (("litert-lm", "npu", "native-benchmark-128x256"),
                                       ("llama.cpp", "gpu", "native-benchmark-128x256"),
                                       ("litert-lm", "cpu", TASK)):
            with self.assertRaises(SystemExit):
                cell.engine_command(runtime, backend, "MODEL", task, "PROMPT", 128, None, None,
                                    engine_dir="/e", regime="warm")

    def test_native_warm_console_reads_iteration_two(self):
        # a warm launch's console: the warmup, the measured iteration, then the Aggregated median (its
        # per-iteration labels must not reach the count check or the rates)
        aggregated = ("Aggregated BenchmarkInfo (median over 2 iterations):\n"
                      "  Prefill Turn 1: Processed 128 tokens in 1s duration.\n    Prefill Speed: 999.0 tokens/sec.\n"
                      "  Decode Turn 1: Processed 256 tokens in 1s duration.\n    Decode Speed: 999.0 tokens/sec.\n")
        console = iteration(128, 256, 30.0) + iteration(128, 256, 31.0) + aggregated
        samples = parsers.parse_litert_iterations(console)
        self.assertEqual([s["decodeTokensPerSecond"] for s in samples], [30.0, 31.0])
        counts = parsers.litert_native_counts(console, 128, 256)
        self.assertEqual((counts["prefillTokens"], counts["decodeTokens"], counts["flags"]), ([128], [256], []))

    def test_prompt_matches_swift_literals_and_27_blocks(self):
        generator = load_module("prompt_generator", ROOT / "scripts/gen_task_prompts.py")
        swift = (ROOT / "ios/BenchmarkApp/Sources/Benchmark/Tasks/LongContextTask.swift").read_text()
        raw_lorem = re.search(r'let lorem = """\n(.*?)\n\s*"""', swift, re.S).group(1)
        lorem = "".join(line.strip().removesuffix("\\") for line in raw_lorem.splitlines())
        tail_branch = swift.split("if forceLongOutput {")[1].split("} else {")[0]
        strings = re.findall(r'"((?:\\.|[^"\\])*)"', tail_branch)
        tail = "".join(json.loads('"' + s + '"') for s in strings)
        registry = (ROOT / "ios/BenchmarkApp/Sources/Benchmark/BenchmarkTask.swift").read_text()
        definition = re.search(r'LongContextTask\(id: "' + TASK + r'"(.*?)\)', registry, re.S).group(1)
        blocks = int(re.search(r"blocks: (\d+)", definition).group(1))
        swift_budget = int(re.search(r"maxTokens: (\d+)", definition).group(1))
        self.assertIn("forceLongOutput: true", definition)
        self.assertEqual(blocks, 27)
        expected = "\n".join([f"[{i}] {lorem}" for i in range(blocks)] + [tail])
        actual, budget = generator.PROMPTS[TASK]
        self.assertEqual(actual.encode(), expected.encode())
        self.assertEqual((ROOT / "prompts/text" / (TASK + ".txt")).read_bytes(), expected.encode())
        self.assertEqual(budget, swift_budget)
        self.assertEqual(budget, 256)
        self.assertEqual(len(re.findall(r"^\[\d+\]", actual, re.M)), 27)

    def test_long_context_4k_to_32k_prompts_match_swift_and_validate(self):
        generator = load_module("prompt_generator_sweep", ROOT / "scripts/gen_task_prompts.py")
        validate_cells = load_module("validate_cells_sweep", ROOT / "scripts/validate_cells.py")
        registry = (ROOT / "ios/BenchmarkApp/Sources/Benchmark/BenchmarkTask.swift").read_text()
        expected_blocks = {
            "long-context-4096-gen256": (54, 8192),
            "long-context-8192-gen256": (108, 16384),
            "long-context-16384-gen256": (216, 32768),
            "long-context-32768-gen256": (420, 32768),
            # (N-1)K of prompt + 256 of output in a context of N K
            "long-context-3072-gen256": (41, 4096),
            "long-context-7168-gen256": (98, 8192),
            "long-context-15360-gen256": (210, 16384),
            "long-context-31744-gen256": (435, 32768),
        }
        for task_id, (want_blocks, ctx) in expected_blocks.items():
            defn = re.search(r'LongContextTask\(id: "' + re.escape(task_id) + r'"(.*?)\)', registry, re.S)
            self.assertIsNotNone(defn, task_id)
            self.assertEqual(int(re.search(r"blocks: (\d+)", defn.group(1)).group(1)), want_blocks)
            self.assertEqual(int(re.search(r"maxTokens: (\d+)", defn.group(1)).group(1)), 256)
            self.assertIn("tail: LongContextTask.norefTail", defn.group(1))
            text, budget = generator.PROMPTS[task_id]
            self.assertEqual(budget, 256)
            self.assertEqual(len(re.findall(r"^\[\d+\]", text, re.M)), want_blocks)
            self.assertEqual((ROOT / "prompts/text" / f"{task_id}.txt").read_text(), text)
            self.assertIn(task_id, validate_cells.TASKS)
            with tempfile.TemporaryDirectory() as td:
                cells = Path(td) / "sweep.cells"
                cells.write_text(
                    f"mac litert-lm litert-local/M {task_id} backend=gpu context-tokens={ctx} runs=4 local=1\n"
                    f"android litert-lm litert-local/M {task_id} backend=gpu file=m.litertlm context-tokens={ctx} local=1\n"
                )
                errs, _ = validate_cells.validate_file(cells)
                self.assertEqual(errs, [], f"{task_id}: {errs}")

    def test_battery_temperature_conversion_and_absence(self):
        with patch.object(device_probe, "adb", return_value="level: 91\nstatus: 2\nUSB powered: true\ntemperature: 367\n"):
            self.assertEqual(device_probe.battery("NEVER-CONNECT")["temperatureC"], 36.7)
        with patch.object(device_probe, "adb", return_value="level: 91"):
            self.assertIsNone(device_probe.battery("NEVER-CONNECT")["temperatureC"])

    def test_round_order_and_adjacency_all_sittings(self):
        for suffix in ("", "-qwen06", "-qwen17", "-qwen4", "-gemmae2b", "-gemmae4b"):
            path = ROOT / "matrices" / f"dashboard-longctx-v1-android-s26{suffix}.cells"
            anchors, payload, _ = campaign.parse_cells(path)
            schedule = list(campaign.round_schedule(anchors, payload, 2))
            one = [c for r, l, c in schedule if r == 1]
            two = [c for r, l, c in schedule if r == 2]
            self.assertEqual(two, list(reversed(one)))
            for order in (one, two):
                self.assertEqual(sum(c["opts"].get("anchor") == "1" for c in order), 1)
                keys = [(c["runtime"], c["model_id"], c["opts"].get("backend"), c["opts"].get("file"))
                        for c in order if not c["opts"].get("anchor")]
                for key in set(keys):
                    positions = [i for i, k in enumerate(keys) if k == key]
                    self.assertEqual(positions, list(range(min(positions), max(positions) + 1)))

    def test_dry_run_never_touches_device_or_subprocess(self):
        path = ROOT / "matrices/dashboard-longctx-v1-android-s26-gemmae2b.cells"
        with patch.dict(os.environ, {"ROUNDS": "2"}), patch.object(sys, "argv", ["run_campaign.py", str(path), "--dry-run"]), \
             patch.object(campaign.subprocess, "run", side_effect=AssertionError("subprocess forbidden")), \
             patch.object(campaign.subprocess, "call", side_effect=AssertionError("subprocess forbidden")), \
             patch.object(campaign, "thermal_status", side_effect=AssertionError("device forbidden")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(campaign.main(), 0)
        plan = [json.loads(line) for line in output.getvalue().splitlines()]
        launches = [p for p in plan if "launch" in p]
        self.assertEqual(len(launches), 20)
        self.assertEqual([p["cell"] for p in launches[10:]], [p["cell"] for p in launches[:10]][::-1])

    def test_capture_identity_includes_file_backend_allocation(self):
        stems = {cell.capture_stem("litert-lm", backend, "repo/model", TASK, file, ctx)
                 for backend in ("cpu", "gpu") for ctx in (2304, 4096, 8192) for file in ("one.litertlm", "two.litertlm")}
        self.assertEqual(len(stems), 12)

    def test_gate_selection_does_not_mix_allocations_or_files(self):
        with tempfile.TemporaryDirectory(prefix="longctx-identity-") as tmp:
            for filename in ("one.litertlm", "two.litertlm"):
                for ctx in (2304, 4096, 8192):
                    name = cell.capture_stem("litert-lm", "cpu", "repo/model", TASK, filename, ctx)
                    (Path(tmp) / (name + "_stamp_run1_iter1.json")).write_text("{}")
            target = {"runtime": "litert-lm", "model_id": "repo/model", "task": TASK,
                      "opts": {"backend": "cpu", "file": "one.litertlm", "context-tokens": "4096"}}
            selected = campaign.cell_records(target, tmp)
            self.assertEqual(len(selected), 1)
            self.assertIn("__ctx4096_", selected[0])

    def run_mocked_cell(self, output, runtime="litert-lm", hot=False, exit_code=0, task=TASK, build=None):
        tmp = tempfile.TemporaryDirectory(prefix="longctx-unit-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        model = folder / "model.litertlm"
        model.write_bytes(b"offline fixture")
        argv = ["run_cell.py", "--runtime", runtime, "--model-id", "fixture/model", "--task", task,
                "--runs", "1", "--context-tokens", "4096", "--file", str(model), "--out", str(folder),
                "--round-index", "2", "--launch-index", "7", "--serial", "NEVER-CONNECT"]
        if runtime == "litert-lm": argv += ["--backend", "gpu"]
        if build: argv += ["--engine-build", build]
        if hot: argv += ["--gate-timed-out"]
        with patch.object(sys, "argv", argv), \
             patch.object(cell, "ensure_model", return_value=("/fixture/model", str(model))), \
             patch.object(cell, "push_prompt", return_value=("/fixture/prompt", 256)), \
             patch.object(cell, "observed_engine", return_value=("b8999" if runtime == "llama.cpp" else "v0.16.0", "fixture-sha")), \
             patch.object(cell, "adb", return_value="present"), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "OFFLINE-FIXTURE"}), \
             patch.object(cell, "thermal_status", return_value=(1, "light") if hot else (0, "nominal")), \
             patch.object(cell, "screen_conditions", return_value={"screen": "on-usb", "screenSource": "measured"}), \
             patch.object(cell, "battery", side_effect=[{"batteryLevel": 1.0, "batteryState": "charging", "temperatureC": 31.2},
                                                       {"batteryLevel": 0.99, "batteryState": "charging", "temperatureC": 32.4}]), \
             patch.object(cell, "run_once", return_value=(output, exit_code, 512.0)) as launch:
            rc = cell.main()
        self.assertEqual(launch.call_count, 1)
        rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
        for r in rows:
            self.assertEqual((folder / r["provenance"]["rawLog"]).read_text(), output)
            self.assertEqual(r["conditions"]["roundIndex"], 2)
            self.assertEqual(r["conditions"]["launchIndex"], 7)
        return rc, rows

    def test_two_records_regimes_temperature_and_thermal_timeout(self):
        rc, rows = self.run_mocked_cell(TWO, hot=True)
        self.assertEqual(rc, 0)  # the table does not decide thermal admission
        self.assertEqual([r["conditions"]["regime"] for r in rows], ["cold", "warm"])
        self.assertEqual([r["metrics"]["generatedTokenCount"] for r in rows], [256, 93])
        self.assertEqual([r["metrics"]["coldRun"] for r in rows], [True, False])
        self.assertEqual(len({r["conditions"]["launchID"] for r in rows}), 1)
        for r in rows:
            self.assertEqual(r["conditions"]["batteryTemperatureInitialC"], 31.2)
            self.assertEqual(r["conditions"]["batteryTemperatureFinalC"], 32.4)
            self.assertTrue(r["conditions"]["thermalGateTimeoutNonNominal"])

    def test_text_check_is_on_by_default_and_a_fail_keeps_its_records(self):
        # text-check-rule: no env -> checked; off-task text -> the launch fails (FAILURES.txt
        # in a campaign) while both records stay with their rate, flagged; =0 turns it off
        off = TWO.replace(REPLY, OFF_TASK)
        with patch.dict(os.environ):
            os.environ.pop("BENCH_TEXT_CHECK", None)
            rc, rows = self.run_mocked_cell(TWO)
            self.assertEqual(rc, 0)
            self.assertEqual([r["conditions"]["textCheck"]["status"] for r in rows], ["PASS", "PASS"])
            rc, rows = self.run_mocked_cell(off)
            self.assertEqual(rc, 1)
            self.assertEqual(len(rows), 2)
            for r in rows:
                self.assertEqual(r["conditions"]["textCheck"]["flags"], ["text-off-task-screen"])
                self.assertIn("text-off-task-screen", r["conditions"]["protocolFlags"])
                self.assertTrue(r["metrics"]["decodeTokensPerSecond"])
            os.environ["BENCH_TEXT_CHECK"] = "0"
            rc, rows = self.run_mocked_cell(off)
            self.assertEqual(rc, 0)
            self.assertFalse(any("textCheck" in r["conditions"] for r in rows))

    def test_llama_cli_on_the_cpu_is_checked_at_a_long_input(self):
        def run(task, reply, build=None):
            prompt = (ROOT / "prompts/text" / f"{task}.txt").read_text()
            shown = prompt if len(prompt.encode()) <= 500 else prompt.encode()[:500].decode(errors="ignore") + " ... (truncated)"
            rc, rows = self.run_mocked_cell(f"> {shown}\n\n{reply}\n\n[ Prompt: 200.0 t/s | Generation: 20.0 t/s ]\n", "llama.cpp", task=task, build=build)
            self.assertEqual((len(rows), rows[0]["metrics"]["decodeTokensPerSecond"]), (1, 20.0))
            return rc, rows[0]["conditions"].get("textCheck"), rows[0]
        with patch.dict(os.environ):
            os.environ.pop("BENCH_TEXT_CHECK", None)
            for task in ("long-context-3072-gen256", "long-context-8192-gen256"):
                with self.subTest(task=task):
                    rc, check, row = run(task, REPLY)
                    self.assertEqual((rc, check["status"]), (0, "PASS"))
                    self.assertIn("decodedText", row["provenance"])
                    rc, check, row = run(task, OFF_TASK)
                    self.assertEqual((rc, check["flags"]), (1, ["text-off-task-screen"]))
                    self.assertIn("text-off-task-screen", row["conditions"]["protocolFlags"])
            # the same for a build in a folder of its own, as the lists' rows name one
            for reply, status in ((REPLY, "PASS"), (OFF_TASK, "FAIL")):
                rc, check, row = run("long-context-3072-gen256", reply, "b13368-snapdragon")
                self.assertEqual((check["status"], row["conditions"]["ggmlDevice"], row["conditions"]["nGpuLayers"]), (status, "none", 0))
            # a run without any reply, and a shorter text, which keeps the form its records have had
            self.assertEqual(run("long-context-3072-gen256", "")[1]["status"], "FAIL")
            self.assertEqual(run("long-context-1024-gen256", OFF_TASK)[:2], (0, None))
            os.environ["BENCH_TEXT_CHECK"] = "0"
            self.assertEqual(run("long-context-3072-gen256", OFF_TASK)[:2], (0, None))

    def test_missing_second_iteration_keeps_failed_record_without_borrowing_counts(self):
        rc, rows = self.run_mocked_cell("max_tokens: 4096\n" + iteration(1986, 256, 31.0))
        self.assertEqual(rc, 1)
        self.assertEqual(len(rows), 2)
        self.assertNotIn("generatedTokenCount", rows[1]["metrics"])

    def test_nonzero_exit_retains_both_records_and_flags_the_launch(self):
        rc, rows = self.run_mocked_cell(TWO, exit_code=139)
        self.assertEqual(rc, 1)
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row["conditions"]["exitCode"], 139)
            self.assertIn("engine-exit-139", row["conditions"]["protocolFlags"])

    def test_llama_control_has_one_cold_process_record(self):
        rc, rows = self.run_mocked_cell("[ Prompt: 200.0 t/s | Generation: 20.0 t/s ]", runtime="llama.cpp")
        self.assertEqual(rc, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["conditions"]["regime"], "cold-process")
        self.assertNotIn("generatedTokenCount", rows[0]["metrics"])
        self.assertEqual(rows[0]["metrics"]["harnessStamp"], "2026-08-android-cli-v1")   # not a llama-bench run

    @patch.object(cell, "script_settings", lambda _: {"threads": 6, "GGML_HEXAGON_OPPOLL": "1"})    # b1 is in no registry
    def test_llama_bench_two_launch_commands(self):
        # a llama.cpp native-benchmark run = the prefill launch, then the decode launch at the
        # prefill's depth; a side build's flags on both; without a phase the one-process form
        task, side = "native-benchmark-1024x256", f"{cell.ENGINES_DIR}/b1"
        want = {
            (None, None): ("./llama-bench -m MODEL -t 4 -p 1024 -n 0 -r 1 -o json",
                           "./llama-bench -m MODEL -t 4 -p 0 -n 256 -d 1024 -r 2 -o json"),
            (None, side): (f"{side}/bin/llama-bench -m MODEL -t 4 -p 1024 -n 0 -r 1 -o json",
                           f"{side}/bin/llama-bench -m MODEL -t 4 -p 0 -n 256 -d 1024 -r 2 -o json"),
            ("gpu", side): (f"{side}/bin/llama-bench -m MODEL -t 6 -p 1024 -n 0 -r 1 -o json -ngl 99 --device GPUOpenCL",
                            f"{side}/bin/llama-bench -m MODEL -t 6 -p 0 -n 256 -d 1024 -r 2 -o json -ngl 99 "
                            "--device GPUOpenCL"),
            ("npu", side): (f"{side}/bin/llama-bench -m MODEL -t 6 -p 1024 -n 0 -r 1 -o json -ngl 99 -ub 1024 --device HTP0",
                            f"{side}/bin/llama-bench -m MODEL -t 6 -p 0 -n 256 -d 1024 -r 2 -o json -ngl 99 -ub 1024 "
                            "--device HTP0"),
        }
        self.assertEqual(cell.LLAMA_BENCH_PHASES, ("prefill", "decode"))
        for (backend, engine_dir), launches in want.items():
            got = [cell.engine_command("llama.cpp", backend, "MODEL", task, None, None, None, None,
                                       engine_dir=engine_dir, bench_phase=phase) for phase in cell.LLAMA_BENCH_PHASES]
            self.assertEqual(tuple(g[0] for g in got), launches)
            # prefill launch: n_ctx = -p 1024; decode launch: -n 256 at depth -d 1024 = 1280
            self.assertEqual([g[1:] for g in got], [("llama-bench", "n/a (llama-bench)", 1024),
                                                    ("llama-bench", "n/a (llama-bench)", 1280)])
            one = cell.engine_command("llama.cpp", backend, "MODEL", task, None, None, None, None, engine_dir=engine_dir)
            self.assertEqual(one[0], launches[0].replace(" -p 1024 -n 0 -r 1 ", " -p 1024 -n 256 -r 2 "))
        with self.assertRaises(ValueError):
            cell.llama_bench_counts(task, "both")

    def test_llama_bench_launch_test_reads_counts_and_depth(self):
        def t(p, g, d):
            return {"n_prompt": p, "n_gen": g, "n_depth": d, "avg_ts": 1.0}
        check = parsers.llama_bench_launch_test
        self.assertEqual(check([t(1024, 0, 0)], "prefill", 1024, 256), (t(1024, 0, 0), []))
        self.assertEqual(check([t(1024, 0, None)], "prefill", 1024, 256), (t(1024, 0, None), []))
        self.assertEqual(check([t(0, 256, 1024)], "decode", 1024, 256), (t(0, 256, 1024), []))
        for tests, phase, flag in [
            ([t(1024, 0, 0), t(0, 256, 0)], "prefill", "prompt-token-count-mismatch"),   # the one-process form
            ([t(512, 0, 0)], "prefill", "prompt-token-count-mismatch"),
            ([], "decode", "decode-token-count-mismatch"),
            ([t(0, 128, 1024)], "decode", "decode-token-count-mismatch"),
            ([t(0, 256, 0)], "decode", "decode-depth-mismatch"),                         # -d not applied
            ([t(0, 256, None)], "decode", "decode-depth-mismatch"),
        ]:
            self.assertEqual(check(tests, phase, 1024, 256), (None, [flag]))

    @staticmethod
    def bench_console(tests, policy6_khz=4742400):
        """A llama-bench launch's console as run_cell.run_once returns it: the sampler's CPU lines
        (policy6 read at policy6_khz), its memory reads, the engine's JSON, the exit line."""
        return ("CPUPOLICY policy0 3628800 0 1 2 3 4 5\nCPUPOLICY policy6 4742400 6 7\n"
                f"VmHWM:\t  400000 kB\nVmRSS:\t  380000 kB\nCpus_allowed_list:\t0-7\nCPUMAX 3628800 {policy6_khz}\n"
                "===ENGINE_OUTPUT===\n" + json.dumps(tests, indent=2) + "\nEXIT_CODE=0\n")

    def run_mocked_bench(self, consoles, backend=None, thermal=((0, "nominal"),) * 3, extra=(), temps=(31.0,) * 9):
        """run_cell.main on a llama.cpp native-benchmark-1024x256 row, runs=1, --launch-cooldown 120:
        consoles = {phase: console} (the launch's command picks it); every device read mocked."""
        tmp = tempfile.TemporaryDirectory(prefix="llama-bench-unit-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        model = folder / "model.gguf"
        model.write_bytes(b"offline fixture")
        argv = ["run_cell.py", "--runtime", "llama.cpp", "--model-id", "fixture/model", "--task",
                "native-benchmark-1024x256", "--runs", "1", "--file", str(model), "--out", str(folder),
                "--serial", "NEVER-CONNECT", "--launch-cooldown", "120"]
        if backend:
            argv += ["--backend", backend, "--engine-build", "b1"]
        argv += extra
        reads = iter(temps)

        def launch(cmd, *rest, **kw):
            return consoles["decode" if " -d 1024 " in cmd else "prefill"], 0, 371.0

        with patch.object(sys, "argv", argv), patch.dict(os.environ), \
             patch.object(cell, "ensure_model", return_value=("/fixture/model.gguf", str(model))), \
             patch.object(cell, "observed_engine", return_value=("b11721", "fixture-sha")), \
             patch.object(cell, "adb", return_value="present"), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "OFFLINE-FIXTURE"}), \
             patch.object(cell, "thermal_status", side_effect=list(thermal)), \
             patch.object(cell, "screen_conditions", return_value={"screen": "on-usb", "screenSource": "measured"}), \
             patch.object(cell, "battery", side_effect=lambda s: {"batteryLevel": 0.9, "batteryState": "charging", "temperatureC": next(reads)}), \
             patch.object(cell, "wait_cpu_uncapped", return_value=False) as cap_wait, \
             patch.object(cell.time, "sleep") as sleep, \
             patch.object(cell, "run_once", side_effect=launch) as run:
            os.environ.pop("BENCH_SESSION_DEADLINE", None)
            rc = cell.main()
        rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
        if rc == cell.TOO_WARM:
            return rc, rows, [c.args[0] for c in run.call_args_list], ""
        self.assertEqual(len(rows), 1)
        self.assertEqual(cap_wait.call_count, 2)                     # the cpu-cap wait before each launch
        self.assertEqual([c.args for c in sleep.call_args_list], [(120,)])   # the cooldown between them
        return rc, rows[0], [c.args[0] for c in run.call_args_list], (folder / rows[0]["provenance"]["rawLog"]).read_text()

    def test_a_pinned_cpu_run_names_its_command(self):
        # one record a launch, outside the round mode: the command says which threads were asked for (none)
        tmp = tempfile.TemporaryDirectory(prefix="pinned-cpu-unit-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        model = folder / "model.litertlm"
        model.write_bytes(b"offline fixture")
        argv = ["run_cell.py", "--runtime", "litert-lm", "--backend", "cpu", "--model-id", "fixture/model", "--task",
                "native-benchmark-1024x256", "--context-tokens", "2048", "--runs", "1", "--file", str(model), "--out", str(folder),
                "--serial", "NEVER-CONNECT"]
        with patch.object(sys, "argv", argv), \
             patch.object(cell, "ensure_model", return_value=("/fixture/model", str(model))), \
             patch.object(cell, "observed_engine", return_value=("v0.21.0", "fixture-sha")), \
             patch.object(cell, "adb", return_value="present"), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "OFFLINE-FIXTURE"}), \
             patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
             patch.object(cell, "screen_conditions", return_value={"screen": "on-usb", "screenSource": "measured"}), \
             patch.object(cell, "battery", return_value={"batteryLevel": 0.9, "batteryState": "charging", "temperatureC": 31.0}), \
             patch.object(cell, "wait_cpu_uncapped", return_value=False), \
             patch.object(cell, "run_once", return_value=(iteration(1024, 256, 38.0), 0, 512.0)) as run:
            cell.main()
        c = json.loads(next(folder.glob("*.json")).read_text())["conditions"]
        self.assertNotIn("roundIndex", c)
        self.assertNotIn("engineBuild", c)
        self.assertTrue(c["engineCommand"].startswith("./litert_lm_advanced_main --backend=cpu "), c["engineCommand"])
        self.assertIn(c["engineCommand"], run.call_args.args[0])
        self.assertNotIn("thread", c["engineCommand"])
        self.assertIs(c["speculativeDecoding"], False)

    def bench_test(self, p, g, d, rate, **fields):
        return {"n_prompt": p, "n_gen": g, "n_depth": d, "avg_ts": rate, "stddev_ts": 0.5, **fields}

    def test_llama_bench_run_is_two_launches_flat(self):
        # the flat build: prefill rate from the prefill launch, decode rate from the decode launch
        # at depth 1024, named in the harness stamp; both commands and each launch's cap reads in
        # the record; the decode launch's capped policy flags the run; its start off nominal makes
        # the run's start state
        consoles = {"prefill": self.bench_console([self.bench_test(1024, 0, 0, 495.5)]),
                    "decode": self.bench_console([self.bench_test(0, 256, 1024, 151.25)], policy6_khz=4000000)}
        rc, row, cmds, log = self.run_mocked_bench(consoles, thermal=[(0, "nominal"), (1, "light"), (1, "light")])
        self.assertEqual(rc, 0)   # a cap and a start state are conditions, not engine failures (cpu-cap-rule)
        self.assertEqual(cmds, ["./llama-bench -m /fixture/model.gguf -t 4 -p 1024 -n 0 -r 1 -o json",
                                "./llama-bench -m /fixture/model.gguf -t 4 -p 0 -n 256 -d 1024 -r 2 -o json"])
        m, c = row["metrics"], row["conditions"]
        self.assertEqual((m["promptTokensPerSecond"], m["promptTokenCount"], m["decodeTokensPerSecond"],
                          m["generatedTokenCount"], m["coldRun"]), (495.5, 1024, 151.25, 256, False))
        self.assertEqual(m["harnessStamp"], "2026-08-android-cli-v1+llama-bench-d1024")
        self.assertEqual([(x["phase"], x["engineCommand"]) for x in c["launches"]], list(zip(("prefill", "decode"), cmds)))
        self.assertEqual(c["launches"][1]["cooldownBeforeSeconds"], 120)
        self.assertNotIn("cooldownBeforeSeconds", c["launches"][0])
        self.assertEqual([x["cpuMaxFreqMHz"]["policy6"]["min"] for x in c["launches"]], [4742.4, 4000])
        self.assertEqual([bool(x["cpuCapped"]) for x in c["launches"]], [False, True])
        self.assertEqual([x["llamaBenchTests"][0]["n_depth"] for x in c["launches"]], [0, 1024])
        self.assertEqual(c["cpuMaxFreqMHz"]["policy6"], {"min": 4000, "start": 4000, "hw": 4742.4, "cpus": "6-7"})
        self.assertEqual(c["cpusAllowedList"], "0-7")
        self.assertIn("cpu-capped", c["protocolFlags"])
        self.assertEqual((m["initialThermalState"], c["thermalRawStatus"]), ("light", 1))
        self.assertEqual([x["initialThermalState"] for x in c["launches"]], ["nominal", "light"])
        self.assertNotIn("engineCommand", c)   # the flat build's record names its commands per launch
        self.assertEqual(log.count("===ENGINE_OUTPUT==="), 2)
        self.assertTrue(log.startswith("===LAUNCH 1/2 prefill===\n") and "\n===LAUNCH 2/2 decode===\n" in log)

    @patch.object(cell, "script_settings", lambda _: {"threads": 6, "GGML_HEXAGON_OPPOLL": "1"})    # b1 is in no registry
    def test_llama_bench_run_is_two_launches_side_build(self):
        # a GPU side build: its flags and env on both launches, the device read from both JSONs
        dev = {"devices": "GPUOpenCL", "backends": "OpenCL", "gpu_info": "Adreno", "n_gpu_layers": 99,
               "flash_attn": -1, "n_ubatch": 512}
        consoles = {"prefill": self.bench_console([self.bench_test(1024, 0, 0, 900.0, **dev)]),
                    "decode": self.bench_console([self.bench_test(0, 256, 1024, 40.0, **dev)])}
        rc, row, cmds, _ = self.run_mocked_bench(consoles, backend="gpu")
        self.assertEqual(rc, 0)
        side = f"{cell.ENGINES_DIR}/b1"
        self.assertEqual(cmds, [f"{side}/bin/llama-bench -m /fixture/model.gguf -t 6 -p 1024 -n 0 -r 1 -o json -ngl 99 "
                                "--device GPUOpenCL",
                                f"{side}/bin/llama-bench -m /fixture/model.gguf -t 6 -p 0 -n 256 -d 1024 -r 2 -o json -ngl 99 "
                                "--device GPUOpenCL"])
        c, env = row["conditions"], cell.launch_env(side, "gpu", "llama.cpp")
        self.assertEqual(row["runtime"], "llama.cpp-gpu")
        self.assertEqual([x["engineCommand"] for x in c["launches"]], [f"{env} {cmd}" for cmd in cmds])
        self.assertEqual(c["engineCommand"], f"{env} {cmds[0]} ; {env} {cmds[1]}")
        self.assertEqual(len(c["backendRegistered"]), 1)
        self.assertNotIn("protocolFlags", c)
        self.assertEqual((row["metrics"]["promptTokensPerSecond"], row["metrics"]["decodeTokensPerSecond"]), (900.0, 40.0))
        self.assertEqual(row["metrics"]["harnessStamp"], "2026-08-android-cli-v1+llama-bench-d1024")

    def test_a_battery_stop_holds_for_the_second_launch_of_a_run_too(self):
        consoles = {"prefill": self.bench_console([self.bench_test(1024, 0, 0, 495.5)]),
                    "decode": self.bench_console([self.bench_test(0, 256, 1024, 151.25)])}
        with patch.object(cell, "battery_wait", return_value="") as wait:
            rc, row, cmds, _ = self.run_mocked_bench(consoles, extra=["--battery-max", "36"], temps=(33.0, 35.5, 37.25))
        self.assertEqual((rc, len(cmds), [c.args[0] for c in wait.call_args_list]), (0, 2, [36]))
        c = row["conditions"]
        self.assertEqual((c["batteryMaxC"], c["batteryTemperatureInitialC"], c["batteryTemperatureFinalC"]), (36, 33.0, 37.25))
        self.assertEqual([x["batteryTemperatureC"] for x in c["launches"]], [33.0, 35.5])
        with patch.object(cell, "battery_wait", return_value="battery-39.0C-over-36C-after-15-min"):
            rc, rows, cmds, _ = self.run_mocked_bench(consoles, extra=["--battery-max", "36"])
        self.assertEqual((rc, rows, len(cmds)), (cell.TOO_WARM, [], 1))
        with patch.object(cell, "battery_wait") as wait:        # a row without the word: never waited for
            _, row, _, _ = self.run_mocked_bench(consoles)
        self.assertFalse(wait.called)
        self.assertNotIn("batteryMaxC", row["conditions"])

    def test_llama_bench_decode_off_its_depth_gives_no_decode_rate(self):
        consoles = {"prefill": self.bench_console([self.bench_test(1024, 0, 0, 495.5)]),
                    "decode": self.bench_console([self.bench_test(0, 256, 0, 190.0)])}
        rc, row, _, _ = self.run_mocked_bench(consoles)
        self.assertEqual(rc, 1)
        self.assertEqual(row["conditions"]["protocolFlags"], ["decode-depth-mismatch"])
        self.assertNotIn("decodeTokensPerSecond", row["metrics"])
        self.assertEqual(row["metrics"]["promptTokensPerSecond"], 495.5)

    def test_report_reads_android_layout_and_preserves_regimes(self):
        report = load_module("longctx_report", ROOT / "scripts/longctx_ab_report.py")
        _, rows = self.run_mocked_cell(TWO)
        _, control = self.run_mocked_cell("[ Prompt: 200.0 t/s | Generation: 20.0 t/s ]", runtime="llama.cpp")
        with tempfile.TemporaryDirectory(prefix="longctx-report-") as tmp:
            folder = Path(tmp) / "app-path-android"
            folder.mkdir()
            for i, row in enumerate(rows + control):
                (folder / f"{i}.json").write_text(json.dumps(row))
            (folder / "excluded.json.attempt1").write_text(json.dumps(rows[0]))
            loaded = report.load(tmp, TASK)
            self.assertEqual([r["regime"] for r in loaded], ["cold", "warm", "cold-process"])
            self.assertEqual([r["ctx"] for r in loaded], [4096] * 3)


class BatteryStop(unittest.TestCase):
    """battery-max=<C>, by the runner's own loop: a stand-in phone whose battery cools while it rests and warms with each launch."""
    LONG = "android litert-lm fixture/long native-benchmark-3072x256 backend=cpu runs=3 file=l.litertlm context-tokens=4096 battery-max=36"
    HELD = "android llama.cpp fixture/long native-benchmark-3072x256 runs=3 file=l.gguf battery-max=36"
    PLAIN = "android llama.cpp fixture/plain short-chat runs=3 file=p.gguf"

    def session(self, rows, room=30.0, heat=4.0, start=31.0, cools=0.2, deadline=float("inf"), verdicts=(), rounds=None, codes=None):
        """-> (exit code, [(seconds, battery at its start, the row's repo, runs)] of the launches, SKIPPED.txt's lines, looks at
        the battery). `room`: what the battery cools down to, by `cools` degrees a minute; `heat`: what a launch adds;
        `verdicts`: the gate's, in turn, then OK; `codes`: the exit codes of a row's launches by its repo, in turn, then 0."""
        world = dict(t=1000.0, temp=start, looks=0)
        verdicts, codes, launches = iter(verdicts), {k: iter(v) for k, v in (codes or {}).items()}, []

        def rest(seconds):
            world.update(t=world["t"] + seconds, temp=max(room, world["temp"] - cools * seconds / 60))

        def look(serial=None):
            world["looks"] += 1
            return {"temperatureC": world["temp"]}

        def launch(cmd):
            name = cmd[cmd.index("--model-id") + 1].split("/")[1]
            launches.append((world["t"], world["temp"], name, int(cmd[cmd.index("--runs") + 1])))
            world["t"] += 120
            world["temp"] += heat if name == "long" else 0.5
            return next(codes.get(name, iter(())), 0)
        clock = SimpleNamespace(time=lambda: world["t"], sleep=rest, strftime=lambda *a: "00:00:00", localtime=lambda *a: None)
        with tempfile.TemporaryDirectory(prefix="battery-stop-") as tmp, contextlib.redirect_stdout(io.StringIO()) as said, \
             contextlib.redirect_stderr(said), \
             patch.dict(os.environ, {"CAMPAIGN": "c", "BENCH_RAW_ROOT": tmp, "BENCH_TEST_LOCK_DIR": tmp}), \
             patch.object(sys, "argv", ["run_campaign.py", str(Path(tmp) / "x.cells")]), \
             patch.object(campaign, "time", clock), patch.object(device_probe, "time", clock), \
             patch.object(device_probe, "battery", side_effect=look), patch.object(campaign, "SERIAL", "FAKESELF"), \
             patch.object(campaign, "COOLDOWN", 120), patch.object(campaign, "GATE_COOLDOWN", 180), \
             patch.object(campaign, "LAUNCH_WALL", {}), patch.object(campaign, "GATE_DEADLINE", deadline), \
             patch.object(campaign, "thermal_status", return_value=(0, "nominal")), \
             patch.object(campaign, "gate_verdict", side_effect=lambda *a, **k: next(verdicts, "OK")), \
             patch.object(campaign.subprocess, "call", side_effect=launch):
            for name in ("ROUNDS", "BENCH_LOCK_DIR", "BENCH_SESSION_DEADLINE"):
                os.environ.pop(name, None)
            if rounds:
                os.environ["ROUNDS"] = rounds
            (Path(tmp) / "x.cells").write_text("\n".join(rows) + "\n")
            try:
                rc = campaign.main()
            except SystemExit as e:
                rc = f"{e.code}: {said.getvalue()}"
            out = Path(tmp) / "c" / "app-path-android" / "SKIPPED.txt"
            return rc, launches, out.read_text().splitlines() if out.exists() else [], world["looks"]

    def test_every_launch_starts_at_36_or_less(self):
        rc, launches, left, _ = self.session([self.LONG, self.PLAIN])
        self.assertEqual((rc, left, len(launches)), (0, [], 6))
        warm = [temp for _, temp, name, _ in launches if name == "long"]
        self.assertTrue(max(warm) <= 36, warm)
        # the same phone without the word: the battery climbs past it, and nothing looks at it
        rc, launches, left, looks = self.session([self.LONG.replace(" battery-max=36", ""), self.PLAIN], cools=0.0)
        self.assertEqual((rc, left, len(launches), looks), (0, [], 6, 0))
        self.assertTrue(launches[-1][1] > 36, launches)

    def test_a_phone_that_stays_warm_loses_the_row_after_15_minutes_and_nothing_else(self):
        rc, launches, left, _ = self.session([self.LONG, self.HELD, self.PLAIN], room=38.0, start=39.0)
        self.assertEqual((rc, [name for _, _, name, _ in launches]), (0, ["plain"] * 3))
        self.assertEqual(left, [
            "CELL_SKIP litert-lm-cpu fixture/long native-benchmark-3072x256 reason=battery-38.0C-over-36C-after-15-min",
            "CELL_SKIP llama.cpp fixture/long native-benchmark-3072x256 reason=battery-38.0C-over-36C-after-15-min"])
        # both rows' rest and wait before the first launch: 2 x (120 s + 15 min), then its own rest; no wait in a later round
        self.assertEqual([round(t - 1000) for t, *_ in launches], [2160, 2400, 2640])

    def test_a_row_stopped_on_its_way_says_how_many_runs_it_has(self):
        rc, launches, left, _ = self.session([self.LONG], heat=12.0, verdicts=["SHORT 1"])
        self.assertEqual((rc, len(launches)), (0, 1))
        self.assertTrue(left[0].endswith("-over-36C-after-15-min-with-1-of-3-runs-made"), left)

    def test_no_launch_ends_after_the_phone_has_to_go_back(self):
        end = 1000.0 + 25 * 60
        rc, launches, left, _ = self.session([self.LONG, self.HELD], deadline=end)
        self.assertEqual(rc, 0)
        self.assertTrue(launches and max(t + 120 for t, *_ in launches) <= end, launches)
        self.assertEqual(len(left), 2)
        for line in left:
            self.assertIn("no-time-left-before-the-phone-goes-back-with-", line)

    def test_the_gates_second_try_looks_at_the_battery_before_each_run(self):
        rc, launches, left, _ = self.session([self.LONG], heat=2.5, verdicts=["SPREAD 9"] * 3)
        self.assertEqual((rc, left, [n for *_, n in launches]), (0, [], [1] * 6))
        self.assertTrue(max(temp for _, temp, *_ in launches) <= 36, launches)
        plain = self.PLAIN.replace("fixture/plain", "fixture/other")
        _, launches, _, _ = self.session([plain], verdicts=["SPREAD 9"] * 3)
        self.assertEqual([n for *_, n in launches], [1, 1, 1, 3])       # any other row: one command, as before

    def test_a_run_stopped_between_its_two_launches_ends_the_row_and_is_no_failure(self):
        rc, launches, left, _ = self.session([self.HELD, self.PLAIN], codes={"long": [0, cell.TOO_WARM]})
        self.assertEqual((rc, sorted(name for _, _, name, _ in launches)), (0, ["long"] * 2 + ["plain"] * 3))    # whatever a round's order
        self.assertEqual(left, ["CELL_SKIP llama.cpp fixture/long native-benchmark-3072x256 "
                                "reason=battery-over-36C-between-the-two-launches-of-a-run-with-1-of-3-runs-made"])

    def test_the_round_mode_refuses_the_word(self):
        rc, launches, _, _ = self.session([self.LONG], rounds="2")
        self.assertIn("battery-max= is not read in round mode", rc)
        self.assertEqual(launches, [])


class PushPromptTests(unittest.TestCase):
    """push_prompt skips the transfer when the phone holds the same bytes."""

    def run_push(self, found, strict=False):
        calls = []

        def fake_adb(args, serial=None, **kw):
            calls.append(args)
            return found if args[0] == "shell" and "sha256sum" in args[1] else ""

        digest = cell.sha256_file(os.path.join(cell.ROOT, "prompts", "text", "short-chat.txt"))
        with patch.object(cell, "adb", side_effect=fake_adb), \
             patch.object(cell, "STRICT_SMOKE", strict):
            out = cell.push_prompt("short-chat", "SERIAL")
        return digest, calls, out

    def pushes(self, calls):
        return [c for c in calls if c[0] == "push"]

    def test_same_bytes_on_phone_is_not_pushed(self):
        digest = cell.sha256_file(os.path.join(cell.ROOT, "prompts", "text", "short-chat.txt"))
        _, calls, out = self.run_push(f"{digest}  /data/local/tmp/llmbench/prompts/short-chat.txt\n")
        self.assertEqual(self.pushes(calls), [])
        self.assertTrue(out[0].endswith("/prompts/short-chat.txt"))
        self.assertIsNotNone(out[1])

    def test_missing_or_different_is_pushed(self):
        for found in ("MISSING\n", "0" * 64 + "  /x\n", ""):
            _, calls, _ = self.run_push(found)
            self.assertEqual(len(self.pushes(calls)), 1, found)

    def test_strict_smoke_still_refuses_to_overwrite(self):
        with self.assertRaises(SystemExit):
            self.run_push("0" * 64 + "  /x\n", strict=True)
        _, calls, _ = self.run_push("MISSING\n", strict=True)
        self.assertEqual(len(self.pushes(calls)), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

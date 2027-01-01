#!/usr/bin/env python3
"""Offline checks of the runner on the rows whose two passes a program of the bench's makes: ONNX Runtime GenAI (ortgenai_run) and
ExecuTorch (et_llama_passes, et_gemma4_passes). The command, the records of a launch and what fails it. No phone and no engine;
what is read from the programs' output is checked in test_own_passes.py.

  python3 android/bench/test_own_passes_runner.py
"""
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.pop("BENCH_TWO_PASS", None)  # the default form is what this file checks
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parsers  # noqa: E402
import run_campaign as campaign  # noqa: E402
import run_cell as cell  # noqa: E402

DATA = pathlib.Path(__file__).resolve().parent / "testdata"
ORT_LOG = (DATA / "ortgenai/linux-x86_64-0.17.0-two-pass-qwen3-0.6b-short-chat.console.txt").read_text(encoding="utf-8")
ET = DATA / "executorch"
FULL = "CPUPOLICY policy0 4742400 0 1 2 3 4 5 6 7\nCPUMAX 4742400\nCPUTIME {:.6f}\n===ENGINE_OUTPUT===\n"
ORT_START, ET_START = 1798012629.0, 1791379685.0  # before the two logs' first times


def ort_console(rest=0.0, log=ORT_LOG):
    """The recorded launch, pass 2 moved to `rest` seconds after pass 1."""
    for old in (1798012639.613, 1798012639.979, 1798012645.914):
        log = log.replace(f"{old:.3f}", f"{old - 0.416 + rest:.3f}")
    return FULL.format(ORT_START) + log + "EXIT_CODE=0\n"


def et_console(rest=120.0, filled=19, threads=4):
    """Two passes in et_llama_passes' form, each with the output llama_main had on a Galaxy S26 (stored launch), the threads as
    asked for; filled = the positions pass 2's log says were filled after its prompt."""
    out, err = ((ET / f"s26-short-chat.{name}.txt").read_text(encoding="utf-8") for name in ("stdout", "stderr"))
    err = err.replace("num threads = 8", f"num threads = {threads}")
    at = err.index("I 00:00:01.221537")  # generate() begins here
    before, log = err[:at], err[at:]
    streams = ["", before]
    for n in (1, 2):
        start = 1791379687.045 + (n - 1) * (1.077 + rest)
        head = f"ET_PASS pass={n} passes=2 rest_s={int(rest) if n == 2 else 0} process_started_at=1791379686.000\n"
        tail = f"ET_PASS_END pass={n} started_at={start:.3f} first_token_at={start + 0.057:.3f} ended_at={start + 1.077:.3f}\n"
        streams[0] += head + out + ("" if out.endswith("\n") else "\n") + tail
        streams[1] += head + (log if n == 1 else log.replace("given pos_ 19", f"given pos_ {filled}")) + tail
    return FULL.format(ET_START) + streams[0] + "ET_PASSES_END passes=2\nEXIT_CODE=0\n", streams[1] + "ET_PASSES_END passes=2\n"


def et_inputs(folder):
    prompt = ET / "short-chat.qwen3-chat.txt"
    return {"runner": "llama_main", "promptText": prompt.read_text(encoding="utf-8"), "prompt": str(prompt), "promptSha256": "p",
            "promptManifest": {"hostPromptTokens": 19, "transformers": "x"}, "contextTokens": 2048, "contextSource": "recipe.json",
            "hfRepo": "Qwen/Qwen3-0.6B", "hfRevision": "0" * 40, "alias": "alias", "label": "8da4w", "exporter": "export_llm",
            "pte": str(folder / "model.bin"), "pteSha256": "m", "recipePath": "/r/x.recipe.json", "recipeSha256": "r",
            "tokenizer": "/r/tokenizer.json", "tokenizerSha256": "t"}


class Commands(unittest.TestCase):
    def test_the_two_engines_take_the_passes_and_the_rest(self):
        command, binary, _, context = cell.engine_command("onnxruntime-genai", "cpu", "/m/x", "short-chat", "/p/x.txt", 128, None, 2048,
                                                          two_pass=True)
        self.assertEqual((command, binary, context),
                         (f"{cell.ORTGENAI_DIR}/ortgenai_run -i /m/x --prompt_file /p/x.txt -g 128 -ml 2048 --passes 2 --rest 120",
                          f"{cell.ORTGENAI_FOLDER}/ortgenai_run", 2048))
        for model, program in (("Qwen3-0.6B-x.pte", "et_llama_passes"), ("gemma-4-E2B-it-x.pte", "et_gemma4_passes")):
            command, binary, _, _ = cell.engine_command("executorch", "xnnpack", f"/m/{model}", "short-chat", "/p/x.txt", 128, None,
                                                        2048, two_pass=True)
            self.assertEqual(binary, f"executorch-{cell.EXECUTORCH_TAG}/{program}")
            self.assertIn(f"exec ./{binary} --model_path=/m/{model} ", command)
            self.assertIn(" --max_new_tokens=128 --cpu_threads=4 --passes=2 --rest=120 2>", command)

    def test_one_pass_is_the_command_before(self):
        self.assertTrue(cell.engine_command("onnxruntime-genai", "cpu", "/m/x", "short-chat", "/p/x.txt", 128, None, 2048)[0]
                        .endswith("ortgenai_run -i /m/x --prompt_file /p/x.txt -g 128 -ml 2048"))
        command, binary, _, _ = cell.engine_command("executorch", "xnnpack", "/m/Qwen3-0.6B-x.pte", "short-chat", "/p/x.txt", 128, None, 2048)
        self.assertEqual(binary, f"executorch-{cell.EXECUTORCH_TAG}/llama_main")
        self.assertNotIn("--passes", command)

    def test_the_protocol_row_of_ort_has_the_tools_own_warm_up(self):
        args = ("onnxruntime-genai", "cpu", "/m/x", "native-benchmark-1024x256", None, None, None, 2048)
        self.assertIn(" -r 1 -w 0 -ml 2048", cell.engine_command(*args)[0])
        self.assertIn(" -r 1 -w 1 -ml 2048", cell.engine_command(*args, regime="warm")[0])
        with self.assertRaises(SystemExit):
            cell.engine_command("litert-lm", "npu", "/m/x.litertlm", *args[3:], regime="warm")
        cold, warm = (cell.engine_command("executorch", "xnnpack", "/m/Qwen3-0.6B-x.pte", *args[3:], regime=regime)[0]
                      for regime in ("cold", "warm"))
        self.assertEqual(warm, cold.replace("--decode_tokens=256", "--decode_tokens=256 --warmup").replace("/et_native_bench ", "/et_native_warm "))
        opts = {"file": "Qwen3-0.6B-x.pte", "backend": "xnnpack"}
        for more, program in (({}, "et_native_bench"), ({"regime": "warm"}, "et_native_warm")):
            self.assertEqual(cell.tool_in_own_folder("executorch", "o/m", args[3], {**opts, **more}),
                             f"{cell.DEV_DIR}/executorch-{cell.EXECUTORCH_TAG}/{program}")

    def test_one_digest_checks_both_presence_and_version(self):
        digest = "f" * 64
        pins = {"executorch": {"v1": {"et_native_warm_sha256": digest}}}
        with patch.object(cell, "adb", return_value=digest + "  binary") as adb:
            self.assertEqual(cell.observed_engine("executorch-v1/et_native_warm", pins, None), ("v1", digest))
            adb.assert_called_once()

    def test_native_warmup_must_match_the_task(self):
        line = "ET_NATIVE_BENCH_WARMUP prefill_tokens=1024 prefill_ms=1000 decode_steps=255 decode_ms=5000\n"
        end = "ET_NATIVE_BENCH_OK prefill_tokens=1024 generated_tokens=256 decode_forward_steps=255\n"
        for wrong in (line * 2 + end, end + line, line.replace("255", "254") + end,
                      line.replace("1024", "128") + end, line.replace("5000", "0") + end):
            self.assertIn("warmup-mismatch", parsers.parse_et_native_bench(wrong, "", 1024, 256, warm=True)["flags"])
        self.assertIn("warmup-iteration-not-asked-for", parsers.parse_et_native_bench(line, "", 1024, 256)["flags"])

    def test_a_model_without_an_executorch_runner_has_no_program(self):
        for task in ("short-chat", "native-benchmark-1024x256"):
            self.assertIsNone(cell.tool_in_own_folder("executorch", "own-export/x", task, {"file": "LFM3-1.7B-x.pte", "backend": "xnnpack"}))

    def test_the_job_asks_for_the_program_the_command_starts(self):
        qwen, gemma = "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte", "gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte"
        for runtime, backend, file, task in (("executorch", "xnnpack", qwen, "short-chat"), ("executorch", "xnnpack", gemma, "short-chat"),
                                             ("executorch", "xnnpack", qwen, "native-benchmark-1024x256"),
                                             ("onnxruntime-genai", "cpu", "x", "short-chat")):
            for two_pass in (True, False):
                with self.subTest(file=file, task=task, two_pass=two_pass), patch.object(cell, "TWO_PASS", two_pass):
                    binary = cell.engine_command(runtime, backend, f"/m/{file}", task, "/p/x.txt", 128, None, 2048,
                                                 two_pass=cell.counts_second_pass(runtime, task))[1]
                    self.assertEqual(cell.tool_in_own_folder(runtime, "o/m", task, {"file": file, "backend": backend}),
                                     f"{cell.DEV_DIR}/{binary}")

    def test_which_rows(self):
        for runtime in cell.OWN_PASS_RUNTIMES:
            self.assertTrue(cell.counts_second_pass(runtime, "short-chat"))
            self.assertFalse(cell.counts_second_pass(runtime, "native-benchmark-1024x256"))
            self.assertEqual(campaign.records_per_launch({"runtime": runtime, "task": "short-chat", "opts": {}}), 2)
            with patch.object(cell, "TWO_PASS", False):
                self.assertFalse(cell.counts_second_pass(runtime, "short-chat"))


class Folder(unittest.TestCase):
    def test_only_the_nightly_job_removes_it(self):
        cells = [{"runtime": "onnxruntime-genai", "model_id": "fixture/model", "opts": {"file": "x"}}] * 2
        for by, kept, removed in ((None, None, 0), ("", None, 0), ("person", None, 0), ("hand", None, 0),
                                  ("schedule", None, 1), ("by day", None, 1), ("schedule", "1", 0), ("by day", "1", 0)):
            env = {k: v for k, v in (("BENCH_JOB_BY", by), ("BENCH_ORTGENAI_KEEP_MODEL", kept)) if v is not None}
            with self.subTest(by=by, kept=kept), patch.dict(os.environ, env, clear=True), \
                    patch.object(campaign.atexit, "register") as registered:
                self.assertEqual(cell.ortgenai_folder_stays(), not removed)
                folders = campaign.keep_ortgenai_folders(cells, "NEVER-CONNECT")
                self.assertEqual(len(folders), 1)
                self.assertEqual([c.args for c in registered.call_args_list],
                                 [(cell.remove_ortgenai_folder, folders[0], "NEVER-CONNECT")] * removed)
                self.assertEqual(os.environ["BENCH_ORTGENAI_KEEP_MODEL"], "1")  # the cells of the campaign leave it alone


class Records(unittest.TestCase):
    def run_cell(self, runtime, console, stderr="", exit_code=0, rest=120):
        tmp = tempfile.TemporaryDirectory(prefix="own-passes-")
        self.addCleanup(tmp.cleanup)
        folder = pathlib.Path(tmp.name)
        (folder / "model.bin").write_bytes(b"offline fixture")
        ort = runtime == "onnxruntime-genai"
        if not ort:
            console += "\n===ENGINE_STDERR===\n" + stderr
        argv = ["run_cell.py", "--runtime", runtime, "--model-id", "fixture/model", "--task", "short-chat", "--runs", "1",
                "--file", "x", "--out", str(folder), "--serial", "NEVER-CONNECT", "--backend", "cpu" if ort else "xnnpack",
                "--context-tokens", "2048", *([] if ort else ["--recipe", "alias"])]
        files = {"model.onnx": {"sha256": "f" * 64, "bytes": 7}}
        with contextlib.ExitStack() as patches, contextlib.redirect_stdout(io.StringIO()) as printed:
            launch = None
            for name, what in (
                    ("ortgenai_present", {"return_value": True}), ("resolve_ortgenai_folder", {"return_value": (str(folder), files)}),
                    ("push_ortgenai_folder", {}), ("remove_ortgenai_folder", {}),
                    ("ensure_model", {"return_value": (f"{cell.DEV_DIR}/models/fixture_Qwen3-0.6B-x.pte", str(folder / "model.bin"))}),
                    ("push_prompt", {"return_value": (f"{cell.DEV_DIR}/prompts/short-chat.txt", 128)}), ("push_exact", {}),
                    ("observed_engine", {"return_value": ("fixture-tag", "fixture-sha")}), ("adb", {"return_value": "present"}),
                    ("device_info", {"return_value": {"systemName": "Android", "modelIdentifier": "OFFLINE-FIXTURE"}}),
                    ("thermal_status", {"return_value": (0, "nominal")}),
                    ("screen_conditions", {"return_value": {"screen": "on-usb", "screenSource": "measured"}}),
                    ("battery", {"return_value": {"batteryLevel": 1.0, "batteryState": "charging", "temperatureC": 27.5}}),
                    ("run_once", {"return_value": (console, exit_code, 512.0)})):
                mock = patches.enter_context(patch.object(cell, name, **what))
                launch = mock if name == "run_once" else launch
            patches.enter_context(patch.object(cell, "SECOND_PASS_REST", rest))
            patches.enter_context(patch.object(cell.ortgenai_recipe, "lookup", return_value={"label": "INT4"}))
            patches.enter_context(patch.object(parsers, "executorch_inputs", return_value=et_inputs(folder)))
            patches.enter_context(patch.object(cell.atexit, "register"))
            patches.enter_context(patch.object(sys, "argv", argv))
            rc = cell.main()
        rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*_iter*.json"))]
        texts = [(folder / r["provenance"]["decodedText"]).read_text() for r in rows]
        return SimpleNamespace(rc=rc, rows=rows, texts=texts, launch=launch, printed=printed.getvalue())

    def check_shape(self, ran, rest):
        self.assertEqual(ran.rc, 0, ran.printed)
        self.assertEqual(len(ran.rows), 2)
        self.assertEqual([r["metrics"]["coldRun"] for r in ran.rows], [True, False])
        self.assertEqual([r["conditions"]["iterationIndex"] for r in ran.rows], [1, 2])
        self.assertEqual(ran.texts[0], ran.texts[1])
        self.assertEqual(["startToFirstWordMS" in r["metrics"] for r in ran.rows], [True, False])
        self.assertAlmostEqual(ran.rows[1]["conditions"]["restBeforePassSeconds"], rest, delta=0.1)
        for r in ran.rows:
            c = r["conditions"]
            self.assertEqual((c["countedPass"], c["restBeforeSecondPassSeconds"], c["contextTokens"]), (2, rest, 2048))
            self.assertEqual(c["protocolFlags"], [])
            self.assertEqual(c["textCheck"]["status"], "PASS")
            self.assertEqual(c["cpuMaxFreqPassMHz"]["policy0"]["min"], 4742.4)
            self.assertGreater(c["loadSeconds"], 0)
            self.assertTrue(r["metrics"]["harnessStamp"].endswith("+two-pass"), r["metrics"]["harnessStamp"])

    def test_ort_writes_a_record_per_pass(self):
        ran = self.run_cell("onnxruntime-genai", ort_console(rest=120))
        self.check_shape(ran, 120)
        first, second = ran.rows
        self.assertIn("decode=21.396", ran.printed)
        self.assertEqual([r["metrics"]["decodeTokensPerSecond"] for r in ran.rows], [20.244, 21.396])
        self.assertEqual([r["conditions"]["engineReport"]["prefill_ms"] for r in ran.rows], [341.025, 365.486])
        for r in ran.rows:      # the question's wait holds the making of the generator, the engine's own first token does not
            report = r["conditions"]["engineReport"]
            self.assertAlmostEqual(r["metrics"]["questionToFirstTokenMS"], report["generator_ms"] + report["ttft_ms"], places=3)
            self.assertEqual(r["metrics"]["firstTokenLatencyMS"], report["ttft_ms"])
        self.assertAlmostEqual(first["metrics"]["startToFirstWordMS"], 3923.0, delta=1)
        self.assertEqual(first["conditions"]["startToFirstWordBasis"], "the engine's first token")
        self.assertEqual(len(second["conditions"]["engineLibraries"]), 2)
        self.assertEqual(ran.launch.call_args.args[3], 2 * 1800 + 120)

    def test_executorch_writes_a_record_per_pass(self):
        console, stderr = et_console()
        ran = self.run_cell("executorch", console, stderr)
        self.check_shape(ran, 120)
        for r in ran.rows:
            m, c = r["metrics"], r["conditions"]
            self.assertAlmostEqual(m["decodeTokensPerSecond"], 127 / 1.020, delta=0.01)
            self.assertAlmostEqual(m["promptTokensPerSecond"], 19 / 0.057, delta=0.01)
            self.assertEqual((c["executorchRunner"], c["passProgram"], c["cpuThreads"]), ("llama_main", "et_llama_passes", 4))
            self.assertEqual(r["provenance"]["definitions"], parsers.EXECUTORCH_DEFINITIONS["et_llama_passes"])
            self.assertEqual(c["warm"], not m["coldRun"])
            self.assertAlmostEqual(m["questionToFirstTokenMS"], 57, delta=1)    # the call to the first token
            self.assertGreater(m["memoryPeakEngineReportedMB"], 1000)
        self.assertAlmostEqual(ran.rows[0]["metrics"]["startToFirstWordMS"], 2102.0, delta=1)
        self.assertEqual(ran.launch.call_args.args[1], f"executorch-{cell.EXECUTORCH_TAG}/et_llama_passes")

    def test_what_fails_a_launch(self):
        def flags(ran):
            self.assertEqual(ran.rc, 1)
            self.assertEqual(len(ran.rows), 2)
            return ran.rows[1]["conditions"]["protocolFlags"]
        cut = ORT_LOG[:ORT_LOG.index("ORTGENAI_PASS pass=2")]
        ran = self.run_cell("onnxruntime-genai", ort_console(log=cut), exit_code=1)
        self.assertEqual(flags(ran)[:3], ["two-pass-launch-failed", "benchmark-iteration-count-1-expected-2", "engine-exit-1"])
        self.assertNotIn("decodeTokensPerSecond", ran.rows[1]["metrics"])
        self.assertNotIn("engineReport", {k for k, v in ran.rows[1]["conditions"].items() if v})
        self.assertEqual(flags(self.run_cell("onnxruntime-genai", ort_console(rest=3))), ["rest-between-passes-not-kept"])
        first, second = ORT_LOG.split("ORTGENAI_PASS pass=2")
        for tokens, wrong in ((9, ["reply-tokens-differ-between-passes"]), (127, [])):  # one less is a way of counting
            console = ort_console(120, first + "ORTGENAI_PASS pass=2" + second.replace("gen_tokens=128 ", f"gen_tokens={tokens} ")
                                  .replace("seq_tokens=147 ", f"seq_tokens={19 + tokens} "))
            ran = self.run_cell("onnxruntime-genai", console)
            self.assertEqual((ran.rc, ran.rows[1]["conditions"].get("protocolFlags")), (int(bool(wrong)), wrong), tokens)
        self.assertEqual(flags(self.run_cell("executorch", *et_console(filled=38))), ["iteration-2-not-from-an-empty-cache"])
        console, log = et_console()
        first, second = console.split("ET_PASS pass=2")
        short = first + "ET_PASS pass=2" + second.replace('"generated_tokens":127', '"generated_tokens":9')
        self.assertIn("reply-tokens-differ-between-passes", flags(self.run_cell("executorch", short, log)))
        console, _ = et_console()  # the log did not come: nothing says how full the cache was
        silent = flags(self.run_cell("executorch", console, ""))
        self.assertEqual(silent[:2], ["iteration-1-empty-cache-witness-missing", "iteration-2-empty-cache-witness-missing"])
        self.assertEqual(flags(self.run_cell("executorch", *et_console(threads=8))), ["cpu-threads-mismatch"])
        dead = self.run_cell("executorch", FULL.format(ET_START) + "EXIT_CODE=1\n", "E 00:00:00.1 no model\n", exit_code=1)
        self.assertEqual(flags(dead)[:3], ["two-pass-launch-failed", "benchmark-iteration-count-0-expected-2", "engine-exit-1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

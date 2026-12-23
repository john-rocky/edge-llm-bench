#!/usr/bin/env python3
"""Offline checks of the runner on the rows whose two passes a program of the bench's makes: ONNX Runtime GenAI (ortgenai_run). The
command, the records of a launch and what fails it. No phone and no engine; what is read from the program's output is checked in
test_own_passes.py.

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
ORT_START = 1798012629.0  # before the log's first time


def ort_console(rest=0.0, log=ORT_LOG):
    """The recorded launch, pass 2 moved to `rest` seconds after pass 1."""
    for old in (1798012639.613, 1798012639.979, 1798012645.914):
        log = log.replace(f"{old:.3f}", f"{old - 0.416 + rest:.3f}")
    return FULL.format(ORT_START) + log + "EXIT_CODE=0\n"


def et_inputs(folder):
    prompt = ET / "short-chat.qwen3-chat.txt"
    return {"runner": "llama_main", "promptText": prompt.read_text(encoding="utf-8"), "prompt": str(prompt), "promptSha256": "p",
            "promptManifest": {"hostPromptTokens": 19, "transformers": "x"}, "contextTokens": 2048, "contextSource": "recipe.json",
            "hfRepo": "Qwen/Qwen3-0.6B", "hfRevision": "0" * 40, "alias": "alias", "label": "8da4w", "exporter": "export_llm",
            "pte": str(folder / "model.bin"), "pteSha256": "m", "recipePath": "/r/x.recipe.json", "recipeSha256": "r",
            "tokenizer": "/r/tokenizer.json", "tokenizerSha256": "t"}


class Commands(unittest.TestCase):
    def test_the_program_takes_the_passes_and_the_rest(self):
        command, binary, _, context = cell.engine_command("onnxruntime-genai", "cpu", "/m/x", "short-chat", "/p/x.txt", 128, None, 2048,
                                                          two_pass=True)
        self.assertEqual((command, binary, context),
                         (f"{cell.ORTGENAI_DIR}/ortgenai_run -i /m/x --prompt_file /p/x.txt -g 128 -ml 2048 --passes 2 --rest 120",
                          f"{cell.ORTGENAI_FOLDER}/ortgenai_run", 2048))

    def test_one_pass_is_the_command_before(self):
        self.assertTrue(cell.engine_command("onnxruntime-genai", "cpu", "/m/x", "short-chat", "/p/x.txt", 128, None, 2048)[0]
                        .endswith("ortgenai_run -i /m/x --prompt_file /p/x.txt -g 128 -ml 2048"))

    def test_the_protocol_row_of_ort_has_the_tools_own_warm_up(self):
        args = ("onnxruntime-genai", "cpu", "/m/x", "native-benchmark-1024x256", None, None, None, 2048)
        self.assertIn(" -r 1 -w 0 -ml 2048", cell.engine_command(*args)[0])
        self.assertIn(" -r 1 -w 1 -ml 2048", cell.engine_command(*args, regime="warm")[0])
        with self.assertRaises(SystemExit):
            cell.engine_command("executorch", "xnnpack", "/m/Qwen3-0.6B-x.pte", *args[3:], regime="warm")

    def test_which_rows(self):
        for runtime in cell.OWN_PASS_RUNTIMES:
            self.assertTrue(cell.counts_second_pass(runtime, "short-chat"))
            self.assertFalse(cell.counts_second_pass(runtime, "native-benchmark-1024x256"))
            self.assertEqual(campaign.records_per_launch({"runtime": runtime, "task": "short-chat", "opts": {}}), 2)
            with patch.object(cell, "TWO_PASS", False):
                self.assertFalse(cell.counts_second_pass(runtime, "short-chat"))


class Records(unittest.TestCase):
    def run_cell(self, runtime, console, stderr="", exit_code=0, rest=120):
        tmp = tempfile.TemporaryDirectory(prefix="own-passes-")
        self.addCleanup(tmp.cleanup)
        folder = pathlib.Path(tmp.name)
        (folder / "model.bin").write_bytes(b"offline fixture")
        ort = runtime == "onnxruntime-genai"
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
                    ("executorch_binary_on_device", {}), ("executorch_stderr", {"return_value": stderr}),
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


if __name__ == "__main__":
    unittest.main(verbosity=2)

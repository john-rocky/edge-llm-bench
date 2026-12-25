#!/usr/bin/env python3
"""Offline checks of the programs that run a prompt several times in one process: ONNX Runtime GenAI (ortgenai_run --passes,
android/ortgenai/) and ExecuTorch (et_llama_passes, et_gemma4_passes, android/executorch/). What is read from a launch, and what is
flagged. No phone and no engine.

  python3 android/bench/test_own_passes.py
"""
import os
import pathlib
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parsers  # noqa: E402

DATA = pathlib.Path(__file__).resolve().parent / "testdata"
# ortgenai_run --passes 2 on a Linux host (GenAI 0.17.0, ONNX Runtime 1.30.0, Qwen3 0.6B, one thread); only the folders of the
# ORTGENAI_LIBS lines were changed, to a phone's
ORT_LOG = (DATA / "ortgenai/linux-x86_64-0.17.0-two-pass-qwen3-0.6b-short-chat.console.txt").read_text(encoding="utf-8")
ET = DATA / "executorch"


def ort(console, context=2048, budget=128, expected=2):
    return parsers.ortgenai_two_pass_results(console, context, budget, expected)


class OrtGenAI(unittest.TestCase):
    def test_both_passes_are_read_apart(self):
        iterations, checks, passes, launch = ort(ORT_LOG)
        self.assertEqual(checks, {"invalidDecodeCount": 0, "protocolFlags": []})
        self.assertEqual([m["promptTokenCount"] for m in iterations], [19, 19])
        self.assertEqual([m["generatedTokenCount"] for m in iterations], [128, 128])
        # prompt clock = the start of the prompt pass to its scores; the pick of the first token is not in it
        for one, prefill_ms, rate in zip(passes, (341.025, 365.486), (20.244, 21.396)):
            self.assertAlmostEqual(one["metrics"]["promptTokensPerSecond"], 19 / prefill_ms * 1000, delta=0.01)
            self.assertAlmostEqual(one["metrics"]["decodeTokensPerSecond"], rate, delta=0.01)
        self.assertEqual(passes[0]["reply"], passes[1]["reply"])
        self.assertTrue(passes[1]["reply"].startswith("<think>\nOkay, the user is asking"))
        self.assertEqual(launch, {"startedAt": 1798012629.562, "readyAt": 1798012631.731, "firstWordAt": 1798012632.923,
                                  "why": "ok"})
        # the wall times of a pass are the clock's own: start to first token is ttft_ms
        for one in passes:
            self.assertAlmostEqual((one["firstTokenAt"] - one["startedAt"]) * 1000, one["report"]["ttft_ms"], delta=1.1)
        self.assertGreater(passes[1]["startedAt"], passes[0]["endedAt"])

    def test_one_pass_reads_as_it_did(self):
        block = ORT_LOG[ORT_LOG.index("ORTGENAI prompt_tokens="):ORT_LOG.index("ORTGENAI_PASS pass=2")]
        metrics, report, libraries, reply = parsers.parse_ortgenai(block)
        first = ort(ORT_LOG)[2][0]
        self.assertEqual((metrics, report, libraries, reply),
                         (first["metrics"], first["report"], first["libraries"], first["reply"]))
        self.assertEqual(parsers.parse_ortgenai_passes(block)[0], [])

    def test_a_launch_that_was_cut(self):
        cut = ORT_LOG[:ORT_LOG.index("ORTGENAI_PASS pass=2")]
        iterations, checks, _, launch = ort(cut)
        self.assertEqual(len(iterations), 1)
        self.assertEqual(launch["why"], "the launch was cut")
        self.assertEqual(checks["protocolFlags"], ["two-pass-launch-failed", "benchmark-iteration-count-1-expected-2"])
        self.assertEqual(ort("")[1]["protocolFlags"], ["two-pass-launch-failed", "benchmark-iteration-count-0-expected-2"])

    def test_what_is_wrong_in_a_pass_is_flagged(self):
        at = ORT_LOG.index("ORTGENAI_PASS pass=2")
        head, second = ORT_LOG[:at], ORT_LOG[at:]
        # the second pass went on from the first one's sequence
        kept = head + second.replace("seq_tokens=147", "seq_tokens=294")
        self.assertEqual(ort(kept)[1]["protocolFlags"], ["iteration-2-not-from-an-empty-cache"])
        # an EOS is counted as generated and is not in the sequence
        eos = head + second.replace("stop=budget", "stop=eos").replace("seq_tokens=147", "seq_tokens=146")
        self.assertEqual(ort(eos)[1]["protocolFlags"], [])
        fewer = head + second.replace("prompt_tokens=19", "prompt_tokens=18").replace("seq_tokens=147", "seq_tokens=146")
        self.assertEqual(ort(fewer)[1]["protocolFlags"], ["prompt-tokens-differ-between-passes"])
        self.assertEqual(ort(ORT_LOG, context=4096)[1]["protocolFlags"],
                         ["allocation-witness-mismatch"])
        self.assertEqual(ort(ORT_LOG, budget=100)[1]["protocolFlags"],
                         ["iteration-1-output-budget-exceeded", "iteration-2-output-budget-exceeded"])
        self.assertEqual(ort(head + second.replace("decode_tps=21.396", "decode_tps=-"))[1]["protocolFlags"],
                         ["iteration-2-incomplete-metrics"])

class ExecuTorch(unittest.TestCase):
    """The output of et_llama_passes and et_gemma4_passes: recorded on Linux x64, v1.5.1 (testdata/executorch)."""

    def read(self, name, runner, expected=2, logged=True, log=None):
        out, err = ((ET / f"{name}.{x}.txt").read_text(encoding="utf-8") for x in ("stdout", "stderr"))
        prompt = (ET / "short-chat.qwen3-chat.txt").read_text(encoding="utf-8") if runner == "llama_main" else None
        return parsers.executorch_two_pass_results(out, err if log is None else log(err), runner, prompt, 2048, 128, expected, logged)

    def test_both_passes_are_read_apart(self):
        for name, runner in (("linux-x86_64-two-pass-qwen3-0.6b-short-chat", "llama_main"),):
            iterations, checks, passes, launch = self.read(name, runner)
            self.assertEqual((len(iterations), checks["protocolFlags"], launch["why"]), (2, [], "ok"), name)
            self.assertEqual(passes[0]["reply"], passes[1]["reply"])
            self.assertGreater(len(passes[0]["reply"]), 100)
            for one in passes:
                self.assertEqual(one["metrics"]["generatedTokenCount"], 127 if runner == "llama_main" else 128)  # llama_main counts the steps after the first
                self.assertGreater(one["endedAt"], one["firstTokenAt"])
                self.assertGreater(one["firstTokenAt"], one["startedAt"])
            self.assertNotEqual(passes[0]["metrics"]["promptTokensPerSecond"], passes[1]["metrics"]["promptTokensPerSecond"])
            self.assertAlmostEqual(passes[1]["startedAt"] - passes[0]["endedAt"], 3, delta=0.2)  # --rest=3

    def test_the_log_has_to_say_that_the_cache_was_empty(self):
        name = "linux-x86_64-two-pass-qwen3-0.6b-short-chat"
        full = self.read(name, "llama_main", log=lambda err: err[::-1].replace("given pos_ 19"[::-1], "given pos_ 166"[::-1], 1)[::-1])
        self.assertEqual(full[1]["protocolFlags"], ["iteration-2-not-from-an-empty-cache"])
        silent = self.read(name, "llama_main", log=lambda err: "")
        self.assertEqual(silent[1]["protocolFlags"], ["iteration-1-empty-cache-witness-missing", "iteration-2-empty-cache-witness-missing"])

    def test_a_build_without_the_log(self):
        """The Mac's release build prints the lines of the passes and nothing of the library's log."""
        only = lambda err: "".join(line for line in err.splitlines(True) if line.startswith("ET_PASS"))  # noqa: E731
        _, checks, passes, _ = self.read("linux-x86_64-two-pass-qwen3-0.6b-short-chat", "llama_main", logged=False, log=only)
        self.assertEqual((checks["protocolFlags"], len(passes)), ([], 2))

    def test_a_launch_that_was_cut(self):
        out = (ET / "linux-x86_64-two-pass-qwen3-0.6b-short-chat.stdout.txt").read_text(encoding="utf-8")
        cut = out[:out.index("ET_PASS pass=2")]
        iterations, checks, _, launch = parsers.executorch_two_pass_results(cut, "", "llama_main", None, 2048, 128, 2, False)
        self.assertEqual((len(iterations), launch["why"]), (1, "the launch was cut"))
        self.assertTrue(checks["protocolFlags"])


class Definitions(unittest.TestCase):
    def test_a_pass_is_not_described_as_the_makers_warm_up(self):
        doc = (pathlib.Path(__file__).resolve().parents[2] / "docs/executorch-arm-v1.md").read_text(encoding="utf-8")
        for runner, program in parsers.EXECUTORCH_PASS_PROGRAMS.items():
            if runner == parsers.EXECUTORCH_NATIVE_RUNNER:
                continue  # the warm-up is unmeasured
            maker, own = (parsers.EXECUTORCH_DEFINITIONS[name].split("\n") for name in (runner, program))
            changed = [line for line in own if line not in maker]
            self.assertEqual([line.split(" ")[0] for line in changed],
                             ["cold", "questionToFirstTokenMS"] + ["Clock:"] * (runner == "gemma4_e2e_runner"), program)
            self.assertIn(f"pass 1 of an {program} process", changed[0])
            self.assertFalse([word for word in ("--warmup", "no warm regime", "10 ms resolution") if word in "\n".join(own)])
            self.assertEqual([line for line in maker + own if line not in doc], [], "docs/executorch-arm-v1.md holds them word for word")


if __name__ == "__main__":
    unittest.main(verbosity=2)

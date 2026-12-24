"""Every engine that can guess ahead with a second, smaller model (speculative decoding) is told not to, and the record says so.

The engines' own default is off today. These tests hold the command and the record to it whatever a later release's default is.
"""
import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [os.path.join(ROOT, "android", "bench"), os.path.join(ROOT, "scripts")]
import count_moves  # noqa: E402
import run_cell as cell  # noqa: E402
import run_windows_matrix as windows  # noqa: E402

LITERT, LLAMA = "--speculative_decoding=off", "--spec-type none"
TEXTS = ("short-chat", "long-context-1024-gen256")
NATIVE = "native-benchmark-1024x256"


def command(runtime, backend, task, build=None, **kw):
    folder = f"{cell.ENGINES_DIR}/{build}" if build else None
    context = None if backend == "npu" and runtime == "litert-lm" else 2048      # an NPU file's own
    return cell.engine_command(runtime, backend, "/m/x.bin", task, "/p.txt", 256, None, context, engine_dir=folder,
                               engine_build=build, **kw)[0]


@patch.object(cell, "script_settings", new=lambda _: {"threads": 4, "GGML_HEXAGON_OPPOLL": None})     # these builds need no entry
class GuessingOff(unittest.TestCase):
    def test_litert_lm_is_told_off_in_every_row(self):
        for backend, build in (("cpu", None), ("gpu", None), ("cpu", "v0.21.0"), ("gpu", "v0.19.0"), ("npu", "v0.21.0-npu")):
            for task in (*TEXTS, NATIVE):
                with self.subTest(backend=backend, build=build, task=task):
                    self.assertEqual(command("litert-lm", backend, task, build).split().count(LITERT), 1)
        self.assertEqual(command("litert-lm", "gpu", NATIVE, regime="warm").split().count(LITERT), 1)

    def test_llama_cpp_is_told_off_where_it_could(self):
        for backend, build in ((None, None), (None, "b13642"), ("gpu", "b13642-snapdragon"), ("npu", "b11469")):
            for task in TEXTS:
                with self.subTest(backend=backend, build=build, task=task):
                    self.assertEqual(command("llama.cpp", backend, task, build).count(LLAMA), 1)
            # llama-bench has no such option and refuses unknown words
            self.assertNotIn("--spec", command("llama.cpp", backend, NATIVE, build, bench_phase="decode"))

    def test_an_older_build_gets_no_word_it_would_refuse(self):
        for runtime, backend, build in (("litert-lm", "gpu", "v0.18.1"), ("litert-lm", "cpu", "v0.9.0"), ("litert-lm", "gpu", "own-build"),
                                        ("llama.cpp", None, "b8999"), ("llama.cpp", "gpu", "own-build")):
            with self.subTest(runtime=runtime, build=build):
                text = command(runtime, backend, "short-chat", build)
                self.assertNotIn("spec", text)
                self.assertEqual(cell.guessing_conditions(text), {})

    def test_the_record_says_it_from_the_command_that_ran(self):
        for runtime, backend in (("litert-lm", "gpu"), ("llama.cpp", None)):
            self.assertEqual(cell.guessing_conditions(command(runtime, backend, "short-chat")), {"speculativeDecoding": False})
        self.assertEqual(cell.guessing_conditions(command("llama.cpp", None, NATIVE, bench_phase="decode")), {})
        self.assertEqual(cell.guessing_conditions(None), {})
        with open(os.path.join(ROOT, "schema", "result.v1.json"), encoding="utf-8") as fh:
            self.assertTrue("speculativeDecoding" in json.load(fh)["properties"]["conditions"]["properties"])

    def test_windows_runs_the_same_words(self):
        for row, want in ((windows.WinRow(0, "litert-lm", "gpu", "m/x", "short-chat", 1, 2048, False, "litert-lm-gpu"), [LITERT]),
                          (windows.WinRow(1, "llama.cpp", "", "m/x", "short-chat", 1, 2048, False, "llama.cpp"), LLAMA.split())):
            words = windows.lab_args(row, "x", 128)
            self.assertEqual([w for w in words if "spec" in w or w == "none"], want)

    def test_saying_it_is_no_change_of_settings(self):
        for old in ("./litert_lm_advanced_main --backend=gpu --async=false", "./llama-cli -m x -st"):
            flag = LITERT if "litert" in old else LLAMA
            self.assertEqual(count_moves.command(f"{old} {flag}"), count_moves.command(old))
            self.assertEqual(count_moves.command(f"{old} {flag} --num_iterations=2"), count_moves.command(f"{old} --num_iterations=2"))
        on = "./litert_lm_advanced_main --speculative_decoding=on"
        self.assertEqual(count_moves.command(on), on)


if __name__ == "__main__":
    unittest.main()

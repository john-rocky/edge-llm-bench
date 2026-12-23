#!/usr/bin/env python3
"""What no_winner.py says before a comparison runs, held against the rules that the report applies at its end."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare
import compare_starts
import mac_program
import model_files
import model_list
import no_winner
import render_leaderboard

LITERT = {"runtime": "litert-lm", "model_id": "org/m", "bytes": 1_000_000_000}
LLAMA = {"runtime": "llama.cpp", "model_id": "org/m-gguf", "bytes": 1_000_000_000}
MLX = {"runtime": "mlx-swift", "model_id": "org/m-mlx", "bytes": 1_000_000_000}


class NoWinnerTest(unittest.TestCase):
    def whys(self, *args, **facts):
        return [(one.of, one.why) for one in no_winner.beforehand(*args, **facts)]

    def test_nothing_is_said_where_an_engine_can_be_named(self):
        for platform in ("mac", "linux-cpu", "windows", "ios"):
            self.assertEqual(self.whys(platform, [LITERT, LLAMA]), [])
        self.assertEqual(self.whys("linux-cpu", [dict(LITERT, fixed_context=1280), LLAMA]), [])
        self.assertEqual(self.whys("linux-cpu", [LITERT, dict(LLAMA, bytes=2e10)]), [])  # there the engines take turns

    def test_one_reason_about_all_stands_alone(self):
        heavy = [dict(LITERT, bytes=2e10), dict(LLAMA, bytes=2e10)]
        for platform, files, facts, why in (
                ("linux-cpu", heavy, dict(starts=1), "one start does not show who is faster"),
                ("android", [LITERT, LLAMA], {}, "cannot do that on an Android phone yet"),
                ("mac", [LLAMA, MLX], {}, "it has no file with these bits"),
                ("mac", heavy, {}, "12 GB or more heats the Mac"),
                ("mac", [LITERT, dict(LLAMA, bytes=12e9)], {}, "12 GB or more heats the Mac"),
                ("linux-cpu", [dict(LITERT, fixed_context=1279), LLAMA], {}, "made for 1,279 tokens and the benchmark needs 1,280")):
            with self.subTest(why=why):
                (of, found), = self.whys(platform, files, **facts)
                self.assertEqual(of, "")
                self.assertIn(why, found)

    def test_a_reason_about_one_pair_names_it(self):
        found = no_winner.beforehand("mac", [LITERT, dict(LLAMA, bytes=12e9), MLX])
        self.assertEqual(no_winner.lines(found, "Never shown."), [
            "No faster engine will be named for LiteRT-LM and llama.cpp: a model file of 12 GB or more heats the Mac, and the engines do not "
            "take turns here."])
        on_cpu = {"runtime": "executorch", "backend": "xnnpack", "model_id": "org/m-et", "bytes": 1e9}
        (of, why), = self.whys("mac", [LITERT, LLAMA, on_cpu])
        self.assertEqual((of, why), ("LiteRT-LM and ExecuTorch", "one of them runs on the CPU and the other on the GPU"))

    def test_what_to_type_stands_once(self):
        quick = no_winner.beforehand("linux-cpu", starts=1)
        self.assertEqual(no_winner.lines(quick, "Another model."), [
            "No faster engine will be named for this: each engine starts once for a task, and one start does not show who is faster. "
            f"Without --quick each engine starts {compare_starts.STARTS} times."])
        self.assertTrue(no_winner.lines(no_winner.beforehand("mac", [LLAMA, MLX]), "Another model.")[0].endswith(" bits. Another model."))

    def test_the_mac_s_program(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "yardstick"
            program = mac_program.Program(path, None, "release")
            self.assertIsNone(mac_program.keeps_the_model(program))  # no file
            for content, keeps in ((b"", None), (b"\0yardstick\0", False), (b"\0+litert-one-engine\0", True)):
                path.write_bytes(content)
                self.assertIs(mac_program.keeps_the_model(program), keeps)
                found = self.whys("mac", [LITERT, LLAMA], program=program)
                self.assertEqual([of for of, _ in found], ["the engines' own benchmark"] if keeps is False else [])

    def test_two_files_of_one_engine(self):
        """An old and a new file run in the same way, so a program that loads LiteRT-LM's model again keeps nobody from naming the faster."""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "yardstick"
            path.write_bytes(b"\0yardstick\0")
            facts = dict(program=mac_program.Program(path, None, "release"))
            for one, listed in ((LITERT, LLAMA), (LLAMA, LITERT), (MLX, LITERT)):
                pair = [dict(one, name=name) for name in ("new", "old")]
                with self.subTest(engine=one["runtime"]):
                    self.assertEqual(self.whys("mac", pair, **facts), [])
                    self.assertEqual([of for of, _ in self.whys("mac", [*pair, listed], **facts)], ["the engines' own benchmark"])
                    self.assertEqual(self.whys("mac", [pair[0], dict(pair[1], bytes=12e9)], **facts), [
                        ("", "a model file of 12 GB or more heats the Mac, and the engines do not take turns here")])
            self.assertEqual(self.whys("mac", [*(dict(LLAMA, name=name) for name in ("new", "old")), MLX], **facts), [])
            self.assertEqual(len(self.whys("mac", **facts)), 1)      # for the list of models

    def test_heavy_as_the_report_judges_it(self):
        """For every file of the model list: the same answer as render_leaderboard's from the bits read in the file."""
        known, seen = json.loads(model_files.BITS_FILE.read_text()), set()
        for model in model_list.load()["models"]:
            for files in compare.comparable(model, model_files.RUNTIMES, "mac").values():
                for file in files:
                    if bits := known.get(file["sha256"]):
                        judged = render_leaderboard._heavy("mac", (file["runtime"], {"model_sha256": file["sha256"]}))
                        self.assertEqual(no_winner.heavy(dict(file, bits=bits)), judged, file["file"])
                        seen.add(judged)
        self.assertEqual(seen, {True, False})

    def test_a_mixture_of_experts_with_two_widths(self):
        def file(runtime, name, share):
            group = {"weights": 1000, "bpw": 4.5, "width": "4", "widths": {"4": share, "8": round(1 - share, 4)}}
            return {"runtime": runtime, "model_id": name, "bytes": 1e9, "bits": {
                "read_from": name, "groups": {"body": group, "head": group, "embedding": group}, "bpw": 4.5}}
        name = "org/model-8b-a1b"
        self.assertEqual(self.whys("mac", [file("litert-lm", name, 1.0), file("llama.cpp", name, 1.0)]), [])
        (of, why), = self.whys("mac", [file("litert-lm", name, 0.9), file("llama.cpp", name, 0.9)])
        self.assertEqual(of, "writing the answer")
        self.assertIn("mixture of experts", why)
        self.assertEqual(self.whys("mac", [file("litert-lm", "org/model-8b", 0.9), file("llama.cpp", "org/model-8b", 0.9)]), [])


if __name__ == "__main__":
    unittest.main()

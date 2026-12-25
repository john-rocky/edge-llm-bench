#!/usr/bin/env python3
"""Device-free checks of the own-file-rule (methodology/fairness-rules.md; CI: leaderboard-check): one file a runtime in an order of files with other bits,
and both of one size.

  python3 scripts/test_own_file.py
"""
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import render_leaderboard as board  # noqa: E402
import test_same_state  # noqa: E402
from test_same_state import EIGHT, FOUR, LONG, NATIVE, PURE, Q4_0, SHORT, UNREAD, cell, row  # noqa: E402

# Gemma 4 E2B, as models/file-bits.json has read the files: MLX's plain 4-bit one, its second one (69 % of the body in 4 bits, the rest and the tables in 8), LiteRT-LM's
# (60 % of the body in 2 bits), llama.cpp's
PLAIN, SECOND = ({"model_id": f"mlx-community/gemma-4-e2b-it-{x}", "model_file": ""} for x in ("4bit", "qat-OptiQ-4bit"))
OURS = {"model_id": "litert-community/gemma-4-E2B-it-litert-lm", "model_file": "gemma-4-E2B-it.litertlm"}
THEIRS = {"model_id": "unsloth/gemma-4-E2B-it-GGUF/Q4_K_M", "model_file": "gemma-4-E2B-it-Q4_K_M.gguf"}
HEAVIER = "a heavier file of this model; the comparison reads gemma-4-e2b-it-4bit"
NO_RUNS = {}


def number(arm, speed, file, task=LONG, day="2026-12-23", ttft="100", **extra):
    """(arm, arm_row result) of three later passes on a Mac around a reply speed."""
    return cell("mac", arm, [speed, speed + .1, speed + .2], task, day=day, minutes=range(3), **{"ttft_ms": ttft, "prefill_tps": "8000", **file, **extra})


def read(line, task=LONG, runs=NO_RUNS, **more):
    """{key: the words for its row} of the numbers that the comparison does not read, and the line itself."""
    out = board.read_files("mac", task, line, runs=runs, **more)
    return {k: a["other_file"] for k, (_, a) in out.items() if a.get("other_file")}, out


class OwnFile(unittest.TestCase):
    def test_size(self):
        size = lambda quant="", **file: board.size_class({"model_sha256": "", "quant": quant, **file})  # noqa: E731
        self.assertEqual([size(**f) for f in (PLAIN, SECOND, OURS, THEIRS, FOUR, Q4_0, PURE, EIGHT)], [4] * 7 + [8])
        # never read: the label, then the name; a version or a size of the model is no width
        for want, quant, name in ((4, "INT4 (dynamic, block-32 weights)", "m.litertlm"), (8, "int8 dynamic on linears", "m.litertlm"), (4, "Q4_K_M", "m.gguf"),
                                  (4, "mixed int4 + int8", "m_mixed_int4_ekv2048.litertlm"), (4, "mixed", "Qwen3.5-0.8B_mixed48_h1024.litertlm"),
                                  (4, "unrecorded", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"), (8, "unrecorded", "gemma3-270m-it-q8.litertlm"),
                                  (8, "", "m_multi-prefill-seq_q8_ekv4096.litertlm"), (4, "", "m-4bit.gguf"), (4, "", "m-xnnpack-8da4w.pte"),
                                  (None, "unrecorded", "gemma-4-E2B-it.litertlm"), (None, "", "Qwen3.8-27B.gguf"), (None, "", "MiniCPM-V-4.7.gguf"), (None, "", "Qwen3-4B.gguf")):
            self.assertEqual(size(quant, model_id="org/m", model_file=name), want, (quant, name))

    def test_the_faster_file_is_read(self):
        ours, line = number("litert-lm", 154, OURS), {"plain": number("mlx-swift", 196, PLAIN), "second": number("mlx-swift", 165, SECOND)}
        words, out = read({"ours": ours, **line})
        self.assertEqual(words, {"second": HEAVIER})
        # before, both had the order; now the one that is read has it
        self.assertEqual([board.order("mac", LONG, x, ours) for x in line.values()], [(0, board.AS_PUBLISHED)] * 2)
        self.assertEqual([board.order("mac", LONG, out[k], ours) for k in line], [(0, board.AS_PUBLISHED), None])
        self.assertIn(HEAVIER, board.not_ranked("mac", LONG, ours, out["second"]))
        self.assertEqual(board.order_words("mac", LONG, ours, out["second"]).split(";")[0], "no order: a heavier file of this model")
        self.assertEqual([board.file_note("mac", *out[k]) for k in ("ours", "plain", "second")], ["", "", HEAVIER])
        # each device processor by itself, and only one runtime's files: a second runtime with another file changes nothing
        self.assertEqual(read({"a": number("litert-lm", 154, OURS), "b": number("llama.cpp", 160, THEIRS), "c": line["second"]})[0], {})
        # one file at two context sizes is one file, whichever name the record has for it
        named = {"model_id": OURS["model_id"] + "/kv4096", "model_file": "litert-community_gemma-4-E2B-it-litert-lm_kv4096_gemma-4-E2B-it.litertlm"}
        self.assertEqual(read({"a": ours, "b": number("litert-lm", 120, named, context_tokens="4096")})[0], {})

    def test_no_other_file_stands_in(self):
        """The file that is read may be too near for an order; the slower one, far enough away, has none in its place."""
        rival = number("litert-lm", 192, OURS)
        _, out = read({"rival": rival, "plain": number("mlx-swift", 196, PLAIN), "second": number("mlx-swift", 165, SECOND)})
        self.assertEqual([board.order("mac", LONG, rival, out[k]) for k in ("plain", "second")], [None, None])
        self.assertEqual(board.order("mac", LONG, rival, number("mlx-swift", 165, SECOND)), (0, board.AS_PUBLISHED))

    def test_a_file_that_may_not_be_read(self):
        fast, slow = number("mlx-swift", 196, PLAIN), number("mlx-swift", 165, SECOND)
        other = "; the comparison reads gemma-4-e2b-it-qat-OptiQ-4bit"
        # one of its replies failed the text check
        failed = cell("mac", "mlx-swift", [196, 196.1, 196.2], LONG, day="2026-12-23", minutes=range(3), ttft_ms="100", **PLAIN)[1]
        self.assertEqual(read({"fast": ("mlx-swift", dict(failed, text_fail_n=1)), "slow": slow})[0], {"fast": "a file of this model whose replies fail the text check" + other})
        # a forced reply is not checked: the caller names the file that failed in a text task
        bad = {("mlx-swift", board.file_of(fast[1]))}
        self.assertEqual(read({"fast": fast, "slow": slow}, NATIVE, failed=bad)[0], {"fast": "a file of this model whose replies fail the text check" + other})
        self.assertEqual(list(read({"fast": fast, "slow": slow}, failed=bad)[0]), ["slow"])         # its replies in this task passed
        # its replies repeat themselves
        told = "warm_told"
        self.assertEqual(read({"fast": ("mlx-swift", dict(fast[1], **{told: "the reply repeats itself"})), "slow": slow})[0], {"fast": "a file of this model whose replies fail the text check" + other})
        # nobody can get it
        with patch.object(board, "_not_public", lambda a: "this file is not published" if board.file_of(a) == board.file_of(fast[1]) else ""):
            words, out = read({"fast": fast, "slow": slow})
            self.assertEqual(words, {"fast": "a file of this model that is not published" + other})
            self.assertEqual(board.file_note("mac", *out["fast"]), "this file is not published; a file of this model that is not published" + other)
        # no file is left: nothing is chosen
        self.assertEqual(read({"fast": fast, "slow": slow}, NATIVE, failed=bad | {("mlx-swift", board.file_of(slow[1]))})[0], {})

    def test_the_whole_task_decides(self):
        # 256 tokens at 200 and at 180 a second are 1.28 and 1.42 s; the first token after 0.5 and 0.1 s
        quick, reader = number("mlx-swift", 200, PLAIN, ttft="500"), number("mlx-swift", 180, SECOND)
        self.assertEqual(read({"a": quick, "b": reader})[0], {"a": "a slower file of this model; the comparison reads gemma-4-e2b-it-qat-OptiQ-4bit"})
        # without a first token on one side, the prompt at its speed: 1,024 tokens at 2,000 and 8,000 a second
        self.assertEqual(list(read({"a": number("mlx-swift", 200, PLAIN, ttft="", prefill_tps="2000"), "b": reader})[0]), ["a"])
        # where one of them has no prompt at all, the reply alone, and the row says so
        self.assertEqual(read({"a": number("mlx-swift", 200, PLAIN, ttft="", prefill_tps=""), "b": reader})[0],
                         {"b": HEAVIER + " by the reply alone"})

    def test_an_earlier_file(self):
        """Another file of the runtime has a newer number, and this one was not run on the platform for more than a week before it."""
        new, old, rival = number("litert-lm", 150, FOUR), number("litert-lm", 190, dict(FOUR, model_file="Qwen3_1.7B_mixed_int4.litertlm"), day="2026-10-12"), number("llama.cpp", 100, PURE)
        line, last = {"new": new, "old": old}, ("mac", "litert-lm", board.file_of(old[1]))
        words, out = read(line)
        self.assertEqual(words, {"old": "an earlier file of this model; the comparison reads Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"})
        self.assertEqual([board.order("mac", LONG, out[k], rival) for k in line], [(0, board.SAME_BITS), None])
        self.assertIn(words["old"], board.not_ranked("mac", LONG, out["old"], rival))
        # it ran on another Mac until a week before: a second file, and the faster one
        self.assertEqual(read(line, runs={last: "2026-12-16"})[0], {"new": "a slower file of this model; the comparison reads Qwen3_1.7B_mixed_int4.litertlm"})
        self.assertEqual(list(read(line, runs={last: "2026-12-15"})[0]), ["old"])
        # a file that nobody can get makes none an earlier one
        with patch.object(board, "_not_public", lambda a: "" if a is old[1] else "this file is not published"):
            self.assertEqual(list(read(line)[0]), ["new"])

    def test_an_order_between_equal_bits_stays(self):
        slow, fast = number("litert-lm", 150, FOUR), number("litert-lm", 190, dict(FOUR, model_file="Qwen3-1.7B_int4_gpu.litertlm", quantization="int4"))
        rival = number("llama.cpp", 100, PURE)
        words, out = read({"slow": slow, "fast": fast})
        self.assertEqual(list(words), ["slow"])
        self.assertEqual(board.order("mac", LONG, out["slow"], rival), (0, board.SAME_BITS))
        self.assertEqual(board.order("mac", LONG, out["fast"], rival), (0, board.AS_PUBLISHED))

    def test_two_sizes_keep_their_order_and_the_words_name_both(self):
        """Different bits are no reason against an order of two runtimes; it says the bits of both files. Two files of one runtime with two sizes are in none."""
        four, eight, unread = number("mlx-swift", 300, FOUR), number("llama.cpp", 143, EIGHT), number("llama.cpp", 143, dict(UNREAD, model_file="m.gguf"))
        for metric in ("decode_tps",):       # the prompts of these rows are alike
            got = board.order("mac", LONG, four, eight, metric)
            self.assertEqual(got and got[1], board.AS_PUBLISHED, metric)
            notes = [n for n in board.order_notes("mac", LONG, four, eight, metric) if n.startswith("the two model files are not alike: MLX's has body 4")]
            self.assertEqual(len(notes), 1, metric)
            self.assertRegex(notes[0], r"MLX's has body 4, .* bits, llama\.cpp's body (8|mixed \(\d\.\d on average\)), .* bits$")
            self.assertNotIn("not alike", board.order_words("mac", LONG, four, eight, metric))      # it says the bits of both in its own words
            alone = number("llama.cpp", 300, Q4_0)
            self.assertIsNone(board.order("mac", LONG, alone, eight, metric))
            self.assertIn("the model files are of two sizes (4 bits / 8 bits)", board.not_ranked("mac", LONG, alone, eight, metric))
        self.assertEqual(board.files_note(four, four, ("A", "B")), "")
        self.assertRegex(board.files_note(four, unread, ("A", "B")), r"A's has body 4, .* bits, B's bits not known$")
        self.assertEqual(board.order("mac", LONG, four, number("llama.cpp", 143, Q4_0)), (0, board.AS_PUBLISHED))
        self.assertEqual(board.order("mac", LONG, four, unread), (0, board.AS_PUBLISHED))     # nothing says its size

    def test_a_much_heavier_file_is_named(self):
        """ONNX Runtime's Qwen3 4B has 28 % of its body and its tables in 8 bits, MLX's has 4 everywhere: both are 4-bit files, and the order says the difference."""
        onnx = {"model_id": "onnx-community/Qwen3-4B-ONNX", "model_file": "webgpu-int4-kld-block-32", "model_sha256": "bcaf3e1fc7ee93a7dc2eb4d973ea2fbdcabe8f3fb00b589b86d07ab46ab7245a"}
        ours, mlx = number("onnxruntime-genai-webgpu", 70, onnx), number("mlx-swift", 137, {"model_id": "mlx-community/Qwen3-4B-4bit", "model_file": ""})
        words = "the file of onnxruntime-genai-webgpu is heavier: a reply step reads 6.1 bits a weight against 4.5"
        for two, who in (((ours, mlx), 1), ((mlx, ours), 0)):
            self.assertEqual(board.order("mac", LONG, *two), (who, board.AS_PUBLISHED))
            self.assertIn(words, board.not_ranked("mac", LONG, *two))
            self.assertNotIn(words, board.not_ranked("mac", LONG, *two, "prefill_tps"))     # a prompt is not read a weight at a time
        # 5.0 against 4.5, and a file that was never read
        for file in ({"model_id": "unsloth/Qwen3-4B-GGUF/Q4_K_M", "model_file": "Qwen3-4B-Q4_K_M.gguf"}, UNREAD):
            self.assertFalse(any("is heavier" in w for w in board.not_ranked("mac", LONG, mlx, number("llama.cpp", 100, file))))

    def test_best_and_worst_leave_the_second_file_out(self):
        line = {"plain": number("mlx-swift", 196, PLAIN), "second": number("mlx-swift", 150, SECOND), "ours": number("litert-lm", 154, OURS)}
        with patch.object(board, "RANK_AS_PUBLISHED", True), patch.object(board, "_last_runs", lambda summary: NO_RUNS):
            self.assertEqual(board.ranks("mac", LONG, line), {"plain": "best", "ours": "worst"})

    def test_the_leaderboard_says_it(self):
        rows = [row("mac", arm, SHORT, False, v, i, **file) for arm, v, file in (("mlx-swift", 196, PLAIN), ("mlx-swift", 165, SECOND), ("litert-lm", 154, OURS)) for i in range(3)]
        with patch.object(board, "load", lambda name: rows if name == "device-runs.csv" else []), patch.object(board, "structural_exclusions", lambda: {}), \
             patch.object(board, "beside_tags", lambda: ({}, {})), patch.object(board, "_last_runs", lambda summary: NO_RUNS):
            text = board.generate()
        self.assertEqual(text.count("**Gemma 4 E2B**"), 1)
        lines = {x.split("`")[1]: x for x in text.splitlines() if x.startswith("| ") and "`" in x}
        self.assertIn(f"| 165.0 ({HEAVIER}) | — |", lines[SECOND["model_id"]])
        self.assertIn("| 196.0 | — |", lines[PLAIN["model_id"]])
        self.assertIn("| 154.0 | — |", lines[OURS["model_id"]])
        self.assertNotIn("single-arm", text)

    def test_every_table_says_that_nobody_can_get_a_file(self):
        """Core AI's Qwen3 1.7B on a Mac, an export of our own: its number stands above MLX's in every table, and nobody else can measure it."""
        own, theirs, words = {"model_id": "core-ai/qwen3-1.7b-gpu", "model_file": ""}, {"model_id": "mlx-community/Qwen3-1.7B-4bit", "model_file": ""}, "(this file is not published)"
        rows = [row("mac", arm, SHORT, False, v, i, **file) for arm, v, file in (("core-ai", 326.5, own), ("mlx-swift", 312.9, theirs)) for i in range(3)]
        alone = [row("ios", "core-ai", SHORT, False, 98.3, i, **own) for i in range(3)]
        cells = f"mac core-ai {own['model_id']} {SHORT}\nmac mlx-swift {theirs['model_id']} {SHORT}\n"
        with patch.object(board, "_not_public", lambda a: "this file is not published" if a["model_id"] == own["model_id"] else ""), \
             patch.object(board, "structural_exclusions", lambda: {}), patch.object(board, "beside_tags", lambda: ({}, {})), \
             patch.object(board, "_last_runs", lambda summary: NO_RUNS):
            with patch.object(board, "load", lambda name: rows + alone if name == "device-runs.csv" else []):
                text = board.generate()
            out, md, page = test_same_state.SameState.dashboard(self, rows, cells)
        self.assertIn(f"| 326.5 {words} | — |", text)
        self.assertIn(f"| 98.3 {words} | — |", text)        # a table of one runtime says it as well
        self.assertIn("| 312.9 | — |", text)
        self.assertEqual({a: c["file_note"] for a, c in out.items()}, {"core-ai": words[1:-1], "mlx-swift": ""})
        self.assertEqual((md.count(words), md.count("326.5"), page.count(words[1:-1])), (2, 2, 2))

    def test_the_last_day_of_a_file(self):
        rows = [row("mac", "mlx-swift", NATIVE, False, 100, timestamp=f"{day}T01:00:00Z", **file) for day, file in (("2026-12-01", PLAIN), ("2026-12-09", PLAIN), ("2026-12-02", SECOND))]
        rows.append(row("mac", "mlx-swift", NATIVE, False, "", timestamp="2026-12-20T01:00:00Z", **PLAIN))      # no number, no run of it
        board._last_runs.cache_clear()
        self.addCleanup(board._last_runs.cache_clear)
        with patch.object(board, "load", lambda name: rows):
            self.assertEqual(board._last_runs("a folder"), {("mac", "mlx-swift", (PLAIN["model_id"], "")): "2026-12-09", ("mac", "mlx-swift", (SECOND["model_id"], "")): "2026-12-02"})


if __name__ == "__main__":
    unittest.main()

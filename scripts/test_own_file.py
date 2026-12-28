#!/usr/bin/env python3
"""Device-free checks of the own-file-rule (methodology/fairness-rules.md; CI: leaderboard-check): one file a runtime in an order of files with other bits,
and both of one size.

  python3 scripts/test_own_file.py
"""
import pathlib
import subprocess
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
LIGHT = {"model_id": "unsloth/gemma-4-E2B-it-qat-mobile-GGUF", "model_file": "gemma-4-E2B-it-qat-UD-Q2_K_XL.gguf"}
INT8 = {"model_id": "litert-community/Qwen3.5-4B", "model_file": "Qwen3.5-4B_int8_gpu_composite_v0200.litertlm"}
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

    def test_a_new_lighter_file_needs_its_own_answers(self):
        def sha(file):
            return next(key for key, entry in board._known_bits()[0].items() if entry is board._bits(file))

        def count(file, right, **more):
            record = dict(path=file["model_id"], date="2026-12-25", questions={"set": "ten"}, token_limit=128, room=512, right=right)
            return {"sha256": sha(file), "refs": [file["model_id"]], "record": {**record, **more}}

        for runtime, file in (("llama.cpp", LIGHT), ("litert-lm", OURS)):
            with self.subTest(runtime=runtime), patch.object(board, "_first_runs", return_value={}), \
                    patch.object(board.right_answers, "counted", return_value={}) as stored:
                fast = number(runtime, 250, file, day="2026-12-25", model_sha256=sha(file))
                rival = number("mlx-swift", 150, PLAIN, day="2026-12-25")
                words, out = read({"fast": fast, "mlx": rival})
                self.assertEqual(list(words), ["fast"])
                self.assertIn("right answers are not counted", board.file_note("mac", *out["fast"]))
                self.assertEqual(board.note_words(words["fast"]), "right answers not yet compared")
                self.assertIsNone(board.order("mac", LONG, out["fast"], rival))
                self.assertEqual(read({"fast": (runtime, dict(fast[1], own_run=True))})[0], {})

                counts = stored.return_value
                counts["mlx-swift"] = [count(PLAIN, "1" * 100)]
                for right, why in (("1" * 100, ""), ("1" * 99 + "0", ""), ("0" * 100, "fewer right answers than MLX's")):
                    for more in ({}, {"room": 1024}):      # a file with less room was asked with the room it has
                        counts[runtime] = [count(file, right, **more)]
                        words, out = read({"fast": fast})
                        self.assertEqual(board.note_words(words["fast"]) if words else "", why)
                        self.assertEqual(board.order("mac", LONG, out["fast"], rival), None if why else (0, board.AS_PUBLISHED))
                        if why:
                            self.assertEqual("different room for a reply (this file 1024, 0 of 100 replies had not ended; MLX's 512, 0 of 100" in words["fast"], bool(more), words["fast"])
                counts["mlx-swift"] = [count(PLAIN, "1" * 60 + "0" * 40)]
                counts[runtime] = [count(file, "1" * 100)]
                self.assertEqual(read({"fast": fast})[0], {})
                for other in ({"questions": {"set": "other"}}, {"token_limit": 256}):
                    counts[runtime] = [count(file, "1" * 100, **other)]
                    self.assertIn("fast", read({"fast": fast})[0])
                counts[runtime] = [dict(count(file, "1" * 100), sha256="0" * 64)]
                self.assertIn("fast", read({"fast": fast})[0])

    def test_a_count_decides_only_where_mlx_has_60_right(self):
        def sha(file):
            return next(key for key, entry in board._known_bits()[0].items() if entry is board._bits(file))

        def count(file, right, of=300, tail=0):
            maths = board.right_answers._maths()
            return {"sha256": sha(file), "refs": [file["model_id"]], "record": dict(
                path=file["model_id"], date="2026-12-26", questions=maths.question_info(of), token_limit=2048, right="1" * right + "0" * (of - right - tail) + "1" * tail)}

        every, few, fewer = board.right_answers._maths().ALL, "too few right answers to compare", "fewer right answers than MLX's"
        waits = "right answers not yet compared"
        self.assertEqual(board.right_answers.FIRST, board.right_answers._maths().COUNT)
        self.assertEqual([board.right_answers.few("1" * n + "0" * (of - n)) for n, of in ((59, 300), (60, 300), (263, every), (264, every))], [True, False, True, False])
        for runtime, file in (("llama.cpp", LIGHT), ("litert-lm", OURS)):
            fast, rival = number(runtime, 250, file, day="2026-12-25", model_sha256=sha(file)), number("mlx-swift", 150, PLAIN, day="2026-12-25")
            for mine, theirs, why in (((11,), (11,), few), ((200,), (59,), few), ((0,), (59,), few), ((60,), (60,), ""), ((20,), (60,), fewer),
                                      # Of all questions MLX's file has 60 right here, of the first 300 only 14: what both were asked counts.
                                      ((14,), (14, every, 46), few), ((14, every, 46), (14,), few), ((14, every, 46), (14, every, 46), ""),
                                      ((14, every), (14, every, 46), fewer), ((59, every), (59, every), few),
                                      (None, (59, every), few), (None, (60, every), waits), (None, (59,), waits)):
                with self.subTest(runtime=runtime, mine=mine, theirs=theirs), patch.object(board, "_first_runs", return_value={}), \
                        patch.object(board.right_answers, "counted", return_value={runtime: [count(file, *mine)] if mine else [], "mlx-swift": [count(PLAIN, *theirs)]}):
                    words, out = read({"fast": fast, "mlx": rival})
                    self.assertEqual({k: board.note_words(x) for k, x in words.items()}, {"fast": why} if why else {})
                    self.assertEqual(board.order("mac", LONG, out["fast"], rival), None if why else (0, board.AS_PUBLISHED))
                    # A file from before the rule and one that is as heavy as MLX's keep their places.
                    self.assertEqual(read({"fast": (runtime, dict(fast[1], date="2026-12-24"))})[0], {})
                    with patch.object(board, "mlx_file", return_value=(board._step_bits(board._bits(file)), *board.mlx_file(fast[1], 4)[1:])):
                        self.assertEqual(read({"fast": fast})[0], {})

    def test_a_lighter_file_of_a_model_that_is_not_asked_waits(self):
        model = next(m for m in board._tracked_models() if any(f["repo"] == PLAIN["model_id"] for f in m["files"]))
        table = ({"model": model["id"], "job": "translation", "page": "https://example.org", "words": "a translator", "read_on": "2026-12-26"},)
        self.addCleanup(board.right_answers.not_asked.cache_clear)
        for lines, why in ((table, "model not asked for right answers"), ((), "right answers not yet compared")):
            board.right_answers.not_asked.cache_clear()
            for runtime, file in (("llama.cpp", LIGHT), ("litert-lm", OURS)):
                fast, rival = number(runtime, 250, file, day="2026-12-25"), number("mlx-swift", 150, PLAIN, day="2026-12-25")
                with self.subTest(runtime=runtime, lines=len(lines)), patch.object(board, "_first_runs", return_value={}), \
                        patch.object(board.right_answers, "not_asked_lines", return_value=lines):
                    self.assertEqual({k: board.note_words(x) for k, x in read({"fast": fast, "mlx": rival})[0].items()}, {"fast": why})
                    # A file from before the rule keeps its place, and a model without an MLX file has nothing to be held against.
                    self.assertEqual(read({"fast": (runtime, dict(fast[1], date="2026-12-24"))})[0], {})
                    with patch.object(board, "mlx_file", return_value=None):
                        self.assertEqual(read({"fast": fast})[0], {})

    def test_the_tables_load_no_program_that_asks_a_model(self):
        """The nightly jobs read the tables, also from a copy of their folder, and such a program changes where modules are looked for."""
        code = f"import sys; sys.path.insert(0, {str(ROOT / 'scripts')!r}); import render_leaderboard; print(sorted(sys.modules.keys() & {{'answer_check', 'school_maths'}}))"
        said = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((said.stdout.strip(), said.stderr), ("[]", ""))

    def test_the_slower_file_is_read_until_the_lighter_one_has_answers(self):
        fast = number("llama.cpp", 250, LIGHT, day="2026-12-25")
        slow = number("llama.cpp", 150, THEIRS, day="2026-12-25")
        line = {"fast": fast, "slow": slow}
        earlier = row("android", "llama.cpp-cpu", SHORT, True, 50, **LIGHT)
        board._first_runs.cache_clear()
        self.addCleanup(board._first_runs.cache_clear)
        with patch.object(board, "load", return_value=[dict(earlier, decode_tps="")]):
            words, out = read(line)
            self.assertEqual(list(words), ["fast"])
            self.assertIn("the comparison reads " + THEIRS["model_file"], words["fast"])
        board._first_runs.cache_clear()
        with patch.object(board, "load", return_value=[earlier]):
            self.assertEqual(list(read(line)[0]), ["slow"])

    def test_a_file_as_heavy_as_mlxs_or_without_one(self):
        fast = number("llama.cpp", 250, LIGHT, day="2026-12-25")
        with patch.object(board, "_first_runs", return_value={}), patch.object(board, "_mlx_files") as files:
            step = board._step_bits(board._bits(LIGHT))
            for ratio in (1, .99, .98):
                files.return_value = ({board._file_name(LIGHT): "m"}, {("m", 4): (step / ratio, "a" * 64, "org/mlx-4bit", "")})
                self.assertEqual(bool(read({"fast": fast})[0]), ratio < .99)
            files.return_value = ({}, {})
            self.assertEqual(read({"fast": fast})[0], {})

    def test_where_mlx_has_no_file_of_this_size_its_lightest_one_counts(self):
        step = board._step_bits(board._bits(LIGHT))
        heavy, light = ((step * more, letter * 64, "org/mlx", "") for more, letter in ((3, "b"), (2, "a")))
        for runtime, file in (("llama.cpp", LIGHT), ("litert-lm", OURS)):
            fast = number(runtime, 250, file, day="2026-12-25")
            names = {board._file_name(file): "m"}
            for files, held in (({("m", 8): light}, light), ({("m", 8): light, ("m", 16): heavy}, light), ({("m", 4): heavy, ("m", 8): light}, heavy),
                                ({("m", 8): (step / 9, "c" * 64, "org/mlx", "")}, None), ({("another", 8): light}, None)):
                with self.subTest(runtime=runtime, files=files), patch.object(board, "_mlx_files", return_value=(names, files)):
                    with patch.object(board, "_first_runs", return_value={}):
                        self.assertEqual(bool(read({"fast": fast})[0]), bool(held))
                        if held:
                            self.assertEqual(board.mlx_file(fast[1], 4), held)
                    # A file with a number from before the rule keeps its place.
                    with patch.object(board, "_first_runs", return_value={board.file_of(fast[1]): "2026-12-24", (board.file_of(fast[1]), None): "2026-12-24"}):
                        self.assertEqual(read({"fast": fast})[0], {})

    def test_eight_bits_beside_eight_bits(self):
        """8.01 bits in LiteRT-LM's file and 8.50 in MLX's: only the scales beside the weights differ, so the new file waits for no answers."""
        ours = number("litert-lm", 100, INT8, day="2026-12-25")
        name = board._one_model("Qwen3.5 4B")
        with patch.object(board, "_first_runs", return_value={}):
            step, sha, *_ = board._mlx_files()[1][name, 8]
            self.assertLess(board._step_bits(board._bits(INT8)), .99 * step)
            self.assertEqual(read({"ours": ours})[0], {})
            body = dict(board._known_bits()[0][sha]["groups"]["body"], width="mixed")
            mixed = dict(board._known_bits()[0][sha], groups=dict(board._known_bits()[0][sha]["groups"], body=body))
            with patch.object(board, "_known_bits", return_value=({**board._known_bits()[0], sha: mixed}, board._known_bits()[1])):
                self.assertEqual(list(read({"ours": ours})[0]), ["ours"])

    def test_the_page_calls_it_a_test_file(self):
        repo = "mlboydaisuke/gemma-4-E4B-it-litert-lm-rope-composite"
        why = "its own page calls it a test file"
        for arm, other, stock, name in (("litert-lm", "llama.cpp", FOUR, "test-4bit.litertlm"), ("llama.cpp", "litert-lm", PURE, "test-4bit.gguf")):
            with self.subTest(arm=arm):
                fast = number(arm, 200, {"model_id": repo + "/test", "model_file": name}, source="results/raw/test.json")
                rival = number(other, 100, stock)
                words, line = read({"test": fast, "stock": number(arm, 150, stock), "rival": rival})
                self.assertEqual(list(words), ["test"])
                self.assertIn("the comparison reads " + stock["model_file"], words["test"])
                self.assertEqual(board.painted("mac", LONG, fast, "decode_tps"), 200.1)
                self.assertIsNone(board.order("mac", LONG, fast, rival))
                self.assertIn(why, board.not_ranked("mac", LONG, fast, rival))
                self.assertIn(why, board.file_note("mac", *fast))
                marks = board.row_marks("mac", LONG, line)
                self.assertEqual((marks.marks["test"], marks.why["test"]), ("grey", why))
                own = arm, dict(fast[1], own_run=True)
                self.assertEqual(board._out_of_reach(own[1]), "")
                self.assertEqual(list(read({"test": own, "stock": line["stock"]})[0]), ["stock"])

    def test_the_whole_task_decides(self):
        # 256 tokens at 200 and at 180 a second are 1.28 and 1.42 s; the first token after 0.5 and 0.1 s
        quick, reader = number("mlx-swift", 200, PLAIN, ttft="500"), number("mlx-swift", 180, SECOND)
        self.assertEqual(read({"a": quick, "b": reader})[0], {"a": "a slower file of this model; the comparison reads gemma-4-e2b-it-qat-OptiQ-4bit"})
        # without a first token on one side, the prompt at its speed: 1,024 tokens at 2,000 and 8,000 a second
        self.assertEqual(list(read({"a": number("mlx-swift", 200, PLAIN, ttft="", prefill_tps="2000"), "b": reader})[0]), ["a"])
        # where one of them has no prompt at all, the reply alone, and the row says so
        self.assertEqual(read({"a": number("mlx-swift", 200, PLAIN, ttft="", prefill_tps=""), "b": reader})[0],
                         {"b": HEAVIER + " by the reply alone"})

    def test_an_order_reads_the_file_that_the_front_row_shows(self):
        """Prompt, reply and first token of 1, 7 and 1 s against 3, 4 and 3 s: the sum of the front row has the wait twice, 9 s against 10. By the reply and the wait alone it would be the other file."""
        line = {"a": number("mlx-swift", 256 / 7, PLAIN, ttft="1000", prefill_tps="1024"), "b": number("mlx-swift", 64, SECOND, ttft="3000", prefill_tps=str(1024 / 3))}
        points = {k: {"a": a, "decode_tps": a["warm"], "engine": a["engine"], "model_id": a["model_id"], "sitting": "", "time": ""} for k, (_, a) in line.items()}
        self.assertEqual({k: round(s) for k, s in board.front_seconds(points).items()}, {"a": 9, "b": 10})
        lines = [{"arm": "mlx-swift", "platform": "mac", "runtime": "mlx-swift", "device": "Mac16,9", "key": k, "current": p} for k, p in points.items()]
        front, _ = board.front_file("mac", LONG, lines, set(), lambda x: x["current"]["model_id"])
        self.assertEqual((front["key"], list(read(line)[0])), ("a", ["b"]))

    def test_a_file_that_waits_takes_no_part_in_the_choice(self):
        """The one that waits has a reply speed alone. The two others are chosen by all that they have, as in an order: 9 s against 10, and by the reply alone it would be the second."""
        line = {"a": number("mlx-swift", 256 / 7, PLAIN, ttft="1000", prefill_tps="1024"), "b": number("mlx-swift", 64, SECOND, ttft="3000", prefill_tps=str(1024 / 3)),
                "waits": number("mlx-swift", 90, dict(PLAIN, model_id="mlx-community/gemma-4-e2b-it-3bit"), ttft="", prefill_tps="")}
        points = {k: {"a": a, "decode_tps": a["warm"], "engine": a["engine"], "model_id": a["model_id"], "sitting": "", "time": ""} for k, (_, a) in line.items()}
        lines = [{"arm": "mlx-swift", "platform": "mac", "runtime": "mlx-swift", "device": "Mac16,9", "key": k, "current": p} for k, p in points.items()]
        with patch.object(board, "_lighter_file", side_effect=lambda arm, a, size: board.NOT_COUNTED if "3bit" in a["model_id"] else ""):
            front, waits = board.front_file("mac", LONG, lines, set(), lambda x: x["current"]["model_id"])
            # nor in what else could stand there, on a machine without rounds of its own: the 10 s, of an older release, by the reply alone
            released = [dict(x, device="Mac14,2", current=dict(x["current"], engine=engine, a=dict(x["current"]["a"], engine=engine)))
                        for x, engine in zip(lines, ("3.33.0", "3.30.0", "3.33.0"))]
            others = board.may_lead("mac", LONG, released, set(), lambda x: x["current"]["model_id"])
        self.assertEqual((front["key"], [(x["key"], round(mine, 1), round(its, 1)) for x, mine, its, _ in waits]), ("a", [("waits", 2.8, 7.0)]))
        self.assertEqual([x["key"] for x in others], ["a"])

    def test_an_order_reads_no_file_that_could_not_stand_in_front(self):
        """A faster build of no numbered release, or a file with a prompt speed alone, leaves the place to the file in front, and the order against another runtime stands."""
        plain, ours = number("mlx-swift", 160, PLAIN), number("litert-lm", 110, OURS)
        arm, silent = number("mlx-swift", 200, SECOND)
        for other, said in ((number("mlx-swift", 200, SECOND, engine_version="our own build"), "that ran with a build of no numbered release"),
                            ((arm, dict(silent, warm=None, cold_median=None)), "without a reply speed")):
            words, out = read({"plain": plain, "other": other, "ours": ours})
            self.assertEqual(words, {"other": f"a file of this model {said}; the comparison reads gemma-4-e2b-it-4bit"})
            self.assertEqual(board.order("mac", LONG, out["plain"], out["ours"]), (0, board.AS_PUBLISHED))
        # where nothing else ran, the comparison reads what there is
        self.assertEqual(list(read({"a": number("mlx-swift", 160, PLAIN, engine_version="our own build"), "b": number("mlx-swift", 200, SECOND, engine_version="our own build")})[0]), ["a"])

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
        # a newer release beside the pinned one has a line of its own in one table, and the words are the same in all
        self.assertIn(words, board.not_ranked("mac", LONG, (ours[0] + " 0.20.0", ours[1]), mlx))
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

#!/usr/bin/env python3
"""Device-free checks of the same-state-rule (methodology/fairness-rules.md; CI: leaderboard-check): what an engine
had done before the counted pass, from the summary row to the mark on the leaderboard, the dashboards and compare.py.

  python3 scripts/test_same_state.py
"""
import csv
import datetime
import functools
import json
import math
import os
import pathlib
import sys
import tempfile
import unittest
import warnings
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "android" / "bench"))
import build_summary  # noqa: E402
import compare_screen  # noqa: E402
import parsers  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import prompt_clock  # noqa: E402
import render_leaderboard as board  # noqa: E402

# files models/file-bits.json has read: every group at 4 bits, the same for llama.cpp, a 4-bit body with a 6-bit embedding,
# every group at 8; and one it has not
FOUR = {"model_id": "litert-community/Qwen3-1.7B", "model_file": "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"}
PURE = {"model_id": "mlboydaisuke/edge-llm-bench-files", "model_file": "Qwen3-1.7B-Q4_0-pure.gguf"}
Q4_0 = {"model_id": "unsloth/Qwen3-1.7B-GGUF", "model_file": "Qwen3-1.7B-Q4_0.gguf"}
EIGHT = {"model_id": "unsloth/Qwen3-1.7B-GGUF/Q8_0", "model_file": "Qwen3-1.7B-Q8_0.gguf"}
UNREAD = {"model_id": "org/m", "model_file": "m-4bit.gguf"}
NATIVE, SHORT, LONG = "native-benchmark-1024x256", "short-chat", "long-context-1024-gen256"
board.fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own table says nothing of them
FIRST, START_UP, FULL, NEW = board.FIRST_PASS, board.START_UP_RUN, board.FULL_PASS, board.NEW_ENGINE


def row(plat, runtime, task, cold, decode=20.0, minute=0, **extra):
    """One device-runs.csv row as csv.DictReader returns it."""
    return {**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "campaign": f"results/raw/2026-12-23-fixture-{plat}",
            "platform": plat, "timestamp": f"2026-12-23T01:{minute:02d}:00Z", "runtime": runtime, "task": task,
            "engine_version": "v1", "model_id": f"org/{runtime}", "model_disk_mb": "600", "decode_tps": str(decode), "prefill_tps": "100.0",
            "prompt_tokens": "1024", "gen_tokens": "256", "first_step_ms": "20" if runtime.startswith("litert-lm") else "",
            "cold_run": str(cold), "thermal_initial": "nominal" if plat == "ios" else "", "device": f"FIXTURE-{plat.upper()}", "os_version": "16", "context_tokens": "2048",
            # llama-bench in the two-launch form: the reply after the prompt (methodology/android.md)
            "harness_stamp": "cli+llama-bench-d1024" if runtime.startswith("llama.cpp") else "cli", **extra}


def cell(plat, arm, values, task=SHORT, cold=None, metric="decode_tps", minutes=range(9), day=None, **extra):
    """(arm, arm_row result) of one run per value, first passes on a phone unless told otherwise."""
    cold, extra = plat == "android" if cold is None else cold, {**FOUR, **extra}
    if day:
        return arm, board.arm_row([row(plat, arm, task, cold, minute=i, **{metric: str(v), "timestamp": f"{day}T01:{i:02d}:00Z"}, **extra)
                                   for i, v in zip(minutes, values)])
    return arm, board.arm_row([row(plat, arm, task, cold, minute=i, **{metric: str(v)}, **extra) if metric != "decode_tps"
                               else row(plat, arm, task, cold, v, i, **extra) for i, v in zip(minutes, values)])


class SameState(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        # most made-up rows name no record: their replies count as read, and as answers
        read = board._reply_starts.__wrapped__
        starts = patch.object(board, "_reply_starts", functools.cache(lambda records: read(records) if any(s for s, _ in records) else {"answer"}))
        starts.start()
        self.addCleanup(starts.stop)

    def test_state_of_a_row(self):
        for plat, runtime, task, cold, want in (
                ("android", "litert-lm-cpu", SHORT, True, FIRST), ("android", "litert-lm-gpu", NATIVE, True, FIRST),
                ("android", "litert-lm-gpu", NATIVE, False, FULL), ("android", "litert-lm-npu", SHORT, True, START_UP),
                ("android", "llama.cpp", SHORT, True, START_UP), ("android", "llama.cpp-npu", NATIVE, False, FULL),
                ("android", "executorch-xnnpack", NATIVE, True, FIRST),
                ("android", "onnxruntime-genai-cpu", NATIVE, True, FIRST),
                ("android", "onnxruntime-genai-cpu", NATIVE, False, FULL),
                ("windows", "llama.cpp-cuda", SHORT, True, START_UP), ("windows", "litert-lm-gpu-igpu", SHORT, True, FIRST),
                ("mac", "litert-lm", NATIVE, False, NEW), ("mac", "litert-lm", SHORT, False, FULL),
                ("ios", "litert-lm", NATIVE, False, NEW), ("ios", "llama.cpp", NATIVE, False, FULL),
                ("mac", "executorch-mlx", SHORT, False, FULL), ("mac", "litert-lm-gpu", NATIVE, True, FIRST),
                ("linux", "llama.cpp", NATIVE, True, FIRST), ("linux", "litert-lm", NATIVE, False, FULL),
                # not read: no state is made up
                ("mac", "core-ai", SHORT, True, ""), ("android", "another-engine", SHORT, True, ""),
                ("", "llama.cpp", SHORT, True, "")):
            self.assertEqual(board.pass_state(row(plat, runtime, task, cold)), want, (plat, runtime, task, cold))
        self.assertEqual(board.pass_state({"platform": "android", "runtime": "llama.cpp", "cold_run": ""}), "")

    def test_forced_passes_on_one_engine_are_after_a_full_pass(self):
        # the Mac and iPhone programs since 23 December 2026: one engine for all forced passes of a launch, said by the stamp
        one = {"harness_stamp": "2026-07-30-protocol-r4" + prompt_clock.ONE_ENGINE}
        for plat, arm in (("mac", "litert-lm"), ("mac", "litert-lm-cpu"), ("mac", "litert-lm-npu"), ("ios", "litert-lm"), ("ios", "litert-lm-cpu")):
            self.assertEqual([board.pass_state(row(plat, arm, NATIVE, cold, **stamp)) for cold in (True, False) for stamp in (one, {})],
                             ["" if arm.endswith("npu") else FIRST] * 2 + [FULL, NEW], (plat, arm))
        # the word a record carries wins, whatever the row would be read as; another word is none
        for word in (FIRST, START_UP, FULL, NEW):
            for plat, arm, cold in (("mac", "litert-lm", False), ("ios", "core-ai", True), ("android", "llama.cpp", True)):
                self.assertEqual(board.pass_state(row(plat, arm, NATIVE, cold, pass_state=word)), word)
        self.assertEqual([board.pass_state(row("mac", "litert-lm", NATIVE, False, pass_state=w)) for w in ("", "warm")], [NEW, NEW])
        # so such a number has orders beside the other runtimes, and one of the older way has none
        for plat in ("mac", "ios"):
            app = "2026-07-30-protocol-r4"
            for metric in board.SPEEDS:
                new, old = (cell(plat, "litert-lm", [90, 91, 92], NATIVE, metric=metric, first_step_max_ms="5", first_step_ms="",
                                 harness_stamp=app + s, **{"ttft_ms": "60"} if metric != "ttft_ms" else {}) for s in (prompt_clock.ONE_ENGINE, ""))
                rival = cell(plat, "llama.cpp", [30, 31, 32], NATIVE, metric=metric, harness_stamp=app)
                self.assertEqual(board.order(plat, NATIVE, new, rival, metric), (1 if metric == "ttft_ms" else 0, board.SAME_BITS), (plat, metric))
                self.assertEqual(board.not_ranked(plat, NATIVE, new, rival, metric), [])
                self.assertIsNone(board.order(plat, NATIVE, old, rival, metric))
                self.assertIn(f"not timed in the same state ({NEW} / {FULL})", board.not_ranked(plat, NATIVE, old, rival, metric))

    def test_no_order_between_a_row_of_the_older_program_and_a_newer_one(self):
        """The table of 23 December 2026 in methodology/fairness-rules.md: LiteRT-LM's text tasks and llama.cpp's Gemma rows."""
        gemma = {"model_id": "unsloth/gemma-4-E2B-it-GGUF"}
        for plat in ("mac", "ios"):
            for arm, other, task, files in (("litert-lm", "llama.cpp", SHORT, {}), ("litert-lm", "mlx-swift", LONG, {}),
                                            ("llama.cpp", "mlx-swift", NATIVE, gemma), ("llama.cpp", "mlx-swift", SHORT, gemma)):
                def numbers(state):
                    return (cell(plat, arm, [90, 91, 92], task, pass_state=state, **files),
                            cell(plat, other, [30, 31, 32], task, pass_state=state, **files))
                (one, two), (new_one, new_two) = numbers(""), numbers(FULL)
                for x, y, ordered in ((one, two, True), (new_one, new_two, True), (one, new_two, False), (new_two, one, False)):
                    self.assertEqual(board.order(plat, task, x, y) is not None, ordered, (plat, arm, task, ordered))
                self.assertIn("one side was measured by the Mac and iPhone program of before 23 December 2026, which ran it another way",
                              board.not_ranked(plat, task, one, new_two))
                self.assertEqual(board.unlike_marks(plat, task, {"a": one, "b": new_two}),
                                 {"a": "≠ measured by the program of before 23 December 2026", "b": ""})
                # the other runtime ran its rows as before: an older one of it stands beside a newer one
                self.assertIsNotNone(board.order(plat, task, new_one, two), (plat, arm, task))
        phone = [cell("android", arm, v, SHORT, pass_state=s) for arm, v, s in (("litert-lm-gpu", [90, 91, 92], ""), ("llama.cpp-gpu", [30, 31, 32], FIRST))]
        self.assertNotIn("23 December", " ".join(board.not_ranked("android", SHORT, *phone)))

    def test_marks(self):
        full, again = cell("mac", "mlx-swift", [20, 21], NATIVE), cell("mac", "llama.cpp", [30, 31], NATIVE)
        new = cell("mac", "litert-lm", [40, 41], NATIVE)
        marks = lambda *line: list(board.unlike_marks("mac", NATIVE, dict(enumerate(line))).values())  # noqa: E731
        self.assertEqual(marks(full, again), ["", ""])
        self.assertEqual(marks(new), [""])
        self.assertEqual(marks(full, again, new), [f"≠ {FULL}", f"≠ {FULL}", f"≠ {NEW}"])
        self.assertEqual(board.pair_mark("mac", NATIVE, new, full), f" (≠ {NEW} / {FULL})")
        self.assertEqual(board.pair_mark("mac", NATIVE, full, again), "")
        # two unknown states are not known to be the same
        unknown = cell("android", "another-engine", [20, 21])
        self.assertEqual(board.unlike("android", SHORT, unknown, unknown)[0],
                         ("not timed in the same state", "state not recorded", "state not recorded"))

    def test_not_ranked_names_every_reason(self):
        ours = cell("android", "litert-lm-gpu", [20, 21, 22], NATIVE, cold=False)
        why = lambda other: board.not_ranked("android", NATIVE, ours, other)  # noqa: E731
        rival = lambda values=(30, 31, 32), cold=False, **extra: cell(  # noqa: E731
            "android", "llama.cpp-gpu", values, NATIVE, cold=cold, **extra)
        self.assertEqual(why(rival()), [])
        self.assertEqual(why(rival(cold=True)), [f"not timed in the same state ({FULL} / {START_UP})"])
        self.assertEqual(why(rival((30, 31))), ["one side has fewer than 3 counted passes"])
        # two sittings: only further apart than two sittings of one row were there, on this phone's GPU 13.8 %, and than 10 %
        s26, other = dict(device="SM-S942Q"), dict(day="2026-11-02", campaign="another")
        here = {cold: cell("android", "litert-lm-gpu", [20, 21, 22], NATIVE, cold=cold, **s26) for cold in (True, False)}
        near = "measured in different sittings and no more than 13.8 % apart"
        unknown = "measured in different sittings, and how far two of them differ here by themselves is not known"
        # the table has first passes of this phone and task, and no later ones
        for v, cold, extra, want in ((23.9, True, other, None), (23.8, True, other, near), (23, True, {}, None), (23.9, False, other, unknown)):
            there = cell("android", "onnxruntime-genai-gpu", (23, v, 25), NATIVE, cold=cold, **extra, **s26)
            self.assertEqual(board.not_ranked("android", NATIVE, here[cold], there), [want] if want else [])
            self.assertEqual(board.order("android", NATIVE, here[cold], there), None if want else (1, board.SAME_BITS))
        iphone = [cell("ios", arm, v, NATIVE, device="iPhone19,2", **x) for arm, v, x in (
            ("mlx-swift", (20, 21, 22), {}), ("llama.cpp", (22.5, 23, 23.5), other), ("llama.cpp", (23, 23.2, 24), other))]
        self.assertEqual([board.order("ios", NATIVE, iphone[0], x) for x in iphone[1:]], [None, (1, board.SAME_BITS)])
        # and nothing where the difference between two sittings is not known
        here = cell("android", "litert-lm-gpu", [20, 21, 22], NATIVE, cold=False)
        far = cell("android", "llama.cpp-gpu", (90, 91, 92), NATIVE, cold=False, **other)
        self.assertEqual(board.not_ranked("android", NATIVE, here, far), [unknown])
        self.assertIsNone(board.order("android", NATIVE, here, far))
        # another place of compute
        elsewhere = cell("android", "onnxruntime-genai-cpu", [30, 31, 32], NATIVE, cold=False)
        self.assertEqual(why(elsewhere), ["not computed at the same place (GPU / CPU)"])
        self.assertIsNone(board.order("android", NATIVE, here, elsewhere))
        # other work: a reply of 492 tokens is not one of 128; 20 prompt tokens and 19 are the same prompt
        work = lambda n, m: cell("mac", "mlx-swift", [30, 31, 32], prompt_tokens=str(n), gen_tokens=str(m))  # noqa: E731
        self.assertEqual(board.not_ranked("mac", SHORT, work(19, 128), work(20, 127)), [])
        self.assertEqual([len(board.unlike("mac", SHORT, work(19, 128), work(19, n))) for n in (126, 127, 128, 129, 130)], [1, 0, 0, 0, 1])
        self.assertEqual(board.not_ranked("mac", SHORT, work(19, 128), work(19, 492)),
                         ["the reply had not the same number of tokens (reply of 128 tokens / reply of 492 tokens)"])
        self.assertEqual(board.not_ranked("mac", SHORT, work(21, 128), work(63, 128)),
                         ["the prompt had not the same number of tokens (prompt of 21 tokens / prompt of 63 tokens)"])
        self.assertIsNone(board.order("mac", SHORT, work(19, 128), work(19, 492)))
        # the 1K text has had two wordings, 1,338 and 1,355 tokens long; a record of the first one names none
        text = lambda version, n: cell("mac", "mlx-swift", [30, 31, 32], LONG, prompt_version=version, prompt_tokens=str(n), gen_tokens="256")  # noqa: E731
        new = "noref-2026-10-19"
        self.assertEqual(board.not_ranked("mac", LONG, text("", 1338), text(new, 1355)),
                         ["not the same wording of the text (the text's first wording / the text's wording of 2026-10-19)"])
        self.assertIsNone(board.order("mac", LONG, text("", 1338), cell("mac", "llama.cpp", [60, 61, 62], LONG, prompt_version=new)))
        self.assertEqual([board.unlike("mac", LONG, text(v, 1355), text(v, 1355)) for v in ("", new)], [[], []])
        both = board.arm_row([row("mac", "mlx-swift", LONG, False, 30 + i, i, prompt_version=v, prompt_tokens="1355", **FOUR) for i, v in enumerate(("", new, new))])
        self.assertEqual(board.unlike("mac", LONG, ("mlx-swift", both), text(new, 1355))[0][:2],
                         ("not the same wording of the text", "the text's first wording and wording of 2026-10-19"))
        # another context length, or none on record; MLX and llama-bench take what the work needs
        at = lambda plat, arm, n, task=LONG, v=30: cell(plat, arm, [v] * 3, task, cold=(plat, task) == ("android", SHORT), context_tokens=n)  # noqa: E731
        differs, silent = "not the same context length", "the context length was not recorded"
        two = "context of 2,048 tokens", "context of 4,096 tokens"
        for plat, task, one, other_, want in (
                ("mac", LONG, ("core-ai", "672"), ("onnxruntime-genai-webgpu", "2048"), [(differs, "context of 672 tokens", "context of 2,048 tokens")]),
                ("mac", LONG, ("core-ai", ""), ("onnxruntime-genai-webgpu", ""), [(silent, *["context length not recorded"] * 2)]),
                ("mac", LONG, ("core-ai", "2048"), ("onnxruntime-genai-webgpu", ""), [(silent, two[0], "context length not recorded")]),
                ("mac", LONG, ("mlx-swift", "2554"), ("llama.cpp", "2048"), []), ("mac", LONG, ("llama.cpp", "672"), ("mlx-swift", "2048"), []),
                ("android", NATIVE, ("litert-lm-gpu", "2048"), ("llama.cpp-gpu", ""), []),
                ("android", SHORT, ("litert-lm-gpu", "2048"), ("llama.cpp-gpu", "4096"), [(differs, *two)]),
                ("mac", NATIVE, ("litert-lm", "2048"), ("llama.cpp", "4096"), [(differs, *two)]),
                # llama.cpp makes its context a multiple of 256: asked for 672 it holds 768
                ("mac", SHORT, ("litert-lm", "672"), ("llama.cpp", "672"), [(differs, "context of 672 tokens", "context of 768 tokens")]),
                ("ios", SHORT, ("core-ai", "768"), ("llama.cpp-cpu", "672"), []), ("mac", SHORT, ("litert-lm", "672"), ("core-ai", "672"), []),
                ("android", SHORT, ("litert-lm-gpu", "2048"), ("llama.cpp-gpu", "2048"), [])):
            found = board.unlike(plat, task, at(plat, *one, task), at(plat, *other_, task))
            self.assertEqual([u for u in found if u[0] in (differs, silent)], want)
        self.assertIsNone(board.order("mac", LONG, at("mac", "core-ai", "672"), at("mac", "onnxruntime-genai-webgpu", "2048", v=60)))
        self.assertEqual(board.order("mac", LONG, at("mac", "core-ai", "2048"), at("mac", "onnxruntime-genai-webgpu", "2048", v=60)), (1, board.SAME_BITS))
        # the length that a file was made for belongs to the file, an ExecuTorch file's as an NPU file's: no reason against an order,
        # and one that says nothing about the runtimes, whichever length the other side has
        for plat, arm in (("mac", "executorch-mlx"), ("ios", "executorch-xnnpack")):
            for n, beside in (("672", "llama.cpp"), ("2048", "llama.cpp"), ("", "llama.cpp"), ("2554", "onnxruntime-genai")):
                pair = [cell(plat, a, [v] * 3, SHORT, context_tokens=m) for a, m, v in (
                    (arm, "2048", 30), (beside + ("-cpu" if plat == "ios" else "-webgpu" if beside != "llama.cpp" else ""), n, 60))]
                if plat == "ios":
                    pair = [(a, dict(x, launches=["a", "d"] if i else ["b", "c"], start_heat=["nominal"])) for i, (a, x) in enumerate(pair)]
                self.assertEqual([w for w, *_ in board.unlike(plat, SHORT, *pair) if "context" in w], [])
                asked = pair[0], (pair[1][0], dict(pair[1][1], open={"decode_tps": {"times": 1.1, "words": ["x"], "llama_file": True}}))
                self.assertEqual(board.order(plat, SHORT, *asked), (1, board.AS_PUBLISHED), (plat, n))
                self.assertIn("a model file made for one context length", board.not_ranked(plat, SHORT, *asked)[0])
        # the length of an NPU file too
        npu = at("mac", "litert-lm-npu", "4096"), cell("mac", "core-ai-ane", [60, 61, 62], LONG, cold=False)
        self.assertEqual(board.unlike("mac", LONG, *npu), [])
        self.assertEqual(board.order("mac", LONG, *npu), (1, board.AS_PUBLISHED))
        self.assertEqual(board.not_ranked("mac", LONG, *npu), ["a model file made for one context length (context of 4,096 tokens / context of 2,048 tokens)"])
        # the prompt has one clock for every runtime (test_prompt_clock.py); the app's first token is not a program's
        for metric, a, b, want in (
                ("prefill_tps", "litert-lm", "mlx-swift", []),
                ("prefill_tps", "llama.cpp", "mlx-swift", []), ("prefill_tps", "litert-lm", "litert-lm-gpu", []),
                ("ttft_ms", "litert-lm", "mlx-swift", [])):
            x, y = (cell("mac", arm, v, LONG, metric=metric, harness_stamp="2026-07-30-protocol-r4") for arm, v in (
                (a, (200, 201, 202)), (b, (100, 101, 102))))
            self.assertEqual([w for w, *_ in board.unlike("mac", LONG, x, y, metric)], want)
            self.assertEqual(board.order("mac", LONG, x, y, metric) is None, bool(want))
        program = cell("mac", "executorch-mlx", (100, 101, 102), LONG, metric="ttft_ms", harness_stamp="executorch-mac-v1")
        self.assertEqual(board.unlike("mac", LONG, y, program, "ttft_ms"),
                         [("the first token was not timed by the same clock", "timed by the test app",
                           "timed by executorch's own program")])
        known = [(arm, dict(a, device="Mac16,9")) for arm, a in (ours, rival(**other))]     # a device the table has for later passes
        self.assertEqual(board.order("android", NATIVE, *known), (1, board.SAME_BITS))
        two_builds = known[0], (known[1][0], dict(known[1][1], builds=2))
        self.assertEqual(board.not_ranked("android", NATIVE, *two_builds), ["the launches of one side are not one build"])
        self.assertIsNone(board.order("android", NATIVE, *two_builds))
        # one sitting: the third launch by another version, or by another build of the same one
        for field in ("engine_version", "engine_artifact"):
            mixed = "llama.cpp-gpu", board.arm_row([row("android", "llama.cpp-gpu", NATIVE, False, v, i, **{**FOUR, field: "new" if i == 2 else "old"})
                                                    for i, v in enumerate((100, 101, 102))])
            mine = cell("android", "litert-lm-gpu", (20, 21, 22), NATIVE, cold=False)
            self.assertEqual(board.not_ranked("android", NATIVE, mine, mixed), ["the launches of one side are not one build"], field)
            self.assertIsNone(board.order("android", NATIVE, mine, mixed), field)
        # files of different bits: not a word about the runtimes
        self.assertEqual(why(rival(**PURE)), [])
        self.assertEqual(why(rival(**Q4_0)), ["the model files have different bits (output 4 vs 6, embedding 4 vs 6)"])
        self.assertEqual(why(rival(**UNREAD)), ["the model files are not known to have the same bits"])
        # some 20 tokens are no speed; the time to the first token is one
        chat = [cell("mac", "litert-lm", v, metric=m) for m in ("prefill_tps", "ttft_ms") for v in ((200, 201, 202), (100, 101, 102))]
        self.assertEqual(board.not_ranked("mac", SHORT, *chat[:2], "prefill_tps"), ["too few prompt tokens for a speed"])
        self.assertIsNone(board.order("mac", SHORT, *chat[:2], "prefill_tps"))
        long = [cell("mac", "litert-lm", v, LONG, metric="prefill_tps") for v in ((200, 201, 202), (100, 101, 102))]
        self.assertEqual(board.order("mac", LONG, *long, "prefill_tps"), (0, board.SAME_BITS))
        self.assertEqual(board.order("mac", SHORT, *chat[2:], "ttft_ms"), (1, board.SAME_BITS))
        # what arm_row says of a mean and of the app's early clock
        self.assertEqual(why((rival()[0], dict(rival()[1], bench_other="mean of repetitions"))),
                         ["not the same kind of number (one counted pass / mean of repetitions)"])
        self.assertEqual(why((rival()[0], dict(rival()[1], prompt_clock_early_n=3))), [board.WRONG_CLOCK])

    def test_a_first_pass_is_a_span_where_its_effect_is_known(self):
        first = cell("android", "litert-lm-gpu", [50, 50, 50], NATIVE, cold=True)
        full = lambda v: cell("android", "llama.cpp-gpu", [v] * 3, NATIVE, cold=False, **PURE)  # noqa: E731
        got = lambda v, **k: board.order("android", NATIVE, first, full(v), **k)  # noqa: E731
        # its second pass would be 34 to 61.5: ahead of 30 whatever it is, behind 70, and nothing is said between
        self.assertEqual([got(30), got(70)], [(0, board.SAME_BITS), (1, board.SAME_BITS)])
        self.assertEqual(board.order("android", NATIVE, full(30), first), (1, board.SAME_BITS))
        self.assertEqual([got(33), got(60)], [None, None])
        self.assertEqual(board.not_ranked("android", NATIVE, first, full(30)), [])
        self.assertEqual(board.not_ranked("android", NATIVE, first, full(33)), [f"not timed in the same state ({FIRST} / {FULL})"])
        # that is for two rows of the older form: a rival whose launches name the pass that counts has no order beside a first pass
        for values in (30, 70):
            new = cell("android", "llama.cpp-gpu", [values] * 3, NATIVE, cold=False, counted_pass="2", launch_pass="2", **PURE)
            for pair in ((first, new), (new, first)):
                self.assertIsNone(board.order("android", NATIVE, *pair))
                self.assertIn("not timed in the same state", " ".join(board.not_ranked("android", NATIVE, *pair)))
            self.assertIsNotNone(board.order("android", NATIVE, cell("android", "litert-lm-gpu", [50] * 3, NATIVE, cold=False, counted_pass="2", launch_pass="2"), new))
        # two sittings: each side by the line of its own state, and later passes of this phone and task have none
        far = (first[0], dict(first[1], device="SM-S942Q")), (full(30)[0], dict(full(30)[1], device="SM-S942Q", campaign="another"))
        self.assertIsNone(board.order("android", NATIVE, *far))
        # the mark stays on both; on a CPU, on Windows, for a start-up run and for the first token the effect is not known
        self.assertEqual(board.unlike_marks("android", NATIVE, {0: first, 1: full(30)}), {0: f"≠ {FIRST}", 1: f"≠ {FULL}"})
        self.assertIsNone(board.order("windows", NATIVE, cell("windows", "litert-lm-gpu", [50] * 3, NATIVE, cold=True),
                                      cell("windows", "llama.cpp-gpu", [9] * 3, NATIVE, cold=False)))
        self.assertIsNone(board.order("android", LONG, first, cell("android", "llama.cpp-gpu", [9] * 3, LONG, cold=True)))
        self.assertIsNone(board.order("android", NATIVE, *(cell("android", a, v, NATIVE, cold=c, metric="ttft_ms") for a, v, c in (
            ("litert-lm-gpu", [50] * 3, True), ("litert-lm-gpu", [900] * 3, False))), "ttft_ms"))

    def test_the_places(self):
        for plat, arm, want in (
                ("android", "llama.cpp", "CPU"), ("windows", "llama.cpp", "CPU"), ("mac", "llama.cpp", "GPU"), ("ios", "mlx-swift", "GPU"),
                ("ios", "llama.cpp-cpu", "CPU"), ("android", "executorch-xnnpack", "CPU"), ("mac", "executorch-mlx", "GPU"),
                ("mac", "executorch-xnnpack v1.6.0", "CPU"),
                ("mac", "onnxruntime-genai-webgpu", "GPU"), ("windows", "llama.cpp-cuda", "GPU"), ("mac", "core-ai", "GPU"),
                ("mac", "core-ai-ane", "NPU"), ("windows", "litert-lm-gpu-igpu", "integrated GPU"), ("mac", "litert-lm-npu", "NPU"),
                ("android", "litert-lm-cpu-ynnpack", "CPU"), ("linux", "litert-lm", "CPU"),
                ("android", "executorch-qnn", "NPU"), ("android", "executorch-vulkan", "GPU")):
            self.assertEqual(board.place(plat, arm), want, (plat, arm))
        # one best number a place, and none across
        line = {arm: cell("mac", arm, [v, v, v], NATIVE) for arm, v in (
            ("mlx-swift", 90), ("llama.cpp", 80), ("onnxruntime-genai-cpu", 30), ("llama.cpp-cpu", 20), ("core-ai-ane", 50))}
        for _, a in line.values():
            a["launches"] = ["first", "second"]
        self.assertEqual(board.ranks("mac", NATIVE, line), {"mlx-swift": "best", "llama.cpp": "worst",
                                                            "onnxruntime-genai-cpu": "best", "llama.cpp-cpu": "worst"})

    def test_an_order_is_of_one_of_two_kinds(self):
        side = lambda arm, values, file: cell("android", arm, values, NATIVE, cold=False, **file)  # noqa: E731
        slow, fast = side("litert-lm-gpu", [20, 21, 22], FOUR), [30, 31, 32]
        OWN = ("the higher number is llama.cpp-gpu's, with each runtime's own file (litert-lm-gpu: body 4, output 4, embedding 4 "
               "bits; llama.cpp-gpu: %s)")
        for file, kind, words in (
                (PURE, board.SAME_BITS, "llama.cpp-gpu is faster (same bits)"),
                (Q4_0, board.AS_PUBLISHED, OWN % "body 4, output 6, embedding 6 bits"),
                (UNREAD, board.AS_PUBLISHED, OWN % "bits not known")):
            rival = side("llama.cpp-gpu", fast, file)
            self.assertEqual(board.order("android", NATIVE, slow, rival), (1, kind))
            self.assertEqual(board.order("android", NATIVE, rival, slow), (0, kind))
            self.assertEqual(board.order_words("android", NATIVE, slow, rival), words)
            # the second kind names no best number unless the switch says so, and never lets a sentence be written
            won = {"a": "worst", "b": "best"}
            self.assertEqual(board.ranks("android", NATIVE, {"a": slow, "b": rival}), won if kind == board.SAME_BITS else {})
            with patch.object(board, "RANK_AS_PUBLISHED", True):
                self.assertEqual(board.ranks("android", NATIVE, {"a": slow, "b": rival}), won)
                self.assertEqual(board.not_ranked("android", NATIVE, slow, rival) == [], kind == board.SAME_BITS)
        # a reader's names, and the first token, where the lower number is the better one
        first = [cell("mac", arm, v, LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4", **f) for arm, v, f in (
            ("litert-lm", [200] * 3, FOUR), ("llama.cpp", [100] * 3, PURE), ("llama.cpp", [100] * 3, UNREAD))]
        said = lambda rival: board.order_words("mac", LONG, first[0], rival, "ttft_ms", names=("LiteRT-LM", "llama.cpp"))  # noqa: E731
        self.assertEqual(said(first[1]), "llama.cpp is faster (same bits)")
        self.assertEqual(said(first[2]), "the lower number is llama.cpp's, with each runtime's own file (LiteRT-LM: body 4, output 4, "
                                         "embedding 4 bits; llama.cpp: bits not known)")
        # an older export of the same bits says nothing about the engine
        older = slow[0], dict(slow[1], older_export=True)
        self.assertEqual(board.order("android", NATIVE, older, side("llama.cpp-gpu", fast, PURE)), (1, board.AS_PUBLISHED))
        self.assertEqual(board.not_ranked("android", NATIVE, older, side("llama.cpp-gpu", fast, PURE)), ["an older export of this model"])
        # no order at all: too near, not timed alike, two versions pooled in another set of runs
        near = side("llama.cpp-gpu", [22.01, 22.01, 22.01], PURE)
        self.assertIsNone(board.order("android", NATIVE, slow, near))
        self.assertEqual(board.order_words("android", NATIVE, slow, near), "no order: too near each other")
        self.assertEqual(board.order_words("android", NATIVE, slow, cell("android", "llama.cpp-gpu", fast, NATIVE, cold=True)),
                         f"no order: not timed in the same state ({FULL} / {START_UP})")
        self.assertIsNone(board.order("android", NATIVE, slow, cell("android", "llama.cpp-gpu", fast, NATIVE, cold=True)))
        rival = side("llama.cpp-gpu", fast, PURE)
        self.assertIsNone(board.order("android", NATIVE, slow, (rival[0], dict(rival[1], campaign="another", builds=2))))
        self.assertIsNone(board.order("android", NATIVE, slow, (rival[0], dict(rival[1], builds=2))))
        for two in ("engine_version", "engine_artifact"):
            self.assertEqual(board.arm_row([row("mac", "x", SHORT, False, **{two: v}) for v in ("a1", "c2")])["builds"], 2)
        for systems in (["16", "17"], ["17"], [""]):
            self.assertIsNone(board.order("android", NATIVE, *(
                (arm, dict(a, device="Mac16,9", campaign=n, systems=s)) for (arm, a), n, s in ((slow, "1", ["16"]), (rival, "2", systems)))))
        for a, b in ((["16"], ["16"]), ([""], [""])):
            self.assertEqual(board.order("android", NATIVE, *(
                (arm, dict(a_, device="Mac16,9", campaign=n, systems=s)) for (arm, a_), n, s in ((slow, "1", a), (rival, "2", b)))),
                (1, board.SAME_BITS) if a[0] else None)

    def test_where_one_launch_a_side_is_not_enough(self):
        def app(plat, arm, value, launches=(0,), **extra):
            """A Mac's or an iPhone's number: each launch a cold pass and three counted ones."""
            return arm, board.arm_row([row(plat, arm, LONG, n == 0, value, timestamp=f"2026-12-23T01:{m:02d}:{n:02d}Z",
                                           **{**FOUR, **extra}) for m in launches for n in range(4)])
        why = lambda plat, *two: board.not_ranked(plat, LONG, *two)  # noqa: E731
        single = "one side has a single launch, and here one launch a side gave false orders"
        for plat, arms, device, want in (("mac", ("llama.cpp-cpu", "onnxruntime-genai-cpu"), "Mac16,9", single),
                                         ("mac", ("mlx-swift", "llama.cpp"), "Mac16,9", None),
                                         ("ios", ("mlx-swift", "llama.cpp"), board.IPHONE_17_PRO, single),
                                         ("ios", ("mlx-swift", "llama.cpp"), "iPhone19,2", None)):
            self.assertEqual(why(plat, app(plat, arms[0], 40, device=device), app(plat, arms[1], 20, (1,), device=device)),
                             [want] if want else [])
            self.assertEqual(why(plat, app(plat, arms[0], 40, (0, 2), device=device), app(plat, arms[1], 20, (1, 3), device=device)), [])
        self.assertIsNone(board.order("mac", LONG, app("mac", "llama.cpp-cpu", 40), app("mac", "onnxruntime-genai-cpu", 20, (1,))))
        # the 1K prompt on a Mac's GPU: two launches a side, or more than 10 % apart; its reply takes one
        prompt = lambda arm, v, *n: app("mac", arm, 40, *n, prefill_tps=str(v))  # noqa: E731
        near = ["measured with a single launch on one side and no more than 10 % apart"]
        for v, minutes, want in ((108, ((0,), (1,)), near), (108, ((0, 2), (1, 3)), []), (111, ((0,), (1,)), [])):
            two = prompt("mlx-swift", v, minutes[0]), prompt("llama.cpp", 100, minutes[1])
            self.assertEqual(board.not_ranked("mac", LONG, *two, "prefill_tps"), want)
            self.assertEqual(board.order("mac", LONG, *two, "prefill_tps"), None if want else (0, board.SAME_BITS))
        self.assertEqual(why("mac", app("mac", "mlx-swift", 43), app("mac", "llama.cpp", 40, (1,))), [])
        # a phone of a device lab is the same model of phone, and needs two launches as well
        lab = board.IPHONE_17_PRO + " (DDP iphone17pro-1)"
        for minutes, want in ((((0,), (1,)), [single]), (((0, 2), (1, 3)), [])):
            two = [app("ios", arm, v, m, device=lab) for arm, v, m in zip(("mlx-swift", "llama.cpp"), (40, 20), minutes)]
            self.assertEqual(why("ios", *two), want)
            self.assertEqual(board.order("ios", LONG, *two) is None, bool(want))
        # a second launch without a counted pass is none: its replies failed, or only its first pass is there
        for plat, arms, device in (("mac", ("litert-lm-cpu", "onnxruntime-genai-cpu"), "Mac16,9"), ("ios", ("mlx-swift", "llama.cpp"), board.IPHONE_17_PRO)):
            for passes, extra in ((4, {"text_check": "FAIL:reply-empty"}), (1, {})):
                two = [(arm, board.arm_row([row(plat, arm, LONG, n == 0, v, timestamp=f"2026-12-23T01:{m:02d}:{n:02d}Z",
                                                **{**FOUR, "device": device, **(extra if m > 1 and n else {})})
                                            for m in (i, i + 2) for n in range(4 if m < 2 else passes)])) for i, (arm, v) in enumerate(zip(arms, (40, 20)))]
                self.assertEqual([len(a["launches"]) for _, a in two], [1, 1], (plat, passes))
                self.assertIsNone(board.order(plat, LONG, *two), (plat, passes))
        # a launch that ended badly is none
        self.assertEqual(app("mac", "mlx-swift", 40, (0, 2), run_flags="engine-exit-1")[1]["launches"], [])
        # a model of 12 GB or more: in turns that change direction, on the GPU too
        large = {"model_id": "unsloth/Qwen3.8-27B-GGUF/UD-Q4_K_M", "model_file": "Qwen3.8-27B-UD-Q4_K_M.gguf"}
        for other, minutes, ok in (("mlx-swift", (0, 9), False), ("mlx-swift", (1, 2), True)):
            two = app("mac", other, 40, minutes), app("mac", "llama.cpp", 20, (0, 3) if ok else (10, 12), **large)
            self.assertEqual(any("12 GB" in w for w in why("mac", *two)), not ok)
            self.assertEqual(board.order("mac", LONG, *two) is None, not ok)
        self.assertTrue(any("12 GB" in w for w in why("mac", (two[0][0], dict(two[0][1], campaign="another")), two[1])))
        # a file that no list names: by what its record says, and the same turns where nothing does
        size = "the size of a model file is not known, and a large one heats the machine, and these were not measured in turns that change direction"
        for says, heavy in (({"model_disk_mb": "40000"}, True), ({"model_disk_mb": "1561"}, False), ({"model_bytes": "40000000000"}, True), ({}, None)):
            file = {"model_id": "org/Another-70B-GGUF", "model_file": "Another-70B.gguf", "model_disk_mb": "", **says}
            for minutes, turns in (((1, 2), True), ((10, 12), False)):
                pair = app("mac", "mlx-swift", 40, (0, 3), **file), app("mac", "llama.cpp", 20, minutes, **file)
                self.assertIs(board._heavy("mac", pair[1]), heavy, says)
                found = why("mac", *pair)
                self.assertEqual([size in found, any("12 GB" in w for w in found)], [heavy is None and not turns, heavy is True and not turns], (says, minutes))
                self.assertEqual(board.order("mac", LONG, *pair) is None, heavy is not False and not turns, (says, minutes))
        self.assertEqual(build_summary.device_row("results/raw/s/1.json", {"metrics": {"coldRun": True}, "model": {"onDiskSizeMB": 1561}}, {})["model_disk_mb"], 1561)

    def test_a_launch_gives_one_number(self):
        def app(plat, arm, launches, metric="decode_tps", task=LONG, **extra):
            """A number of launches with these counted passes, after a first one; a pass 5 is what comes after the fourth value. On Windows
            the passes of a launch carry one time, elsewhere each its own."""
            rows = [row(plat, arm, task, n == 0, minute=m, **{**FOUR, **({"launch_pass": str(n + 1), "counted_pass": str(len(passes) + 1), "source": "one.jsonl"} if plat == "windows" else {}), metric: str(v),
                                                                 "timestamp": f"2026-12-23T01:{m:02d}:{0 if plat == 'windows' else n:02d}Z", **extra})
                    for m, passes in enumerate(launches) for n, v in enumerate((1, *passes))]
            return arm, board.arm_row(rows)
        steady = lambda v: [(v, v, v)] * 3  # noqa: E731
        warm_windows = patch.dict(board.REGIME, windows="warm")
        warm_windows.start()
        self.addCleanup(warm_windows.stop)
        # the middle one of the launches' middle passes, never one middle over all passes: 104.6, not 107.05; the ends are the launches'
        two = [(102, 102.1, 108), (107, 107.1, 107.2)]
        for plat, arms in (("mac", ("mlx-swift", "llama.cpp")), ("ios", ("mlx-swift", "llama.cpp")), ("linux", ("litert-lm-cpu", "llama.cpp")),
                           ("windows", ("litert-lm-gpu", "llama.cpp-gpu"))):
            for metric, key in (("decode_tps", "warm"), ("prefill_tps", "prefill"), ("ttft_ms", "ttft")):
                extra = {"first_step_ms": ""} if metric == "prefill_tps" else {}
                a = app(plat, arms[1], two, metric, **extra)[1]
                self.assertAlmostEqual(a[key], 104.6, msg=(plat, metric))
                self.assertEqual((a["ranges"][metric], a["launches"][1:] and len(a["launches"])), ([102.1, 107.1, 6], 2), (plat, metric))
                # one launch: its counted passes
                self.assertEqual(app(plat, arms[1], [(103, 101, 102)], metric)[1]["ranges"][metric], [101, 103, 3])
            self.assertIsNone(board.order(plat, LONG, app(plat, arms[1], two), app(plat, arms[0], steady(100))))
        self.assertAlmostEqual(app("mac", "llama.cpp", two, "prefill_tps")[1]["prefill_ordered"], 104.6)
        self.assertEqual(board.order("mac", LONG, app("mac", "llama.cpp", [(105, 106, 111), (107, 107.1, 107.2)]), app("mac", "mlx-swift", steady(100))),
                         (0, board.SAME_BITS))
        # a pass after the fourth counts for nothing; more than 5 % faster than the middle of 2 to 4, it says the launch was still rising
        for last, words in ((109, False), (109.3, True), (90, False)):
            for plat, arms in (("mac", ("mlx-swift", "llama.cpp")), ("windows", ("litert-lm-gpu", "llama.cpp-gpu"))):
                for metric, passes in (("decode_tps", (103, 104, 107, last)), ("ttft_ms", tuple(104 / v * 104 for v in (103, 104, 107, last)))):
                    a = app(plat, arms[1], [passes] * 3, metric, first_step_ms="", harness_stamp="r-protocol-r4")
                    self.assertAlmostEqual(a[1]["warm" if metric == "decode_tps" else "ttft"], 104)
                    self.assertEqual((a[1]["ranges"][metric][2], list(a[1]["rising"])), (9, [metric] if words else []), (last, metric))
                    beside = app(plat, arms[0], steady(60 if metric == "decode_tps" else 200), metric, first_step_ms="", harness_stamp="r-protocol-r4")
                    self.assertEqual(board.not_ranked(plat, LONG, a, beside, metric), [])        # it is ahead, and faster still
                    self.assertEqual(board.order(plat, LONG, a, beside, metric), (0, board.SAME_BITS), (plat, metric, last))
                    said = board.order_words(plat, LONG, a, beside, metric, names=("A", "B"))
                    self.assertEqual(said, "A is faster (same bits)" + "; A was still getting faster; it was faster all the same" * words)
                    # behind, it could have been the faster one
                    beside = app(plat, arms[0], steady(200 if metric == "decode_tps" else 60), metric, first_step_ms="", harness_stamp="r-protocol-r4")
                    self.assertEqual(any("still rising" in w for w in board.not_ranked(plat, LONG, a, beside, metric)), words)
                    self.assertEqual(board.order(plat, LONG, a, beside, metric) is None, words, (plat, metric, last))
        # it is the middle one of the launches that says so, not one of them
        self.assertEqual(app("windows", "llama.cpp-gpu", [(100, 100, 100, v) for v in (120, 101, 102)])[1]["rising"], {})
        for plat in ("windows", "mac"):
            self.assertAlmostEqual(app(plat, "llama.cpp-gpu", [(100, 100, 100, v) for v in (120, 110, 102)])[1]["rising"]["decode_tps"], 10)
        # five passes a launch are the state of four
        self.assertEqual({app("windows", "llama.cpp-gpu", [p] * 3)[1]["warm_state"] for p in ((9, 9, 9), (9, 9, 9, 9))}, {FULL})
        # Linux: its starts count, not the passes of one; Windows: three launches a side
        single, few = "one side has a single launch, and here one launch a side gave false orders", "one side has fewer than 3 launches"
        for plat, arms, n, want in (("linux", ("litert-lm-cpu", "llama.cpp"), 1, single), ("linux", ("litert-lm-cpu", "llama.cpp"), 2, ""),
                                    ("windows", ("litert-lm-gpu", "llama.cpp-gpu"), 2, few), ("windows", ("litert-lm-gpu", "llama.cpp-gpu"), 3, "")):
            pair = app(plat, arms[0], steady(40)[:n]), app(plat, arms[1], steady(20))
            self.assertEqual(board.not_ranked(plat, LONG, *pair), [want] if want else [], (plat, n))
            self.assertEqual(board.order(plat, LONG, *pair) is None, bool(want))
        # ExecuTorch's program on a Mac is started for every run
        a = board.arm_row([row("mac", "executorch-mlx", NATIVE, i == 0, 20 + i, i) for i in range(4)])
        self.assertEqual((len(a["launches"]), a["warm"], a["ranges"]["decode_tps"]), (3, 22, [21, 23, 3]))

    def test_the_launch_that_builds_the_cache_is_none_that_an_order_counts(self):
        """latest_session counts it as made, so that a sitting of three launches with it is no short one. It enters no number, and it is
        none of the three launches a side that an order needs: a row with two others shows its number and has no order."""
        def side(plat, arm, value, launches, built):
            """One pass a launch on Android, five on Windows; the first launch built the engine's cache (built) and read 9."""
            return arm, board.arm_row([
                row(plat, arm, LONG, n == 0, 9 if built and m == 0 else value, timestamp=f"2026-12-23T0{m}:00:00Z", first_ever=str(built and m == 0),
                    **FOUR, **({"launch_pass": str(n + 1), "counted_pass": "5", "source": "one.jsonl"} if plat == "windows" else {}))
                for m in range(launches) for n in range(5 if plat == "windows" else 1)])
        other = side("windows", "llama.cpp-gpu", 20, 3, False)
        for launches, built, counted in ((3, True, 2), (2, False, 2), (4, True, 3), (3, False, 3)):
            a = side("windows", "litert-lm-gpu", 40, launches, built)
            self.assertEqual((a[1]["warm"], len(a[1]["launches"])), (40, counted), (launches, built))
            self.assertEqual(board.not_ranked("windows", LONG, a, other), ["one side has fewer than 3 launches"] if counted < 3 else [], (launches, built))
            self.assertEqual(board.order("windows", LONG, a, other) is None, counted < 3, (launches, built))
        a = side("android", "litert-lm-gpu", 40, 3, True)
        self.assertEqual((a[1]["cold_median"], len(a[1]["launches"])), (40, 2))
        self.assertIsNone(board.order("android", LONG, a, side("android", "llama.cpp-gpu", 20, 3, False)))

    def test_a_phones_cpu_needs_the_same_cores_and_its_makers_threads(self):
        """2026-12-23: in a sitting made from an S26's own runs, "llama.cpp is faster" became "LiteRT-LM is faster" without a word
        when llama.cpp was held on the small cores (taskset 0f) or ran with -t 1. Both stood in its records."""
        INT4, Q4 = FOUR["model_file"], "m-Q4_K_M.gguf"

        def side(arm, value, minutes, mask="none", threads=None, plat="android"):
            threads = threads if threads is not None else "4" if arm.startswith(("llama", "exec")) else "default"
            return arm, board.arm_row([
                row(plat, arm, NATIVE, False, value + i, timestamp=f"2026-12-23T01:{m:02d}:00Z", model_id=FOUR["model_id"], campaign="one",
                    model_file=INT4 if arm.startswith("litert") else Q4, cpu_capped="true", cpu_cap_drop_pct="12", cpu_cap_start_drop_pct="0",
                    harness_stamp="cli+llama-bench-d1024", device="SM-S942Q", cpu_mask=mask, cpu_threads=threads)
                for i, m in enumerate(minutes)])

        def why(ours={}, rival={}, arms=("litert-lm-cpu", "llama.cpp")):
            two = side(arms[0], 40, (0, 10), **ours), side(arms[1], 20, (5, 9), **rival)
            found = [(w, *words) for w, *words in board.unlike("android", NATIVE, *two)]
            self.assertEqual(found, [(w, b, a) for w, a, b in board.unlike("android", NATIVE, *reversed(two))])   # neither side is spared
            if found:
                self.assertIsNone(board.order("android", NATIVE, *two))
            return found
        cores, threads = "not started on the same cores", "not the number of threads its maker names for a phone"
        self.assertEqual(why(), [])
        self.assertEqual(why({"mask": "f0"}, {"mask": "f0"}), [])          # the Pixel 8a's middle four, on both sides
        self.assertEqual(why({}, {"mask": "f"}), [(cores, "no core mask", "core mask f")])
        self.assertEqual(why({"mask": "7c"}, {"mask": "3c"}), [(cores, "core mask 7c", "core mask 3c")])
        self.assertEqual(why({"mask": "f0"}), [(cores, "core mask f0", "no core mask")])
        # LiteRT-LM chose its own cores, and the record shows it: our mask did not count there, whatever the other side has
        for picked in ("none, picked 4-8", "f0, picked 4-8"):
            for rival in ("none", "f0"):
                self.assertEqual(why({"mask": picked}, {"mask": rival}), [])
        # a record that does not show it is compared as any other; so is a row of which one launch does not show it
        self.assertEqual(why({"mask": "none"}, {"mask": "f0"}), [(cores, "no core mask", "core mask f0")])
        shown, silent = side("litert-lm-cpu", 40, (0,), mask="none, picked 4-8"), side("litert-lm-cpu", 40, (10,))
        mixed = dict(shown[1], cpu_masks=shown[1]["cpu_masks"] + silent[1]["cpu_masks"])
        self.assertEqual(list(board._cores_and_threads((shown[0], mixed), side("llama.cpp", 20, (5, 9), "f0"))), [(cores, "no core mask", "core mask f0")])
        for held in ("none, ran on 0-3",):
            for both in (False, True):
                arms = ("executorch-xnnpack", "llama.cpp") if both else ("litert-lm-cpu", "llama.cpp")
                self.assertEqual(why({"mask": held} if both else {}, {"mask": held}, arms),
                                 [("an engine ran on other cores than the bench gave it", "ran on 0-3" if both else "", "ran on 0-3")])
        # each engine's own number, on whichever side
        self.assertEqual(why({}, {"threads": "1"}), [(threads, "", "1 thread")])
        self.assertEqual(why({"threads": "8"}), [(threads, "8 threads", "")])
        self.assertEqual(why({"threads": "4"}), [])
        self.assertEqual(why({}, {"threads": "default"}), [(threads, "", "no number of threads")])
        self.assertEqual(why({"threads": "9"}, {}, ("executorch-xnnpack", "llama.cpp")), [(threads, "9 threads", "")])
        self.assertEqual(why({}, {}, ("onnxruntime-genai-cpu", "llama.cpp")), [])
        self.assertEqual(why({"threads": "4"}, {}, ("onnxruntime-genai-cpu", "llama.cpp")), [(threads, "4 threads", "")])
        # an older row that does not say is not held to it; one of a runner that names both is, on whatever day
        for silent in ("", "not recorded"):
            for ours, rival, want in (({"threads": silent}, {}, ("the number of threads was not recorded", "threads not recorded", "")),
                                      ({}, {"mask": silent}, ("the cores were not recorded", "", "cores not recorded"))):
                self.assertEqual(why(ours, rival), [want] if silent else [])
        # a processor of another kind, or a phone whose programs cannot bind a core, is not asked
        self.assertEqual([w for w, *_ in board.unlike("android", NATIVE, side("litert-lm-gpu", 40, (0, 10)), side("llama.cpp-gpu", 20, (5, 9), "f", "6"))], [])

    def test_the_summary_says_how_a_phone_cpu_run_was_started(self):
        def said(runtime="llama.cpp", system="Android", soc="Tensor G4", **conditions):
            return build_summary.cpu_setup_of({"runtime": runtime, "device": {"systemName": system, "soc": soc}, "conditions": conditions})
        clock = {"policy0": {"cpus": "0-5"}, "policy6": {"cpus": "6-7"}}
        cli = "LD_LIBRARY_PATH=/x ./llama-cli -m m.gguf -t 4 -c 2048 -tb 8"
        self.assertEqual(said(cpuAffinity="none", cpusAllowedList="0-7", cpuMaxFreqMHz=clock, engineCommand=cli), ("none", "4"))
        self.assertEqual(said(cpuAffinity="taskset 0f", cpusAllowedList="0-3", cpuMaxFreqMHz=clock, engineCommand=cli), ("f", "4"))
        self.assertEqual(said(cpuAffinity="none", cpusAllowedList="0-3", cpuMaxFreqMHz=clock), ("none, ran on 0-3", ""))
        self.assertEqual(said(cpuAffinity="taskset f0", cpusAllowedList="0-7", cpuMaxFreqMHz=clock), ("f0, ran on 0-7", ""))
        # LiteRT-LM picks its cores on Google's chips (a Pixel 9 without a mask: 4-7), and takes 4 threads where no number is named
        self.assertEqual(said("litert-lm-cpu", cpuAffinity="none", cpusAllowedList="4-7", cpuMaxFreqMHz=clock,
                              engineCommand="./litert_lm_main --backend=cpu"), ("none, picked 4-7", "default"))
        self.assertEqual(said("litert-lm-cpu", cpuAffinity="taskset f0", cpusAllowedList="4-6", cpuMaxFreqMHz=clock), ("f0, picked 4-6", ""))
        # on any other chip it does not, so there somebody else held it on these cores
        self.assertEqual(said("litert-lm-cpu", soc="SM8850", cpuAffinity="none", cpusAllowedList="0-3", cpuMaxFreqMHz=clock), ("none, ran on 0-3", ""))
        for shows_nothing in ({}, {"cpusAllowedList": "0-7"}):       # no list, or the cores that every program has
            self.assertEqual(said("litert-lm-cpu", cpuAffinity="none", cpuMaxFreqMHz=clock, **shows_nothing), ("none", ""))
        # a run of two launches names a command for each; ExecuTorch says itself how many it took
        self.assertEqual(said(cpuAffinity="none", launches=[{"engineCommand": "./llama-bench -t 4"}, {"engineCommand": "./llama-bench -t 1"}]),
                         ("none", "1 / 4"))
        self.assertEqual(said(cpuAffinity="none", engineCommand="./a -t 4 ; ./a -p 1"), ("none", "4 / default"))
        self.assertEqual(said("executorch-xnnpack", cpuAffinity="taskset f0", cpusAllowedList="4-7", cpuThreads=9,
                              engineCommand="./llama_main --model_path=m.pte"), ("f0", "9"))
        self.assertEqual(said(), ("", ""))
        self.assertEqual(said(cpuSetupForm=1), ("not recorded", "not recorded"))
        self.assertEqual(said(cpuSetupForm=1, cpuAffinity="none", engineCommand=cli), ("none", "4"))
        self.assertEqual(said(system="macOS", cpuAffinity="none", engineCommand=cli), ("", ""))

    def test_a_phones_cpu_needs_five_things(self):
        INT4, Q4 = FOUR["model_file"], "m-Q4_K_M.gguf"

        def side(arm, file, minutes=(5, 9), starts=(0, 0), values=(20, 21), sitting="one", day="2026-12-23",
                 plat="android", stamp="cli+llama-bench-d1024", device="SM-S942Q", **extra):
            """One warm run of the protocol task per launch; starts: the clock ceiling at each start, % below the maximum."""
            return arm, board.arm_row([
                row(plat, arm, NATIVE, False, v, timestamp=f"{day}T01:{m:02d}:00Z", campaign=sitting,
                    model_id=FOUR["model_id"], model_file=file,
                    cpu_capped="true", cpu_cap_drop_pct="12", cpu_cap_start_drop_pct="" if s is None else str(s),
                    harness_stamp=stamp, device=device, **extra) for v, m, s in zip(values, minutes, starts)])

        def why(rival, ours=side("litert-lm-cpu", INT4, (0, 10), values=(40, 41)), plat="android"):
            return [w for w, *_ in board.unlike(plat, NATIVE, ours, rival)]
        self.assertEqual(why(side("llama.cpp", Q4)), [])
        # 1: one sitting, in turns, two launches a side
        blocks = "not measured in turns that change direction"
        three = lambda arm, m: side(arm, INT4, m, (0, 0, 0), (20, 21, 22))  # noqa: E731
        self.assertEqual(why(three("llama.cpp", (5, 9, 25)), three("litert-lm-cpu", (0, 10, 20))), [])   # A B B A A B
        self.assertEqual(why(side("llama.cpp", Q4, (5, 15))), [blocks])                            # A B A B: always after A
        self.assertEqual(why(side("llama.cpp", Q4), side("litert-lm-cpu", INT4, (0, 10, 20, 30), (0,) * 4, (40,) * 4)),
                         [blocks])                                                                 # A B B A A A
        self.assertEqual(why(side("llama.cpp", Q4, (15, 25))), [blocks])                           # A A B B
        self.assertEqual(why(side("llama.cpp", Q4, sitting="two", day="2026-12-22")), ["measured on different days"])
        self.assertEqual(why(side("llama.cpp", Q4, sitting="two")), ["measured in different sittings"])
        self.assertEqual(why(side("llama.cpp", Q4, (5,))), ["one side has a single launch"])       # A B A
        # 2: free at the start, and recorded; how far it fell during the launch is no condition
        self.assertEqual(why(side("llama.cpp", Q4, starts=(0, 5))), [])
        self.assertEqual(why(side("llama.cpp", Q4, starts=(0, 6))), ["the processor's clock was already lowered at the start"])
        self.assertEqual(why(side("llama.cpp", Q4, starts=(0, None))), ["the processor's clock at the start was not recorded"])
        # 3: the same before the counted pass (test_not_ranked_names_every_reason), and the reply after the prompt
        self.assertEqual(why(side("llama.cpp", Q4, stamp="cli")), ["the reply did not start at the same place"])
        self.assertEqual(board.unlike("android", NATIVE, side("litert-lm-cpu", INT4, (0, 10)),
                                      side("executorch-xnnpack", Q4, stamp="cli"), "prefill_tps")[1:], [])
        # a lab phone holds its clock down: alike on both sides within 2 points, in one job, which runs on one phone
        jobs = lambda *found: patch.object(board, "_lab_jobs", lambda a: found[0] if a["warm"] > 30 else found[-1])  # noqa: E731
        one_job = jobs({"job 1"})
        one_job.start()
        self.addCleanup(one_job.stop)
        lab = "SM-S942U1 (DDP m1q-36)"
        ours = side("litert-lm-cpu", INT4, (0, 10), (28.3, 28.3), (40, 41), device=lab)
        self.assertEqual(why(side("llama.cpp", Q4, starts=(28.3, 30.3), device=lab), ours), [])
        for starts in ((28.3, 30.4), (26.2, 28.3)):
            self.assertEqual(why(side("llama.cpp", Q4, starts=starts, device=lab), ours),
                             ["the lab phone did not hold the processor's clock alike"])
        self.assertEqual(why(side("llama.cpp", Q4, starts=(28.3, None), device=lab), ours),
                         ["the processor's clock at the start was not recorded"])
        for found in (({"job 1"}, {"job 2"}), ({"job 1", "job 2"},), (set(), set()), ({None},)):
            with jobs(*found):
                self.assertEqual(why(side("llama.cpp", Q4, starts=(28.3, 30.3), device=lab), ours),
                                 ["not known to be measured inside one job on one phone of the lab"], found)
        # only where both ran on the processor; an iPhone's bare arms run on the GPU
        self.assertEqual(why(side("llama.cpp-gpu", Q4, (15, 25), (None, None), sitting="two")), [])
        # an iPhone shows no ceiling: its record is the heat state, and a launch there is known by its cold first pass
        def iphone(arm, minutes, heat="nominal"):
            return arm, board.arm_row([row("ios", arm, NATIVE, cold, 20 + m, timestamp=f"2026-12-23T01:{m:02d}:{s:02d}Z",
                                           thermal_initial=heat) for m in minutes for s, cold in ((0, True), (9, False), (18, False))])
        first = iphone("litert-lm-cpu", (0, 10))
        self.assertEqual(why(iphone("llama.cpp-cpu", (5, 9)), first, "ios")[1:], [])
        self.assertEqual(why(iphone("llama.cpp-cpu", (5, 15)), first, "ios")[1:], [blocks])
        self.assertEqual(why(iphone("llama.cpp-cpu", (5,)), first, "ios")[1:], ["one side has a single launch"])
        for heat in ("fair", ""):
            self.assertEqual(why(iphone("llama.cpp-cpu", (5, 9), heat), first, "ios")[1:],
                             ["a launch did not start at the heat state nominal"])
        self.assertEqual(why(side("mlx-swift", Q4, (15, 25), plat="ios"), side("core-ai", INT4, (0, 10), plat="ios"), "ios"), [])
        # the same start is asked on an iPhone's GPU and Neural Engine too, of the launch and not of its later passes; what is not on record is no reason there
        for arm in ("mlx-swift", "core-ai-ane"):
            for heat, want in (("nominal", []), ("", []), ("fair", ["a launch did not start at the heat state nominal (fair)"])):
                self.assertEqual([w for w in board.not_ranked("ios", NATIVE, iphone("litert-lm" + "-npu" * arm.endswith("ane"), (0, 10)), iphone(arm, (5, 15), heat)) if "heat" in w], want, (arm, heat))
        self.assertFalse(any("heat" in w for w in board.not_ranked("mac", NATIVE, *[cell("mac", a, (20, 21, 22), NATIVE, thermal_initial="fair")
                                                                                     for a in ("mlx-swift", "core-ai")])))
        # two launches a side are enough here
        self.assertEqual(board.ranks("android", NATIVE, {"a": side("litert-lm-cpu", INT4, (0, 10), values=(40, 41)),
                                                         "b": side("onnxruntime-genai-cpu", INT4)}), {"a": "best", "b": "worst"})

    def test_two_versions_start_under_the_same_clock(self):
        def same(a, b, arm="litert-lm-cpu", plat="android", lab=False, sittings=("s", "s")):
            return board.same_start(plat, arm, *({"cpu_start_drops": x, "lab_phone": lab, "campaign": s} for x, s in zip((a, b), sittings)))
        self.assertTrue(same([0, 0], [0, 5]))
        self.assertFalse(same([0, 0], [0, 5.1]))
        self.assertTrue(same([28.3, 28.3], [27, 28.3], lab=True))    # a lab phone holds it down, for both alike
        self.assertFalse(same([28.3, 28.3], [26, 28.3], lab=True))
        self.assertTrue(same([28.3, 28.3], [28.3, 28.3], lab=True, sittings=("s", "t")))
        self.assertTrue(same(None, [30, 30], sittings=("s", "t")))   # not recorded: nothing is said against the pair
        self.assertTrue(same(None, [28.3, 28.3], lab=True))          # on a lab phone within one sitting only
        self.assertFalse(same(None, [28.3, 28.3], lab=True, sittings=("s", "t")))
        self.assertTrue(same([0, 0], [30, 30], "litert-lm-gpu"))
        self.assertTrue(same([0, 0], [30, 30], plat="mac"))

    def test_the_general_android_build_of_llama_cpp_is_an_open_question(self):
        def side(arm, minutes, times=1, engine="v1", device="SM-S942Q", task=LONG, tokens=1355, file=PURE):
            """Two launches in turns from a free clock (tokens None: no count on record): prompt 100 tok/s, first token 20 ms after it, reply 20 tok/s, all of it `times` as fast."""
            return arm, dict(board.arm_row([
                row("android", arm, task, True, 20 * times, minute=m, prefill_tps=str(100 * times), ttft_ms=str(((tokens or 20) * 10 + 20) / times), prompt_tokens=str(tokens or ""),
                    gen_tokens="256", pass_state=FULL, cpu_cap_start_drop_pct="0", engine_version=engine, device=device, **file) for m in minutes]), first_token_clock="one clock")
        def got(times, metric, engine="b13368", **more):
            pair, task = (side("litert-lm-cpu", (0, 10), times, **more), side("llama.cpp", (5, 9), engine=engine, **more)), more.get("task", LONG)
            return [board.order("android", task, *x, metric) for x in (pair, pair[::-1])], board.not_ranked("android", task, *pair, metric)
        first, second = [(0, board.SAME_BITS), (1, board.SAME_BITS)], [(1, board.SAME_BITS), (0, board.SAME_BITS)]
        ran, unsettled = "llama.cpp ran its general Android build here, and ", "whether the Snapdragon build of the same release is faster at this is not settled"
        read = ran + "with Qwen3 0.6B and Gemma 4 E2B the Snapdragon build of the same release read a 1K prompt more than three times as fast"
        untried = "another public build of the same release has not been tried on this phone yet"
        for metric, inside, beyond, here, pixel in (("prefill_tps", 2, 6.1, read, "; on a Galaxy S26 it read the prompt much faster with Qwen3 0.6B and Gemma 4 E2B"), ("ttft_ms", 2, 6.1, read, "; on a Galaxy S26 it read the prompt much faster with Qwen3 0.6B and Gemma 4 E2B"),
                                                    ("decode_tps", 1.9, 2.1, ran + unsettled, "")):
            # twice as fast at the prompt: the other build may be faster still
            self.assertEqual(got(inside, metric), ([None, None], [here]), metric)
            self.assertEqual(got(inside, metric, device="Pixel 8a"), ([None, None], [untried + pixel]), metric)
            self.assertEqual(got(beyond, metric)[0], first, metric)
            # llama.cpp ahead keeps its order. The Snapdragon build, a build that is no release and another phone are not asked
            self.assertEqual(got(0.5, metric)[0], second, metric)
            for more in ({"engine": "b13368-snapdragon"}, {"engine": "v1"}, {"device": "SM-S938Q"}):
                self.assertEqual(got(inside, metric, **more)[0], first, (metric, more))
        # the short chat: bounds alone
        chat = {"task": SHORT, "tokens": 20}
        self.assertEqual([got(t, "decode_tps", **chat) for t in (1.08, 1.2)], [([None, None], [ran + unsettled]), (first, [])])
        self.assertEqual(got(1.08, "decode_tps", device="Pixel 8a", **chat)[1], [untried])
        # most stored chats have no token count: the task says that they are short
        uncounted, a = {"task": SHORT, "tokens": None}, side("llama.cpp", (5, 9), engine="b13368", task=SHORT, tokens=None)[1]
        self.assertEqual((a["prompt_tokens"], [board._asked("android", SHORT, "llama.cpp", a, m)["words"][-1] for m in ("decode_tps", "ttft_ms")]), (None, [ran + unsettled] * 2))
        self.assertEqual([board._build_gain(task, a, "decode_tps") for task in (SHORT, "native-benchmark-20x128", NATIVE, LONG)], [1.08, 1.08, 1.95, 1.95])
        # the numbers stay, and the sentence beside the row says what is true of it: its release, its phone, its text
        rival = lambda **k: side("llama.cpp", (5, 9), **{"engine": "b13368", **k})  # noqa: E731
        note = lambda **k: board.build_note("android", k.get("task", LONG), *rival(**k))  # noqa: E731
        self.assertEqual(rival()[1]["cold_median"], 20)
        s26 = ("llama.cpp ran its general Android build here. With Qwen3 0.6B and Gemma 4 E2B the Snapdragon build of the same release read a 1K prompt more than three times as fast on this phone's "
               "CPU (23 December 2026); this row has not run with it yet.")
        step = ("llama.cpp ran with its default prompt step here. With a step of 60 tokens the same build read a 1K prompt of Qwen3 0.6B 1.7 times as fast on this phone "
                "(23 December 2026); this row has not run with it yet.")
        self.assertEqual([note(), note(device="Pixel 8a"), note(device="Pixel 11 Pro")], [s26, step, step.replace("1.7", "1.9")])
        self.assertEqual([note(engine="b11721"), note(engine="b11721", device="Pixel 8a")], [s26.replace("the same release", "b13368"), step.replace("the same build", "b13368")])
        self.assertEqual([note(device="SM-S942U1 (DDP m1q-36)"), note(device="Pixel 8a (DDP akita-35)")], [s26.replace("this phone", "a Galaxy S26"), step.replace("this phone", "a Pixel 8a")])
        for none in ({"engine": "b13368-snapdragon"}, {"device": "SM-S938Q"}, chat, {"device": "Pixel 8a", **chat}, uncounted, {"device": "Pixel 8a", **uncounted}):
            self.assertEqual(note(**none), "", none)
        self.assertEqual([board.build_note("android", LONG, *side(arm, (5, 9), engine=e)) for arm, e in (("litert-lm-cpu", "v1"), ("llama.cpp-gpu", "b13368"))], ["", ""])
        # a launch with a prompt step of its own: no sentence, and the question stays
        a = dict(rival(device="Pixel 8a")[1], records=[("results/raw/s/1.json", "")])
        for command, said in (("./llama-cli -t 4 -st -ub 60", ""), ("./llama-cli -t 4 -st", step)):
            with patch.object(board, "_raw_file", lambda source, c=command: {"": {"conditions": {"engineCommand": c}}}):
                self.assertEqual(board.build_note("android", LONG, "llama.cpp", a), said)
                self.assertEqual(board._asked("android", LONG, "llama.cpp", a, "prefill_tps")["times"], 5.7)
        # a newer release beside the pinned one is stamped with the release alone: its record says which of the two builds ran
        a = dict(rival()[1], records=[("results/raw/s/1.json", "")])
        for build, said, times in (("b13368-snapdragon", "", None), ("b13368", s26, 5.7), ("", s26, 5.7)):
            with patch.object(board, "_raw_file", lambda source, b=build: {"": {"conditions": {"engineBuild": b}}}):
                self.assertEqual(board.build_note("android", LONG, "llama.cpp", a), said, build)
                self.assertEqual((board._asked("android", LONG, "llama.cpp", a, "prefill_tps") or {}).get("times"), times, build)
        # a first token gains with the reading of the prompt alone
        a = rival()[1]
        self.assertAlmostEqual(board._build_gain(LONG, a, "ttft_ms"), 13570 / (13550 / 5.7 + 20))
        self.assertEqual(board._build_gain(LONG, dict(a, prefill=None), "ttft_ms"), 5.7)
        # a line that says what the Q4_0 file gives is about the same work: the larger one counts. Any other question multiplies
        asked = lambda **q: board._asked("android", LONG, "llama.cpp", dict(a, open={"decode_tps": {"words": ["w"], **q}}), "decode_tps")["times"]  # noqa: E731
        self.assertEqual([asked(times=1.2, llama_file=True), asked(times=2.2, llama_file=True), asked(times=2), asked(times=None)], [1.95, 2.2, 3.9, None])

    def test_a_number_that_is_known_to_read_too_low_says_so_and_is_never_the_slower_one(self):
        def side(arm, engine, times=1, task=LONG, device="SM-S942Q", tokens=1338, **more):
            minutes = (0, 10) if arm.startswith("litert") else (5, 9)
            return arm, dict(board.arm_row([
                row("android", arm, task, True, 20 * times, minute=m, prefill_tps=str(100 * times), ttft_ms=str(tokens * 10 / times), prompt_tokens=str(tokens), pass_state=FULL,
                    cpu_cap_start_drop_pct="0", engine_version=engine, device=device, **{**FOUR, **more}) for m in minutes]), first_token_clock="one clock")
        ort, et = "onnxruntime-genai-cpu", "executorch-xnnpack"
        old, new, snap = (f"onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android {v} (Maven)" for v in ("1.30.0", "1.31.0", "1.30.0-snapshot"))
        slow = "a release that reads a long prompt too slowly on this phone (microsoft/onnxruntime#33196)"
        other = slow.replace("this phone", "a Galaxy S26 and a Pixel 8a, not checked on this phone")
        crowd = "more threads than cores (9 on 4)"
        nine, chat = {"cpu_mask": "f0", "cpu_threads": "9"}, {"task": SHORT, "tokens": 19}
        for arm, engine, more, words in (
                (ort, old, {}, slow), (ort, old, {"task": NATIVE, "tokens": 1024}, slow), (ort, old, {"device": "Pixel 8a"}, slow), (ort, old, {"device": "Pixel 9"}, other),
                (ort, new, {}, ""), (ort, old.replace("1.30.0", "1.30.01"), {}, ""), (ort, old, chat, ""),
                (et, "v1.5.1", {"device": "Pixel 8a", **nine}, crowd), (et, "v1.5.1", {"device": "Pixel 8a", **nine, **chat}, crowd),
                (et, "v1.5.1", {"device": "Pixel 8a", **nine, "cpu_threads": "4"}, ""), (et, "v1.5.1", {"cpu_mask": "none", "cpu_threads": "8"}, "")):
            with self.subTest(arm=arm, engine=engine, **more):
                one, task = side(arm, engine, **more), more.get("task", LONG)
                self.assertEqual(board.beside_mark("android", *one), words and f"⚠ {words}; never called the slower one")
                self.assertEqual((one[1]["cold_median"], one[1]["prefill"]), (20, 100))     # the numbers stay
                for metric in board.SPEEDS:
                    held = [w for w in board.held_back("android", task, one, metric) if "still getting faster" not in w[1]]
                    self.assertEqual(held, [(words, "{} may read too low", 0, None)] if words else [], metric)
        for arm, engine, more in ((ort, old, {}), (et, "v1.5.1", {"device": "Pixel 8a", **nine})):      # both sides on the CPU: an order is at stake
            one, same = side(arm, engine, **more), {k: v for k, v in more.items() if k == "device"}
            for metric in board.SPEEDS:
                with self.subTest(arm=arm, metric=metric):
                    behind, ahead = (one, side("litert-lm-cpu", "v1", 3, **same)), (one, side("litert-lm-cpu", "v1", 0.3, **same))
                    self.assertIsNone(board.order("android", LONG, *behind, metric))
                    self.assertIn(board.known_low("android", *one), board.not_ranked("android", LONG, *behind, metric))
                    self.assertNotIn(board.known_low("android", *one), board.not_ranked("android", LONG, *ahead, metric))      # ahead in spite of it is ahead
        self.assertEqual([board.known_low(plat, ort, side(ort, old)[1]) for plat in ("mac", "ios", "windows")], [""] * 3)
        for start in ("a release that reads a long prompt too slowly", "more threads than cores"):
            self.assertIn("⚠ " + start, board.MARK_LEGEND)

    def test_a_launch_that_built_the_file_cache_is_in_no_number(self):
        def record(launch, i, value, cache, plat="android", first=False):
            return {"runtime": "litert-lm-cpu", "task": LONG, "timestamp": f"2026-12-23T01:{launch}0:00Z", "engineVersion": "v0.21.0",
                    "model": {"id": "org/m", "file": "m.litertlm"}, "device": {"modelIdentifier": "SM-S942Q" if plat == "android" else "Mac15,14", "systemName": "Android" if plat == "android" else "macOS"},
                    "conditions": {"engineCache": cache, "iterationIndex": i}, "metrics": {"decodeTokensPerSecond": value, "coldRun": i == 1, "firstEver": first}}
        def number(*records):
            rows = [build_summary.as_csv_row(build_summary.device_row(f"results/raw/s/{n}.json", r, {})) for n, r in enumerate(records)]
            return board.arm_row(rows)
        built, loaded = ({"xnnpackWeightCache": w, "gpuCache": "absent"} for w in ("built", "loaded"))
        # metrics.firstEver is blank, and only the cache's own line says it: both passes of that launch are out
        a = number(record(1, 1, 10, built), record(1, 2, 11, built), *[record(n, i, v, loaded) for n in (2, 3) for i, v in ((1, 20), (2, 30))])
        self.assertEqual((a["cold_median"], a["cold_n"], a["warm"], a["warm_n"]), (20, 2, 30, 2))
        # our own phones' records have no such line: the mark of the first pass holds for the launch, in the words of a committed summary too
        for passes_as_text in (False, True):
            rows = [build_summary.device_row(f"results/raw/s/{n}-{i}.json", {**record(n, i, v, None, first=n == 1 and i == 1), "runtime": "litert-lm-gpu"}, {})
                    for n, values in ((1, (10, 11)), (2, (20, 30)), (3, (20, 30))) for i, v in enumerate(values, 1)]
            rows = [build_summary.as_csv_row(r) for r in rows] if passes_as_text else rows
            build_summary.mark_first_ever_launches(rows)
            a = board.arm_row([build_summary.as_csv_row(r) for r in rows])
            self.assertEqual((a["cold_median"], a["cold_n"], a["warm"], a["warm_n"]), (20, 2, 30, 2))
        # a Windows launch of two passes keeps the marks of its records, and so does the engines' own benchmark entry
        for more in ({"platform": "windows", "task": LONG}, {"platform": "android", "task": NATIVE}):
            rows = [dict({"first_ever": k == 0, "timestamp": "2026-12-23T01:00:00Z", "runtime": "litert-lm-gpu"}, **more) for k in range(2)]
            build_summary.mark_first_ever_launches(rows)
            self.assertEqual([r["first_ever"] for r in rows], [True, False], more)
        # where the record does not say it, the engine's own line in the log does
        lines = {"written": "VERBOSE: XNNPack weight cache: written to '/data/m.xnnpack_cache'.", "started": "INFO: XNNPack weight cache build for '/data/m' started.",
                 "loaded": "VERBOSE: XNNPack weight cache: loaded from '/data/m.xnnpack_cache'."}
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp:
            for (word, line), arm, plat, mark in ((x, a, p, m) for x in lines.items() for a in ("litert-lm-cpu", "litert-lm-gpu") for p in ("android", "mac") for m in (False, None)):
                d = {**record(1, 1, 10, None, plat, first=mark), "runtime": arm, "provenance": {"rawLog": f"{word}.log"}}
                pathlib.Path(tmp, f"{word}.log").write_text(f"I am a log\n{line}\n")
                marked = build_summary.device_row(os.path.join(tmp, "r.json"), d, {}, campaign="c")["first_ever"]
                self.assertIs(marked, True if (word, arm, plat) in (("written", "litert-lm-cpu", "android"), ("started", "litert-lm-cpu", "android")) else mark, (word, arm, plat))
            gone = {**record(1, 1, 10, None), "provenance": {"rawLog": "gone.log"}}
            self.assertIs(build_summary.device_row(os.path.join(tmp, "r.json"), gone, {}, campaign="c")["first_ever"], False)
        # and the memory is of the other launches too, on every place of compute: the later pass of the first launch held 900 MB
        for arm in ("litert-lm-gpu", "litert-lm-npu", "litert-lm-cpu"):
            rows = [build_summary.device_row(f"results/raw/s/{n}-{i}.json", {**(d := record(n, i, 20, None, first=n == 1 and i == 1)), "runtime": arm,
                                                                               "metrics": {**d["metrics"], "memoryMedianResidentMB": 900 if n == 1 else 600}}, {})
                    for n, i in ((1, 1), (1, 2), (2, 1))]
            build_summary.mark_first_ever_launches(rows)
            self.assertEqual(board.arm_row([build_summary.as_csv_row(r) for r in rows])["mem"], 600, arm)
        # a Mac's runner removes the caches after every launch, and its records say so in a text
        for cache in (built, "beside the model, before: none"):
            self.assertEqual(number(*[record(1, i, 20 + i, cache, "mac") for i in range(1, 5)])["warm"], 23)

    def test_every_reader_of_a_raw_folder_marks_the_whole_launch(self):
        """The mark is on the first pass's record alone, so a reader that does not go through the summary sets it on the other passes itself."""
        import check_against
        import dashboard_job
        import run_mac_matrix
        import session_check
        from history_page import records
        with tempfile.TemporaryDirectory(prefix="same-state-raw-") as tmp:
            name = "2026-12-23-fixture-android"
            passes = pathlib.Path(tmp, "results", "raw", name, "app-path-android")
            passes.mkdir(parents=True)
            for n, i in ((1, 1), (1, 2), (2, 1), (2, 2)):
                (passes / f"r{n}{i}.json").write_text(json.dumps({
                    "id": f"{n}-{i}", "runtime": "litert-lm-gpu", "task": LONG, "timestamp": f"2026-12-23T01:{n}0:00Z", "engineVersion": "v0.21.0",
                    "model": {"id": "org/m", "file": "m.litertlm"}, "device": {"modelIdentifier": "SM-S942Q", "systemName": "Android"}, "conditions": {"iterationIndex": i},
                    "metrics": {"decodeTokensPerSecond": 20 + i, "coldRun": i == 1, "firstEver": n == 1 and i == 1}}))
            raw = pathlib.Path(tmp, "results", "raw")
            (raw / name / "compare.json").write_text("{}")
            check = session_check.Check.__new__(session_check.Check)
            check.raw, check.ctx = str(raw), {"dir_rows": {}, "screens": {}}
            with patch.object(dashboard_job, "ROOT", tmp), patch.object(dashboard_job, "load_rows", lambda: []):
                read = {"dashboard_job": dashboard_job.sitting_rows([f"results/raw/{name}"])}
            read["session_check"], read["check_against"] = check.dir_rows(name), check_against._raw_records(str(raw / name))
            (raw / name / "compare.json").unlink()                 # a comparison is in neither of these two
            run_mac_matrix.build_records_summary(raw / name, pathlib.Path(tmp, "private"), None, [str(raw)])
            with open(os.path.join(tmp, "private", "device-runs.csv"), newline="") as fh:
                read["run_mac_matrix"] = list(csv.DictReader(fh))
            read["history_page"] = records.read(os.path.join(tmp, "results")).rows
            for reader, rows in read.items():
                self.assertEqual(sorted((r["timestamp"][14:16], r["first_ever"]) for r in rows), [("10", "True")] * 2 + [("20", "False")] * 2, reader)

    def test_other_programs_beside_a_side_ask_for_a_larger_lead(self):
        mac, pc, cpu = ((1.0, 10), (1.952, 10), (2.0, 16), (3.9, 16), (4.1, None)), ((1.0, None), (2.0, None)), ((0.5, None), (1.952, None))
        for plat, arms, loads, task in (("mac", ("mlx-swift", "llama.cpp"), mac, NATIVE), ("mac", ("mlx-swift", "llama.cpp"), mac, SHORT), ("mac", ("litert-lm-cpu", "llama.cpp-cpu"), cpu, SHORT),
                                        ("windows", ("litert-lm-gpu", "llama.cpp-vulkan"), pc, NATIVE), ("windows", ("litert-lm-cpu", "llama.cpp"), cpu, NATIVE)):
            for cores, behind in (("", 0), (f"{loads[0][0] - 0.004:.3f}", 0), *loads):
                why, few = f"other programs ran beside a launch ({float(cores or 0):.1f} cores)", ", and a lead of {} % or less proves nothing then"
                # beside the slower side, the faster one, both: how large its lead has to be (None: no lead is enough)
                for busy, asks in (((0,), behind), ((1,), behind and 10 if behind is not None else 10), ((0, 1), behind)):
                    for lead in (9.5, 10.5, 15.5, 16.5, 95):
                        stands = asks is not None and lead > asks
                        pair = [cell(plat, arm, (v - .1, v, v + .1), task, beside_cores=cores if i in busy else "") for i, (arm, v) in enumerate(zip(arms, (21, 21 * (1 + lead / 100))))]
                        pair = [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in pair]     # one a side is not enough on a Mac's CPU
                        got = [board.order(plat, task, *x) for x in (pair, pair[::-1])]
                        self.assertEqual(got, [(1, board.SAME_BITS), (0, board.SAME_BITS)] if stands else [None, None], (plat, arms, cores, busy, lead))
                        words = [w for w in board.not_ranked(plat, task, *pair) if "other programs" in w]
                        self.assertEqual(bool(words), not stands, (plat, arms, cores, busy, lead))
                        if busy != (0, 1) and words:
                            self.assertEqual(words, [why + (few.format(asks) if asks else "")])
                        end = {(0,): "; other programs ran beside A; the lead is larger than what they are known to cost", (1,): "; other programs ran beside B; it was faster all the same"}.get(busy)
                        if stands and end:
                            self.assertEqual(board.order_words(plat, task, *pair, names=("A", "B")).endswith(end), behind != 0)
        # a short chat's prompt is over in a moment, and beside other programs it came up to 13.3 % later: no lead is enough for its first token, for its reply 10 %
        for cores, stands in (("", [1, 1]), ("1.4", [1, None])):
            pair = [cell("mac", arm, (v - .1, v, v + .1), SHORT, ttft_ms=first, harness_stamp="2026-07-30-protocol-r4", beside_cores=c) for arm, v, first, c in (("mlx-swift", 21, "200", cores), ("litert-lm", 25, "100", ""))]
            self.assertEqual([(board.order("mac", SHORT, *pair, metric) or [None])[0] for metric in ("decode_tps", "ttft_ms")], stands, cores)
            self.assertEqual([any("other programs" in w for w in board.not_ranked("mac", SHORT, *pair, metric)) for metric in ("decode_tps", "ttft_ms")], [x is None for x in stands], cores)
        # a side with a clear lead that something else stops: its other programs are no reason, and nothing says that its lead is small
        fast, slow = cell("mac", "mlx-swift", (40, 41, 42), NATIVE, beside_cores="2.1"), cell("mac", "llama.cpp", (20, 20.5, 21), NATIVE)
        self.assertEqual(board.not_ranked("mac", NATIVE, fast, (slow[0], {**slow[1], "builds": 2})), ["the launches of one side are not one build"])
        # each number stands by itself. Qwen3 4B on a PC's GPU: LiteRT-LM's reply is 6.6 % faster, and only llama.cpp's prompt was still rising
        lite = cell("windows", "litert-lm-gpu", (144.9, 145.1, 145.3), NATIVE, prefill_tps="900", ttft_ms="1100")
        for prompt, first in (("700", "1400"), ("1200", "800")):
            rival = cell("windows", "llama.cpp-cuda", (136, 136.2, 136.4), NATIVE, prefill_tps=prompt, ttft_ms=first)
            for what, stops in ((None, ()), ("prefill_tps", ("prefill_tps", "ttft_ms")), ("ttft_ms", ("prefill_tps", "ttft_ms")), ("decode_tps", ("decode_tps",))):
                late = rival[0], {**rival[1], "rising": {what: 7} if what else {}, "first_token_clock": lite[1]["first_token_clock"]}
                for metric in board.SPEEDS:
                    calm = board.order("windows", NATIVE, lite, (late[0], {**late[1], "rising": {}}), metric)
                    self.assertIsNotNone(calm, metric)
                    self.assertEqual(board.order("windows", NATIVE, lite, late, metric), None if metric in stops and calm[0] == 0 else calm, (prompt, what, metric))
        # still getting faster and other programs beside it: the line says both
        a = ("llama.cpp", {**cell("mac", "llama.cpp", (40, 41, 42), NATIVE, beside_cores="1.5")[1], "rising": {"decode_tps": 7}})
        self.assertEqual(board.order_words("mac", NATIVE, a, cell("mac", "mlx-swift", (20, 21, 22), NATIVE), names=("A", "B")),
                         "A is faster (same bits); A was still getting faster; it was faster all the same; other programs ran beside A; it was faster all the same")
        # only the launches that count are asked
        rows = [row("mac", "mlx-swift", NATIVE, False, 20, n, beside_cores=cores, first_ever=first) for n, (cores, first) in enumerate((("1.9", "True"), ("0.21", ""), ("0.3", "")))]
        self.assertEqual(board.arm_row(rows)["beside_cores"], 0.3)
        # each platform's own fields
        for conditions, want in (({"busyOthers": ["du:52%", "mds_stores:103%"]}, 1.55), ({"busyOthers": []}, 0), ({"busyCoresBeforeLaunch": 0.6251}, 0.625),
                                 ({"busyOthers": ["du:52%"], "busyCoresBeforeLaunch": 2.9}, 2.9), ({}, None),
                                 ({"hostCpu": {"busyPercent": {str(n): 1 for n in range(16)}}, "hostBefore": {"cpuBusyPercent": 3.1, "processorTimePercent": 9}, "hostAfter": {"cpuBusyPercent": 2}}, 0.496),
                                 # the older job read another counter, which stands far above the programs' own time
                                 ({"hostCpu": {"busyPercent": {str(n): 1 for n in range(16)}}, "hostBefore": {"cpuBusyPercent": 26}, "hostAfter": {"cpuBusyPercent": 20}}, None)):
            self.assertEqual(build_summary.beside_cores_of({"conditions": conditions}), want, conditions)

    def test_the_start_of_the_clock_decides_and_not_its_fall(self):
        def rows(starts, falls, device="SM-S942Q"):
            return [row("android", "litert-lm-cpu", SHORT, True, v, i, device=device, cpu_capped="true", cpu_cap_drop_pct=str(f), cpu_cap_start_drop_pct=str(s))
                    for i, (v, s, f) in enumerate(zip((40, 41, 42), starts, falls))]
        def shown(rows, a):
            a = {**a, "arm": "litert-lm-cpu", "platform": "android", "task": SHORT, "engine": "v1", "cpu_capped_counted": f"{a['cpu_capped_counted_n']}/{len(rows)}"}
            return render_dashboard.cap_mark(a)
        # a free start: every launch counts, and the largest fall is shown
        a = board.arm_row(free := rows((0, 5, 0), (16.2, 63.2, 40)))
        self.assertEqual((a["n"], a["cold_median"], a["cpu_capped_n"]), (3, 41, 0))
        self.assertEqual(shown(free, a), "◇ cpu-capped, counted (free at the start), max drop 63.2 % (3 of 3 runs)")
        self.assertNotIn("ceiling_fell", board.cell_row(free))
        # a lowered start, or none on record: the line stays, and the cell shows them with the note alone
        for starts in ((5.1, 6, 7), ("", "", "")):
            low = rows(starts, (16.2, 63.2, 40))
            self.assertEqual((board.arm_row(low)["n"], board.cell_row(low)["ceiling_fell"]), (0, board.CEILING_NOTE), starts)
        self.assertEqual(board.arm_row(rows((0, "", ""), (40, 40, 40)))["n"], 1)
        # a lab's phone was held down from the start, and the note says at how much
        for starts, words in (((28.3, 34, 28.3), "66 to 72"), ((28.3,) * 3, "72")):
            lab = rows(starts, (28.3, 53, 34), "SM-S942U1 (DDP m1q-36)")
            a, note = board.cell_row(lab), f"the lab's phone started with its big cores' clock ceiling at {words} % of the maximum"
            self.assertEqual((board.arm_row(lab)["n"], a["n"], a["ceiling_fell"]), (0, 3, note))
            self.assertEqual(shown(lab, a), f"⚠ {note}, no order (3 of 3 runs)")
            self.assertIn(note, board.not_ranked("android", SHORT, ("litert-lm-cpu", a), ("llama.cpp", a)))

    def test_a_token_count_that_is_not_recorded_leaves_no_order(self):
        for key, what in (("prompt_tokens", "prompt"), ("gen_tokens", "reply")):
            for missing in ((1,), (0, 1)):
                pair = [cell("mac", arm, v, NATIVE, **({key: ""} if i in missing else {})) for i, (arm, v) in enumerate((("mlx-swift", (20, 21, 22)), ("llama.cpp", (40, 41, 42))))]
                for metric in board.SPEEDS:
                    self.assertIn(f"the number of the {what}'s tokens was not recorded", board.not_ranked("mac", NATIVE, *pair, metric))
                    self.assertIsNone(board.order("mac", NATIVE, *pair, metric))
                self.assertEqual(board.unlike("mac", NATIVE, *pair), [])        # no mark beside the numbers

    def test_a_forced_first_token_of_litert_lm_is_no_time_by_the_apps_clock(self):
        # the engine makes it from the prompt's time and a mean reply step; the other side's is the first token as the app saw it
        app = {"harness_stamp": "2026-07-30-protocol-r4"}
        for plat in ("mac", "ios"):
            pair = [cell(plat, arm, v, NATIVE, metric="ttft_ms", **app, **more) for arm, v, more in (
                ("litert-lm", (300, 301, 302), {"first_step_ms": "", "prefill_tps": "3600"}), ("llama.cpp", (290, 291, 292), {}))]
            self.assertIsNone(board.order(plat, NATIVE, *pair, "ttft_ms"), plat)
            self.assertTrue(board.not_ranked(plat, NATIVE, *pair, "ttft_ms"), plat)

    def test_a_reply_whose_two_clocks_disagree_is_in_no_order(self):
        why = "the two clocks of one side's reply disagree: its engine's speed and its tokens by the wall clock are more than 10 % apart"
        for wall, want in (("100", False), ("92", False), ("", False), ("90", True), ("47", True), ("212", True)):
            pair = cell("mac", "mlx-swift", (40, 41, 42), LONG), cell("mac", "litert-lm", (100, 100, 100), LONG, decode_tps_wall=wall)
            self.assertEqual(why in board.not_ranked("mac", LONG, *pair), want, wall)
            self.assertEqual(board.order("mac", LONG, *pair) is None, want, wall)
            self.assertFalse(why in board.not_ranked("mac", LONG, *pair, "prefill_tps"))

    def test_the_newest_release_stands_whatever_ran_last(self):
        def sitting(plat, arm, version, day, value):
            return [dict(r, campaign=f"{version}-{day}", engine_version=version, timestamp=f"2026-12-{day}T01:0{i}:00Z")
                    for i in range(3) for r in [row(plat, arm, SHORT, True, value + i, i)]]
        for plat, arm, old, new in (("android", "llama.cpp", "b9999", "b13368"), ("android", "llama.cpp-gpu", "b11469-snapdragon", "b13368-snapdragon"),
                                    ("windows", "llama.cpp-gpu", "b11721-win-vulkan-x64", "b13368-win-vulkan-x64"),
                                    ("windows", "llama.cpp-cuda", "b11721-win-cuda-13.4-x64", "b13368-win-cuda-13.3-x64"),
                                    ("android", "litert-lm-gpu", "v0.9.0", "v0.21.0")):
            for rows in (sitting(plat, arm, new, 21, 20) + sitting(plat, arm, old, 22, 40), sitting(plat, arm, old, 21, 40) + sitting(plat, arm, new, 22, 20)):
                self.assertEqual({r["engine_version"] for r in board.latest_session(rows)[0]}, {new})
            # a build under a label stays behind every release; two builds of one release go by time
            for label in ("main@1dadd00c", new + "-mine"):
                self.assertEqual({r["engine_version"] for r in board.latest_session(sitting(plat, arm, old, 21, 20) + sitting(plat, arm, label, 22, 40))[0]}, {old})
        self.assertEqual(board.latest_session(sitting("windows", "llama.cpp-cuda", "b13368-win-cuda-13.4-x64", 21, 20)
                                              + sitting("windows", "llama.cpp-cuda", "b13368-win-cuda-13.3-x64", 22, 20))[1], "2026-12-22")
        # names without a release number go by time, as before
        self.assertEqual(board.latest_session(sitting("mac", "mlx-swift", "f" * 40, 21, 20) + sitting("mac", "mlx-swift", "0" * 40, 22, 20))[1], "2026-12-22")

    def test_a_night_for_two_versions_gives_no_table_its_number(self):
        """A phone's night with two versions of one runtime has no other runtime in it. Its number of the old version is newer than the
        one of the weekly sitting, and an order on a phone's processor needs both sides from one set of runs."""
        week, night, first = (f"results/raw/2026-12-{day}-dashboard-v1-s26-{name}-android" for day, name in ((20, "t"), (22, "repeat"), (23, "repeat-first")))

        INT4, Q4 = FOUR["model_file"], "m-Q4_K_M.gguf"

        def runs(arm, values, campaign, minutes, version="v1", **extra):
            return [row("android", arm, NATIVE, False, v, timestamp=f"{campaign[12:22]}T01:{m:02d}:00Z", campaign=campaign, engine_version=version,
                        model_id=FOUR["model_id"], model_file=Q4 if arm == "llama.cpp" else INT4,
                        cpu_capped="true", cpu_cap_drop_pct="12", cpu_cap_start_drop_pct="0",
                        harness_stamp="cli+llama-bench-d1024", device="SM-S942Q", **extra) for v, m in zip(values, minutes)]
        other = "llama.cpp", board.arm_row(runs("llama.cpp", (20, 21), week, (5, 9)))
        weekly, again = runs("litert-lm-cpu", (40, 41), week, (0, 10)), runs("litert-lm-cpu", (50, 51, 52), night, (0, 10, 20))
        for rows in (weekly, weekly + again, weekly + again + runs("litert-lm-cpu", (60, 61, 62), first, (0, 10, 20))):
            ours = "litert-lm-cpu", board.arm_row(rows)
            self.assertEqual((ours[1]["campaign"], ours[1]["warm"]), (week, 40.5))
            self.assertEqual(board.unlike("android", NATIVE, ours, other), [])
        # where the weekly sitting has no number of this version and file, the night's one stands
        for name, rows in (("no other sitting", []), ("another version", runs("litert-lm-cpu", (40, 41), week, (0, 10), "v0")),
                           ("a check run", weekly[:1]), ("its runs ended badly", [dict(r, run_flags="WRONG_EXIT") for r in weekly])):
            self.assertEqual(board.arm_row(rows + again)["campaign"], night, name)
        # a computer's second morning runs the other runtime again too: its newest sitting stands
        pc = [[dict(r, platform="windows", campaign=c, timestamp=f"{c[:10]}T01:{i:02d}:00Z") for i, r in enumerate(again)]
              for c in ("2026-12-20-dashboard-v1-windows", "2026-12-22-dashboard-v1-repeat-windows")]
        self.assertEqual(board.latest_session(pc[0] + pc[1])[1], "2026-12-22")

    def test_three_passes_of_one_launch_are_not_three_launches(self):
        # the passes of a launch carry one time, the start of the launch, in every stored record of a phone and of the PC
        for plat, arms in (("android", ("litert-lm-gpu", "llama.cpp-gpu")), ("windows", ("litert-lm-gpu", "llama.cpp-cuda")),
                                 ("windows", ("litert-lm-cpu", "llama.cpp"))):
            for launches, want in ((1, "one side has fewer than 3 launches"), (2, "one side has fewer than 3 launches"), (3, None)):
                pair = [(arm, board.arm_row([row(plat, arm, NATIVE, False, v + p / 10, timestamp=f"2026-12-23T01:{n}{i}:00Z", **FOUR)
                                             for n in range(launches) for p in range(3)])) for i, (arm, v) in enumerate(zip(arms, (40, 30)))]
                self.assertEqual([len(a["launches"]) for _, a in pair], [launches] * 2)
                self.assertEqual(board.order(plat, NATIVE, *pair) is None, bool(want), (plat, launches))
                self.assertEqual(want in board.not_ranked(plat, NATIVE, *pair) if want else board.not_ranked(plat, NATIVE, *pair) == [], True)

    def test_a_change_of_a_version_needs_the_start_of_an_order(self):
        """On a phone's CPU; one function says it for two runtimes and for two versions of one."""
        def why(a, b, arm="litert-lm-cpu", plat="android", lab=False):
            sides = [{"cpu_start_drops": x, "lab_phone": lab, "start_heat": x} for x in (a, b)]
            return board.slowed_start(plat, arm, *sides, one_job=False)
        lowered = "the processor's clock was already lowered at the start"
        self.assertEqual([why([0, 0], [0, 5]), why([0, 0], [0, 5.1]), why([28, 28], [28, 28])], ["", lowered, lowered])
        self.assertEqual(why(None, [0, 0]), "the processor's clock at the start was not recorded")
        self.assertEqual([why([28.3, 28.3], [27, 28.3], lab=True), why([28.3, 28.3], [26, 28.3], lab=True)],
                         ["", "the lab phone did not hold the processor's clock alike"])
        with patch.object(board, "_lab_jobs", lambda a: a["jobs"]):
            same, other = ({"cpu_start_drops": [28, 28], "lab_phone": True, "jobs": {job}} for job in ("a", "b"))
            self.assertEqual([board.slowed_start("android", "litert-lm-cpu", same, b, one_job=one) for b in (same, other) for one in (True, False)],
                             ["", "", "not known to be measured inside one job on one phone of the lab", ""])
        self.assertEqual([why(["nominal"], [heat], plat="ios") for heat in ("nominal", "fair")], ["", "a launch did not start at the heat state nominal"])
        self.assertEqual([why([0, 0], [30, 30], "litert-lm-gpu"), why(None, None, "litert-lm-gpu"), why([0, 0], [30, 30], plat="mac")], [""] * 3)

    def test_the_later_passes_alone(self):
        """A phone's text cell reads the first pass of each launch; both speeds of the later ones are there when somebody asks."""
        rows = [row("android", "litert-lm-cpu", LONG, cold, decode, minute=m, prefill_tps=str(prompt + m))
                for m in range(3) for cold, decode, prompt in ((True, 20, 300), (False, 24, 400))]
        first, later = board.arm_row(rows), board.arm_row(rows, later=True)
        self.assertEqual((first["cold_median"], first["prefill"], later["warm"], later["prefill"]), (20, 301, 24, 401))
        self.assertEqual((board.first_full_pass("android", LONG, first), board.first_full_pass("android", LONG, later)), (True, False))

    def test_a_prompt_clock_that_stopped_early_is_in_no_order(self):
        """llama.cpp in the Mac app before 2026-12-05 22:27 UTC (run_flags.PROMPT_CLOCK_EARLY): the rate is no number, and no
        other llama.cpp row with the same fault is held against it either."""
        def side(speed, flag=""):
            return "llama.cpp", board.arm_row([row("mac", "llama.cpp", LONG, False, minute=m, prefill_tps=str(speed + m), run_flags=flag)
                                               for m in range(3)])
        early = board.run_flags.PROMPT_CLOCK_EARLY
        self.assertEqual(board.order("mac", LONG, side(200), side(100), "prefill_tps")[0], 0)
        self.assertIsNone(side(200, early)[1]["prefill_ordered"])
        # beside runs with a right clock it is left out of the row's own prompt speed too, not only out of the order
        mixed = board.arm_row([row("mac", "llama.cpp", LONG, False, minute=m, prefill_tps=speed, run_flags=flag)
                               for m, (speed, flag) in enumerate([("100", ""), ("900", early), ("120", "")])])
        self.assertEqual(mixed["prefill"], 110)
        for other in (side(100, early), side(100)):
            self.assertIsNone(board.order("mac", LONG, side(200, early), other, "prefill_tps"))
    def test_a_lab_phone_is_another_phone(self):
        ours, lab = "SM-S942Q", "SM-S942U1 (DDP m1q-36)"
        for arms in (("litert-lm-gpu", "llama.cpp-gpu"), ("litert-lm-npu", "llama.cpp-npu")):
            for devices, ok in (((ours, lab), False), ((lab, ours), False), ((ours, ours), True), ((lab, lab), True)):
                pair = [cell("android", arm, v, NATIVE, cold=False, device=d) for arm, v, d in zip(arms, ([20, 21, 22], [40, 41, 42]), devices)]
                self.assertEqual(board.order("android", NATIVE, *pair) is not None, ok, (arms, devices))
                self.assertEqual(any("another phone" in w for w in board.not_ranked("android", NATIVE, *pair)), not ok)
        # a sitting on one phone never stands in for a shorter one on the other
        full, short = ([row("android", "litert-lm-gpu", SHORT, True, 20 + i, i, campaign=c, device=d, timestamp=f"2026-12-{day}T01:0{i}:00Z") for i in range(n)]
                       for c, d, day, n in (("lab", lab, 21, 3), ("own", ours, 23, 2)))
        self.assertEqual(board.arm_row(full + short)["campaign"], "own")

    def test_a_reply_that_goes_round_in_circles_is_in_no_order(self):
        sound = "On-device AI keeps the data on the phone, answers without a network, costs nothing for each request and starts at once. " \
                "A camera can name a plant, a microphone can turn speech into text, and a keyboard can finish a sentence while nobody listens."
        loop = "The given text is a series of paragraphs, each containing a sentence. " * 12
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp, patch.object(board, "ROOT", tmp):
            for cached in (board._raw_file, board._whole_reply, board._loops):
                cached.cache_clear()
                self.addCleanup(cached.cache_clear)
            def side(arm, values, text, how):
                """how: the reply lies whole in the record, in a file beside it, in one named from the repository, between other lines of a log, or only its
                first 200 characters are there"""
                name = f"{arm}-{len(text)}-{how}"
                folder = pathlib.Path(tmp, "raw")
                folder.mkdir(exist_ok=True)
                pathlib.Path(tmp if how == "repository" else folder, name + ".txt").write_text(
                    f"I 00:00 executorch\n{text}\nPyTorchObserver {{}}\n" + "x" * 999 if how == "log" else text)
                pathlib.Path(folder, name + ".json").write_text(json.dumps({"runtime": arm, "outputSample": text if how == "whole" else text[:200],
                                                                         "provenance": {"stdoutLog" if how == "log" else "decodedText": name + ".txt"} if how in ("beside", "repository", "log") else {}}))
                return cell("mac", arm, values, LONG, source="raw/" + name + ".json", **FOUR)
            why = "one reply went round in circles"
            for mine, its, how, want in ((sound, loop, "whole", True), (sound, loop, "repository", True), (sound, loop, "log", True), (sound, loop, "beside", True),
                                         (loop, sound, "beside", True), (sound, sound, "whole", False), (sound, sound, "log", False),
                                         (loop, loop, "beside", False), (sound, loop, "cut", False)):
                pair = side("mlx-swift", (20, 21, 22), mine, how), side("llama.cpp", (40, 41, 42), its, how)
                self.assertEqual(why in board.not_ranked("mac", LONG, *pair), want, (how, want))
                self.assertEqual(board.order("mac", LONG, *pair), None if want else (1, board.SAME_BITS), (how, want))
                self.assertEqual(board.unlike("mac", LONG, *pair), [])
            # an old log gives back the prompt in the place of the reply, and the prompt repeats itself
            self.assertEqual([board._not_the_prompt(t) for t in ("[1] Lorem ipsum dolor sit amet " * 9, "1. Real-time", None)], [None, "1. Real-time", None])
            # a task of forced tokens has no reply to read
            self.assertFalse(any("circles" in w for w in board.not_ranked("mac", NATIVE, *pair)))

    def test_a_reply_that_thinks_first_keeps_its_orders(self):
        starts = {"tag": ("<think>\nOkay", "[Start thinking]\nOkay", "[thought]\nOkay"),
                  "thought": ("Okay, the user is asking", "Okay, let's tackle this", "Thinking Process:\n1.", "We need to answer user", "The user wants 25",
                              "\nHmm, the user is asking", "\nWe need to generate 25 distinct things"),
                  "answer": ("1. Real-time", "Okay, here is a list", "We need better phones", "</think>\n\nThe word", "Imagine a phone")}
        def side(arm, value, text, plat="mac", task=LONG, sample=True, metric="decode_tps"):
            board._raw_file.cache_clear(), board._reply_starts.cache_clear(), board._whole_reply.cache_clear(), board._loops.cache_clear()
            pathlib.Path(board.ROOT, arm + ".txt").write_text(text)
            pathlib.Path(board.ROOT, arm + ".json").write_text(json.dumps({"runtime": arm, "outputSample": text, "provenance": {}} if sample else
                                                                          {"runtime": arm, "provenance": {"decodedText": arm + ".txt"}}))
            return cell(plat, arm, (value, value, value), task, metric=metric, source=arm + ".json", **({} if metric == "decode_tps" else {"decode_tps": "50", "harness_stamp": "2026-07-30-protocol-r4"}))
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp, patch.object(board, "ROOT", tmp):
            for cached in (board._raw_file, board._whole_reply, board._reply_starts, board._loops):
                self.addCleanup(cached.cache_clear)
            for kind, texts in starts.items():
                for text in texts:
                    for sample in (True, False):        # an Android record has no sample: the text beside it is read
                        a = side("litert-lm", 40, text, sample=sample)[1]
                        self.assertEqual(board._reply_starts(tuple(a["records"])), {kind}, text)
                        self.assertEqual(board.thinking_note(a), "" if kind == "answer" else "this runtime's reply begins with its reasoning")
            self.assertEqual(board.thinking_note({"records": [("", "")]}), "")
            for ours in starts:
                for theirs in starts:
                    pair = side("litert-lm", 40, starts[ours][0]), side("mlx-swift", 60, starts[theirs][0])
                    self.assertEqual([board.order("mac", LONG, *pair), board.not_ranked("mac", LONG, *pair)], [(1, board.SAME_BITS), []], (ours, theirs))
            # a tag kept back: four steps at 50 a second are 80 ms, and the first token of that side may have come so much earlier
            words = "one engine keeps the tag of the thought back: its first token may have come 80 ms before its first text"
            for ours, theirs, ms, ahead in (("thought", "tag", 475, None), ("thought", "tag", 505, 1), ("thought", "answer", 475, None), ("thought", "thought", 475, 1),
                                            ("tag", "answer", 475, 1), ("answer", "tag", 475, 1), ("thought", "tag", 380, 0)):
                pair = side("litert-lm", ms, starts[ours][0], metric="ttft_ms"), side("mlx-swift", 400, starts[theirs][0], metric="ttft_ms")
                for one, other, want in (pair + (ahead,), pair[::-1] + (None if ahead is None else 1 - ahead,)):
                    got = board.order("mac", LONG, one, other, "ttft_ms")
                    self.assertEqual(got and got[0], want, (ours, theirs, ms))
                    self.assertEqual(board.not_ranked("mac", LONG, one, other, "ttft_ms"), [words] if want is None else [], (ours, theirs, ms))
            # no reply on record is not known: that engine may be the one that keeps the tag back
            def unread(arm, ms):
                arm = side(arm, ms, "", metric="ttft_ms")
                pathlib.Path(board.ROOT, arm[0] + ".json").write_text(json.dumps({"runtime": arm[0], "provenance": {}}))
                board._raw_file.cache_clear(), board._reply_starts.cache_clear()
                return arm
            words = "no reply of litert-lm could be read, and that engine may keep the tag of a thought back: its first token may have come 80 ms before its first text"
            for theirs, ms, ahead in (("tag", 475, None), ("answer", 475, None), ("tag", 505, 1), ("thought", 475, 1), ("tag", 380, 0)):
                other = side("mlx-swift", 400, starts[theirs][0], metric="ttft_ms")
                pair = unread("litert-lm", ms), other
                got = board.order("mac", LONG, *pair, "ttft_ms")
                self.assertEqual(got and got[0], ahead, (theirs, ms))
                self.assertEqual(board.not_ranked("mac", LONG, *pair, "ttft_ms"), [words] if ahead is None else [], (theirs, ms))
            # the other platforms' engines time the token themselves
            pair = side("litert-lm-gpu", 475, starts["thought"][0], "windows", metric="ttft_ms"), side("llama.cpp-gpu", 400, starts["tag"][0], "windows", metric="ttft_ms")
            self.assertEqual(board._hidden_tag_ms("windows", LONG, *pair, "ttft_ms"), 0)

    def of_records(self, plat, arm, task, records, **extra):
        """(arm, arm_row result) of the runs of these raw records, which a row names by their path, as a comparison's rows do."""
        name = os.path.join(self.folder, f"{arm}-{len(os.listdir(self.folder))}.jsonl")
        with open(name, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(d) + "\n" for d in records)
        rows = [row(plat, arm, task, False, d["metrics"]["decodeTokensPerSecond"], i, source=name, source_record=f"line:{i + 1}", **{
            "prefill_tps": str(d["metrics"]["promptTokensPerSecond"]), "first_step_max_ms": "9" if arm == "litert-lm" else "", "first_step_ms": "", **FOUR, **extra})
            for i, d in enumerate(records)]
        return arm, board.arm_row(rows)

    def raw_records(self):
        """An empty folder for of_records()."""
        folder = tempfile.TemporaryDirectory(prefix="same-state-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_a_speed_that_does_not_fit_the_time_of_its_runs_is_in_no_order(self):
        """What an engine says of its speeds beside the clock of the program that ran it, for each engine and both tasks."""
        self.raw_records()
        unfit, late = "the speeds of one side do not fit the time its runs took", "the side with the higher prompt speed was not ahead with its first text"
        clocks = (unfit, late, "the two clocks of one side's reply disagree: its engine's speed and its tokens by the wall clock are more than 10 % apart")

        def side(arm, task, prompt=8000, reply=100, says=1, says_prompt=1, rest=.002, stamp="+litert-one-engine", runs=3, clock=True, odd=0):
            """rest: s of the call, or before the first text, that are neither prompt nor reply; odd: so many of the runs took a second more"""
            out = []
            for i in range(runs):
                metrics = {"promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": prompt * says * says_prompt, "decodeTokensPerSecond": (reply + i / 10) * says,
                           "harnessStamp": "r4" + stamp}
                if clock and task == NATIVE:
                    metrics["wallSeconds"] = 1024 / prompt + 256 / (reply + i / 10) + rest + (i < odd)
                elif clock:
                    metrics.update(promptTokensPerSecondWallClock=1024 / (1024 / prompt + rest), decodeTokensPerSecondWallClock=reply + i / 10)
                out.append({"runtime": arm, "metrics": metrics})
            return self.of_records("mac", arm, task, out, harness_stamp="r4" + stamp, decode_tps_wall="" if task == NATIVE else str(reply))
        for one, other in (("llama.cpp", "mlx-swift"), ("mlx-swift", "llama.cpp"), ("litert-lm", "llama.cpp"), ("llama.cpp", "litert-lm"), ("mlx-swift", "litert-lm")):
            for task in (NATIVE, LONG):
                for how, prompt, reply in (
                        (dict(says=1.5), None, None), (dict(says=2), None, None), (dict(says=4), None, None), (dict(says=1000), None, None),
                        (dict(says_prompt=2), None, "near"), (dict(says_prompt=40), None, "near"),
                        # honest: truly faster, truly slower, and a first text that came as late as in the slowest stored run
                        (dict(prompt=16000, reply=200), 1, 1), (dict(prompt=12000, reply=130), 1, 1), (dict(prompt=4000, reply=50), 0, 0),
                        (dict(prompt=16000, reply=200, rest=.013), 1, 1), (dict(prompt=1000, reply=20, rest=.1 if task == LONG else .013), 0, 0),
                        # one run of three in which the machine stood still for a second
                        (dict(prompt=16000, reply=200, odd=1), 1, 1),
                        # no clock in the record itself: nothing is said (the reply of the long text has its second clock in the summary)
                        (dict(says=2, clock=False), 1, 1 if task == NATIVE else None)):
                    pair = side(other, task), side(one, task, **how)
                    for metric, want in (("prefill_tps", prompt), ("decode_tps", reply)):
                        got, why = board.order("mac", task, *pair, metric), board.not_ranked("mac", task, *pair, metric)
                        self.assertEqual(got and got[0], want if want != "near" else None, (one, other, task, how, metric, why))
                        self.assertEqual(board.order("mac", task, *pair[::-1], metric) is None, got is None, (one, other, task, how, metric))
                        self.assertEqual(any(w in clocks for w in why), want is None, (one, other, task, how, metric, why))
        # the older program's LiteRT-LM call made its engine too: its time says nothing of the speeds
        for stamp, said in (("", False), ("+litert-one-engine", True)):
            pair = side("litert-lm", NATIVE, prompt=16000, rest=1.5, stamp=stamp), side("llama.cpp", NATIVE)
            self.assertEqual(unfit in board.not_ranked("mac", NATIVE, *pair, "prefill_tps"), said, stamp)
        # the first token of the benchmark is the engine's own number too
        self.assertIn(unfit, board.not_ranked("mac", NATIVE, side("mlx-swift", NATIVE, says=2), side("llama.cpp", NATIVE), "ttft_ms"))
        # a tag that LiteRT-LM keeps back makes its first text up to four steps late, and its prompt all the same faster
        def thinking(arm, prompt, first, text):
            return self.of_records("mac", arm, LONG, [{"runtime": arm, "outputSample": text, "metrics": {
                "promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": prompt, "decodeTokensPerSecond": 100, "promptTokensPerSecondWallClock": 1024 / first}}] * 3)
        for text, first, want in (("Okay, the user is asking", .125, 1), ("Okay, the user is asking", .17, None), ("<think>\nOkay", .125, None), ("<think>\nOkay", .115, 1)):
            pair = thinking("llama.cpp", 8000, .13, "<think>\nOkay"), thinking("litert-lm", 12000, first, text)
            got = board.order("mac", LONG, *pair, "prefill_tps")
            self.assertEqual([got and got[0], late in board.not_ranked("mac", LONG, *pair, "prefill_tps")], [want, want is None], (text, first))
        # a Mac that reads 100 times as fast as it writes, both engines with their first text 18 steps after the prompt: honest, and the order stands
        quick = side("llama.cpp", LONG, prompt=10000, rest=.18), side("mlx-swift", LONG, prompt=20000, rest=.12)
        self.assertEqual([board._second_clock(LONG, tuple(x[1]["records"]))[0] for x in quick], [set(), set()])
        self.assertEqual(board.order("mac", LONG, *quick, "prefill_tps"), (1, board.SAME_BITS))
        # a chat's few tokens have no prompt speed, so their clock is not asked
        self.assertEqual(board._second_clock(SHORT, tuple(side("mlx-swift", NATIVE)[1]["records"])), (set(), None))

    def test_a_run_that_compare_timed_itself(self):
        """A card that reads the prompt in 33 ms and writes for 500 ms. A request can only add time to that."""
        prompt_only = {"prefill_tps", "ttft_ms"}
        server, package = ("llama.cpp-cuda", "llama-server"), ("litert-lm-gpu", "litertlm_package_bench.py")
        for (runtime, instrument), prompt, whole, unfit in (
                (server, 0.033, 0.533, set()), (server, 0.033, 0.573, set()), (server, 0.033, 0.60, prompt_only), (server, 0.0825, 0.533, prompt_only),
                (server, 0.033, 0.653, {*prompt_only, "decode_tps"}), (package, 0.033, 0.533, set()), (package, 0.033, 0.573, prompt_only)):
            record = {"runtime": runtime, "provenance": {"instrument": instrument}, "conditions": {"runSeconds": whole}, "metrics": {
                "promptTokenCount": 1024, "promptTokensPerSecond": 1024 / prompt, "generatedTokenCount": 256, "decodeTokensPerSecond": 512}}
            with self.subTest(runtime=runtime, prompt=prompt, whole=whole), patch.object(board, "_records", return_value=[record] * 3):
                self.assertEqual(board._second_clock.__wrapped__(NATIVE, ()), (unfit, None))

    def test_a_restless_mac_still_gets_its_answer(self):
        """Small programs beside every run, a browser at 5 %: the order stands, on the GPU and on the CPU."""
        for busy, said in ((["Browser:5%"], False), (["Browser:5%", "WindowServer:20%", "launchd:4%"], False), (["compiler:780%"], True)):
            beside = str(build_summary.beside_cores_of({"conditions": {"busyOthers": busy}}))
            for slow, fast in (("mlx-swift", "llama.cpp"), ("llama.cpp-cpu", "litert-lm-cpu")):
                pair = [cell("mac", arm, (v, v + .1, v + .2), NATIVE, beside_cores=beside) for arm, v in ((slow, 20), (fast, 22))]
                self.assertEqual(any("other programs" in w for w in board.not_ranked("mac", NATIVE, *pair)), said, (busy, slow))
                if slow == "mlx-swift":
                    self.assertEqual(board.order("mac", NATIVE, *pair), None if said else (1, board.SAME_BITS), busy)

    def test_what_only_the_raw_record_says(self):
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp, patch.object(board, "ROOT", tmp):
            board._raw_file.cache_clear()
            self.addCleanup(board._raw_file.cache_clear)
            pathlib.Path(tmp, "a.jsonl").write_text(json.dumps({"id": "x", "conditions": {"ddp": {"jobId": "j"}}}) + "\n\n" + json.dumps({"n": 2}) + "\n")
            pathlib.Path(tmp, "b.json").write_text(json.dumps({"n": 3}))
            self.assertEqual(board._records({"records": [("a.jsonl", "line:3"), ("b.json", ""), ("", "")]}), [{"n": 2}, {"n": 3}])
            self.assertEqual(board._lab_jobs({"records": [("a.jsonl", "x")]}), {"j"})
            self.assertEqual(board._records({"records": [("gone.json", "")]}), [])

    def test_llama_cpp_on_a_phones_cpu_is_not_called_slower_unasked(self):
        def line(ours, theirs, asked=None):
            same = dict(cpu_cap_start_drop_pct="0", harness_stamp="cli+llama-bench-d1024")
            rival = cell("android", "llama.cpp", theirs, NATIVE, cold=False, minutes=(0, 3), **same)
            return {"ours": cell("android", "litert-lm-cpu", ours, NATIVE, cold=False, minutes=(1, 2), **same),
                    "llama.cpp": (rival[0], dict(rival[1], open=asked or {}))}
        judge = lambda got: (board.ranks("android", NATIVE, got),  # noqa: E731
                             board.not_ranked("android", NATIVE, got["ours"], got["llama.cpp"]))
        ranks, why = judge(line([60, 61], [30, 31]))
        self.assertEqual((ranks, len(why)), ({}, 1))
        self.assertIn("Q4_0", why[0])
        self.assertEqual(judge(line([30, 31], [60, 61])), ({"llama.cpp": "best", "ours": "worst"}, []))
        # the caller's file knows how much
        asked = {"decode_tps": {"times": 1.5, "words": ["its other file"], "llama_file": True}}
        self.assertEqual(judge(line([60, 61], [30, 31], asked)), ({"ours": "best", "llama.cpp": "worst"}, []))
        self.assertEqual(judge(line([60, 61], [42, 43], asked)), ({}, ["its other file"]))
        # another question of the caller's does not answer this one, nor does it hide one that shuts the number out
        for times in (1.5, None):
            got = line([60, 61], [30, 31], {"decode_tps": {"times": times, "words": ["a newer build"]}})
            self.assertEqual(judge(got)[0], {})
            self.assertEqual([w.split(":")[0] for w in judge(got)[1]], ["a newer build", "llama.cpp may be faster here with a Q4_0 file"])
        self.assertEqual(board.ranks("android", NATIVE, line([30, 31], [60, 61], {"decode_tps": {"times": None, "words": ["x"]}})), {})
        # the Q4_0 file itself may be called slower; an iPhone's processor has the same question under another name
        for plat, arm, file, asks in (("android", "llama.cpp", PURE, False), ("android", "llama.cpp", EIGHT, True), ("ios", "llama.cpp-cpu", EIGHT, True),
                                      ("ios", "llama.cpp-cpu", Q4_0, False), ("ios", "llama.cpp", EIGHT, False), ("android", "llama.cpp-gpu", EIGHT, False)):
            self.assertEqual(bool(board._asked(plat, NATIVE, *cell(plat, arm, [30, 31], NATIVE, cold=False, **file), "decode_tps")), asks, (plat, arm))

    def test_the_bits_of_a_file(self):
        def of(mid, name):
            entry = board._bits({"model_id": mid, "model_file": name})
            return entry and "/".join(board.model_bits.group_width(entry, g) for g in ("body", "head", "embedding"))
        for mid, name, want in (
                # with the repository's name in front, as the phones' runner writes it, and a quantization behind the repository
                ("litert-community/Qwen3-1.7B", "litert-community_Qwen3-1.7B_Qwen3_1.7B.litertlm", "8/8/8"),
                ("litert-community/Qwen3-1.7B", "litert-community_Qwen3-1.7B_Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm", "4/4/4"),
                ("unsloth/Qwen3-1.7B-GGUF/Q4_K_M", "Qwen3-1.7B-Q4_K_M.gguf", "mixed/6/6"),
                ("mlx-community/Qwen3-1.7B-4bit", "", "4/4/4"),
                # a name is not enough
                ("org/m", "m-4bit.safetensors", None), ("org/m", "", None)):
            self.assertEqual(of(mid, name), want, name)
        self.assertEqual([board.bits_words(x) for x in (Q4_0, EIGHT, UNREAD)],
                         ["body 4, output 6, embedding 6 bits", "body 8, output 8, embedding 8 bits", "bits not known"])
        # the sha256 of a record decides alone: another file under the same name has its own bits, or none that are known
        eight = next(k for k, e in board._known_bits()[0].items() if e["read_from"].endswith("/Qwen3-1.7B-Q8_0.gguf"))
        for sha, want in (("", "body 4, output 4, embedding 4 bits"), (eight, "body 8, output 8, embedding 8 bits"), ("0" * 64, "bits not known"),
                          (f"{eight} / {'0' * 64}", "bits not known")):
            self.assertEqual(board.bits_words(dict(FOUR, model_sha256=sha)), want)
        self.assertEqual([board.arm_row([row("mac", "x", LONG, False, model_sha256=s) for s in two])["model_sha256"] for two in ("aa", "ab")],
                         ["a", "a / b"])
        # one file on both sides, though nobody read its bits; not two files behind each number
        for sha, want in (("0" * 64, []), (f"{'0' * 64} / {'1' * 64}", None), ("", None)):
            self.assertEqual(board.bits_apart(dict(UNREAD, model_sha256=sha), dict(UNREAD, model_sha256=sha)), want)
        self.assertIsNone(board.bits_apart(dict(UNREAD, model_sha256="0" * 64), dict(UNREAD, model_sha256="1" * 64)))
        self.assertEqual(board.bits_apart(FOUR, PURE), [])
        self.assertEqual(board.bits_apart(FOUR, EIGHT), ["body 4 vs 8", "output 4 vs 8", "embedding 4 vs 8"])
        self.assertIsNone(board.bits_apart(FOUR, UNREAD))
        # one file with a mixed body has the same bits as itself, whoever runs it
        mixed = {"model_id": "litert-community/gemma-4-E2B-it-litert-lm", "model_file": "gemma-4-E2B-it.litertlm"}
        self.assertEqual(board.bits_apart(mixed, dict(mixed)), [])

    def test_the_heavier_of_two_files_of_the_same_bits(self):
        LIGHT = {"model_id": "litert-community/Qwen3-1.7B", "model_file": "Qwen3_1.7B.litertlm"}        # 8.014 bits a weight, EIGHT has 8.5
        self.assertEqual([[round(v, 2) for v in board._bits_a_step(*two)] for two in ((LIGHT, EIGHT), (EIGHT, LIGHT), (FOUR, PURE))],
                         [[8.01, 8.5], [8.5, 8.01], [4.5, 4.5]])
        self.assertEqual([board._bits_a_step(*two) for two in ((FOUR, EIGHT), (EIGHT, EIGHT), (LIGHT, UNREAD))], [None] * 3)
        words = "the heavier file reads 6.1 % more bits per step (8.50 against 8.01)"

        def pair(ours, theirs, metric="decode_tps"):
            return [cell("mac", arm, (v, v + 0.1, v + 0.2), LONG, metric=metric, **file) for arm, v, file in (("mlx-swift", ours, LIGHT), ("llama.cpp", theirs, EIGHT))]
        for ours, theirs, order, why in ((110, 100, None, [words]),                         # 10 % ahead with the lighter file: 3.7 % are left
                                         (112, 100, (0, board.SAME_BITS), []), (100, 106, (1, board.SAME_BITS), []),   # the heavier one ahead is ahead
                                         (100, 103, None, [words])):
            two = pair(ours, theirs)
            self.assertEqual((board.order("mac", LONG, *two), board.not_ranked("mac", LONG, *two)), (order, why), (ours, theirs))
            self.assertEqual(board.not_ranked("mac", LONG, *two[::-1]), why)
        # the prompt has no such term, nor has a pair of files with different bits
        self.assertEqual(board.order("mac", LONG, *pair(107, 100, "prefill_tps"), "prefill_tps"), None)
        self.assertEqual(board.order("mac", LONG, *pair(111, 100, "prefill_tps"), "prefill_tps"), (0, board.SAME_BITS))
        a, b = (cell("mac", arm, (v, v, v), LONG, **file) for arm, v, file in (("mlx-swift", 107, FOUR), ("llama.cpp", 100, EIGHT)))
        self.assertEqual(board.order("mac", LONG, a, b), (0, board.AS_PUBLISHED))
        # the output counts, an embedding table that is only looked up does not; experts
        group = lambda weights, bpw, **widths: {"weights": weights, "bpw": bpw, "width": "8", "widths": widths or {"8": 1.0}}  # noqa: E731
        entry = {"read_from": "org/m/m.gguf", "groups": {"body": group(3, 8), "embedding": group(1, 16), "head": group(1, 12)}}
        self.assertEqual(board._step_bits(entry), 9)
        for name, share, want in (("org/m-35B-A3B/f", 0.99, None), ("org/m-35B-A3B/f", 0.9994, 9), ("org/m-35B/f", 0.99, 9), ("org/m-A2.5B-GGUF/f", 0.5, None)):
            entry.update(read_from=name)
            entry["groups"]["body"]["widths"] = {"8": share, "32": 1 - share}
            self.assertEqual(board._step_bits(entry), want, name)
        with patch.object(board, "_bits_a_step", lambda a, b: (None, 8.5)):
            two = pair(200, 100)
            self.assertIsNone(board.order("mac", LONG, *two))
            self.assertEqual(board.not_ranked("mac", LONG, *two),
                             ["a mixture of experts with weights of more than one width: how many bits a step reads is not known"])

    def test_ahead_beyond_the_spread(self):
        def got(a, b, metric="decode_tps"):
            arm = "llama.cpp-gpu" if metric == "ttft_ms" else "litert-lm-gpu"      # LiteRT-LM's forced passes do not time it
            line = {k: cell("android", arm, v, NATIVE, cold=False, metric=metric) for k, v in (("a", a), ("b", b))}
            return board.ranks("android", NATIVE, line, metric)
        self.assertEqual(got([30, 31, 32], [20, 21, 22]), {"a": "best", "b": "worst"})
        self.assertEqual(got([30, 31, 32], [20, 21, 22], "prefill_tps"), {"a": "best", "b": "worst"})
        self.assertEqual(got([40, 41, 42], [20, 21, 22], "ttft_ms"), {"a": "worst", "b": "best"})
        self.assertEqual(got([30, 31, 32], [20, 21]), {})             # three passes a side
        self.assertEqual(got([20, 30, 30], [25, 26, 26]), {})         # the ranges overlap
        self.assertEqual(got([34, 50, 60], [31, 32, 33]), {"a": "best", "b": "worst"})  # the runs' own scatter is no condition
        self.assertEqual(got([21] * 3, [20] * 3), {})                 # the medians have to be more than 5 % apart
        self.assertEqual(got([21.1] * 3, [20] * 3), {"a": "best", "b": "worst"})
        self.assertEqual(got([0.012] * 3, [0.011] * 3), {})           # the same number as shown
        self.assertEqual(got([20] * 3, [30] * 3, "ttft_ms"), {})      # the first token: more than 10 ms besides
        self.assertEqual(got([20] * 3, [31] * 3, "ttft_ms"), {"a": "best", "b": "worst"})
        # three in a line: no best while the first two are not told apart
        line = {k: cell("android", "litert-lm-gpu", v, NATIVE, cold=False) for k, v in
                (("a", [30, 31, 32]), ("b", [31, 32, 33]), ("c", [10, 10, 11]))}
        self.assertEqual(board.ranks("android", NATIVE, line), {"c": "worst"})
        # an unlike number takes no rank and leaves none; the two others are still told apart by order
        line = {"a": line["a"], "b": cell("android", "llama.cpp-gpu", [50, 51, 52], NATIVE, cold=True), "c": line["c"]}
        self.assertEqual(board.ranks("android", NATIVE, line), {})
        self.assertEqual(board.order("android", NATIVE, line["a"], line["c"]), (0, board.SAME_BITS))

    def test_a_number_in_no_order_stands_in_the_way_of_the_fastest(self):
        """A reply that repeats itself is in no order, and its number may still be the highest one, or the first token the earliest."""
        side = lambda arm, v, metric="decode_tps", **extra: cell("android", arm, [v] * 3, NATIVE, cold=False, metric=metric, **extra)  # noqa: E731
        two = {"b": side("llama.cpp-gpu", 30), "c": side("llama.cpp-gpu", 20)}
        for value, above in ((40, {"a": ["the reply repeats itself"]}), (30, {"a": ["the reply repeats itself"]}), (29, {})):
            line = {"a": side("litert-lm-gpu", value, run_flags="reply-repeats-itself"), **two}
            self.assertEqual(board.ranks("android", NATIVE, line), {"b": "best", "c": "worst"})
            self.assertEqual(board.fastest("android", NATIVE, line), ("b", above), value)
        # the same number as the page shows it, without decimals
        line = {"a": side("litert-lm-gpu", 299.8, run_flags="reply-repeats-itself"), "b": side("llama.cpp-gpu", 300.2), "c": two["c"]}
        self.assertEqual([board.fastest("android", NATIVE, line, digits=d)[1] != {} for d in (0, 1)], [True, False])
        # the lower, the better
        first = {"b": side("llama.cpp-gpu", 600, "ttft_ms"), "c": side("llama.cpp-gpu", 900, "ttft_ms")}
        for value, stands in ((500, True), (700, False)):
            best, above = board.fastest("android", NATIVE, {"a": side("llama.cpp-gpu", value, "ttft_ms", run_flags="reply-repeats-itself"), **first}, "ttft_ms")
            self.assertEqual((best, list(above)), ("b", ["a"] * stands))

    def test_the_order_takes_its_prompt_speed_from_one_place(self):
        numbers = lambda: {k: cell("android", "litert-lm-gpu", v, NATIVE, cold=False, metric="prefill_tps")  # noqa: E731
                           for k, v in (("a", [300, 310, 320]), ("b", [200, 210, 220]))}
        self.assertEqual(board.ranks("android", NATIVE, numbers(), "prefill_tps"), {"a": "best", "b": "worst"})
        with patch.object(board, "prompt_speed", lambda r: prompt_clock.Speed(*[1e5 / float(r["prefill_tps"])] * 4)):
            line = numbers()
        self.assertEqual(board.ranks("android", NATIVE, line, "prefill_tps"), {"a": "worst", "b": "best"})
        self.assertEqual([a["prefill"] for _, a in line.values()], [310, 210])   # what the tables show stays
        # no order is read from a prompt rate the tables leave out
        early = [board.prompt_speed(row("mac", "llama.cpp", NATIVE, False, run_flags=f)) for f in ("", "cpu-capped", "prompt-clock-early")]
        self.assertEqual([s and s.value for s in early], [100, 100, None])

    def test_an_order_holds_for_the_whole_span(self):
        # [low, shown, high] of each number, a rate unless said; what an open question may turn out to be
        for name, spans, want, metric in (
                ("1a", ([80, 100, 100], [90] * 3), {}, "decode_tps"),
                ("1b", ([80, 100, 100], [70] * 3), {0: "best", 1: "worst"}, "decode_tps"),
                ("2a", ([100] * 3, [90, 90, 153]), {}, "decode_tps"),
                ("2b", ([100] * 3, [50, 50, 85]), {0: "best", 1: "worst"}, "decode_tps"),
                ("2c", ([100] * 3, [50, 50, math.inf]), {}, "decode_tps"),
                ("2c above", ([100] * 3, [120, 120, math.inf]), {1: "best", 0: "worst"}, "decode_tps"),
                ("3a", ([80, 100, 170], [90] * 3), {}, "decode_tps"),
                ("3b", ([80, 100, 170], [75] * 3), {0: "best", 1: "worst"}, "decode_tps"),
                ("3c", ([80, 100, 170], [200] * 3), {1: "best", 0: "worst"}, "decode_tps"),
                ("4a", ([80, 100, 100], [70, 70, 119]), {}, "decode_tps"),
                ("4b", ([80, 100, 120], [70, 90, 110]), {}, "decode_tps"),
                ("5", ([80, 100, 100], [90] * 3, [40] * 3), {2: "worst"}, "decode_tps"),
                ("6", ([130, 100, 100], [120] * 3), {}, "ttft_ms"),
                ("6 best", ([100, 100, 50], [80] * 3), {}, "ttft_ms")):
            line = {}
            for k, (low, shown, high) in enumerate(spans):
                arm, a = cell("android", "llama.cpp-gpu", [shown] * 3, NATIVE, cold=False, metric=metric)
                worse, times = (low / shown, shown / high) if metric == "ttft_ms" else (shown / low, high / shown)
                line[k] = arm, dict(a, open={metric: {"worse": worse, "times": times, "words": [f"question {k}"]}})
            self.assertEqual(board.ranks("android", NATIVE, line, metric), want, name)
            # and the reason is named exactly where the question, not the runs, leaves two numbers without an order
            if len(line) == 2:
                self.assertEqual(bool(board.not_ranked("android", NATIVE, line[0], line[1], metric)), not want, name)

    def test_open_questions_come_from_the_callers_file(self):
        tmp = tempfile.TemporaryDirectory(prefix="same-state-")
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "questions.json"
        phone = {"runtime": "LiteRT-LM", "platform": "android", "device_display": "Phone", "backend": "CPU", "task": NATIVE,
                 "model": "Model", "model_id": "org/model", "regime": "warm", "engine": "v0.21.0", "captured": "2026-12-23"}

        def ask(line, cell_=phone):
            path.write_text(json.dumps({"holds": [line]}))
            return board.with_questions({}, cell_, board.read_questions(path))["open"]
        line = {"which": {"runtimes": ["LiteRT-LM"], "backends": ["CPU"], "from": "v0.20.2"}, "words": "measured again",
                "times": {"decode_tps": "any", "ttft_ms": 1.8}}
        self.assertEqual(ask(line), {"decode_tps": {"times": math.inf, "words": ["measured again"]},
                                     "ttft_ms": {"times": 1.8, "words": ["measured again"]}})
        self.assertEqual(ask(line, dict(phone, engine="v0.20.1")), {})
        self.assertEqual(ask(line, dict(phone, engine="main-20261220")), {})
        self.assertEqual(ask(line, dict(phone, backend="GPU")), {})
        self.assertEqual(ask(dict(line, which={"measured_before": "2026-12-23"})), {})
        shut = {"which": {"tasks": [NATIVE]}, "compare": False, "metrics": ["prefill_tps"], "words": "another clock"}
        self.assertEqual(ask(shut), {"prefill_tps": {"times": None, "words": ["another clock"]}})
        ours = cell("android", "litert-lm-gpu", [30, 31, 32], NATIVE, cold=False, metric="prefill_tps")
        held = ours[0], dict(ours[1], open=ask(shut))
        self.assertEqual(board.ranks("android", NATIVE, {0: held, 1: ours}, "prefill_tps"), {})
        self.assertEqual(board.not_ranked("android", NATIVE, held, ours, "prefill_tps"), ["another clock"])
        # a table beside the file names single numbers; a newer measurement drops its row
        (path.parent / "numbers.tsv").write_text(
            "device_display\tmodel_id\truntime\tbackend\ttask\tmeasured\tmetrics\tfault\twhy\n"
            f"Phone\torg/model\tLiteRT-LM\tCPU\t{NATIVE}\t2026-12-23\tdecode_tps\tdrain\tx\n")
        listed = dict(line, which={"list": "numbers.tsv", "faults": ["drain"]})
        self.assertEqual(list(ask(listed)), ["decode_tps"])
        self.assertEqual(ask(listed, dict(phone, captured="2026-12-24")), {})
        # what llama.cpp's faster file was measured to give
        self.assertEqual(ask(dict(line, llama_file=True))["ttft_ms"], {"times": 1.8, "words": ["measured again"], "llama_file": True})
        # an older export: no span, but a word on what an order says
        path.write_text(json.dumps({"holds": [{"which": {"models": ["Model"]}, "older_export": True, "words": "older"}]}))
        asked = board.read_questions(path)
        self.assertEqual([board.with_questions({}, dict(phone, model=m), asked) for m in ("Model", "Another")],
                         [{"open": {}, "older_export": True}, {"open": {}, "older_export": False}])
        # a line that cannot be read whole stops the reader, and so do a key, a filter or a filter's word that is not known
        for bad in (dict(line, which={"phones": ["x"]}), dict(line, which={}), dict(line, times={"memory": 2}),
                    dict(line, times={"decode_tps": 0.5}), dict(line, words=""), dict(line, colour="red"), dict(line, times={"decode_tps": 1}),
                    dict(line, worse={"prefill_tps": 2}), dict(line, worse={"decode_tps": 1}), dict(line, once=["no such line"]),
                    dict(line, which={"runtimes": "LiteRT-LM"}), dict(line, which={"platforms": ["phone"]}), dict(line, which={"in_turn": ["no"]}),
                    dict(line, which={"bits": [4]}), dict(line, which={"from": "main"}), dict(line, which={"past_limit": "yes"}),
                    dict(line, which={"faults": ["drain"]}), dict(line, which={"tasks": [NATIVE], "except": [{"phones": ["x"]}]}),
                    dict(line, which={"tasks": [NATIVE], "except": [{"list": "numbers.tsv", "faults": ["drain"]}]})):
            with self.assertRaises(ValueError, msg=bad):
                ask(bad)
        with self.assertRaises(KeyError):       # a caller's cell without a field that is asked for
            ask(dict(line, which={"quants": ["Q4_0"]}))

    def questions(self, *lines):
        """read_questions of lines in the form of a caller's own file: name, who and why beside what an order reads."""
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp:
            path = pathlib.Path(tmp) / "not_ranked.json"
            path.write_text(json.dumps({"about": "x", "holds": [dict({"who": "x", "why": "{decode_tps}", "words": x["name"]}, **x) for x in lines]}))
            return board.read_questions(path)

    def test_the_pages_file_is_read_as_it_is(self):
        chat = lambda plat, arm, cold=False, **extra: (arm, board.arm_row([row(plat, arm, SHORT, cold, v, i, **{  # noqa: E731
            **FOUR, "device": "SM-S942Q", "quantization": "Q4_K_M", "timestamp": f"2026-12-23T01:0{i}:00Z", **extra}) for i, v in enumerate((20, 21, 22))]))
        cell_of = lambda plat, one, task=SHORT: board.question_cell(plat, task, *one)  # noqa: E731
        held = lambda which, plat, one, task=SHORT: "decode_tps" in board.with_questions(  # noqa: E731
            one[1], cell_of(plat, one, task), self.questions({"name": "x", "which": which, "times": {"decode_tps": 1.5}}))["open"]
        rival = chat("android", "llama.cpp", engine_version="b11469-snapdragon", gen_tokens="128", cpu_cap_start_drop_pct="0")
        self.assertEqual({k: v for k, v in cell_of("android", rival).items() if k not in ("model_id", "device_display")}, {
            "runtime": "llama.cpp", "platform": "android", "backend": "CPU", "task": SHORT, "model": "Qwen 3 1.7B", "engine": "b11469-snapdragon",
            "captured": "2026-12-23", "regime": "warm" if board.REGIME["android"] == "warm" else "cold", "quant": "Q4_K_M", "bits": "4", "source": "records",
            "in_turn": "yes", "decode_from_empty": False, "reply_past_limit": False})
        for which, want in (({"quants": ["Q4_K_M"]}, True), ({"quants": ["Q4_0"]}, False), ({"bits": ["4"]}, True), ({"bits": ["8"]}, False),
                            ({"sources": ["records"]}, True), ({"sources": ["issue 1"]}, False), ({"in_turn": ["yes"]}, True),
                            ({"models": ["Qwen3-1.7B"]}, True), ({"models": ["Qwen3-0.6B"]}, False), ({"devices": ["Galaxy S26"]}, True),
                            ({"past_limit": True}, False), ({"past_limit": False}, True),
                            ({"backends": ["CPU"], "except": [{"quants": ["Q4_K_M"], "models": ["Qwen3-1.7B"]}]}, False),
                            ({"backends": ["CPU"], "except": [{"quants": ["Q4_K_M"], "models": ["Qwen3-4B"]}]}, True),
                            # builds of llama.cpp, with a word behind them or without; releases are in no range of builds
                            ({"before": "b13098"}, True), ({"before": "b11469"}, False), ({"from": "b11469"}, True), ({"from": "b11470"}, False),
                            ({"before": "v0.21.0"}, False), ({"from": "v0.1.0"}, False)):
            self.assertEqual(held(which, "android", rival), want, which)
        self.assertEqual([board._release(v) for v in ("b13098", "b11469-snapdragon", "v0.21.0", "b12a34f", "main-20261220", "", None)],
                         [(13098,), (11469,), (0, 21, 0)] + [None] * 4)
        # an iPhone's name is the schedule's; a number off a phone's CPU says nothing of turns; a reply that ran on; an 8-bit file by its bits
        phone = chat("ios", "litert-lm", device="iPhone19,2", gen_tokens="558", quantization="INT4", **{k: v for k, v in EIGHT.items()})
        got = cell_of("ios", phone)
        self.assertEqual([got[k] for k in ("device_display", "backend", "in_turn", "reply_past_limit", "bits", "runtime")], ["iPhone 18 Pro", "GPU", "", True, "8", "LiteRT-LM"])
        self.assertEqual(cell_of("windows", chat("windows", "litert-lm-gpu-igpu"))["backend"], "GPU")
        self.assertEqual([cell_of("mac", chat("mac", "mlx-swift", quantization=q, **UNREAD))["bits"] for q in ("Q8_0", "INT4 (mixed, blockwise gs32)", "bf16")],
                         ["8", "4", "mixed"])

    def test_what_a_line_of_the_pages_file_does_to_an_order(self):
        def ends(one, *lines, metric="decode_tps", plat="mac", task=LONG):
            asked = board.with_questions(one[1], board.question_cell(plat, task, *one), self.questions(*lines))
            return asked["open"].get(metric)
        ours = cell("mac", "litert-lm", [100, 101, 102], LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4")
        both = {"which": {"tasks": [LONG]}, "always": True}
        # a factor of 1 says something and moves nothing; how many times worse it may be does
        self.assertIsNone(ends(ours, dict(both, name="a", times={"ttft_ms": 1}), metric="ttft_ms"))
        self.assertEqual(ends(ours, dict(both, name="a", times={"ttft_ms": 1}, worse={"ttft_ms": 1.5}), metric="ttft_ms"), {"times": 1, "words": ["a"], "worse": 1.5})
        self.assertEqual(ends(ours, dict(both, name="a", times={"ttft_ms": 2}), dict(both, name="b", times={"ttft_ms": 1}, worse={"ttft_ms": 1.5}),
                              metric="ttft_ms"), {"times": 2, "words": ["a", "b"], "worse": 1.5})
        for v, want in ((140, None), (170, (0, board.SAME_BITS))):      # 101 ms, at the worst 151.5
            rival = cell("mac", "mlx-swift", [v] * 3, LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4")
            held = ours[0], board.with_questions(ours[1], board.question_cell("mac", LONG, *ours), self.questions(
                dict(both, name="a", which={"runtimes": ["LiteRT-LM"]}, times={"ttft_ms": 1}, worse={"ttft_ms": 1.5})))
            self.assertEqual(board.order("mac", LONG, held, rival, "ttft_ms"), want)
        # what a rule here answers is no question any more: the line may stand in the file and takes no order that the rule allows
        for name, metric, left in (("first-run", "decode_tps", None), ("first-run-gpu-older", "ttft_ms", None), ("windows-same-run", "decode_tps", None),
                                   ("first-step-mac-e2b", "prefill_tps", None), ("first-step-mac-e2b", "ttft_ms", None),
                                   ("mac-other-clock", "prefill_tps", None), ("mac-npu-other-clock", "ttft_ms", None), ("phone-cpu-again", "decode_tps", None),
                                   ("phone-cpu-same-bits", "decode_tps", None), ("empty-context", "decode_tps", None),
                                   ("first-runner", "decode_tps", {"times": 3, "words": ["first-runner"]})):
            line = {"name": name, "which": {"tasks": [LONG]}, "times": {metric: 3}}
            self.assertEqual(ends(ours, line, metric=metric), left, name)
            self.assertEqual(list(self.questions(line)[0]["rule"]), [] if left else [metric], name)
        # what llama.cpp's Q4_0 file was measured to give answers the question that is always open on a phone's CPU
        self.assertTrue(self.questions({"name": "llama-other-file-gemma", "which": {"quants": ["Q4_K_M"]}, "times": {"decode_tps": 1.2}})[0]["llama_file"])
        # words for the caller alone
        self.questions({"name": "a", "which": {"tasks": [LONG]}, "compare": False, "metrics": ["decode_tps"], "once": ["b"], "words_here": "x"},
                       {"name": "b", "which": {"tasks": [LONG]}, "times": {"decode_tps": "any"}, "second_pass": True})
        with self.assertRaises(ValueError):     # one name, one line
            self.questions(*[{"name": "a", "which": {"tasks": [LONG]}, "times": {"decode_tps": 2}}] * 2)

    def test_the_screen_does_not_call_unlike_numbers_comparable(self):
        said = lambda alike: compare_screen.verdict([], compare_screen.Checks([], []), alike=alike)[1]  # noqa: E731
        self.assertIn("can be compared", said(True))
        self.assertIn("Not every two", said(False))

    def test_the_headline_pool_names_the_state(self):
        # a LiteRT-LM session with both iterations: a text task headlines the first, the protocol task the second
        both = [(True, 20.0), (False, 30.0)]
        text = board.arm_row([row("android", "litert-lm-gpu", SHORT, c, v, i) for i, (c, v) in enumerate(both)])
        self.assertEqual((text["cold_state"], text["warm_state"]), (FIRST, FULL))
        self.assertEqual(board.headline_state("android", SHORT, text), FIRST)
        forced = board.arm_row([row("android", "litert-lm-gpu", NATIVE, c, v, i) for i, (c, v) in enumerate(both)])
        self.assertEqual(board.headline_state("android", NATIVE, forced), FULL)
        # a run without a number, and one the pool leaves out, name no state
        rows = [row("android", "llama.cpp", SHORT, True), row("android", "llama.cpp", SHORT, False, decode="", minute=1)]
        self.assertEqual(board.arm_row(rows)["warm_state"], "")

    def test_a_check_run_does_not_replace_a_full_sitting(self):
        def sitting(day, values, plat="mac", arm="mlx-swift", task=SHORT, cold=False, name="", **extra):
            """One launch with a first pass and a counted pass a value; on Android a launch a value."""
            first = [row(plat, arm, task, True, 9, timestamp=f"2026-12-{day}T01:00:00Z")] if plat in ("mac", "ios") else []
            runs = first + [row(plat, arm, task, cold, v, timestamp=f"2026-12-{day}T01:0{i + 1}:00Z") for i, v in enumerate(values)]
            return [dict(r, campaign=name or f"sitting {day}", **{"model_file": "a", "engine_version": "v0.21.0", **extra}) for r in runs]
        got = lambda *sittings, **k: (a := board.arm_row([r for s in sittings for r in s], **k))["campaign"][-2:] + f" {a['n']}"  # noqa: E731
        full, check = sitting(21, [30, 31, 32]), sitting(23, [40, 41])
        self.assertEqual([got(full, check), got(check, full), got(check)], ["21 4", "21 4", "23 3"])
        self.assertEqual(board.arm_row(full + check)["date"], "2026-12-21")
        # a newer full one does, and of two that are not full the newest stands
        self.assertEqual([got(full, sitting(23, [40, 41, 42])), got(sitting(20, [30, 31, 32]), full, check), got(sitting(21, [30, 31]), sitting(23, [40]))],
                         ["23 4", "21 4", "23 2"])
        # a sitting with too few counted launches is not full; a full sitting whose replies failed stays the newest
        # the launch that built the cache was made too, on every platform: a sitting of three launches with one of them is no check run
        def built(day, values, plat, arm):
            runs = [r for i, v in enumerate(values) for r in sitting(day, [v], plat, arm, cold=True, first_ever=str(i == 0))]
            return [dict(r, timestamp=f"2026-12-{day}T0{i}:00:00Z") for i, r in enumerate(runs)]
        for plat, arm in (("windows", "litert-lm-gpu"), ("windows", "llama.cpp-cuda"), ("android", "litert-lm-gpu")):
            older = [dict(r, first_ever="") for r in built(21, [30, 31, 32], plat, arm)]
            self.assertEqual([got(older, built(23, v, plat, arm)) for v in ([9, 40, 41], [9, 40])], ["23 2", "21 3"], (plat, arm))
        for bad in ({"text_check": "FAIL:loop"}, {"run_flags": "engine-exit-1"}, {"backend_registered": "false"}, {"decode_tps": ""}):
            failed, good = sitting(23, [40, 41, 42], **bad), sitting(23, [40, 41, 42])
            a = board.arm_row(full + failed)
            self.assertEqual((a["campaign"][-2:], a["warm"], a["cold_median"]), ("23", None, None), bad)
            self.assertEqual(got(full, good[:-1] + failed[-1:])[:2], "23", bad)                        # one of three failed
            self.assertEqual(got(full, failed[:-1])[:2], "21", bad)                                    # failed, and too short
        # an older engine, an older file, or a file replaced under its name does not come back
        for old in ({"engine_version": "v0.20.1"}, {"engine_version": "abc123"}, {"model_file": "b"}, {"model_sha256": "1" * 64}):
            self.assertEqual(got(sitting(21, [30, 31, 32], **old), [dict(r, model_sha256="2" * 64) for r in check]), "23 3", old)
        self.assertEqual(got(full, [dict(r, model_sha256="2" * 64) for r in check]), "21 4")     # an older record names no sha256
        # a phone's CPU takes two launches, its GPU three passes; what a lab phone's option lets in counts for the choice too
        phone = lambda day, values, arm="litert-lm-cpu", **extra: sitting(day, values, "android", arm, cold=True, **extra)  # noqa: E731
        self.assertEqual([got(phone(21, [30, 31, 32]), phone(23, v)) for v in ([40], [40, 41])], ["21 3", "23 2"])
        self.assertEqual(got(phone(21, [30, 31, 32], "litert-lm-gpu"), phone(23, [40, 41], "litert-lm-gpu")), "21 3")
        gpu = lambda day, values, **extra: phone(day, values, "litert-lm-gpu", **extra)  # noqa: E731
        for bad in ({"text_check": "FAIL:loop"}, {"run_flags": "engine-exit-1"}, {"backend_registered": "false"}):      # an older sitting that failed stands in for none
            self.assertEqual([got(gpu(21, [30, 31, 32], **bad), gpu(23, [40, 41])), got(gpu(21, [30, 31, 32]), gpu(22, [35, 36, 37], **bad), gpu(23, [40, 41]))],
                             ["23 2", "21 3"], bad)
        capped = phone(23, [40, 41], cpu_capped="true", cpu_cap_drop_pct="28")
        self.assertEqual([got(phone(21, [30, 31]), capped, include_cpu_capped=c) for c in (False, True)], ["23 0", "23 2"])
        # first passes, however many, never stand in for later ones; later ones do for later ones
        forced = lambda day, cold, warm: ([row("ios", "litert-lm", NATIVE, True, v, timestamp=f"2026-12-{day}T0{i}:00:00Z", campaign=f"sitting {day}") for i, v in enumerate(cold)]  # noqa: E731
                                          + [row("ios", "litert-lm", NATIVE, False, v, timestamp=f"2026-12-{day}T09:0{i}:00Z", campaign=f"sitting {day}") for i, v in enumerate(warm)])
        self.assertEqual([got(forced(21, [30, 31, 32], w), forced(23, [40], [41, 42])) for w in ([], [33, 34, 35])], ["23 3", "21 6"])
        # what counts here is what arm_row pools
        for s in (full, check, capped, sitting(23, [1, 2], text_check="FAIL:x")):
            self.assertEqual(sum(map(board._counts, s)), board.arm_row(s)["n"])

    def test_a_sitting_with_both_ways_of_forced_passes_is_read_on_one_engine(self):
        one = "2026-07-30-protocol-r4" + prompt_clock.ONE_ENGINE
        rows = [row("mac", "litert-lm", NATIVE, False, v, i, harness_stamp=s) for i, (v, s) in enumerate(
            ((50, one), (60, ""), (51, one), (61, ""), (52, one), (62, "")))]
        a = board.arm_row(rows)
        self.assertEqual((a["warm"], a["warm_n"], a["warm_state"]), (51, 3, FULL))

    def test_launches_of_two_and_of_five_passes_never_share_a_number(self):
        """Two jobs of one day on Windows can write into one folder: the number is that of the launches of five passes alone."""
        def launch(minute, *speeds):
            return [row("windows", "litert-lm-gpu", LONG, n == 0, v, minute, source=f"{minute}.jsonl", launch_pass=str(n + 1), counted_pass=str(len(speeds)), **FOUR)
                    for n, v in enumerate(speeds)]
        short, long = launch(1, 20, 50) + launch(2, 21, 51), launch(3, 22, 100, 101, 102, 103)
        for rows in (short + long, long + short):
            a = board.arm_row(rows)
            self.assertEqual((a["warm"], a["cold_median"], len(a["launches"])), (101, 22, 1))
        self.assertEqual(board.arm_row(short)["cold_median"], 20.5)     # by themselves they are read by the first pass
        # where the middle of the long one is not whole, there is no number, and the short ones do not step in
        self.assertIsNone(board.arm_row(short + [dict(r, run_flags="engine-exit-1") for r in long])["warm"])

    def test_the_pools_behind_each_number(self):
        """A caller can read the runs behind each number from arm_row's own variables, by
        name, at its return. Each is the list of the runs' values, empty where there is none."""
        def pools(rows):
            found = {}
            def at_return(frame, event, arg):
                if event == "return" and frame.f_code is board.arm_row.__code__:
                    found.update(frame.f_locals)
            before = sys.getprofile()
            sys.setprofile(at_return)
            try:
                a = board.arm_row(rows)
            finally:
                sys.setprofile(before)
            return a, {name: found[name] for name in ("warm", "cold", "prefill", "ttft", "mem", "mem_peak")}
        a, found = pools([row("mac", "litert-lm", LONG, n == 0, 20 + n, minute=n, ttft_ms=str(100 + n)) for n in range(4)])
        self.assertEqual((found["warm"], found["cold"], found["prefill"], found["ttft"]), ([21, 22, 23], [20], [100, 100, 100], [101, 102, 103]))
        self.assertEqual(a["ttft"], 102)
        self.assertEqual({type(v) for v in pools([row("mac", "llama.cpp", LONG, n == 0, 20, minute=n) for n in range(4)])[1].values()}, {list})
        # five passes a launch: one value for each launch in all of them, the middle one of its passes 2 to 4
        five = [dict(row("windows", "litert-lm-cpu", SHORT, n == 1, 20 + n, minute=m, ttft_ms=str(100 + n)), source=f"launch {m}", counted_pass="5", launch_pass=str(n))
                for m in range(3) for n in range(1, 6)]
        a, found = pools(five)
        self.assertEqual((found["warm"], found["prefill"], found["ttft"], a["ttft"]), ([23] * 3, [100] * 3, [103] * 3, 103))
        # first tokens of two clocks: the list has the newest run's clock only, as the number does
        a, found = pools([row("mac", "litert-lm", LONG, n == 0, 20, minute=n, ttft_ms=str(100 + n), ttft_clock="" if n < 2 else "program") for n in range(4)])
        self.assertEqual((found["ttft"], a["ttft"]), ([102, 103], 102.5))

    def test_the_version_pattern(self):
        """A caller takes the numbers of a match apart by itself, so a llama.cpp build is no match here."""
        self.assertEqual([bool(board._VERSION_TAG.match(v)) for v in ("v0.21.0", "0.21.0", "b13368", "b13368-win-cpu-x64", "main")],
                         [True, True, False, False, False])
        self.assertEqual([board._release_numbers(v) for v in ("v0.21.0", "b13368", "b13368-win-cpu-x64", "main")], [[0, 21, 0], [13368], [13368], None])

    def test_leaderboard_marks_unlike_rows_only(self):
        rows = [row("android", "litert-lm-gpu", SHORT, True, 21.5), row("android", "llama.cpp-gpu", SHORT, True, 22.5),
                row("mac", "litert-lm", SHORT, False, 201.5), row("mac", "llama.cpp", SHORT, False, 202.5)]
        with patch.object(board, "load", lambda name: rows if name == "device-runs.csv" else []), \
             patch.object(board, "structural_exclusions", lambda: {}), \
             patch.object(board, "beside_tags", lambda: ({}, {})), \
             patch.object(board, "logical_model", lambda mid: "Model"):
            text = board.generate()
        self.assertIn(f"| — | 21.5 ≠ {FIRST} |", text)
        self.assertIn(f"| — | 22.5 ≠ {START_UP} |", text)
        self.assertIn("| 201.5 | — |", text)
        self.assertIn("| 202.5 | — |", text)

    def dashboard(self, rows, cells):
        tmp = tempfile.TemporaryDirectory(prefix="same-state-")
        self.addCleanup(tmp.cleanup)
        summary, matrix = os.path.join(tmp.name, "device-runs.csv"), os.path.join(tmp.name, "fixture.cells")
        with open(summary, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
            w.writeheader()
            w.writerows(rows)
        with open(matrix, "w") as fh:
            fh.write(cells)
        with patch.object(render_dashboard, "SUMMARY_CSV", summary), patch.object(render_dashboard, "ROOT", tmp.name), \
             patch.object(render_dashboard_html, "SUMMARY_CSV", summary), \
             patch.object(render_dashboard, "logical_model", lambda mid: "Model"):
            today = datetime.date(2026, 12, 23)
            out, _ = render_dashboard.build(matrix, os.path.join(tmp.name, "no-schedule.json"), 10, today)
            md = render_dashboard.render_md(out, matrix, 10, today)
            page = render_dashboard_html.render(json.loads(json.dumps(out)), {}, "2026-12-23T00:00:00", 10, [], False, "")
        return {c["arm"]: c for c in out}, md, page

    def test_dashboards_mark_a_cold_row_beside_llama_bench(self):
        cells = ("android litert-lm org/litert-lm-gpu native-benchmark-1024x256 backend=gpu context-tokens=2048\n"
                 "android llama.cpp org/llama.cpp native-benchmark-1024x256\n")
        rival = row("android", "llama.cpp", NATIVE, False, 32.5)
        out, md, page = self.dashboard(
            [row("android", "litert-lm-gpu", NATIVE, True, 31.5, context_tokens="2048"), rival], cells)
        self.assertEqual({a: c["state_mark"] for a, c in out.items()},
                         {"litert-lm-gpu": f"≠ {FIRST}", "llama.cpp": f"≠ {FULL}"})
        self.assertRegex(md, rf"31\.5[^|]* ≠ {FIRST}")
        self.assertRegex(md, rf"32\.5[^|]* ≠ {FULL}")
        self.assertIn(f"<span class=\"flag\">≠ {FIRST}</span>", page)
        # the same cell with its warm-up pass stands beside llama-bench without a mark
        out, md, page = self.dashboard(
            [row("android", "litert-lm-gpu", NATIVE, False, 33.5, context_tokens="2048"), rival], cells)
        self.assertEqual({c["state_mark"] for c in out.values()}, {""})
        self.assertNotRegex(md, r"3[23]\.5[^|]*≠")
        self.assertNotIn("<span class=\"flag\">≠", page)

    def test_weekly_lists_give_a_protocol_cell_one_state(self):
        # the newest session gives a cell its number, so two weekly lists of one phone that run a cell in two states
        # would turn its mark on and off with the order of the nights; and llama-bench always has its warm-up pass
        schedule = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text())
        for key, device in schedule["devices"].items():
            files = [e["cells"] for part in ("split", "parts", "extra_cells") for e in device.get(part) or []]
            regimes = {}
            for path in files:
                for line in (ROOT / path).read_text().splitlines():
                    if not line.startswith("android litert-lm ") or " native-benchmark-1024x256 " not in line:
                        continue
                    _, _, model, task, *rest = line.split("#")[0].split()
                    opts = dict(o.split("=", 1) for o in rest)
                    if opts.get("backend") in ("cpu", "gpu"):
                        cell = model, opts["backend"], opts.get("ynnpack"), opts.get("file"), opts.get("context-tokens")
                        regimes.setdefault(cell, set()).add(opts.get("regime", "cold"))
            self.assertLessEqual({r for found in regimes.values() for r in found}, {"warm"}, (key, regimes))

    def test_model_benchmark_warm_up_is_read_from_its_log(self):
        def console(warm_up):
            blocks = "".join(f"{label}:\n\tavg (us):       {us}\n\tavg (tokens/s): {tps}\n\tp50 (us):       {us}\n"
                             f"\tstddev (us):    0\n\tn:              {n} * {per} token(s)\n"
                             for label, us, tps, n, per in (("Prompt processing (time to first token)", 2e6, 512, 1, 1024),
                                                            ("Token generation", 5e4, 20, 255, 1),
                                                            ("Token sampling", 250, 4000, 1, 1)))
            return ("Batch size: 1, prompt tokens: 1024, tokens to generate: 256\nModel Creation Latency: 1500.25 ms\n"
                    f"First Warmup AppendTokenSequences Latency: {warm_up}\n" + blocks)
        cold, warmed = console("N/A (--warmup=0)"), console("2310.5 ms")
        read = parsers.parse_ortgenai_model_benchmark
        self.assertEqual(read(cold, 1024, 256)[2], [])
        metrics, report, flags = read(warmed, 1024, 256, warmups=1)
        self.assertEqual((flags, report["first_warmup_prefill_ms"]), ([], 2310.5))
        self.assertEqual(metrics, read(cold, 1024, 256)[0])  # the warm-up enters no number
        self.assertEqual(read(cold, 1024, 256, warmups=1)[2], ["warmup-mismatch"])
        self.assertEqual(read(warmed, 1024, 256)[2], ["warmup-mismatch"])


class FirstFullPassTest(unittest.TestCase):
    PACKAGE = "a1"      # a checksum that engine-pins.json gives for Google's own package
    read_packages = staticmethod(board._windows_packages.__wrapped__)

    def setUp(self):
        packages = patch.object(board, "_windows_packages", lambda path: {self.PACKAGE})
        packages.start()
        self.addCleanup(packages.stop)

    def windows_pair(self, model, program, arm="litert-lm-cpu", rival="llama.cpp", fast=50, plat="windows"):
        """Two sides of three launches of five passes, all three numbers of a pass alike; the program with this checksum computed the first."""
        def side(arm, value, program):
            return arm, board.arm_row([
                row(plat, arm, LONG, n == 0, value, timestamp=f"2026-12-23T0{m}:00:00Z", model_id=f"org/{model}", prefill_tps=str(value), ttft_ms=str(value),
                    engine_artifact=f"engine.exe sha256:{program}" if program else "", launch_pass=str(n + 1), counted_pass="5", source="one.jsonl")
                for m in range(3) for n in range(5)])
        return [side(arm, fast, program), side(rival, 20, "00ff")]

    def test_a_windows_program_is_ours_as_long_as_no_package_holds_it(self):
        """The next release that is built here has a checksum that no table knows."""
        lacks, note = board._WINDOWS_BUILD["CPU"][0], board._NOT_TRIED
        self.assertIn("Google's package for Windows of this release has not been measured beside this build yet.", lacks)
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            for model in ("Qwen3-0.6B", "gemma-4-E4B-it"):
                for fast in (50, 9):    # ahead or behind
                    for pair in (self.windows_pair(model, "b2", fast=fast), self.windows_pair(model, "b2", fast=fast)[::-1]):
                        self.assertIsNone(board.order("windows", LONG, *pair, metric), (metric, model, fast))
                        self.assertIn(lacks, board.not_ranked("windows", LONG, *pair, metric))
            package = self.windows_pair("Qwen3-0.6B", self.PACKAGE)
            self.assertNotIn(lacks, board.not_ranked("windows", LONG, *package, metric))
        self.assertEqual(board.order("windows", LONG, *package, "decode_tps")[0], 0)
        said = lambda program, **more: board.beside_words(self.windows_pair("Qwen3-0.6B", program, **more)[0][1], "warm")  # noqa: E731
        self.assertEqual([said("b2"), said(self.PACKAGE), said("")], [lacks, "", ""])
        for arm, rival in (("litert-lm-gpu", "llama.cpp-gpu"), ("litert-lm-gpu-igpu", "llama.cpp-gpu-igpu")):    # the row says it, the order stays
            self.assertEqual([said("b2", arm=arm, rival=rival), said(self.PACKAGE, arm=arm, rival=rival)], [note, ""])
            self.assertEqual(board.order("windows", LONG, *self.windows_pair("Qwen3-0.6B", "b2", arm=arm, rival=rival), "decode_tps")[0], 0)
        for free in (dict(plat="linux"), dict(plat="android"), dict(plat="mac"), dict(arm="llama.cpp"), dict(arm="litert-lm-npu")):
            self.assertNotIn(said("b2", **free), (lacks, note), free)

    def test_the_packages_are_read_from_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "engine-pins.json")
            key = "litert_lm_advanced_main_windows_sha256"
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"litert-lm": {"v9.1.0": {key: "b2", "built_with": "bazel"}, "v9.2.0": {key: "b3"}},
                           "litert-lm-package": {"v9.1.0": {"sha256": "a1", "library_sha256": "a2"}, "v9.2.0": {"sha256": "a3"}}}, fh)
            self.assertEqual(self.read_packages(path), {"a1", "a2", "a3"})
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({}, fh)
            self.assertEqual(self.read_packages(path), set())
        entries = os.path.join(board.ROOT, "windows", "engine-pins.json")
        with open(entries, encoding="utf-8") as fh:
            built_here = {e["litert_lm_advanced_main_windows_sha256"] for e in json.load(fh)["litert-lm"].values() if "windows/build_litert_lm.ps1" in e.get("built_with", "")}
        self.assertTrue(built_here)
        self.assertFalse(built_here & self.read_packages(entries), "a build of ours is no package")

    def test_a_build_of_ours_that_its_makers_package_beats_has_no_order(self):
        with open(os.path.join(board.ROOT, "windows", "engine-pins.json"), encoding="utf-8") as fh:
            ours = json.load(fh)["litert-lm"]["v0.21.0"]["litert_lm_advanced_main_windows_sha256"]
        def pair(model, program=ours, **more):
            return self.windows_pair(model, program, **more)
        words = ("Our own build. In a trial with two Qwen3 models, Google's package for Windows wrote its replies 1.6 to 3 times as fast, and with "
                 "Qwen3 0.6B it read a 1,024-token prompt 1.3 times as fast.")
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            for model in ("Qwen3-0.6B", "Qwen3-4B", "gemma-4-E4B-it"):
                for fast in (50, 9):    # ahead or behind
                    for one, other in (pair(model, fast=fast), pair(model, fast=fast)[::-1]):
                        self.assertIsNone(board.order("windows", LONG, one, other, metric), (metric, model, fast))
                        self.assertIn(words, board.not_ranked("windows", LONG, one, other, metric))
            # another program, the GPU: nothing is held for this reason
            for free in (pair("Qwen3-0.6B", program="a1"), pair("Qwen3-0.6B", program=""), pair("Qwen3-0.6B", arm="litert-lm-gpu", rival="llama.cpp-gpu")):
                self.assertNotIn(words, board.not_ranked("windows", LONG, *free, metric))
        metric = "decode_tps"
        self.assertEqual(board.order("windows", LONG, *pair("Qwen3-0.6B", program="a1"))[0], 0)
        self.assertEqual(board._ends("windows", LONG, pair("Qwen3-4B")[0], metric)[0][0], 50)    # the number stays
        said = lambda one: [board.beside_words(one[1], side) for side in ("warm", "cold")]  # noqa: E731
        self.assertEqual(said(pair("gemma-4-E2B-it")[0]), [words, ""])    # and says why, once in its row
        for free in (pair("gemma-4-E2B-it")[1], pair("Qwen3-0.6B", program="a1")[0], pair("Qwen3-0.6B", arm="litert-lm-npu")[0]):
            self.assertEqual(said(free), ["", ""])
        # on the two GPUs nobody has measured the package: the order is the one that any other program has, and only the row says it
        note = "our own build; Google's Windows package has not been measured on this GPU yet"
        for arm, rival in (("litert-lm-gpu", "llama.cpp-gpu"), ("litert-lm-gpu-igpu", "llama.cpp-gpu-igpu")):
            self.assertEqual(board.place("windows", arm), board.place("windows", rival))
            for fast, ahead in ((50, 0), (9, 1)):
                for metric in ("decode_tps", "prefill_tps"):
                    mine, other = (pair("Qwen3-0.6B", program=p, arm=arm, rival=rival, fast=fast) for p in (ours, "a1"))
                    self.assertEqual(board.order("windows", LONG, *mine, metric)[0], ahead, (arm, metric))
                    self.assertEqual(board.order("windows", LONG, *mine, metric), board.order("windows", LONG, *other, metric))
                    self.assertEqual(board.not_ranked("windows", LONG, *mine, metric), board.not_ranked("windows", LONG, *other, metric))
            self.assertEqual([said(mine[0]), said(mine[1]), said(other[0])], [[note, ""], ["", ""], ["", ""]])

    def test_the_first_full_pass_never_counts(self):
        """What an engine does at load is no full pass, and a cell that holds both kinds is not sure."""
        for task, warm, state, first in (("long-context-1024-gen256", 3, board.FIRST_PASS, True), ("short-chat", 0, board.START_UP_RUN, True),
                                         ("native-benchmark-1024x256", 0, board.FIRST_PASS, True), ("native-benchmark-1024x256", 3, board.FULL_PASS, False),
                                         ("native-benchmark-1024x256", 3, f"{FIRST} / {FULL}", True), ("short-chat", 0, "", False)):
            a = {"warm_n": warm, "warm_state": state if task.startswith("native") and warm else board.FULL_PASS, "cold_state": state}
            self.assertIs(board.first_full_pass("android", task, a), first, (task, warm, state))


if __name__ == "__main__":
    unittest.main()

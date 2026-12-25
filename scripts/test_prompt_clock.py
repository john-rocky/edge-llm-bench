#!/usr/bin/env python3
"""One clock for the prompt speed (scripts/prompt_clock.py), and the orders the leaderboard's rule reads from it. No phone, no
model (CI: leaderboard-check)."""
import functools
import math
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_summary  # noqa: E402
import prompt_clock  # noqa: E402
import render_leaderboard as board  # noqa: E402

NATIVE, LONG, SHORT = "native-benchmark-1024x256", "long-context-1024-gen256", "short-chat"
# a file whose bits models/file-bits.json holds, so that nothing but the prompt decides
REPO, FILE = "litert-community/Qwen3-1.7B", "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"


def row(plat, runtime, rate, task=NATIVE, cold=False, minute=0, tokens=1000, reply=100, step="", most="", **extra):
    """One summary row. rate: what the engine reports; step: this pass's measured first step, most: at most, in ms."""
    return {**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "campaign": "one", "platform": plat, "runtime": runtime, "task": task,
            "timestamp": f"2026-12-23T01:{minute:02d}:00Z", "engine_version": "v0.21.0", "model_id": REPO, "model_file": FILE, "model_disk_mb": "600",
            "cold_run": str(cold), "device": plat, "prefill_tps": str(rate), "decode_tps": str(reply), "prompt_tokens": str(tokens), "gen_tokens": "256",
            "first_step_ms": str(step), "first_step_max_ms": str(most), "os_version": "1", "context_tokens": "2048", "harness_stamp": "cli+llama-bench-d1024", **extra}


def number(plat, runtime, rates, **extra):
    """(arm, arm_row result) of one run a rate; on the Mac of two launches with these rates, whose first passes are not counted."""
    if plat != "mac":
        return runtime, board.arm_row([row(plat, runtime, rate, minute=i, **extra) for i, rate in enumerate(rates)])
    return runtime, board.arm_row([row(plat, runtime, rate, minute=m + i, **dict(extra, cold=True) if not i else extra)
                                   for m in (0, 10) for i, rate in enumerate([rates[0], *rates])])


class PromptClock(unittest.TestCase):
    def setUp(self):
        self.records = []
        steps = patch.object(board, "_first_steps",
                             lambda: prompt_clock.FirstSteps(self.records, board.pass_state, board.logical_model))
        steps.start()
        self.addCleanup(steps.stop)
        # the made-up rows name no record: their replies count as read, and as answers (as in test_same_state.py)
        read = board._reply_starts.__wrapped__
        starts = patch.object(board, "_reply_starts", functools.cache(lambda records: read(records) if any(s for s, _ in records) else {"answer"}))
        starts.start()
        self.addCleanup(starts.stop)

    def judged(self, plat, one, other, task=NATIVE):
        got = board.order(plat, task, one, other, "prefill_tps")
        return got and got[0], board.not_ranked(plat, task, one, other, "prefill_tps")

    # the orders
    def test_a_lead_that_is_only_the_early_clock_is_lost(self):
        # 1,000 tokens in 909 ms by its own clock, 1,109 ms to the first output token; the other takes 1,000 ms
        ours = number("android", "litert-lm-gpu", [1100, 1101, 1102], step=200)
        rival = number("android", "llama.cpp-gpu", [1000, 1001, 1002])
        self.assertEqual(self.judged("android", ours, rival), (1, []))
        self.assertEqual((ours[1]["prefill"], round(ours[1]["prefill_ordered"])), (1101, 902))     # the table keeps the engine's rate
        # a short step leaves the lead
        self.assertEqual(self.judged("android", number("android", "litert-lm-gpu", [1100, 1101, 1102], step=5), rival)[0], 0)

    def test_a_request_that_took_longer_than_llama_cpp_says(self):
        """1,000 tokens in 800 ms by its own clock, and 200 ms of the request that nothing explains: the prompt may have taken them."""
        ours = number("linux", "litert-lm", [1000, 1001, 1002], most=1, task=NATIVE)
        for beyond, who in ((200, None), (3, 1)):
            rival = number("linux", "llama.cpp", [1250, 1251, 1252], most=beyond)
            got = board._ahead(board._ends("linux", NATIVE, rival, "prefill_tps", ours)[1], board._ends("linux", NATIVE, ours, "prefill_tps", rival)[2],
                               "prefill_tps", 2, (3, 5))
            self.assertEqual(bool(got), who == 1, beyond)
        self.assertEqual(prompt_clock.of_runs([[prompt_clock.speed(row("linux", "llama.cpp", 1250, most=200), None)]])["words"], [
            "llama.cpp's request took longer than its own times for the prompt and the reply: its prompt speed is an estimate, between 1,000.0 and 1,250.0 tok/s"])

    def test_measured_steps_give_the_order_of_one_common_clock(self):
        # the same two runs, once by the engine's clock and its measured step, once by a clock that ends at the first token
        for one, other, want in (((1100, 200), (1000, 10), 1), ((1100, 20), (1000, 10), 0), ((1000, 10), (1000, 90), 0),
                                 ((1100, 60), (1000, 10), None)):
            early = [number("android", "litert-lm-gpu", [rate] * 3, step=step) for rate, step in (one, other)]
            common = [number("android", arm, [1000 / (1000 / rate + step / 1000)] * 3)
                      for arm, (rate, step) in (("llama.cpp-gpu", one), ("executorch-vulkan", other))]
            self.assertEqual([self.judged("android", *pair)[0] for pair in (early, common)], [want, want], (one, other))

    def test_an_upper_bound_makes_a_span(self):
        # 1,000 tokens in 500 ms, the first text at most 60 ms later: 1,786 to 2,000 tok/s
        ours = number("mac", "litert-lm", [2000] * 3, task=LONG, most=60)
        against = lambda rate: self.judged("mac", ours, number("mac", "mlx-swift", [rate] * 3, task=LONG), LONG)  # noqa: E731
        self.assertEqual(against(1600), (0, []))        # ahead over the whole span
        self.assertEqual(against(2200), (1, []))        # behind over the whole span
        for rate in (1850, 1750):                       # ahead, or far enough ahead, only at the upper end
            order, why = against(rate)
            self.assertIsNone(order)
            self.assertEqual(why, ["LiteRT-LM's first output token was not timed: its prompt speed is an estimate, "
                                   "between 1,785.7 and 2,000.0 tok/s"])

    def test_no_first_step_at_all(self):
        rival = number("android", "llama.cpp-gpu", [1000] * 3)
        for rate in (2000, 500):        # ahead or behind by its own clock
            ours = number("android", "litert-lm-gpu", [rate] * 3)
            self.assertEqual(self.judged("android", ours, rival), (None, [prompt_clock.NO_STEP]))
            self.assertEqual(board.ranks("android", NATIVE, {"a": ours, "b": rival}, "prefill_tps"), {})
            self.assertEqual(ours[1]["prefill"], rate)      # the table still shows it
        # one run of three without its step is enough
        rows = [row("android", "litert-lm-gpu", 2000, minute=i, step=s, reply=r) for i, (s, r) in enumerate(((5, 100), (5, 100), ("", "")))]
        self.assertIsNone(board.arm_row(rows)["prefill_ordered"])

    def test_nobody_is_the_fastest_beside_a_higher_number_in_no_order(self):
        """ranks names the best of the numbers that can be ranked. A sentence calls it the fastest only where no other one is as high."""
        two = {"b": number("android", "llama.cpp-gpu", [1000] * 3), "c": number("android", "llama.cpp-gpu", [500] * 3)}
        for rate, above in ((2000, {"a": [prompt_clock.NO_STEP]}), (1000, {"a": [prompt_clock.NO_STEP]}), (900, {})):
            line = {"a": number("android", "litert-lm-gpu", [rate] * 3), **two}
            self.assertEqual(board.ranks("android", NATIVE, line, "prefill_tps"), {"b": "best", "c": "worst"})
            self.assertEqual(board.fastest("android", NATIVE, line, "prefill_tps"), ("b", above), rate)
        # shown higher and in an order: its lead is only its early clock
        early = {"a": number("android", "litert-lm-gpu", [1100] * 3, step=200), **two}
        self.assertEqual(early["a"][1]["prefill"], 1100)
        self.assertEqual(board.fastest("android", NATIVE, early, "prefill_tps"), ("b", {}))
        # without a best one there is nobody to be called so
        self.assertEqual(board.fastest("android", NATIVE, {"a": line["a"], "b": line["b"]}, "prefill_tps"), (None, {}))

    def test_a_short_prompt_has_no_speed(self):
        ours = number("mac", "litert-lm", [900] * 3, task=SHORT, tokens=20, most=5)
        rival = number("mac", "llama.cpp", [300] * 3, task=SHORT, tokens="")
        self.assertEqual(self.judged("mac", ours, rival, SHORT), (None, ["the number of the prompt's tokens was not recorded", prompt_clock.TOO_FEW]))
        self.assertEqual(self.judged("mac", ours, number("mac", "llama.cpp", [300] * 3, task=SHORT, tokens=20), SHORT), (None, [prompt_clock.TOO_FEW]))
        self.assertEqual(board.ranks("mac", SHORT, {"a": ours, "b": rival}, "prefill_tps"), {})
        self.assertEqual(ours[1]["prefill"], 900)
        # by its length, whatever the task is called; one full step is enough
        self.assertIsNone(prompt_clock.speed(row("mac", "mlx-swift", 900, tokens=127), None).value)
        self.assertEqual(prompt_clock.speed(row("mac", "mlx-swift", 900, tokens=128), None).value, 900)

    def test_an_unknown_clock_gives_no_order(self):
        ours, unknown = number("mac", "mlx-swift", [900] * 3), number("mac", "another-engine", [300] * 3)
        self.assertEqual(self.judged("mac", ours, unknown), (None, [prompt_clock.UNKNOWN_CLOCK]))

    def test_every_runtime_of_the_state_rule_has_a_known_clock(self):
        # a runtime that gets a state (pass_state) and no clock would silently lose its prompt orders
        for plat, runtimes in {"android": ("litert-lm-cpu", "litert-lm-npu", "llama.cpp", "llama.cpp-npu", "executorch-xnnpack", "onnxruntime-genai-cpu"),
                               "windows": ("litert-lm-gpu-igpu", "llama.cpp-cuda"), "linux": ("litert-lm", "llama.cpp"),
                               "mac": ("litert-lm", "mlx-swift", "llama.cpp", "core-ai-ane", "executorch-mlx", "onnxruntime-genai-webgpu"),
                               "ios": ("litert-lm-cpu", "mlx-swift", "llama.cpp", "core-ai-ane", "executorch-xnnpack", "onnxruntime-genai-cpu")}.items():
            for runtime in runtimes:
                self.assertIsNotNone(board.prompt_speed(row(plat, runtime, 900, step=5 if runtime.startswith("litert") else "")).value, (plat, runtime))

    # where the step comes from
    def test_the_step_of_the_same_pass_comes_first(self):
        self.records = [row("android", "litert-lm-gpu", 1000, step=s) for s in (40, 50, 60)]
        speed = lambda **more: board.prompt_speed(row("android", "litert-lm-gpu", 1000, **more))  # noqa: E731
        self.assertAlmostEqual(speed(step=250).value, 800)
        # a first pass takes its own step, not the one after a warm-up
        self.assertAlmostEqual(speed(step=250, cold=True, first_step_warm_ms="20").value, 800)
        # without one: the median of the runs that are alike in everything, and it is no estimate
        self.assertEqual(speed(), prompt_clock.Speed(*[1000 / 1.05] * 3, 1000))
        for other in (dict(cold=True), dict(task=LONG), dict(engine_version="v0.19.0"), dict(model_file="other"), dict(device="another")):
            self.assertNotEqual(speed(**other), speed(), other)

    def test_the_longest_step_on_record_bounds_an_estimate(self):
        first = [row("mac", "litert-lm", 1000, task=LONG, cold=True, most=m) for m in (90, 150)]
        later = [row("mac", "litert-lm", 1000, task=LONG, most=m) for m in (20, 30)]
        old = [row("mac", "litert-lm", 1000, task=LONG, most=5000, engine_version="v0.16.0")]
        self.records = first + later + old
        least = lambda **more: 1000 / board.prompt_speed(row("mac", "litert-lm", 1000, **more)).least * 1000 - 1000  # noqa: E731
        self.assertAlmostEqual(least(), 150)                        # a new engine for every pass: any pass of the text tasks
        self.assertAlmostEqual(least(cold=True), 150)               # a first pass: the first passes
        self.assertAlmostEqual(least(task="long-context-2048-gen256"), 30)     # the same state
        self.assertAlmostEqual(least(engine_version="v0.20.1"), 5000)          # no record of this version: the longest of any
        self.assertAlmostEqual(least(reply=2), 500)                 # never shorter than an average step
        self.assertEqual(board.prompt_speed(row("mac", "litert-lm", 1000, device="another")).why, prompt_clock.NO_STEP)
        # one engine for all passes: each pass has a bound of its own, and only that one counts for it
        one = dict(harness_stamp="yardstick" + prompt_clock.ONE_ENGINE)
        self.assertAlmostEqual(least(most=12, **one), 12)
        self.assertAlmostEqual(least(**one), 30)                    # without it: the passes after a full pass, not any pass
        self.assertAlmostEqual(least(pass_state=board.FULL_PASS), 30)          # the record's own word for it does the same
        self.assertAlmostEqual(least(pass_state=board.NEW_ENGINE, **one), 150)
        self.assertAlmostEqual(least(most=12), 12)                  # the old form with a bound of its own, from 23 December 2026
        # a forced pass says nothing about the text tasks
        self.records.append(row("mac", "litert-lm", 1000, most=900, **one))
        self.assertAlmostEqual(least(), 150)
        # later passes do not bound a first one
        self.records = later
        self.assertEqual(board.prompt_speed(row("mac", "litert-lm", 1000, cold=True)).why, prompt_clock.NO_STEP)
        # the value is the estimate with an average step, inside its own bound
        self.assertAlmostEqual(board.prompt_speed(row("mac", "litert-lm", 1000, task=LONG, most=60)).value, 1000 / 1.01)
        self.assertAlmostEqual(board.prompt_speed(row("mac", "litert-lm", 1000, task=LONG, most=6)).value, 1000 / 1.006)

    def test_the_first_token_of_a_forced_pass_is_a_span(self):
        # 1,000 tokens in 500 ms and an average step of 10 ms: the engine reports 510 ms, the first token came after 500 to 560
        app = "2026-07-30-protocol-r4"
        ours = number("mac", "litert-lm", [2000] * 3, most=60, ttft_ms="510", harness_stamp=app + prompt_clock.ONE_ENGINE)
        def against(ms, task=NATIVE, ours=ours):  # noqa: E301
            pair = ours, number("mac", "mlx-swift", [900] * 3, task=task, ttft_ms=str(ms), harness_stamp=app)
            got = board.order("mac", task, *pair, "ttft_ms")
            return got and got[0], board.not_ranked("mac", task, *pair, "ttft_ms")
        self.assertEqual((ours[1]["ttft"], against(600), against(450)), (510, (0, []), (1, [])))
        for ms in (575, 480):       # ahead of 510 and behind it, not of the whole span
            self.assertEqual(against(ms), (None, ["LiteRT-LM's first output token was not timed: its time is an estimate, between 500 and 560 ms"]))
        # nothing on record bounds the step: no order, whatever the engine reports
        silent = number("mac", "litert-lm", [2000] * 3, ttft_ms="510", harness_stamp=app + prompt_clock.ONE_ENGINE)
        self.assertEqual(against(5000, ours=silent), (None, [prompt_clock.NO_STEP]))
        # a measured step makes it a point, and a text task's first token was timed by the app
        timed = number("mac", "litert-lm", [2000] * 3, step=60, ttft_ms="510", harness_stamp=app + prompt_clock.ONE_ENGINE)
        self.assertEqual((against(600, ours=timed)[0], against(575, ours=timed), against(520, ours=timed)[0]), (0, (None, []), 1))
        text = number("mac", "litert-lm", [2000] * 3, task=LONG, most=60, ttft_ms="510", harness_stamp=app)
        self.assertEqual((text[1]["ttft_ends"], against(560, LONG, text)), (None, (0, [])))

    def test_the_first_text_bounds_the_step_on_the_neural_engine(self):
        # 1,000 tokens in 200 ms, the first text after 240 ms by the program's own clock: a step of 40 ms at the most
        npu = lambda task=LONG, **more: row("mac", "litert-lm-npu", 5000, task=task, reply=50, **{"ttft_ms": "240", **more})  # noqa: E731
        got = board.prompt_speed(npu())
        self.assertEqual([round(v, 1) for v in got[:4]], [round(1000 / .24, 1), round(1000 / .22, 1), 5000, 5000])
        self.assertAlmostEqual(prompt_clock.own_bound(npu()), 40)
        self.assertEqual(prompt_clock.own_bound(npu(most=12)), 12)                 # a bound on record comes first
        # a first text before the prompt's end says nothing; a forced pass and the other arms report another kind of time
        for r in (npu(ttft_ms="190"), npu(ttft_ms=""), npu(NATIVE), row("mac", "litert-lm", 5000, task=LONG, ttft_ms="240"),
                  row("android", "litert-lm-npu", 5000, task=LONG, ttft_ms="240")):
            self.assertIsNone(prompt_clock.own_bound(r))
            self.assertEqual(board.prompt_speed(r).why, prompt_clock.NO_STEP)
        # it bounds the forced passes of the same arm too, whose own step nobody timed
        self.records = [npu(), npu(ttft_ms="260")]
        self.assertAlmostEqual(1000 / board.prompt_speed(npu(NATIVE)).least * 1e3 - 200, 60)
        # an order over the whole span
        ours = number("mac", "litert-lm-npu", [5000] * 3, task=LONG, ttft_ms="240")
        self.assertEqual([self.judged("mac", ours, number("mac", "core-ai-ane", [v] * 3, task=LONG), LONG)[0] for v in (3900, 4000, 5200, 5300)], [0, None, None, 1])

    def test_a_questions_factor_goes_on_top_of_the_span(self):
        ours = number("mac", "litert-lm", [2000] * 3, task=LONG, most=60)
        rival = number("mac", "mlx-swift", [1600] * 3, task=LONG)
        asked = rival[0], dict(rival[1], open={"prefill_tps": {"times": 1.2, "words": ["another build"]}})
        self.assertEqual(self.judged("mac", ours, asked, LONG)[0], None)
        self.assertEqual(self.judged("mac", ours, asked, LONG)[1][0], ours[1]["prompt_words"][0])
        self.assertIn("another build", self.judged("mac", ours, asked, LONG)[1])
        self.assertTrue(math.isinf(board._ends("mac", LONG, (asked[0], dict(asked[1], open={"prefill_tps": {"times": math.inf, "words": []}})), "prefill_tps")[2][0]))


    def test_the_effect_of_a_second_pass_never_passes_the_engines_own_clock(self):
        # a first pass that might be up to 1.40 times as fast after a full one: by the clock that was counted with, the engine's
        ours = number("android", "litert-lm-gpu", [1000] * 3, step=250, cold=True)
        best = board._ends("android", NATIVE, ours, "prefill_tps", number("android", "executorch-vulkan", [1700] * 3))[2][0]
        self.assertAlmostEqual(best, 1000 * board.FIRST_TO_FULL["android", "GPU"]["prefill_tps"][1])
        self.assertEqual(round(ours[1]["prefill_ordered"]), 800)

    def test_the_summary_keeps_the_bound_of_a_pass_on_one_engine(self):
        for how in ("native benchmark()", "forced benchmark on one engine"):
            record = {"runtime": "litert-lm", "device": {"systemName": "macOS"}, "conditions": {"instrument": f"litert-lm {how} via yardstick", "run": 2},
                      "metrics": {"promptTokenCount": 1024, "promptTokensPerSecond": 2000.0, "firstStepAtMostMS": 12.5}}
            self.assertEqual(build_summary.first_step_of("unused.json", record), (None, None, 12.5), how)


if __name__ == "__main__":
    unittest.main()

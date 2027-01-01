#!/usr/bin/env python3
"""One clock for the prompt speed (scripts/prompt_clock.py), and the orders the leaderboard's rule reads from it. No phone, no
model (CI: leaderboard-check)."""
import contextlib
import functools
import io
import math
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bench_common  # noqa: E402
import build_summary  # noqa: E402
import compare  # noqa: E402
import prompt_clock  # noqa: E402
import render_leaderboard as board  # noqa: E402
import row_colours  # noqa: E402



def setUpModule():      # the numbers here ask about the clock, not about the line of a place. The next module of the same run gets that line back
    line = patch.object(board, "set_line", lambda plat, where, metric, task="", device="": board.APART)
    line.start()
    unittest.addModuleCleanup(line.stop)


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


class ReplyBudget(unittest.TestCase):
    def test_summary_clears_only_over_budget_reply_limits(self):
        def row(task, tokens):
            return dict(task=task, gen_tokens=tokens, ttft_how="timed",
                        reply_tps=100, reply_least_tps=99, reply_most_tps=101)

        over = row(SHORT, 129)
        native = row(NATIVE, 257)
        at_limit = row(SHORT, 128)
        unknown = row("endurance", 400)
        self.assertEqual(build_summary.with_first_tokens([over, native, at_limit, unknown]), [
            dict(over, reply_least_tps=None, reply_most_tps=None),
            dict(native, reply_least_tps=None, reply_most_tps=None),
            at_limit,
            unknown,
        ])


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
    def test_compare_names_the_one_that_the_order_names(self):
        """LiteRT-LM's prompt speed of 1,101 tok/s stops 200 ms before its first token, so 902 stands against the 1,000 of llama.cpp."""
        arms = [number("android", runtime, [speed - 1, speed, speed + 1], **more) for runtime, speed, more in (
            ("litert-lm-gpu", 1101, dict(step=200)), ("llama.cpp-gpu", 1000, {}), ("executorch-vulkan", 500, {}))]
        with contextlib.redirect_stdout(io.StringIO()):
            said = compare.print_whole_table("android", NATIVE, [(runtime, "warm", a["prefill"], a["warm"], a, []) for runtime, a in arms])
        self.assertEqual(self.judged("android", *arms[:2]), (1, []))
        self.assertEqual([sentence for sentence in said if "prompt" in sentence],
                         ["On their own benchmarks, llama.cpp is faster than LiteRT-LM on the GPU at reading the prompt (ExecuTorch left out)."])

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
                               "prefill_tps", 2, (3, 5, 0))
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
        words = "LiteRT-LM's first output token was not timed, and nothing on record says how long it took: its prompt speed is an estimate, {} tok/s or less".format
        for rate, who, why, order in ((2000, None, [words("2,000.0")], {}), (500, 1, [], {"b": "best"})):        # ahead by its own clock: that may be too fast. Behind by it: surely behind
            ours = number("android", "litert-lm-gpu", [rate] * 3)
            self.assertEqual(self.judged("android", ours, rival), (who, why))
            self.assertEqual(board.ranks("android", NATIVE, {"a": ours, "b": rival}, "prefill_tps"), order)
            self.assertEqual(ours[1]["prefill"], rate)      # the table still shows it
        # one run of three without its step is enough
        rows = [row("android", "litert-lm-gpu", 2000, minute=i, step=s, reply=r) for i, (s, r) in enumerate(((5, 100), (5, 100), ("", 100)))]
        self.assertEqual(board.arm_row(rows)["prompt_ends"][0], (0, [0, 0, 3]))

    def test_nobody_is_the_fastest_beside_a_higher_number_in_no_order(self):
        """ranks names the best of the numbers that can be ranked. A sentence calls it the fastest only where no other one is as high."""
        two = {"b": number("android", "llama.cpp-gpu", [1000] * 3), "c": number("android", "llama.cpp-gpu", [500] * 3)}
        for rate, order, first in ((2000, {}, None), (1000, {}, None), (900, {"b": "best"}, "b")):       # it may be the fastest, or the slowest: nobody timed its first step
            line = {"a": number("android", "litert-lm-gpu", [rate] * 3), **two}
            self.assertEqual(board.ranks("android", NATIVE, line, "prefill_tps"), order)
            self.assertEqual(board.fastest("android", NATIVE, line, "prefill_tps"), (first, {}), rate)
        # shown higher and in an order: its lead is only its early clock
        early = {"a": number("android", "litert-lm-gpu", [1100] * 3, step=200), **two}
        self.assertEqual(early["a"][1]["prefill"], 1100)
        self.assertEqual(board.fastest("android", NATIVE, early, "prefill_tps"), ("b", {}))
        # without a best one there is nobody to be called so
        self.assertEqual(board.fastest("android", NATIVE, {"a": number("android", "litert-lm-gpu", [2000] * 3), "b": line["b"]}, "prefill_tps"), (None, {}))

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
                               "mac": ("litert-lm", "mlx-swift", "mlx-lm", "llama.cpp", "core-ai-ane", "executorch-mlx", "onnxruntime-genai-webgpu"),
                               "ios": ("litert-lm-cpu", "mlx-swift", "llama.cpp", "core-ai-ane", "executorch-xnnpack", "onnxruntime-genai-cpu")}.items():
            for runtime in runtimes:
                self.assertIsNotNone(board.prompt_speed(row(plat, runtime, 900, step=5 if runtime.startswith("litert") else "")).value, (plat, runtime))

    def test_the_python_package_of_mlx_is_read_like_the_swift_one(self):
        """mlx-lm 0.32.2 stops its prompt clock when the first token comes out of its generator (mlx_lm/generate.py:733-737)."""
        for arm in ("mlx-lm", "mlx-swift"):
            for rate, first in ((1200, 0), (300, 1)):
                self.assertEqual(self.judged("mac", number("mac", arm, [rate] * 3), number("mac", "llama.cpp", [900] * 3))[0], first, (arm, rate))
            self.assertEqual(prompt_clock.speed(row("ios", arm, 900), None).value, None if arm == "mlx-lm" else 900)      # it runs on a Mac alone

    # where the step comes from
    def test_the_step_of_the_same_pass_comes_first(self):
        self.records = [row("android", "litert-lm-gpu", 1000, step=s) for s in (40, 50, 60)]
        speed = lambda **more: board.prompt_speed(row("android", "litert-lm-gpu", 1000, **more))  # noqa: E731
        self.assertAlmostEqual(speed(step=250).value, 800)
        # a first pass takes its own step, not the one after a warm-up
        self.assertAlmostEqual(speed(step=250, cold=True, first_step_warm_ms="20").value, 800)
        # without one: an estimate with the median of the runs that are alike in everything
        self.assertEqual(speed(), prompt_clock.Speed(0, 1000 / 1.05, 1000, 1000, prompt_clock.NOT_TIMED))      # what the others took is no bound
        for other in (dict(cold=True), dict(task=LONG), dict(engine_version="v0.19.0"), dict(model_file="other"), dict(device="another")):
            self.assertNotEqual(speed(**other), speed(), other)

    def test_windows_package_first_steps_stay_with_their_cache_mode(self):
        def run(stamp="cli+package", **more):
            return row("windows", "litert-lm-cpu", 1000, harness_stamp=stamp, **more)
        kept = run(run_settings="CPU weight cache=loaded", step=60)
        steps = prompt_clock.FirstSteps([run("cli", step=80), run(step=20), kept,
                                         run(run_settings="CPU weight cache=built", step=200)], board.pass_state, board.logical_model)
        for example, want in ((run("cli"), 80), (run(), 20), (run("cli+package+weight-cache-kept"), 60),
                              (run("compare-windows", run_settings="CPU weight cache=loaded"), 60)):
            self.assertEqual((steps.median(example), steps.of_file(example), steps.longest(example)), (want, want, want))

        # The Windows package records can lack every timed first step. Other programs cannot bound one.
        missing = run(run_settings="CPU weight cache=loaded")
        steps = prompt_clock.FirstSteps([run("cli", step=80), run(step=20), missing], board.pass_state, board.logical_model)
        self.assertIsNone(steps.longest(missing))
        self.assertEqual((prompt_clock.speed(missing, lambda: steps).least, prompt_clock.speed(missing, lambda: steps).why), (0, prompt_clock.NO_STEP))

    def test_the_longest_step_on_record(self):
        first = [row("mac", "litert-lm", 1000, task=LONG, cold=True, most=m) for m in (90, 150)]
        later = [row("mac", "litert-lm", 1000, task=LONG, most=m) for m in (20, 30)]
        old = [row("mac", "litert-lm", 1000, task=LONG, most=5000, engine_version="v0.16.0")]
        self.records = first + later + old


        def least(**more):
            r = row("mac", "litert-lm", 1000, **more)
            return prompt_clock.own_bound(r) or board._first_steps().longest(r)
        self.assertAlmostEqual(least(), 150)                        # a new engine for every pass: any pass of the text tasks
        self.assertAlmostEqual(least(cold=True), 150)               # a first pass: the first passes
        self.assertAlmostEqual(least(task="long-context-2048-gen256"), 30)     # the same state
        self.assertAlmostEqual(least(engine_version="v0.20.1"), 5000)          # no record of this version: the longest of any
        self.assertEqual(board.prompt_speed(row("mac", "litert-lm", 1000, device="another")).why, prompt_clock.NO_STEP)
        # it bounds no other run: how slow that one may be is not known, and it is no faster than the engine's own rate
        self.assertEqual(board.prompt_speed(row("mac", "litert-lm", 1000))[::2], (0, 1000, prompt_clock.NOT_TIMED))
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

    def test_the_table_of_first_steps(self):
        kinds = [tuple(line[k] for k in ("device", "processor", "pass", "task")) for line in prompt_clock.first_steps()]
        self.assertEqual(len(kinds), len(set(kinds)))
        for line in prompt_clock.first_steps():
            self.assertEqual((line["unit"] in ("steps", "ms"), line["processor"] in ("CPU", "GPU", "integrated GPU", "NPU"),
                              line["pass"] in ("first", "later", "new engine"), bool(line["measured on"])), (True,) * 4, line)
            for size in ["whole"] + ["in_reply"] * bool(line["in_reply"]):
                value, low, high = (float(line[k] or 0) for k in (size, f"{size}_lowest", f"{size}_highest"))
                self.assertTrue(0 < value and low <= value <= (high or value), line)
            self.assertLessEqual(float(line["in_reply"] or 0), float(line["whole"]), line)
            # a phone and the laptop log when the prompt was read; the Mac and the iPhones give an upper bound of the step and no part of it
            self.assertEqual(bool(line["in_reply"]), not line["device"].startswith(("Mac", "iPhone")), line)

    def test_a_table_prints_an_untimed_speed_with_the_first_step_of_its_kind(self):
        """1,000 tokens in 1,000 ms by the engine's clock and 10 ms a step, so 1,000 / the number is that time and the first step."""
        lines = [dict(dict.fromkeys(("device", "task", "in_reply"), ""), processor=where, unit=unit, whole=whole, **{"pass": before}, **more) for where, before, unit, whole, more in (
            ("GPU", "first", "ms", "242", dict(in_reply="200", device="Galaxy S26")), ("GPU", "first", "ms", "300", dict(device="Galaxy S26", task=LONG)), ("GPU", "first", "ms", "400", {}),
            ("GPU", "later", "steps", "3", dict(in_reply="2")), ("GPU", "new engine", "steps", "1.5", dict(device="Mac Studio (M4 Max)")), ("CPU", "first", "steps", "3", {}), ("CPU", "later", "steps", "1.2", {}))]
        phone, mac = {"device": "SM-S942Q"}, {"device": "Mac16,9"}
        def step(plat, arm, **more):  # noqa: E301
            with patch.object(prompt_clock, "first_steps", lambda: lines):
                speed, how = prompt_clock.up_to_first_token(row(plat, arm, 1000, **more), board._first_steps)
            return round(1e6 / speed - 1000, 2), how
        gpu, usual, one = "litert-lm-gpu", prompt_clock.USUAL, prompt_clock.ONE_STEP
        for plat, arm, more, want in (
                ("android", gpu, dict(phone, cold=True), (200, usual)), ("android", gpu, dict(phone, cold=True, task=LONG), (300, usual)),
                ("android", gpu, dict(cold=True), (400, usual)), ("android", gpu, phone, (20, usual)), ("android", "litert-lm-cpu", dict(phone, cold=True), (30, usual)),
                ("mac", "litert-lm", mac, (15, usual)), ("android", "litert-lm-npu", phone, (10, one)), ("mac", "litert-lm-cpu", mac, (12, usual)),
                ("android", gpu, dict(phone, cold=True, step=77), (77, prompt_clock.THIS_PASS)), ("mac", "litert-lm", dict(mac, most=6), (6, prompt_clock.AT_MOST))):
            self.assertEqual(step(plat, arm, **more), want, (plat, arm, more))
        # the longest on record is a limit; the file's own step in another version goes before the usual one, that of passes that are alike before both
        self.records = [row("android", gpu, 1000, cold=True, step=120, model_file="another", **phone)]
        self.assertEqual(step("android", gpu, cold=True, **phone), (120, usual))
        self.records = [row("android", gpu, 1000, cold=True, step=250, engine_version="v0.20.0", **phone)]
        self.assertEqual(step("android", gpu, cold=True, **phone), (250, prompt_clock.SAME_FILE))
        self.assertEqual(step("android", gpu, cold=False, **phone), (20, usual))
        self.records += [row("android", gpu, 1000, cold=True, step=260, **phone)]
        self.assertEqual(step("android", gpu, cold=True, **phone), (260, prompt_clock.ALIKE))
        self.assertEqual(prompt_clock.up_to_first_token(row("windows", gpu, 1000, cold=True), board._first_steps), (None, ""))
        # a number is as sure as its least sure run
        self.assertEqual(prompt_clock.up_to_first_token_of_runs([[(100, prompt_clock.THIS_PASS)], [(120, usual)], [(90, prompt_clock.ALIKE)]]), (100, usual))
        self.assertEqual(prompt_clock.up_to_first_token_of_runs([[(100, usual)], [(None, "")]]), (None, ""))
        # one run of three without the time of its first text: its own clock stops elsewhere, and the two never share a middle value
        self.assertEqual(prompt_clock.up_to_first_token_of_runs([[(20, prompt_clock.ONE_CLOCK), (22, prompt_clock.ONE_CLOCK)], [(34, usual)]]), (21, prompt_clock.ONE_CLOCK))

    def test_the_ends_of_an_estimate_are_taken_over_the_launches_as_the_number_is(self):
        """Two launches of three passes and one of one: the number is the middle of 101, 111 and 105. Over all seven passes the upper end would be 104."""
        def run(ms):
            return {"ttft_ms": str(ms), "ttft_how": prompt_clock.ESTIMATE, "ttft_least_ms": str(ms - 10), "ttft_most_ms": str(ms + 1)}
        launches = [[run(ms) for ms in passes] for passes in ((100, 101, 102), (103, 111, 112), (105,))]
        number, _ = prompt_clock.middle([[float(r["ttft_ms"]) for r in launch] for launch in launches])
        self.assertEqual((number, prompt_clock.estimate_words(launches)), (105, "estimate, 95 to 106 ms"))
        launches = [[run(ms) for ms in passes] for passes in ((100, 100, 100), (110,), (120,))]
        self.assertEqual(prompt_clock.estimate_words(launches), "estimate, 100 to 111 ms")      # the number is 110; over all five passes the end would be 101

    def test_a_first_text_that_was_timed_alike_is_the_clock_of_every_runtime(self):
        """1,000 tokens. By their own clocks 366 and 250 tokens a second; the first text came after 5 s from the one and after 4 s from the other."""
        text = dict(task=SHORT, device="iPhone19,2", ttft_how="timed", ttft_clock=prompt_clock.FIRST_TEXT)
        one, two = (row("ios", arm, rate, ttft_ms=ms, **text) for arm, rate, ms in (("onnxruntime-genai-cpu", 366, "5000"), ("litert-lm-cpu", 255, "4000")))
        self.assertEqual([prompt_clock.up_to_first_token(r, board._first_steps) for r in (one, two)], [(200, prompt_clock.ONE_CLOCK), (250, prompt_clock.ONE_CLOCK)])
        # by another clock, or without a time: the runtime's own number, and an estimate for LiteRT-LM's
        for change in (dict(ttft_clock="prompt pass and first pick"), dict(ttft_ms="")):
            self.assertEqual(prompt_clock.up_to_first_token({**one, **change}, board._first_steps), (None, ""))
            speed, how = prompt_clock.up_to_first_token({**two, **change}, board._first_steps)
            self.assertEqual((254 < speed < 255, how), (True, prompt_clock.USUAL))
        # the number, its colour and its note
        pair = {arm: number("ios", arm, [rate] * 3, ttft_ms=ms, **text)[1] for arm, rate, ms in (("onnxruntime-genai-cpu", 366, "5000"), ("litert-lm-cpu", 255, "4000"))}
        self.assertEqual({arm: (a["prefill_printed"], a["first_step"]) for arm, a in pair.items()}, {"onnxruntime-genai-cpu": (200, prompt_clock.ONE_CLOCK), "litert-lm-cpu": (250, prompt_clock.ONE_CLOCK)})
        got = row_colours.row_marks("ios", SHORT, {arm: (arm, a) for arm, a in pair.items()}, "prefill_tps", 0)
        self.assertEqual(got.marks, {"litert-lm-cpu": "best"})
        self.assertNotIn(row_colours.UNTIMED, [few for some in got.notes.values() for few, _ in some])

    @patch.object(board.widths, "prompt_lines", return_value={})       # what a repeated token gains is another test's (test_same_state)
    def test_a_colour_is_read_from_the_usual_step(self, _):
        """The usual step gives a speed within 5 % of the rival. With one average step the gap is wider."""
        ours = number("mac", "litert-lm", [10550] * 3, tokens=3072, reply=128, device="Mac16,9")
        rival = number("mac", "llama.cpp", [9760] * 3, tokens=3072, device="Mac16,9")
        paint = lambda: row_colours.row_marks("mac", NATIVE, {x[0]: x for x in (ours, rival)}, "prefill_tps", 0)  # noqa: E731
        self.assertEqual((round(row_colours.painted("mac", NATIVE, ours, "prefill_tps")), ours[1]["first_step"]), (10209, prompt_clock.USUAL))
        self.assertEqual((paint().marks.get("llama.cpp"), paint().notes["litert-lm"][0][0]), ("best", row_colours.UNTIMED))
        ours[1].update(prefill_printed=3072 / (3072 / 10550 + 1 / 128), first_step=prompt_clock.ONE_STEP)
        self.assertEqual((paint().marks.get("llama.cpp"), paint().notes["litert-lm"][0][0]), (None, row_colours.ONE_STEP))
        # a runtime that is behind the least that LiteRT-LM may be keeps nothing either, and one that is ahead of the most it may be keeps its green
        rival = number("mac", "llama.cpp", [11500] * 3, tokens=3072, device="Mac16,9")
        self.assertEqual(paint().marks.get("llama.cpp"), "best")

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
        # nothing bounds the step: LiteRT-LM leads nobody, whatever the engine reports. It is behind a time that its prompt alone took longer than
        silent = number("mac", "litert-lm", [2000] * 3, ttft_ms="510", harness_stamp=app + prompt_clock.ONE_ENGINE)
        self.assertEqual(against(5000, ours=silent), (None, ["LiteRT-LM's first output token was not timed: its time is an estimate, 500 ms or more"]))
        self.assertEqual((against(450, ours=silent), against(499, ours=silent)[0]), ((1, []), None))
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
        # it bounds its own pass alone: a forced pass of the same arm, whose step nobody timed, stays open
        self.records = [npu(), npu(ttft_ms="260")]
        self.assertEqual((board.prompt_speed(npu(NATIVE)).least, board.prompt_speed(npu(NATIVE)).most), (0, 5000))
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
        # a first pass that might be 1.6 times as fast after a full one: by the engine's own clock, which no pass beats
        ours = number("android", "litert-lm-gpu", [1000] * 3, step=250, cold=True)
        with patch.object(board.widths, "state_line", lambda *x: {"width_percent": "60", "largest_percent": "40"}):
            best = board._ends("android", NATIVE, ours, "prefill_tps", number("android", "executorch-vulkan", [1700] * 3))[2][0]
        self.assertAlmostEqual(best, 1600)
        self.assertEqual(round(ours[1]["prefill_ordered"]), 800)

    def test_the_summary_keeps_the_bound_of_a_pass_on_one_engine(self):
        for how in ("native benchmark()", "forced benchmark on one engine"):
            record = {"runtime": "litert-lm", "device": {"systemName": "macOS"}, "conditions": {"instrument": f"litert-lm {how} via yardstick", "run": 2},
                      "metrics": {"promptTokenCount": 1024, "promptTokensPerSecond": 2000.0, "firstStepAtMostMS": 12.5}}
            self.assertEqual(build_summary.first_step_of("unused.json", record), (None, None, 12.5), how)


class FirstToken(unittest.TestCase):
    """The time to the first output token: a clock's, or an estimate that says so (prompt_clock.shown_first_token)."""

    def summary(self, *rows):
        """The rows as build_summary writes them and a reader gets them back."""
        return [build_summary.as_csv_row(r) for r in build_summary.with_first_tokens(list(rows))]

    def run_of(self, plat, runtime, engine_sum, cold=True, **extra):
        # 1,000 tokens in 500 ms, a mean reply step of 10 ms
        return row(plat, runtime, 2000, cold=cold, ttft_ms=str(engine_sum), **extra)

    def test_other_runs_do_not_bound_an_untimed_step(self):
        """The runs of the same file that timed their step give the number. Only the run's own clock gives it an upper end."""
        old = self.run_of("android", "litert-lm-gpu", 510, engine_version="v0.19.0", ttft_before_ms="6")
        measured = self.run_of("android", "litert-lm-gpu", 510, step=280)
        got, _ = self.summary(old, measured)
        self.assertEqual((got["ttft_ms"], got["ttft_least_ms"], got["ttft_most_ms"]), ("786.0", "506.0", ""))
        got, _ = self.summary(old, dict(measured, session_rejected="the phone was hot"))      # a run of a session that does not count gives no number to another
        self.assertEqual(got["ttft_ms"], self.summary(old)[0]["ttft_ms"])
        got, _ = self.summary(dict(old, first_step_max_ms="50"), measured)
        self.assertEqual((got["ttft_ms"], got["ttft_most_ms"]), ("556.0", "556.0"))

    def test_a_number_with_an_average_step_counts_by_its_sure_end(self):
        """The rival behind that end may still be the faster one, so there is no order and no colour. The rival ahead of it leads whatever the step took."""
        arm = "litert-lm-gpu"
        raw = self.run_of("android", arm, 510, ttft_before_ms="6")
        with patch.object(prompt_clock, "first_steps", return_value=[]), patch.object(
                board, "_first_steps", return_value=prompt_clock.FirstSteps([], board.pass_state, board.logical_model)):
            one = arm, board.arm_row(self.summary(raw))
        slower, faster = (("llama.cpp-gpu", board.arm_row(self.summary(*(self.run_of("android", "llama.cpp-gpu", ms, launch_pass=str(n)) for n in range(1, 4)))))
                          for ms in (900, 200))
        for one_rival, speed in ((slower, 1000), (faster, 5000)):
            one_rival[1].update(prefill=speed, prefill_ordered=speed)
        for metric, value, words in (
                ("ttft_ms", 506, "With an average one it would be 516 ms. That is calculated, not measured."),
                ("prefill_tps", 2000, "With an average one it would be 1,961 tok/s. That is calculated, not measured.")):
            with self.subTest(metric=metric):
                self.assertAlmostEqual(board.painted("android", NATIVE, one, metric), value)
                self.assertAlmostEqual(board.ordered_number("android", NATIVE, one, metric), value)
                self.assertIsNone(board.order("android", NATIVE, one, slower, metric))
                marks = board.row_marks("android", NATIVE, {"LiteRT-LM": one, "llama.cpp": slower}, metric)
                self.assertEqual(marks.marks, {})
                self.assertIn("LiteRT-LM, time to the first word: no green, because nobody timed LiteRT-LM's first word, so it may be slower than shown. Time the first word."
                              .replace("time to the first word:", f"{row_colours.colour_evidence._METRIC_WORDS[metric]}:"), [few for few, _ in marks.notes["LiteRT-LM"]])
                marks = board.row_marks("android", NATIVE, {"LiteRT-LM": one, "llama.cpp": faster}, metric)
                self.assertEqual(marks.marks, {"llama.cpp": "best"})
                (few, whole), = [note for note in marks.notes["LiteRT-LM"] if note[0] == row_colours.ONE_STEP]
                self.assertIn(words, whole)
                self.assertLessEqual(len(whole.split()), 25)

    def test_windows_package_chat_clocks(self):
        for fields, label in (({"conditions": {"firstTokenClock": "call to first text"}}, "call to first text"),
                              ({"metrics": {"firstTextLatencyMS": 600}}, "call to first token"), ({}, None)):
            d = dict(runtime="litert-lm-cpu", task="short-chat", **fields)
            clock = build_summary.first_token_clock(d, "windows")
            self.assertEqual(clock, label)
            got, = self.summary(self.run_of("windows", d["runtime"], 550, task=d["task"], ttft_clock=clock))
            self.assertEqual(got["ttft_how"], "timed" if label else "estimate")

    def test_the_step_of_the_pass_takes_the_place_of_the_mean_one(self):
        got, = self.summary(self.run_of("android", "litert-lm-gpu", 510, step=280))
        self.assertEqual([got[k] for k in ("ttft_ms", "ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms")], ["780.0", "timed", "", "", "510"])
        # the step after a warm-up says nothing about a first pass
        got, = self.summary(self.run_of("android", "litert-lm-gpu", 510, first_step_warm_ms="12"))
        self.assertEqual((got["ttft_ms"], got["ttft_how"]), ("510", "estimate"))

    def test_a_number_nobody_timed_is_an_estimate_with_its_ends(self):
        old = self.run_of("android", "litert-lm-gpu", 510, engine_version="v0.19.0")
        got, _ = self.summary(old, self.run_of("android", "litert-lm-gpu", 510, step=280, engine_version="v0.21.0"))
        self.assertEqual([got[k] for k in ("ttft_ms", "ttft_how", "ttft_least_ms", "ttft_most_ms")], ["780.0", "estimate", "500.0", ""])
        a = board.arm_row([got])
        self.assertEqual((a["ttft"], a["ttft_estimate"]), (780, "estimate, 500 ms or more"))
        # no first step on record for the device and model: how late it may be is not known
        got, = self.summary(old)
        self.assertEqual((got["ttft_least_ms"], got["ttft_most_ms"]), ("500.0", ""))
        self.assertEqual(board.arm_row([got])["ttft_estimate"], "estimate, 500 ms or more")
        # one of three runs without an upper end
        self.assertEqual(prompt_clock.estimate_words([[dict(got, ttft_most_ms="780")]] * 2 + [[got]]), "estimate, 500 ms or more")
        # one engine for all passes, on the Mac: the pass has a bound of its own
        got, = self.summary(self.run_of("mac", "litert-lm", 510, cold=False, most=45, harness_stamp="yardstick" + prompt_clock.ONE_ENGINE))
        self.assertEqual([got[k] for k in ("ttft_ms", "ttft_how", "ttft_least_ms", "ttft_most_ms")], ["545.0", "estimate", "500.0", "545.0"])
        # and that bound is shorter than a mean step where the prompt's last step already gives the first token
        got, = self.summary(self.run_of("mac", "litert-lm", 510, cold=False, most=2, harness_stamp="yardstick" + prompt_clock.ONE_ENGINE))
        self.assertEqual([got[k] for k in ("ttft_ms", "ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms")],
                         ["502.0", "estimate", "500.0", "502.0", "510"])

    def test_every_engine_counts_from_the_question(self):
        keys = ("ttft_ms", "ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms")
        gemma = {"model_id": "org/gemma-4-E2B-it-ET1.5.1"}
        for runtime, first, extra, want in (
                ("onnxruntime-genai-cpu", 86.2, {"ttft_before_ms": "236.6"}, ["322.8", "timed", "", "", "86.2"]),
                ("executorch-xnnpack", 86.2, {"ttft_before_ms": "4.0", **gemma}, ["90.2", "timed", "", "", "86.2"]),
                ("executorch-xnnpack", 86.2, {"ttft_before_ms": "0.0", **gemma}, ["86.2", "timed", "", "", "86.2"]),
                ("litert-lm-gpu", 510, {"ttft_before_ms": "6.0", "step": 280}, ["786.0", "timed", "", "", "510"]),
                # the clock started late, and nothing says by how much
                ("onnxruntime-genai-cpu", 86.2, {}, ["86.2", "estimate", "86.2", "", "86.2"]),
                ("executorch-xnnpack", 86.2, gemma, ["86.2", "estimate", "86.2", "", "86.2"]),
                # its clock starts at the question
                ("executorch-xnnpack", 86.2, {}, ["86.2", "timed", "", "", ""])):
            got, = self.summary(self.run_of("android", runtime, first, task=SHORT, **extra))
            self.assertEqual([got[k] for k in keys], want, (runtime, extra))
            self.assertEqual(prompt_clock.engine_sum(got), first if want[4] else None)
            # two versions of one engine are compared by its own number; a summary from before holds that in ttft_ms
            self.assertEqual(prompt_clock.by_the_engine(got)["ttft_ms"], str(first))
            before = {k: v for k, v in got.items() if k not in keys[1:] + ("ttft_before_ms",)}
            self.assertEqual(prompt_clock.engine_sum(dict(before, ttft_ms=str(first))), first if want[4] else None, (runtime, extra))
        # LiteRT-LM's estimate and both its ends hold the opening of the conversation too
        old = self.run_of("android", "litert-lm-gpu", 510, engine_version="v0.19.0", ttft_before_ms="6.0")
        got, _ = self.summary(old, self.run_of("android", "litert-lm-gpu", 510, step=280))
        self.assertEqual([got[k] for k in keys[:4]], ["786.0", "estimate", "506.0", ""])

    def test_how_far_runs_lie_apart_is_counted_without_the_usual_step(self):
        """Two runs of 500 and 550 ms, each with one usual step of 242 ms: 10 % apart as LiteRT-LM reports them, 7 % as the tables show them."""
        line = dict(device="", processor="GPU", task="", unit="ms", whole="242", in_reply="200", **{"pass": "first"})
        rows = [self.run_of("android", "litert-lm-gpu", ms, engine_version="v0.19.0", prefill_tps=str(1e6 / ms)) for ms in (500, 550)]
        with patch.object(prompt_clock, "first_steps", lambda: [line]):
            got = self.summary(*rows)
        timed = dict(got[0], ttft_how=prompt_clock.TIMED, ttft_engine_ms="1")
        self.assertEqual([float(r["ttft_ms"]) for r in got], [742, 792])
        limits = [dict(got[0], first_step_max_ms="5", ttft_most_ms=most) for most in ("495", "505")]
        self.assertEqual([float(r["ttft_ms"]) for r in prompt_clock.as_reported([*got, timed, *limits])], [500, 550, 742, 495, 500])

    def test_both_numbers_of_a_row_take_one_first_step(self):
        """1,000 tokens in 500 ms and 10 ms a step: a prompt speed and a time to the first token that nobody timed end at the same token."""
        gpu, line = "litert-lm-gpu", dict(device="", processor="GPU", task="", unit="ms", whole="242", in_reply="200", **{"pass": "first"})
        old = dict(engine_version="v0.19.0")
        for plat, others, more, lines, whole, inside, how in (
                ("android", [], old, [line], 242, 200, prompt_clock.USUAL),
                ("android", [], old, [dict(line, unit="steps", whole="3", in_reply="2")], 30, 20, prompt_clock.USUAL),
                ("android", [], old, [], 10, 10, prompt_clock.ONE_STEP),
                ("android", [dict(step=280)], old, [line], 280, 280, prompt_clock.SAME_FILE),
                ("android", [dict(step=280, first_step_in_reply_ms="230")], old, [line], 280, 230, prompt_clock.SAME_FILE),
                ("android", [dict(step=280, first_step_in_reply_ms="230", **old)], old, [line], 280, 230, prompt_clock.ALIKE),
                ("mac", [], dict(most=45, harness_stamp="yardstick" + prompt_clock.ONE_ENGINE), [], 45, 45, prompt_clock.AT_MOST)):
            arm = gpu if plat == "android" else "litert-lm"
            rows = [self.run_of(plat, arm, 510, **more), *(self.run_of(plat, arm, 510, **x) for x in others)]
            with patch.object(prompt_clock, "first_steps", lambda: lines):
                got = self.summary(*rows)[0]
                steps = prompt_clock.FirstSteps(rows, board.pass_state, board.logical_model)
                speed, known = prompt_clock.up_to_first_token(rows[0], lambda: steps)
            self.assertEqual((float(got["ttft_ms"]) - 500, round(1e6 / speed - 500, 2), known), (whole, inside, how), (others, more, lines))

    def test_the_row_says_what_of_the_time_an_app_can_do_earlier(self):
        def number_of(runtime, **extra):
            return board.arm_row(self.summary(*(self.run_of("android", runtime, 86.2, task=SHORT, minute=i, **extra) for i in range(3))))
        ours, theirs = number_of("onnxruntime-genai-cpu", ttft_before_ms="236.6"), number_of("executorch-xnnpack")
        words = ("first answer in a new process; an app can make ONNX Runtime's generator before the question arrives, then it is 86 ms; without the "
                 "time to cut the question into tokens")
        self.assertEqual((round(ours["ttft"], 1), ours["ttft_about"], ours["ttft_estimate"], theirs["ttft_about"]), (322.8, words, "", "first answer in a new process"))
        # a number whose start is not on record leads nobody, and the reason names no other engine
        later = board.arm_row(self.summary(*(self.run_of("android", "executorch-xnnpack", 150, task=SHORT, minute=i) for i in range(3))))
        reasons = lambda a: board.not_ranked("android", SHORT, ("onnxruntime-genai-cpu", a), ("executorch-xnnpack", later), "ttft_ms")
        open_start = number_of("onnxruntime-genai-cpu")
        self.assertEqual((open_start["ttft_estimate"], open_start["ttft_words"]), ("estimate, 86 ms or more", [prompt_clock.NO_START + ": its time is an estimate, 86 ms or more"]))
        self.assertEqual([len([w for w in reasons(a) if prompt_clock.NO_START in w]) for a in (ours, open_start)], [0, 1])

    def test_the_middle_pass_keeps_the_middle_of_what_lies_before(self):
        rows = self.summary(*(self.run_of("android", "onnxruntime-genai-cpu", first, task=SHORT, ttft_before_ms=made) for first, made in ((80, "240"), (90, "200"), (86, "230"))))
        middle = bench_common._middle_row(rows, None)
        self.assertEqual([float(middle[k]) for k in ("ttft_ms", "ttft_engine_ms", "ttft_before_ms")], [316, 86, 230])

    def test_a_clock_stays_as_it_is(self):
        for plat, runtime, task in (("mac", "litert-lm", LONG), ("ios", "litert-lm", SHORT), ("mac", "mlx-swift", LONG), ("mac", "mlx-swift", NATIVE),
                                    ("android", "executorch-xnnpack", LONG), ("android", "litert-lm-gpu", "endurance-chat-30m")):
            got, = self.summary(self.run_of(plat, runtime, 560, task=task, most=60 if runtime == "litert-lm" else ""))
            self.assertEqual([got[k] for k in ("ttft_ms", "ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms")], ["560", "timed", "", "", ""], (plat, runtime, task))
            self.assertEqual(board.arm_row([got])["ttft_estimate"], "")
        # no number on record: none is made
        got, = self.summary(self.run_of("android", "litert-lm-gpu", "", step=280))
        self.assertEqual((got["ttft_ms"], got["ttft_how"]), ("", ""))

    def test_a_row_says_what_its_first_token_is(self):
        def number_of(runtime, **extra):
            return board.arm_row(self.summary(*[self.run_of("android", runtime, 510, task=LONG, minute=i, **extra) for i in range(3)]))
        first, copy = "first answer in a new process", "up to 80 ms of it copy the model's state for a later message"
        ours = number_of("litert-lm-cpu", step=280, first_step_in_reply_ms="275")
        self.assertEqual((ours["ttft_about"], ours["ttft_estimate"], board.ttft_note(ours)), (first, "", f" ({first})"))
        for model in ("LFM3-1.7B-LiteRT", "Qwen3.5-0.8B-LiteRT"):
            got = number_of("litert-lm-gpu", step=280, first_step_in_reply_ms="200", model_id="litert-community/" + model)
            self.assertEqual((got["ttft"], got["ttft_about"]), (780, f"{first}; {copy}"))      # it stays in the time
        # the words hold for every runtime, and a number after a warm-up has none
        self.assertEqual(number_of("executorch-xnnpack")["ttft_about"], first)
        warmed = number_of("executorch-xnnpack", pass_state=board.FULL_PASS)
        self.assertEqual(warmed["ttft_about"], "")
        self.assertIsNone(board.order("android", LONG, ("litert-lm-cpu", ours), ("executorch-xnnpack", warmed), "ttft_ms"))
        self.assertTrue([w for w in board.not_ranked("android", LONG, ("litert-lm-cpu", ours), ("executorch-xnnpack", warmed), "ttft_ms") if "first pass / after a full pass" in w])

    def test_two_versions_are_compared_by_the_engines_own_sum(self):
        old, new = self.summary(self.run_of("android", "litert-lm-gpu", 510, engine_version="v0.20.2"), self.run_of("android", "litert-lm-gpu", 505, step=280))
        self.assertEqual([prompt_clock.by_the_engine(r)["ttft_ms"] for r in (old, new)], ["510", "505"])
        # a summary from before the columns holds the engine's sum in ttft_ms, for LiteRT-LM alone
        bare = self.run_of("android", "litert-lm-gpu", 510)
        self.assertEqual([prompt_clock.engine_sum(r) for r in (old, new, {k: v for k, v in bare.items() if k != "ttft_how"}, dict(bare, ttft_how=""))],
                         [510, 505, 510, 510])
        self.assertIsNone(prompt_clock.engine_sum({k: v for k, v in self.run_of("mac", "mlx-swift", 560).items() if k != "ttft_how"}))
        clocked = self.run_of("mac", "mlx-swift", 560)
        self.assertEqual(prompt_clock.by_the_engine(clocked), clocked)

    def test_a_row_that_has_the_columns_is_not_read_twice(self):
        once = self.summary(self.run_of("android", "litert-lm-gpu", 510, step=280))
        self.assertEqual(self.summary(*once), once)


class ReplySpeed(unittest.TestCase):
    """The steps after the first output token over the time of those steps, for every runtime (prompt_clock.reply_speed)."""

    def columns(self, *rows):
        got = [build_summary.as_csv_row(r) for r in build_summary.with_first_tokens(list(rows))][0]
        return [round(float(got[k]), 2) if got[k] else got[k] for k in ("reply_least_tps", "reply_tps", "reply_most_tps")]

    def test_the_first_step_is_taken_out_of_the_reply(self):
        # 101 tokens in 2 s, the first of them after 500 ms: 100 steps in 1.5 s
        ours = dict(reply=50.5, gen_tokens="101", cold=True)
        self.assertEqual(self.columns(row("android", "litert-lm-gpu", 2000, step=500, first_step_in_reply_ms="500", **ours)), ["", 66.67, ""])
        # 400 ms of the step are sure to lie in the clock, the rest may not
        self.assertEqual(self.columns(row("android", "litert-lm-gpu", 2000, step=500, first_step_in_reply_ms="400", **ours)), [62.5, 62.5, 66.67])
        # 5 ms are no step where the others take 20: the work after the reply hides it
        self.assertEqual(self.columns(row("android", "litert-lm-gpu", 2000, step=500, first_step_in_reply_ms="5", **ours)), [50.5, 50.5, 66.67])
        # the Mac: our program's clock from the first text to the last, and its two ends where a token inside it gave no text
        self.assertEqual(self.columns(row("mac", "litert-lm", 2000, reply_tps="51.2", **ours)), ["", 51.2, ""])
        self.assertEqual(self.columns(row("mac", "litert-lm", 2000, reply_tps="51.2", reply_least_tps="51", reply_most_tps="52", **ours)), [51, 51.2, 52])
        # nothing is sure: the engine's rate, and how far it may rise
        self.assertEqual(self.columns(row("android", "litert-lm-gpu", 2000, step=500, first_step_in_reply_ms="0", **ours)), [50.5, 50.5, 66.67])
        # nobody timed the step
        old = row("android", "litert-lm-gpu", 2000, engine_version="v0.19.0", **ours)
        self.assertEqual(self.columns(old), [50, 50.5, ""])
        self.assertEqual(self.columns(old, row("android", "litert-lm-gpu", 2000, step=500, **ours)), [50, 50.5, 66.67])

    def test_other_runtimes_keep_their_steps(self):
        self.assertEqual(self.columns(row("android", "llama.cpp", 2000, reply=50, gen_tokens="101")), ["", 50, ""])
        self.assertEqual(self.columns(row("mac", "mlx-swift", 2000, reply=50, gen_tokens="101", reply_tps="49.5")), ["", 49.5, ""])

    def test_the_prompt_speed_takes_the_step_alone(self):
        # 1,000 tokens in 500 ms and a step of 100 ms; 800 ms between the two clocks go to the first token, not to the prompt speed
        r = row("android", "litert-lm-gpu", 2000, step=900, first_step_in_reply_ms="100", cold=True, ttft_ms="510")
        self.assertAlmostEqual(prompt_clock.speed(r, None).value, 1000 / 0.6, 1)
        self.assertEqual(prompt_clock.shown_first_token(r, None).value, 1400)

    def test_a_step_the_log_cannot_part_is_an_average_one_and_an_estimate(self):
        # 1,000 tokens in 500 ms, an average reply step of 10 ms, a first step of 127 ms of which the log leaves 4 (or nothing) in the reply's clock
        def run(left, **extra):
            return row("android", "litert-lm-gpu", 2000, step=127, first_step_in_reply_ms=left, ttft_ms="510", **extra)
        for left, most in (("4", 1000 / 0.504), ("0", 2000), ("0.0", 2000)):
            got = prompt_clock.speed(run(left), None)
            self.assertEqual([round(v, 3) for v in got[:3]], [round(v, 3) for v in (1000 / 0.627, 1000 / 0.51, most)], left)
        a = number("android", "litert-lm-gpu", [2000] * 3, step=127, first_step_in_reply_ms="0")[1]
        self.assertEqual((round(a["prefill_ordered"]), a["prompt_words"]), (1961, [
            "LiteRT-LM's log does not say how long its first reply step alone took: its prompt speed is an estimate, between 1,594.9 and 2,000.0 tok/s"]))
        # one such launch beside two others: the middle one is the same wherever its step lies, and it was timed
        rows = [row("android", "litert-lm-gpu", 2000, step=127, minute=i, first_step_in_reply_ms=left, ttft_ms="510") for i, left in enumerate(("0", "20", "20"))]
        self.assertEqual((round(board.arm_row(rows)["prefill_ordered"], 1), board.arm_row(rows).get("prompt_words") or []), (1923.1, []))
        # half a step is one, and a log that says nothing of the part gives the whole
        self.assertEqual([prompt_clock.speed(run(left), None)[:3] for left in ("5", "")], [(1000 / 0.505,) * 3, (1000 / 0.627,) * 3])
        # the time to the first token was timed all the same
        self.assertEqual(prompt_clock.shown_first_token(run("0"), None), (627, 627, 627))
        # it is no measured step for a run without one
        steps = prompt_clock.FirstSteps([run("0", minute=1), run("8", minute=2)], board.pass_state, board.logical_model)
        self.assertAlmostEqual(prompt_clock.speed(row("android", "litert-lm-gpu", 2000), lambda: steps).value, 1000 / 0.508)

    def test_a_reply_that_ended_by_its_stop_token_is_right_already(self):
        d = {"runtime": "llama.cpp", "task": LONG, "device": {"systemName": "macOS"}, "conditions": {},
             "metrics": {"decodeTokensPerSecond": 50, "generatedTokenCount": 84, "decodeTokensPerSecondWallClock": 50, "stopReason": "stop"}}
        self.assertFalse(build_summary.reply_counts_first_token(d))
        self.assertFalse(build_summary.reply_counts_first_token(dict(d, runtime="mlx-swift")))
        full = dict(d, runtime="mlx-swift", metrics=dict(d["metrics"], stopReason="length"))
        self.assertTrue(build_summary.reply_counts_first_token(full))
        self.assertFalse(build_summary.reply_counts_first_token(dict(full, provenance={"harness": "next/run.py"})))      # counted in steps already
        self.assertTrue(build_summary.reply_counts_first_token(dict(d, runtime="core-ai")))       # it hands the stop token out and counts it
        self.assertFalse(build_summary.reply_counts_first_token(dict(d, runtime="mlx-lm", provenance={"harness": "next/run.py"})))      # counted in steps already
        for runtime in ("mlx-lm", "mlx-vlm-drafter-off", "mlx-vlm-drafter-on"):                    # they count the stop token
            self.assertTrue(build_summary.reply_counts_first_token(dict(d, runtime=runtime)), runtime)
        d["metrics"]["stopReason"] = "length"
        self.assertTrue(build_summary.reply_counts_first_token(d))

    def test_our_own_clock_reads_litert_lms_reply(self):
        def ours(tokens, texts, rate, wall, stop="length", version="v0.21.0", given=None, **more):
            return build_summary.reply_by_our_clock({"runtime": "litert-lm", "task": LONG, "device": {"systemName": "macOS"}, "conditions": {}, "engineVersion": version, "metrics": {
                "decodeTokensPerSecond": rate, "generatedTokenCount": tokens, "decodeTokensPerSecondWallClock": wall, "streamedChunkCount": texts, "stopReason": stop}, **more}, given)

        def reply(tokens, late, stop="length", before=0, inside=0, step=.01, first=.01, version="v0.21.0"):
            """What a record of a reply holds whose steps take the same time but for the first one. late: every text comes a step late, and the last one with the one before it.
            before, inside: tokens without a text, before the first text and between two."""
            ends = [first + step * n for n in range(tokens)]                    # when each step ended
            texts = [n for n in range(tokens - (stop == "stop")) if n >= before and not before < n <= before + inside]
            came = [ends[min(n + late, tokens - 1)] for n in texts]
            return ours(tokens, len(texts), tokens / ends[-1], (len(texts) - 1) / (came[-1] - came[0]), stop, version)
        for case in (dict(late=1), dict(late=1, first=.02), dict(late=1, before=2), dict(late=1, first=.55), dict(late=1, stop="stop"), dict(late=1, stop="stop", before=2),
                     dict(late=0, version="v0.16.0"), dict(late=0, version="v0.16.0", first=.55), dict(late=0, version="v0.16.0", stop="stop"), dict(late=0, version="")):
            for tokens in (128, 256):
                self.assertEqual([round(v, 6) for v in reply(tokens, **case)], [100] * 3, (tokens, case))
        for case in (dict(late=1, inside=3), dict(late=1, inside=3, stop="stop"), dict(late=0, inside=3, version="v0.16.0")):       # a token without a text between two texts
            least, value, most = reply(128, **case)
            self.assertEqual((round(least, 3) < 98, least < value <= most, round(most, 6)), (True, True, 100), case)
        # a record of each kind: the Mac's GPU at the limit, with and without a think tag; our program ended the reply; a stop token; v0.16.0 with a first step of 0.55 s
        for record, want in (((128, 128, 154.25, 155.9), 155.9 * 126 / 127), ((256, 254, 223.49, 224.46), 224.46 * 252 / 253), ((256, 256, 200 * 256 / 255, 200), 200),
                             ((64, 61, 60.4, 60, "stop"), 60), ((128, 128, 124.23, 264.14, "length", "v0.16.0"), 264.14)):
            self.assertEqual([round(v, 6) for v in ours(*record)], [round(want, 6)] * 3, record)
        self.assertEqual(ours(128, 128, 154.25, 155.9, given="v0.16.0"), ours(128, 128, 154.25, 155.9, version="v0.16.0"))       # the record names a release that did not run
        self.assertIsNone(ours(128, 128, 154.25, 155.9, runtime="llama.cpp"))
        self.assertEqual([build_summary.holds_a_text_back(v) for v in ("v0.15.0", "v0.16.0", "v0.17.0", "v0.21.0", "0.22.0.dev20261223", "main-3f2a", "", None)], [False, False, True, True, True, True, False, False])

    def test_who_counts_the_first_token(self):
        def record(system, runtime, task=LONG, wall=50.0, rate=50.5, pieces=101, **conditions):
            return {"runtime": runtime, "task": task, "device": {"systemName": system}, "conditions": conditions,
                    "metrics": {"decodeTokensPerSecond": rate, "generatedTokenCount": 101, "decodeTokensPerSecondWallClock": wall, "streamedChunkCount": pieces}}
        for want, case in ((True, record("macOS", "mlx-swift")), (True, record("iOS", "llama.cpp")), (True, record("macOS", "core-ai-ane")),
                           (True, record("macOS", "mlx-swift", NATIVE, wall=None)), (False, record("macOS", "llama.cpp", NATIVE, wall=None)),
                           (False, record("macOS", "core-ai", NATIVE, wall=None)), (False, record("iOS", "onnxruntime-genai-cpu")),
                           (False, record("iOS", "executorch-xnnpack")),
                           (True, record("iOS", "litert-lm")),                                          # timed by the program: 101 texts in 100 gaps
                           (False, record("macOS", "litert-lm", rate=50.1)), (False, record("macOS", "litert-lm", pieces=99)),     # the engine's own turn
                           (True, record("Android", "executorch-xnnpack", wall=None, executorchRunner="gemma4_e2e_runner")),
                           (False, record("Android", "executorch-xnnpack", wall=None, executorchRunner="llama_main")),
                           (False, record("Android", "llama.cpp", wall=None)), (False, record("Android", "litert-lm-gpu", wall=None))):
            self.assertEqual(build_summary.reply_counts_first_token(case), want, (case["runtime"], case["task"], case["device"]))


if __name__ == "__main__":
    unittest.main()

"""Small records with different clocks for the first step of a reply."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.read import read
from next.tests.clock_inputs import setUpModule
from next.tests.test_new import estimate, one, record as current, timed
from next.tests.test_read import OUT, record

NATIVE = "native-benchmark-100x40"


def old(runtime, system="macOS", task="short-chat", conditions=None, **metrics):
    d = record(schemaVersion=1, runtime=runtime, task=task, conditions=conditions or {},
               device=dict(systemName=system, modelIdentifier="test"))
    d["metrics"].update(promptTokenCount=100, generatedTokenCount=40, promptTokensPerSecond=1000,
                        decodeTokensPerSecond=20, firstTokenLatencyMS=150, coldRun=True)
    d["metrics"].update(metrics)
    return d


def launches(d, log=None):
    with tempfile.TemporaryDirectory(dir=OUT.parent) as tmp:
        folder = Path(tmp, "results/raw/set/app-path-test")
        folder.mkdir(parents=True)
        if log:
            (folder / "test.log").write_text(log)
            d["provenance"] = dict(rawLog="test.log")
        (folder / "test.json").write_text(json.dumps(d))
        launches, _ = read(tmp, {})
        return launches


def passes(d, log=None):
    return launches(d, log)[0]["passes"]


def made(ms):
    return dict(timed(ms), made=True)


def total(d):
    return passes(d)[0]["values"].get("total_ms")


class EngineTime(unittest.TestCase):
    def test_app_return_and_sum_with_the_same_time(self):
        d = old("mlx-swift", totalGenerationTimeSeconds=2.15)
        self.assertEqual(total(d), timed(2150))
        del d["metrics"]["totalGenerationTimeSeconds"]
        self.assertEqual(total(d), made(2150))

    def test_stated_time_and_estimated_sum(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=3, prompt_tokens=100,
                 values=dict(prefill_tps=estimate(1000, 500, 2000), decode_tps=timed(20),
                             total_ms=estimate(200, 150, 300)))
        self.assertEqual(one(current(passes=[p]))["passes"][0]["values"]["total_ms"], estimate(200, 150, 300))
        del p["values"]["total_ms"]
        got = one(current(passes=[p]))["passes"][0]["values"]
        self.assertEqual(got["total_ms"], dict(estimate(200, 150, 300), made=True))
        self.assertNotIn("made", got["prefill_tps"])

    def test_first_step_in_decode(self):
        for version in ("v0.16.0", "v0.21.0"):
            d = old("litert-lm-gpu", "Windows", NATIVE, firstStepMS=400)
            d["engineVersion"] = version
            # Without an overlap reading, the gap can be any part of the 400 ms.
            self.assertEqual(total(d), dict(estimate(2300, 2100, 2500), made=True))
            del d["metrics"]["firstStepMS"]
            self.assertEqual(total(d), made(2100))

    def test_missing_first_and_one_step(self):
        d = old("litert-lm", generatedTokenCount=1, firstTokenLatencyMS=None)
        self.assertEqual(total(d), made(150))

    def test_late_text_and_stop(self):
        d = old("litert-lm", streamedChunkCount=37, firstTokenLatencyMS=250,
                promptTokensPerSecondWallClock=400, decodeTokensPerSecondWallClock=20,
                totalGenerationTimeSeconds=2.3, stopReason="stop")
        self.assertEqual(total(d), timed(2300))
        d["metrics"]["streamedChunkCount"] = 39
        self.assertEqual(total(d), timed(2300))

    def test_separate_native_passes(self):
        times = [dict(promptTokensPerSecond=1000, decodeTokensPerSecond=r, firstTokenLatencyMS=350,
                      firstStepAtMostMS=250, **{"pass": i}) for i, r in enumerate([20, 40], 1)]
        ps = passes(old("litert-lm-cpu", "Windows", NATIVE, dict(launchPasses=times), wallSeconds=.1))
        self.assertEqual([p["values"]["total_ms"] for p in ps], [made(2100), made(1100)])

    def test_warmup_and_logged_durations(self):
        def turn(start, ms):
            return (f"I0000 00:00:{start}.000000  7 file.cc:1] Creating conversation\n"
                    f"I0000 00:00:{start}.003000  7 file.cc:2] Running single-turn conversation\n"
                    f"I0000 00:00:{start+4}.000000  7 file.cc:3] BenchmarkInfo:\n"
                    "  Prefill Turn 1: Processed 100 tokens in 100ms duration.\n"
                    "  Prefill Speed: 1000.00 tokens/sec\n"
                    f"  Decode Turn 1: Processed 40 tokens in {ms}ms duration.\n"
                    f"  Decode Speed: {16 if ms == 2500 else 20}.00 tokens/sec\n")
        warm = dict(promptTokenCount=100, generatedTokenCount=40, promptTokensPerSecond=1000,
                    decodeTokensPerSecond=16)
        d = old("litert-lm-cpu", "Android", NATIVE, dict(warmupIteration=warm, nativeBenchmark=dict(measuredIteration=2)))
        ps = passes(d, turn(1000000, 2500) + turn(1000010, 2000.12))
        self.assertEqual([p["values"].get("total_ms") for p in ps], [made(2603), made(2103.12)])
        ps = passes(d, turn(1000000, "bad") + turn(1000010, 2000.12))
        self.assertEqual([p["values"].get("total_ms") for p in ps], [made(2600), made(2103.12)])

    def test_package_call_and_next_prompt(self):
        d = old("litert-lm-cpu", "Linux", NATIVE, dict(run=1), firstStepAtMostMS=200)
        run = dict(last_prefill_token_count=100, last_prefill_tokens_per_second=1000,
                   last_decode_tokens_per_second=20, init_to_first_token_time_in_second=1.3)
        second = dict(run, init_to_first_token_time_in_second=3.19)
        self.assertEqual(total(d), made(2100))
        for first, ms in ((dict(run, seconds=2.05), timed(2050)), (run, None)):
            log = "".join("LITERTLM_RUN " + json.dumps(r) + "\n" for r in (first, second))
            self.assertEqual(passes(d, log)[0]["values"].get("total_ms"), ms)

    def test_executorch_runners(self):
        for runner, ms in (("llama_main", 2100), ("gemma4_e2e_runner", 2100), ("et_native_bench", 2050)):
            task = NATIVE if runner == "et_native_bench" else "short-chat"
            d = old("executorch-xnnpack", "macOS", task, dict(executorchRunner=runner), firstTokenLatencyMS=100)
            self.assertEqual(total(d), made(ms))

    def test_ios_steps_and_python_tokens(self):
        for rt in ("executorch-xnnpack", "onnxruntime-genai-cpu"):
            d = old(rt, "iOS", streamedChunkCount=41, decodeTokensPerSecondWallClock=22)
            self.assertEqual(total(d), made(2150))
        d = old("onnxruntime-genai-cpu", decodeSeconds=1.95)
        self.assertEqual(total(d), made(2100))

    def test_late_start(self):
        d = old("onnxruntime-genai-cpu", "Android", conditions=dict(engineReport=dict(generator_ms=1.23456)))
        self.assertEqual(total(d), made(2101.23456))
        del d["conditions"]["engineReport"]
        self.assertEqual(total(d), dict(estimate(2100, 2100, None), made=True))

    def test_llama_clocks(self):
        d = old("llama.cpp", harnessStamp="2026-07-30-protocol-r4",
                streamedChunkCount=40, decodeTokensPerSecondWallClock=24,
                firstTokenLatencyMS=500, promptTokensPerSecondWallClock=200)
        d["engineVersion"] = "b12359"
        self.assertEqual(total(d), made(2125))
        d["engineVersion"] = "b13368"
        self.assertEqual(total(d), made(2500))
        d["metrics"]["stopReason"] = "stop"
        self.assertEqual(total(d), made(2450))

    def test_cli_and_separate_bench_trials(self):
        d = old("llama.cpp", "Android", firstTokenLatencyMS=None)
        for build, ms in (("b8999", 2100), ("b11721", 2050)):
            d["engineVersion"] = build
            self.assertEqual(total(d), made(ms))
        d["task"] = NATIVE
        self.assertIsNone(total(d))

    def test_decode_duration_and_return(self):
        d = old("onnxruntime-genai-cpu", decodeSeconds=1.950139, totalGenerationTimeSeconds=2.2)
        self.assertEqual(total(d), timed(2200))
        d["metrics"]["totalGenerationTimeSeconds"] = 2.1
        self.assertEqual(total(d), timed(2100))

    def test_litert_interval_uses_only_the_two_rates(self):
        d = old("litert-lm", "Windows", NATIVE, firstTokenLatencyMS=estimate(300, 100, 500),
                decodeTokensPerSecond=estimate(20, 10, 25))
        del d["schemaVersion"]
        self.assertEqual(total(d), dict(estimate(2100, 1700, 4100), made=True))

    def test_loop_and_call_bounds(self):
        for rt in ("core-ai", "mlx-swift", "llama.cpp"):
            d = old(rt, harnessStamp="2026-07-30-protocol-r4",
                    streamedChunkCount=40, decodeTokensPerSecondWallClock=20,
                    promptTokensPerSecondWallClock=500, totalGenerationTimeSeconds=2.16,
                    firstTokenLatencyMS=190)
            self.assertEqual(total(d), timed(2160))
            d["metrics"].update(firstTokenLatencyMS=120)
            self.assertEqual(total(d), timed(2160))

    def test_native_rates_and_pause(self):
        for rt, ms in (("core-ai", 2050), ("llama.cpp", 3000), ("mlx-swift", 3000), ("mlx-lm", 3000)):
            d = old(rt, task=NATIVE, firstTokenLatencyMS=100, wallSeconds=3)
            self.assertEqual(total(d), made(ms) if rt == "core-ai" else timed(ms))
        self.assertIsNone(total(old("core-ai", task=NATIVE, wallSeconds=2.09)))
        d = old("core-ai", task=NATIVE, wallSeconds=2.09, wallSecondsBeforeRequest=.06)
        self.assertEqual(total(d), timed(2030))

    def test_swift_stop(self):
        d = old("mlx-swift", stopReason="stop", generatedTokenCount=41)
        self.assertEqual(total(d), made(2150))
        d["metrics"]["stopReason"] = "length"
        self.assertEqual(total(d), made(2200))

    def test_exported_rates(self):
        p = dict(n=1, role="first", counts=True, prompt_tokens=100, reply_tokens=40,
                 outside=dict(first_text_ms=161, last_text_ms=2090, end_ms=2099, texts=40))
        d = old("litert-lm-cpu", "Linux", harnessStamp="next-run-1")
        d["conditions"]["next"] = {"launch": {"runtime": "litert-lm"}, "pass": p}
        self.assertEqual(total(d), timed(2099))

    def test_no_intermediate_rounding(self):
        d = old("litert-lm", task=NATIVE, promptTokensPerSecond=7.35, decodeTokensPerSecond=13.45)
        self.assertEqual(total(d), made(16579.419872))

    def test_new_stream_end(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=3,
                 outside=dict(first_text_ms=120, last_text_ms=180, end_ms=215, texts=3),
                 values=dict(ttft_ms=estimate(100, 50, None), decode_tps=timed(20)))
        got = one(current(passes=[p]))
        self.assertEqual(got["passes"][0]["values"]["total_ms"], timed(215))
        self.assertEqual(got["details"]["passes.0.outside.last_text_ms"], 180)
        p["values"]["total_ms"] = timed(220)
        self.assertEqual(one(current(passes=[p]))["passes"][0]["values"]["total_ms"], timed(215))

    def test_new_rates_already_part_at_first(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=40, prompt_tokens=100,
                 values=dict(ttft_ms=timed(300), decode_tps=timed(20), prefill_tps=timed(400)))
        for runtime in ("litert-lm", "executorch", "mlx"):
            got = one(current(runtime=runtime, asked_replies=1, passes=[p]))
            self.assertEqual(got["passes"][0]["values"]["total_ms"], made(2250))
            rates = dict(p, values=dict(decode_tps=timed(20), prefill_tps=timed(400)))
            got = one(current(runtime=runtime, asked_replies=1, passes=[rates]))
            self.assertEqual(got["passes"][0]["values"].get("total_ms"), made(2200))

    def test_new_step_estimates_cancel(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=40, prompt_tokens=100,
                 values=dict(ttft_ms=estimate(150, 100, None), decode_tps=estimate(20, 19.5, None),
                             prefill_tps=estimate(100 / .15, None, 1000)))
        got = one(current(runtime="litert-lm", asked_replies=1, passes=[p]))
        self.assertEqual(got["passes"][0]["values"]["total_ms"], made(2100))

    def test_new_prompt_floor_and_gemma_count(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=40, prompt_tokens=100,
                 values=dict(ttft_ms=timed(99), decode_tps=timed(20), prefill_tps=timed(1000)))
        for program, ms in (("llama_main", 2050), ("gemma4_e2e_runner", 2100)):
            got = one(current(runtime="executorch", program=program, passes=[p]))
            self.assertEqual(got["passes"][0]["values"]["total_ms"], made(ms))


class LastToken(unittest.TestCase):
    def test_last_text_raises_a_sum_until_it_no_longer_fits(self):
        from next.measurements import measurements
        p = dict(n=1, role="first", counts=True, reply_tokens=3,
                 outside=dict(last_text_ms=230),
                 values=dict(ttft_ms=timed(100), decode_tps=estimate(20, 10, 40)))
        for last in (230, 301):
            p["outside"]["last_text_ms"] = last
            read_back = one(current(passes=[p]))["passes"][0]
            for values in (read_back["values"], measurements(read_back), measurements(p)):
                if last == 301:
                    self.assertNotIn("total_ms", values)
                else:
                    self.assertEqual(values["total_ms"], dict(estimate(230, 230, 300), made=True))

    def test_single_token_uses_a_copy_of_the_first_time(self):
        from next.measurements import measurements
        p = dict(n=1, role="first", counts=True, reply_tokens=1, values=dict(ttft_ms=timed(100)))
        for values in (measurements(p), one(current(passes=[p]))["passes"][0]["values"]):
            self.assertEqual(values["ttft_ms"], timed(100))
            self.assertEqual(values["total_ms"], made(100))
        self.assertEqual(p["values"], dict(ttft_ms=timed(100)))

    def test_recorded_step_without_overlap(self):
        # The step took 400 ms. Anywhere from 0 to 400 of it can be in the 2000.
        for system in ("Android", "Windows"):
            d = old("litert-lm-cpu", system, NATIVE, firstStepMS=400)
            t = total(d)
            self.assertEqual((t.get("how"), t.get("low"), t.get("high")), ("estimate", 2100, 2500))
            self.assertTrue(2100 <= t["v"] <= 2500)
            d["metrics"]["firstStepInReplyMS"] = 100
            self.assertEqual(total(d), made(500 + 2000 - 100))

    def test_measured_first_and_uncertain_step(self):
        # Keep the 500 including the gap. The next 39 take 1600 to 2000.
        p = dict(n=1, role="first", counts=True, prompt_tokens=100, reply_tokens=40,
                 values=dict(ttft_ms=timed(500), prefill_tps=estimate(100 / .15, 200, 1000),
                             decode_tps=estimate(20, 19.5, 24.375)))
        for runtime in ("litert-lm", "onnxruntime-genai"):
            row = one(current(runtime=runtime, asked_replies=1, passes=[p]))
            self.assertEqual(row["passes"][0]["values"]["total_ms"], dict(estimate(2450, 2100, 2500), made=True))
        p["values"]["ttft_ms"] = estimate(500, 300, 600)
        row = one(current(runtime="litert-lm", asked_replies=1, passes=[p]))
        self.assertEqual(row["passes"][0]["values"]["total_ms"], dict(estimate(2450, 1900, 2600), made=True))

        p["outside"] = dict(end_ms=2250)
        row = one(current(runtime="litert-lm", asked_replies=1, passes=[p]))
        self.assertEqual(row["passes"][0]["values"]["total_ms"], timed(2250))

    def test_missing_prompt_and_return(self):
        from next.measurements import measurements
        # The last token must fit in the call even without a prompt speed.
        d = old("litert-lm", promptTokensPerSecond=None, firstTokenLatencyMS=450,
                totalGenerationTimeSeconds=2.2, streamedChunkCount=40)
        self.assertEqual(measurements(passes(d)[0])["total_ms"]["v"], 2200)
        d["metrics"]["totalGenerationTimeSeconds"] = .4
        p = passes(d)[0]
        self.assertNotIn("total_ms", p["values"])
        self.assertNotIn("total_ms", measurements(p))

    def test_contradictory_outside_clocks(self):
        from next.measurements import measurements
        # The call cannot have returned before its last piece of text.
        p = dict(n=1, role="first", counts=True, reply_tokens=40,
                 values=dict(ttft_ms=timed(100), decode_tps=timed(20)),
                 outside=dict(first_text_ms=110, last_text_ms=2100, end_ms=2099, texts=40))
        for supplied in (False, True):
            if supplied:
                p["values"]["total_ms"] = timed(2050)
            read_back = one(current(passes=[p]))["passes"][0]
            self.assertNotIn("total_ms", read_back["values"])
            self.assertNotIn("total_ms", measurements(read_back))
            self.assertNotIn("total_ms", measurements(p))

    def test_whole_question_alone(self):
        # The whole clock includes setup even with no engine latency.
        for rt in ("llama.cpp", "onnxruntime-genai-cpu"):
            d = old(rt, "Android", conditions=dict(engineReport=dict(generator_ms=90)),
                    questionToFirstTokenMS=300)
            del d["metrics"]["firstTokenLatencyMS"]
            v = passes(d)[0]["values"]
            self.assertEqual(v.get("total_ms"), made(300 + 39 * 50))

    def test_replaced_log(self):
        # Match each rate to half a unit in the last printed place.
        d = old("litert-lm-cpu", "Android", conditions=dict(iterationIndex=1))
        block = ("BenchmarkInfo:\n  Prefill Turn 1: Processed 100 tokens in 100ms duration.\n"
                 "  Prefill Speed: {} tokens/sec\n  Decode Turn 1: Processed 40 tokens in 2000.12ms duration.\n"
                 "  Decode Speed: {} tokens/sec\n")
        for prompt, reply in (("1000.00", "40.00"), ("999.9", "20.00")):
            self.assertEqual(passes(d, block.format(prompt, reply))[0]["values"]["total_ms"], made(2100))
        d["metrics"].update(promptTokensPerSecond=1000.04, decodeTokensPerSecond=19.996)
        self.assertEqual(passes(d, block.format("1000.0", "20.00"))[0]["values"]["total_ms"], made(2100.12))

    def test_app_timed_from_first_text(self):
        # In the older app the 40/20 seconds start at the first text.
        for system in ("iOS", "macOS"):
            d = old("litert-lm", system, firstTokenLatencyMS=500, harnessStamp="2026-07-30-protocol-r4")
            for version in ("v0.16.0", "0.17.1", "v0.18.0", "v0.19.0"):
                d["engineVersion"] = version
                self.assertEqual(total(d), made(500 + 40 * 50))
            d["engineVersion"] = "v0.20.0"
            self.assertEqual(total(d), made(100 + 40 * 50))

    def test_app_with_the_speed_of_the_engine(self):
        """In some records of the older app the reply speed is the engine's own. It then begins at the prompt's end, and the last text is the end that the app saw."""
        for version, first, prompt_rate, rate, prompt_texts, text_rate, end in (
                ("v0.16.0", 832, 105.94770553689331, 124.39478496018236, 24.051759718315473, 264.71789955733465, 1311.296),
                ("v0.16.0", 832, 105.94770553689331, 128 * 264.71789955733465 / 127, 24.051759718315473, 264.71789955733465, 1311.756),
                ("v0.19.0", 100, 1000, 20, 1000, 20, 20 + 128 * 50), ("v0.19.0", 100, 100, 20, 200, 25, 200 + 128 * 50)):
            for system in ("iOS", "macOS"):
                d = old("litert-lm", system, firstTokenLatencyMS=first, harnessStamp="2026-07-30-protocol-r4", promptTokenCount=20, generatedTokenCount=128,
                        promptTokensPerSecond=prompt_rate, decodeTokensPerSecond=rate, promptTokensPerSecondWallClock=prompt_texts,
                        decodeTokensPerSecondWallClock=text_rate, streamedChunkCount=128)
                d["engineVersion"] = version
                self.assertAlmostEqual(total(d)["v"], end, delta=.05, msg=(version, rate))

    def test_exported_time_and_ends(self):
        from next.export import row
        from next.tests.test_read import modern
        # A pass can report total_ms independently of either rate.
        for supplied in (timed(2222), estimate(2222, 2200, 2400), estimate(2222, 2100, None)):
            p = dict(n=1, role="first", counts=True, prompt_tokens=100, reply_tokens=40,
                     values=dict(prefill_tps=timed(1000), ttft_ms=timed(150), decode_tps=timed(20),
                                 total_ms=supplied))
            launch = modern(runtime="llama.cpp", release="b13368", task="short-chat", system="Linux")
            del launch["passes"]
            speeds = {k: v["v"] for k, v in p["values"].items() if k != "total_ms"}
            exported = row({}, dict(new="test"), launch, p, "test#1", speeds, 1, set())
            self.assertEqual(total(exported), supplied)

    def test_one_token_no_interval(self):
        # No interval follows the only token, even with a positive rate.
        for rt in ("core-ai", "mlx-swift", "llama.cpp", "litert-lm"):
            d = old(rt, generatedTokenCount=1, firstTokenLatencyMS=100, streamedChunkCount=1,
                    stopReason="length", decodeSeconds=.05)
            d["engineVersion"] = "v0.19.0" if rt == "litert-lm" else "b13368"
            self.assertEqual(total(d), made(100))
        p = dict(n=1, role="first", counts=True, reply_tokens=1,
                 values=dict(ttft_ms=timed(100), decode_tps=timed(20)))
        got = one(current(runtime="executorch", program="gemma4_e2e_runner", passes=[p]))
        self.assertEqual(got["passes"][0]["values"]["total_ms"], made(100))

        p["outside"] = dict(first_text_ms=105, end_ms=150)
        got = one(current(runtime="executorch", program="gemma4_e2e_runner", passes=[p]))
        self.assertEqual(got["passes"][0]["values"]["total_ms"], timed(150))

    def test_app_count_without_chunk_field(self):
        # The app text rate counts 40. Only the two forced loops divide by 39.
        for rt in ("core-ai", "llama.cpp", "mlx-swift"):
            for system in ("macOS", "iOS"):
                d = old(rt, system, firstTokenLatencyMS=100, harnessStamp="2026-07-30-protocol-r4")
                d["engineVersion"] = "b13368"
                for chunks in (None, 40):
                    d["metrics"]["streamedChunkCount"] = chunks
                    self.assertEqual(total(d), made(100 + 40 * 50))
                d["task"] = NATIVE
                self.assertEqual(total(d), made(2100 if rt == "mlx-swift" else 2050))

    def test_unknown_runner(self):
        # Without a runner the reported 20/s can divide either 39 or 40 by the time.
        for rt in ("unknown", "llama.cpp", "core-ai"):
            for chunks in (None, 40):
                t = total(old(rt, firstTokenLatencyMS=100, streamedChunkCount=chunks))
                self.assertEqual((t.get("how"), t.get("low"), t.get("high")), ("estimate", 2050, 2100))
                self.assertTrue(2050 <= t["v"] <= 2100)

    def test_native_prompt_is_first_token(self):
        # Only native clocks ending at the token can replace its time.
        for system in ("macOS", "iOS"):
            for rt, n in (("llama.cpp", 39), ("core-ai", 39), ("mlx-swift", 40)):
                self.assertEqual(total(old(rt, system, NATIVE, firstTokenLatencyMS=None)), made(100 + n * 50))
            self.assertIsNone(total(old("onnxruntime-genai-cpu", system, NATIVE, firstTokenLatencyMS=None)))
        self.assertIsNone(total(old("llama.cpp", "Windows", NATIVE, firstTokenLatencyMS=None)))
        bench = old("llama.cpp", "macOS", NATIVE, firstTokenLatencyMS=None)
        bench["program"] = "llama-bench"
        self.assertIsNone(total(bench))

    def test_cannot_fit_after_measured_first(self):
        from next.measurements import measurements
        # The sum is 500 + 1900 ms. A 2200 ms limit rules it out. A direct return stands.
        d = old("litert-lm-cpu", "Android", firstStepMS=400, firstStepInReplyMS=100,
                conditions=dict(runSeconds=2.2))
        p = passes(d)[0]
        self.assertNotIn("total_ms", p["values"])
        self.assertNotIn("total_ms", measurements(p))
        d["metrics"]["totalGenerationTimeSeconds"] = 2.2
        self.assertEqual(total(d), timed(2200))

    def test_cli_first_pick_is_the_only_token(self):
        # The prompt includes the pick. The old CLI rate gives no further interval.
        d = old("llama.cpp", "Android", generatedTokenCount=1, firstTokenLatencyMS=None)
        d["engineVersion"] = "b8999"
        self.assertEqual(total(d), made(100))

    def test_table_uses_the_stream_end(self):
        from next.measurements import measurements
        # A stream end is timed even if the reply speed is uncertain.
        p = dict(reply_tokens=40, outside=dict(first_text_ms=110, last_text_ms=1800, end_ms=2000),
                 values=dict(ttft_ms=timed(100), decode_tps=estimate(20, 16.25, 24.375)))
        self.assertEqual(measurements(p)["total_ms"], timed(2000))
        p["values"]["decode_tps"] = timed(20)
        t = measurements(p)["total_ms"]
        self.assertEqual(t, timed(2000))
        p["outside"]["end_ms"] = 1600
        self.assertNotIn("total_ms", measurements(p))

    def test_return_before_first_pick(self):
        from next.measurements import measurements
        # The form 1 prompt itself runs to the first token.
        p = dict(n=1, role="first", counts=True, prompt_tokens=100, reply_tokens=40,
                 values=dict(prefill_tps=timed(1000), decode_tps=timed(20)), outside=dict(end_ms=90))
        self.assertNotIn("total_ms", one(current(passes=[p]))["passes"][0]["values"])
        d = old("onnxruntime-genai-cpu", "Android", questionToFirstTokenMS=300,
                totalGenerationTimeSeconds=.2, total_ms=180)
        read_back = passes(d)[0]
        self.assertNotIn("total_ms", read_back["values"])
        self.assertNotIn("total_ms", measurements(read_back))


class ReportedTimes(unittest.TestCase):
    def test_check_respects_a_refusal(self):
        from next.check.evidence import readings
        p = dict(reply_tokens=40, total_unavailable=True,
                 values=dict(ttft_ms=timed(100), decode_tps=timed(20)))
        self.assertNotIn("total_ms", readings(p, None))
        del p["total_unavailable"]
        p["values"]["total_ms"] = timed(2100)
        self.assertEqual(readings(p, None)["total_ms"], timed(2100))

    def test_check_observes_the_call(self):
        from next.check.evidence import readings
        p = dict(reply_tokens=40, outside=dict(last_text_ms=1800, end_ms=2000),
                 values=dict(ttft_ms=timed(100), decode_tps=estimate(20, 16.25, 24.375)))
        self.assertEqual(readings(p, None)["total_ms"], timed(2000))
        p["outside"]["end_ms"] = 1600
        self.assertNotIn("total_ms", readings(p, None))

    def test_integer_count_for_the_clock_only(self):
        p = dict(n=1, role="first", counts=True, prompt_tokens="100", reply_tokens=3.0,
                 values=dict(prefill_tps=timed(1000), decode_tps=timed(20)))
        got = one(current(passes=[p]))["passes"][0]
        self.assertEqual(got["values"].get("total_ms"), made(200))
        self.assertEqual(got["prompt_tokens"], "100")
        self.assertIs(type(got["reply_tokens"]), float)
        self.assertEqual(got["values"]["decode_tps"], timed(20))

    def test_open_end_for_the_clock_only(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=40,
                 values=dict(ttft_ms=estimate(100, 0, None), decode_tps=timed(20)))
        got = one(current(passes=[p]))["passes"][0]["values"]
        self.assertEqual(got["total_ms"], dict(estimate(2050, None, None), made=True))
        self.assertEqual(got["ttft_ms"], estimate(100, 0, None))

    def test_whole_clock_does_not_replace_first(self):
        d = old("onnxruntime-genai-cpu", "Android", questionToFirstTokenMS=300)
        del d["schemaVersion"]
        v = passes(d)[0]["values"]
        self.assertEqual(v["total_ms"], made(2250))
        self.assertEqual(v["ttft_ms"], timed(150))

    def test_only_the_total_can_be_read(self):
        d = old("litert-lm", "Android", firstTokenLatencyMS=None, questionToFirstTokenMS=345,
                generatedTokenCount=1, promptTokensPerSecond=None)
        row, = launches(d)
        self.assertEqual(row["passes"][0]["values"], {"total_ms": made(345)})
        self.assertEqual(row["broken"], "No pass of it has a usable value")

    def test_only_the_supplied_total_is_refused(self):
        p = dict(n=1, role="first", counts=True, reply_tokens=1, values=dict(total_ms=timed(55)),
                 outside=dict(last_text_ms=111, end_ms=110))
        d = current(passes=[p])
        for row in (one(d), *launches(d)):
            self.assertNotIn("total_ms", row["passes"][0]["values"])
            self.assertTrue(row["passes"][0]["counts"])
            self.assertIsNone(row["broken"])


if __name__ == "__main__":
    unittest.main()

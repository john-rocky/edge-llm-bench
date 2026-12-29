#!/usr/bin/env python3
"""LiteRT-LM's first output token after the prompt: read from the engine's clock (android/bench/parsers.py
litert_first_steps) and carried into the summary (build_summary.first_step_of). No phone, no model."""
import csv
import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import build_summary  # noqa: E402
import parsers  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard  # noqa: E402
import run_cell  # noqa: E402

T0 = 1790000000.0


def line(seconds, words):
    return f"I0000 00:00:{T0 + seconds:.6f}   10550 litert_lm_lib.cc:1281] {words}\n"


def iteration(start, prompt, clock, n=1000, total="2000.00", decode="2.56s", stamped=True, later=""):
    """One pass of advanced_main: it starts `start` s after the engine's opening, `prompt` as the engine prints the time of
    the prompt, `clock` the printed "Init to first token" (None: an engine without it)."""
    return ((line(start - 0.55, "Creating conversation") + line(start, "Running single-turn conversation") if stamped else "")
            + "a reply\n" + line(start + 9, "BenchmarkInfo:")
            + "  Init Phases (1):\n    - Total: 2000 ms\n" + f"    Init Total: {total} ms\n"
            + "  Time to first token: 0.51 s\n" + (f"  Init to first token: {clock} s\n" if clock else "")
            + f"  Prefill Turns (Total 1 turns):\n    Prefill Turn 1: Processed {n} tokens in {prompt} duration.\n"
            + "      Prefill Speed: 2000.00 tokens/sec.\n" + later + "  Decode Turns (Total 1 turns):\n"
            + f"    Decode Turn 1: Processed 256 tokens in {decode} duration.\n      Decode Speed: 100.00 tokens/sec.\n")


def console(*iterations, tail=""):
    return "adb noise\n" + line(0, "Creating engine") + "".join(iterations) + tail


TWO = console(iteration(2.6, "500ms", "3.33"), iteration(20.0, "499.5ms", "20.52"),
              tail=line(40, "Aggregated BenchmarkInfo (median of 2 iterations):") + "  Init to first token: 9.99 s\n")


def first_text_row(first, made, pieces, decode, cold=False, runtime="litert-lm", task="short-chat", model="org/model", minute=0):
    """The summary row of an iPhone record whose first text came after `first` ms: `made` tokens in `pieces` texts."""
    metrics = dict(promptTokenCount=21, promptTokensPerSecond=214.0, promptTokensPerSecondWallClock=21 / (first or 5900) * 1e3,
                   decodeTokensPerSecond=decode, generatedTokenCount=made, streamedChunkCount=pieces, firstTokenLatencyMS=first, coldRun=cold)
    record = {"runtime": runtime, "engineVersion": "v0.21.0", "task": task, "timestamp": f"2026-12-22T06:{minute:02d}:00Z", "model": {"id": model},
              "device": {"systemName": "iOS", "modelIdentifier": "iPhone18,1"}, "metrics": metrics}
    return build_summary.device_row(os.path.join(ROOT, "results", "raw", "c", "device-jsonl", f"{minute}.json"), record, {})


class Console(unittest.TestCase):
    def steps(self, text):
        return [round(s["firstStepMS"], 1) if "firstStepMS" in s else None for s in parsers.litert_first_steps(text)]

    def test_the_opening_of_the_conversation_is_read_beside_the_step(self):
        self.assertEqual([round(s["conversationMS"], 1) for s in parsers.litert_first_steps(TWO)], [550, 550])
        self.assertNotIn("conversationMS", parsers.litert_first_steps(console(iteration(2.6, "500ms", "3.33", stamped=False)))[0])
        # the record keeps the step alone
        self.assertFalse([m for m in parsers.parse_litert_iterations(TWO) + [parsers.parse_litert(TWO)] if "conversationMS" in m])

    def test_what_lies_before_an_engines_own_clock(self):
        def before(runtime, system="Android", conditions=None, **metrics):
            return build_summary.before_its_clock("none.json", {"runtime": runtime, "device": {"systemName": system}, "conditions": conditions or {},
                                                               "metrics": {"firstTokenLatencyMS": 86.2, **metrics}})
        made = {"engineReport": {"generator_ms": 236.6}}
        self.assertEqual(before("onnxruntime-genai-cpu", conditions=made), 236.6)
        # the whole time on record comes first, for every engine
        self.assertEqual(before("onnxruntime-genai-cpu", conditions=made, questionToFirstTokenMS=323.0), 236.8)
        self.assertEqual(before("executorch-xnnpack", questionToFirstTokenMS=90.2), 4)
        self.assertEqual(before("executorch-xnnpack", questionToFirstTokenMS=86.2), 0)
        # nothing on record, a whole that is shorter than its part, and another system: not known
        self.assertEqual([before("executorch-xnnpack"), before("onnxruntime-genai-cpu", conditions={"engineReport": {}}), before("executorch-xnnpack", questionToFirstTokenMS=80.0),
                          before("onnxruntime-genai-cpu", "macOS", made), before("litert-lm-gpu")], [None] * 5)

    def test_each_pass_counts_from_its_own_start(self):
        # pass 1: 3.33 s after the opening = 0.73 s after its start, 0.5 s of it the prompt; the 0.6 s between the engine
        # and the conversation are no part of the answer. The block of medians is no pass.
        self.assertEqual(self.steps(TWO), [230.0, 20.5])

    def test_the_part_that_the_reply_clock_holds(self):
        # the block is printed 11.6 s after the opening and the reply took 8.4 s, so its clock began at 3.2 s or before; the first token
        # came at 3.33 s. A prompt turn of 60 ms after the reply lies between the two: the clock began that much earlier.
        read = lambda **k: parsers.litert_first_steps(console(iteration(2.6, "500ms", "3.33", **k)))[0]  # noqa: E731
        self.assertAlmostEqual(read(decode="8.4s")["firstStepInReplyMS"], 130, 1)
        turn = "    Prefill Turn 2: Processed 2 tokens in 60ms duration.\n      Prefill Speed: 33.33 tokens/sec.\n"
        self.assertAlmostEqual(read(decode="8.4s", later=turn)["firstStepInReplyMS"], 190, 1)
        self.assertAlmostEqual(read(decode="8.9s")["firstStepInReplyMS"], 230, 1)      # never more than the step
        self.assertEqual(read(decode="2.56s")["firstStepInReplyMS"], 0)                # other work after the reply: nothing is sure

    def test_the_durations_the_engine_prints(self):
        self.assertEqual([round(parsers._absl_ms(t), 3) for t in ("764.48ms", "1.92s", "1m2.5s", "980us")], [764.48, 1920, 62500, 0.98])

    def test_without_line_times_only_the_first_pass(self):
        text = console(iteration(2, "500ms", "2.70", stamped=False), iteration(20, "500ms", "20.52", stamped=False))
        self.assertEqual(self.steps(text), [200.0, None])

    def test_an_engine_without_the_clock_has_no_first_step(self):
        text = console(iteration(2.6, "500ms", None))
        self.assertEqual(self.steps(text), [None])
        self.assertNotIn("firstStepMS", parsers.parse_litert(text))
        self.assertEqual(parsers.litert_first_steps("no engine ran"), [])

    def test_a_pass_without_the_clock_takes_none_from_the_medians(self):
        text = console(iteration(2.6, "500ms", "3.33"), iteration(20.0, "499.5ms", None),
                       tail=line(40, "Aggregated BenchmarkInfo (median of 2 iterations):") + "  Init to first token: 21.00 s\n")
        self.assertEqual(self.steps(text), [230.0, None])

    def test_a_clock_that_ends_before_the_prompt_does_gives_no_step(self):
        # printed to 0.01 s, a clock can come out below the prompt's end: that is no first step of -10 ms
        self.assertEqual(self.steps(console(iteration(2.6, "500ms", "3.09"))), [None])

    def test_the_records_metrics_carry_it(self):
        self.assertEqual([m["firstStepMS"] for m in parsers.parse_litert_iterations(TWO)], [230.0, 20.5])
        self.assertEqual(parsers.parse_litert(TWO)["firstStepMS"], 20.5)
        # a record keeps the step alone: what it held before this number does not change
        self.assertFalse([m for m in parsers.parse_litert_iterations(TWO) + [parsers.parse_litert(TWO)] if "firstStepInReplyMS" in m])
        self.assertEqual(parsers.parse_litert(TWO)["firstTokenLatencyMS"], 510.0)    # the engine's computed number stays
        metrics, _, conditions = run_cell.warm_launch(TWO, (1000, 256))
        self.assertEqual((metrics["firstStepMS"], conditions["warmupIteration"]["firstStepMS"]), (20.5, 230.0))


class Summary(unittest.TestCase):
    def first(self, text=None, runtime="litert-lm-gpu", system="Android", conditions=None, **metrics):
        with tempfile.TemporaryDirectory() as folder:
            record = {"runtime": runtime, "device": {"systemName": system}, "conditions": conditions or {}, "metrics": metrics}
            if text is not None:
                record["provenance"] = {"rawLog": "run1.log"}
                with open(os.path.join(folder, "run1.log"), "w", encoding="utf-8") as fh:
                    fh.write(text)
            return build_summary.first_step_of(os.path.join(folder, "run1.json"), record)

    def test_a_pass_and_the_warm_one_of_its_process(self):
        self.assertEqual(self.first(TWO, conditions={"iterationIndex": 1}), (230.0, 20.5, None))
        self.assertEqual(self.first(TWO, conditions={"iterationIndex": 2}), (20.5, 20.5, None))
        # both passes in one record, its speeds from the second: with the number of the process beside it, and without
        for more in ({"iterationIndex": 1}, {"iterationIndex": 3}, {}):
            self.assertEqual(self.first(TWO, conditions={"nativeBenchmark": {"iterationsParsed": 2, "measuredIteration": 2}, **more}), (20.5, 20.5, None), more)
        self.assertEqual(self.first(TWO, conditions={"nativeBenchmark": {"iterationsParsed": 2, "measuredIteration": 1}, "iterationIndex": 1}), (230.0, 20.5, None))
        # a launch with one record: its measured pass is the last one
        self.assertEqual(self.first(TWO), (20.5, 20.5, None))
        self.assertEqual(self.first(console(iteration(2.6, "500ms", "3.33"))), (230.0, None, None))
        self.assertEqual(self.first(TWO, system="Windows", conditions={"iterationIndex": 3}), (None, None, None))

    def test_one_record_of_the_second_pass_uses_its_own_step(self):
        conditions = {"iterationIndex": 1, "nativeBenchmark": {"measuredIteration": 2}}
        self.assertEqual(self.first(TWO, conditions=conditions, firstStepMS=20.5), (20.5, 20.5, None))
        self.assertEqual(self.first(TWO, conditions=conditions), (20.5, 20.5, None))
        self.assertEqual(self.first(conditions=conditions, firstStepMS=20.5), (20.5, None, None))

    def test_a_record_without_its_log(self):
        self.assertEqual(self.first(firstStepMS=230.0), (230.0, None, None))
        self.assertEqual(self.first(), (None, None, None))

    def test_the_mac_and_the_iphone_have_an_upper_bound(self):
        rates = dict(promptTokenCount=1000, promptTokensPerSecond=2000.0)
        self.assertEqual(self.first(runtime="litert-lm", system="macOS", promptTokensPerSecondWallClock=1960.7843137, **rates), (None, None, 10.0))
        self.assertEqual(self.first(runtime="litert-lm", system="iOS", firstStepAtMostMS=12.5, **rates), (None, None, 12.5))
        self.assertEqual(self.first(runtime="litert-lm", system="macOS", **rates), (None, None, None))
        # a first text before the end of the prompt's clock bounds nothing
        self.assertEqual(self.first(runtime="litert-lm", system="macOS", promptTokensPerSecondWallClock=2100.0, **rates), (None, None, None))

    def test_a_forced_pass_keeps_the_bound_its_program_wrote(self):
        """On an engine that stayed loaded too: the program takes the earlier passes off."""
        rates = dict(promptTokenCount=1024, promptTokensPerSecond=2000.0, firstStepAtMostMS=12.5)
        for run in (1, 2):
            for how in ("native benchmark()", "forced benchmark on one engine"):
                with self.subTest(run=run, how=how):
                    conditions = {"instrument": f"litert-lm {how} via yardstick", "run": run}
                    self.assertEqual(self.first(runtime="litert-lm", system="macOS", conditions=conditions, **rates), (None, None, 12.5))

    def test_a_first_text_that_is_not_the_first_token(self):
        """The time and the bound are left empty with the reason. Numbers of real records (v0.16.0): iPhone 17 Pro, Qwen3-1.7B, short
        chat, first text after 8,283 ms; the same phone, Qwen3-4B, after 600 s."""
        def row(*case):
            got = first_text_row(*case)
            return got["ttft_ms"], got["first_step_max_ms"], got["ttft_left_out"]
        for case, reason in (((8283, 492, 91, 48.5), "401 of 492 tokens"), ((7641, 492, 91, 52.8, True), "401 of 492 tokens"),
                             ((600007, 128, 128, 23.2), "the program stood still"), ((2101, 128, 128, 36.0), "72 average reply steps"),
                             ((0, 652, 0, 110.7), "no first text was recorded"),       # gemma-3-270m, v0.18.0: 0 ms on record
                             ((0, 652, 0, 110.7, True), "no first text was recorded")):
            with self.subTest(case):
                first, bound, said = row(*case)
                self.assertEqual((first, bound), (None, None))
                self.assertIn(reason, said)
        for case in ((160, 128, 126, 48.5), (700, 128, 127, 48.5), (2110, 128, 128, 36.0, True),       # a first pass may wait for its start-up
                     (8283, 492, 91, 48.5, False, "mlx-swift"), (8283, 492, 91, 48.5, False, "litert-lm", "endurance-chat-30m")):
            with self.subTest(case):
                self.assertEqual((row(*case)[0], row(*case)[2]), (case[0], None))

    def test_a_text_that_mlx_vlm_held_back_to_the_end(self):
        """A Japanese reply of 256 tokens has no spaces, so its text comes with the last token. English comes word by word."""
        def said(first, clock="call to first text", runtime="mlx-vlm-drafter-off"):
            return build_summary.first_text_late({
                "runtime": runtime, "task": "short-chat-japanese-gen256", "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS"},
                "conditions": {"firstTokenClock": clock} if clock else {},
                "metrics": {"firstTokenLatencyMS": first, "promptTokenCount": 100, "promptTokensPerSecond": 1000.0, "decodeTokensPerSecond": 50.0,
                            "generatedTokenCount": 256}})
        self.assertEqual(said(5200), "first text held back: it came 255 average reply steps after the prompt")
        self.assertEqual(said(5200, runtime="mlx-lm"), said(5200))
        self.assertEqual(said(140), "")
        self.assertEqual(said(5200, clock="prompt pass and first pick"), "")       # llama-server says when the token was picked
        self.assertEqual(said(5200, clock=None), "")

    def test_a_round_with_a_helper_model_is_one_text(self):
        """257 tokens in 65 texts: a first step and 64 rounds of 4 tokens."""
        def said(texts, **helper):
            return build_summary.first_text_late({
                "runtime": "litert-lm-drafter-on", "task": "short-chat", "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS"},
                "conditions": {"speculativeDecoding": True, "drafter": helper},
                "metrics": {"firstTokenLatencyMS": 60, "promptTokenCount": 19, "promptTokensPerSecond": 1000.0, "decodeTokensPerSecond": 200.0,
                            "generatedTokenCount": 257, "streamedChunkCount": texts}})
        self.assertEqual(said(65, guessedTokens=192, tokensPerRound=4.0), "")
        self.assertEqual(said(65, guessedTokens=192), "")       # LiteRT-LM did not say how many rounds it made
        self.assertEqual(said(5, guessedTokens=192, tokensPerRound=4.0), "first text held back: 60 of 65 rounds came without a text of their own")
        self.assertIn("192 of 257 tokens", said(65, guessedTokens=0))       # the helper did not run: every token has a text

    def test_an_empty_time_says_why_on_every_table(self):
        """No time is left in the first model's session: each table that prints the time says why. One is left in the second's."""
        cases = {"org/none": [(8283, 492, 91, 48.5), (7991, 492, 91, 48.5)], "org/one": [(8283, 492, 91, 48.5), (160, 128, 126, 48.5)]}
        rows = [build_summary.as_csv_row(first_text_row(*case, model=mid, minute=i)) for mid, runs in cases.items() for i, case in enumerate(runs)]
        why = "first text held back: 401 of 492 tokens came without a text of their own; 2 of 2 runs"
        for mid, want in (("org/none", (None, why)), ("org/one", (160, ""))):
            a = render_leaderboard.arm_row([r for r in rows if r["model_id"] == mid])
            self.assertEqual((a["ttft"], a["ttft_left_out"]), want)
        with tempfile.TemporaryDirectory(prefix="first-text-") as tmp:
            summary, cells = os.path.join(tmp, "device-runs.csv"), os.path.join(tmp, "t.cells")
            with open(summary, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
                w.writeheader()
                w.writerows(rows)
            with open(cells, "w") as fh:
                fh.write("".join(f"ios litert-lm {mid} short-chat\n" for mid in cases))
            day = datetime.date(2026, 12, 23)
            out, _ = render_dashboard.build(cells, os.path.join(tmp, "none.json"), 10, day, summary_csv=summary, raw_dirs=[tmp])
            md = render_dashboard.render_md(out, cells, 10, day)
            history = render_dashboard_html.history_rows(out, summary_csv=summary, raw_dirs=[tmp])
        page = render_dashboard_html.render(json.loads(json.dumps(out)), {}, "2026-12-23T00:00:00", 10, history, False, "")
        self.assertEqual({(c["model_id"], c["status"], c["ttft_ms"], c["ttft_left_out"]) for c in out},
                         {("org/none", "measured", None, why), ("org/one", "measured", 160, "")})
        self.assertIn(f"| — ({why}) |", md)
        self.assertIn(f"<td class=\"n\">— ({why})</td>", page)
        self.assertIn(f"TTFT — ms ({why})", page)
        self.assertEqual((md.count(why), page.count(why)), (1, 2))
        self.assertEqual({(h["model_id"], h["ttft_left_out"]) for h in history}, {("org/none", why), ("org/one", "")})
        source = open(os.path.join(ROOT, "scripts", "render_leaderboard.py"), encoding="utf-8").read()
        self.assertIn("{marked_value(a, a['ttft'], fmt(a['ttft']))}{ttft_note(a)}{at.get('ttft_ms', '')} |", source)

    def test_a_prompt_speed_whose_runs_lie_far_apart_names_both_ends(self):
        """The median stays the number. The exact boundary is included. The dashboard applies the width of the device and task."""
        said, silent = "30.0 to 150.0", ""
        self.assertEqual([render_leaderboard.prompt_apart(s, 80) for s in ([30.0, 150.0, 36.0], [100.0, 180.1], [100.0, 180.0], [50.0], [])],
                         [said, "100.0 to 180.1", silent, silent, silent])
        cases = {"org/far": (36.0, 30.0, 150.0), "org/near": (36.0, 35.5, 36.5)}
        rows = [build_summary.as_csv_row(dict(first_text_row(160, 128, 126, 48.5, model=mid, minute=i), prefill_tps=speed))
                for mid, speeds in cases.items() for i, speed in enumerate(speeds)]
        with tempfile.TemporaryDirectory(prefix="far-apart-") as tmp:
            summary, cells = os.path.join(tmp, "device-runs.csv"), os.path.join(tmp, "t.cells")
            with open(summary, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
                w.writeheader()
                w.writerows(rows)
            with open(cells, "w") as fh:
                fh.write("".join(f"ios litert-lm {mid} short-chat\n" for mid in cases))
            day = datetime.date(2026, 12, 23)
            out, _ = render_dashboard.build(cells, os.path.join(tmp, "none.json"), 10, day, summary_csv=summary, raw_dirs=[tmp])
            md = render_dashboard.render_md(out, cells, 10, day)
            history = render_dashboard_html.history_rows(out, summary_csv=summary, raw_dirs=[tmp])
        page = render_dashboard_html.render(json.loads(json.dumps(out)), {}, "2026-12-23T00:00:00", 10, history, False, "")
        self.assertEqual({(c["model_id"], c["prefill_tps"], c["prefill_apart"]) for c in out}, {("org/far", 36.0, said), ("org/near", 36.0, silent)})
        self.assertEqual({(h["model_id"], h["prefill_apart"]) for h in history}, {("org/far", said), ("org/near", silent)})
        self.assertIn(f"| 36.0 (runs {said}) |", md)
        self.assertIn(f"<td class=\"n\">36.0 (runs {said})</td>", page)
        self.assertIn(f"prefill 36.0 tok/s (runs {said})", page)
        self.assertEqual((md.count("(runs 3"), page.count("(runs 3")), (1, 2))
        source = open(os.path.join(ROOT, "scripts", "render_leaderboard.py"), encoding="utf-8").read()
        self.assertIn("{marked_value(a, a['prefill'], fmt(a['prefill']))}{prompt_note(a['prefill_apart'])}", source)

    def test_no_other_runtime_has_one(self):
        self.assertEqual(self.first(TWO, runtime="llama.cpp-gpu"), (None, None, None))
        self.assertEqual(self.first(runtime="mlx-swift", system="macOS", promptTokenCount=1000, promptTokensPerSecond=2000.0,
                                    promptTokensPerSecondWallClock=1900.0), (None, None, None))

    def test_what_a_request_to_llama_cpp_took_beyond_its_own_times(self):
        """1,000 tokens at 1,000 and 255 steps at 100 a second are 3.55 seconds."""
        def beyond(runtime="llama.cpp", seconds=3.553, **metrics):
            return build_summary.first_step_of("", {"runtime": runtime, "platform": "linux", "conditions": {"runSeconds": seconds}, "metrics": {
                "promptTokenCount": 1000, "promptTokensPerSecond": 1000.0, "generatedTokenCount": 256, "decodeTokensPerSecond": 100.0, **metrics}})
        self.assertEqual(beyond(), (None, None, 3.0))
        self.assertEqual(beyond(promptTokensPerSecond=1250.0), (None, None, 203.0))
        self.assertEqual(beyond(seconds=3.54), (None, None, 0.1))       # the two clocks round
        self.assertEqual([beyond(seconds=None), beyond("mlx-swift"), beyond(decodeTokensPerSecond=None)], [(None, None, None)] * 3)


if __name__ == "__main__":
    unittest.main()

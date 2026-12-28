#!/usr/bin/env python3
"""LiteRT-LM's forced passes on one engine (Mac and iPhone, since 2026-12-23) and the rows from before.

Two ways of timing native-benchmark-<P>x<D> stand in the records: benchmark(), which builds an engine for every
pass, and one engine for all passes. They must stay apart in every median, and a record must say which it is.

  python3 scripts/test_one_engine.py
"""
import json
import re
import unittest
from pathlib import Path

import build_summary
import import_native_benchmark as importer
import prompt_clock
import regression_watch
import render_leaderboard as rl

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "ios/BenchmarkApp/Sources"
STAMP = "2026-07-30-protocol-r4"
TASK = "native-benchmark-1024x256"
ZIP = "CLiteRTLM_mac.xcframework.zip@v0.21.0 sha256:66eaa42d"
LIKE = {"schemaVersion": 1, "runtime": "litert-lm", "engineVersion": "v0.21.0", "engineArtifact": ZIP,
        "model": {"id": "org/m", "primaryFile": "m.litertlm"}, "device": {"modelIdentifier": "Mac16,9"}}


def record(run, prefill, harness, state=None):
    conditions = {"run": run, "runs": 4, **({"passState": state} if state else {})}
    return {"schemaVersion": 1, "runtime": "litert-lm", "engineVersion": "v0.21.0", "task": TASK,
            "timestamp": f"2026-12-23T03:00:0{run}Z", "model": {"id": "org/m", "file": "m.litertlm"},
            "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS"}, "conditions": conditions,
            "metrics": {"coldRun": run == 1, "promptTokensPerSecond": prefill, "decodeTokensPerSecond": prefill / 10,
                        "promptTokenCount": 1024, "generatedTokenCount": 256, "harnessStamp": harness}}


def rows(records):
    return [build_summary.as_csv_row(build_summary.device_row(f"/none/r{i}.json", r, {}, campaign="c"))
            for i, r in enumerate(records)]


NEW = [record(i, p, STAMP + importer.ONE_ENGINE, "first pass" if i == 1 else "after a full pass")
       for i, p in enumerate((900, 1000, 1010, 1020), 1)]
OLD = [record(i, p, STAMP) for i, p in enumerate((500, 600, 610, 620), 5)]
OLD[0]["metrics"]["coldRun"] = True  # its runs are numbered 5 to 8, after the new ones


class OneEngine(unittest.TestCase):
    def test_the_two_ways_never_share_a_median(self):
        for order in (NEW + OLD, OLD + NEW):
            a = rl.arm_row(rows(order))
            self.assertEqual((a["warm"], a["warm_n"], a["prefill"], a["cold_median"], a["cold_n"]),
                             (101.0, 3, 1010.0, 90.0, 1))

    def test_an_mlx_run_of_another_way_never_stands_beside_a_usual_one(self):
        def mlx(records, suffix, campaign, day="23", task=TASK):
            return [{**r, "campaign": campaign, "harness_stamp": STAMP + suffix, "runtime": "mlx-swift", "task": task,
                     "timestamp": r["timestamp"].replace("12-23", f"12-{day}")} for r in rows(records)]
        # without a step's name: the way of before 23 December 2026, also where such a run is the later one
        others = ("", "+mlx-step-256", rl.MLX_STEP + "+mlx-text-class", "+mlx-text-class", rl.MLX_STEP + "+mlx-sdpa-d512-min-kl-1")
        for other in others:
            for campaign, day in (("c", "23"), ("later", "30"), ("before", "16")):  # in the same set of runs, and in one of its own
                there, usual = mlx(NEW, other, campaign, day), mlx(OLD, rl.MLX_STEP, "c")
                for order in (there + usual, usual + there):
                    self.assertEqual((rl.arm_row(order)["warm"], rl.arm_row(order)["warm_n"]), (61.0, 3), (other, campaign))
                self.assertEqual(rl.arm_row(there)["warm"], 101.0)      # alone in its cell it keeps its number
        both = mlx(NEW, "", "c") + mlx(OLD, "+mlx-step-256", "later", "30")
        self.assertEqual((rl.arm_row(both)["warm"], rl.arm_row(both)["warm_n"]), (101.0, 3))
        # only the older way of the forced benchmark takes the order beside a newer program's row of another engine
        self.assertEqual([rl.arm_row(mlx(OLD, s, "c"))["older_way"] for s in ("", rl.MLX_STEP, "+mlx-step-256")], [True, False, False])
        # no step is handed over for a text, so its rows name none: they are the usual ones
        text = [mlx(OLD, "", "c", task="short-chat"), mlx(NEW, "+mlx-text-class", "later", "30", task="short-chat")]
        self.assertEqual({(rl._mlx_way(r), rl._older_way(r)) for r in text[0]}, {((0, ""), False)})
        self.assertEqual(rl.latest_session(text[0] + text[1])[0], text[0])

        # Gemma 4 E2B's usual row has MLX's variable; one without it is still nearer than the older way (a phone runs it so)
        variable = rl.MLX_VARIABLE["gemma-4-e2b"]
        def e2b(suffix, records, day):
            return [{**r, "model_id": "mlx-community/gemma-4-e2b-it-4bit"} for r in mlx(records, suffix, "c" + day, day)]
        usual, without, before = e2b(rl.MLX_STEP + variable, OLD, "24"), e2b(rl.MLX_STEP, NEW, "30"), e2b("", NEW, "31")
        self.assertEqual(rl.latest_session(before + without + usual)[0], usual)
        self.assertEqual(rl.latest_session(before + without)[0], without)
        self.assertEqual([rl._mlx_way(r[0])[0] for r in (usual, without, before, e2b(variable, OLD, "24"))], [0, 1, 2, 3])
        # MLX's Python package has the variable too, and names no step
        with_it, bare = ([{**r, "runtime": "mlx-lm"} for r in x] for x in (e2b(variable, OLD, "24"), e2b("", NEW, "31")))
        self.assertEqual([rl._mlx_way(x[0])[0] for x in (with_it, bare)], [0, 1])
        self.assertEqual([rl._mlx_way({**x[0], "runtime": "mlx-vlm-drafter-on"})[0] for x in (with_it, bare)], [0, 1])      # nor does what runs on it
        self.assertEqual(rl.latest_session(with_it + bare)[0], with_it)
        # another model's row with that variable is a trial
        self.assertEqual(rl._mlx_way(mlx(OLD, rl.MLX_STEP + variable, "c")[0]), (3, variable))
        # each says its way beside its number, in every table (beside_words)
        self.assertEqual([rl.beside_words(rl.arm_row(x), "warm") for x in (usual, without, before, mlx(OLD, "+mlx-step-256", "c"), text[0])],
                         ["prompt in MLX's own steps; MLX_SDPA_D512_MIN_KL=1000000", "prompt in MLX's own steps",
                          "prompt in steps set by the test app", "prompt in steps of 256", ""])

    def test_a_newer_set_by_an_older_program_replaces_none_of_the_usual_way(self):
        def runs(records, campaign, day, **more):
            return [{**r, "campaign": campaign, "timestamp": r["timestamp"].replace("12-23", f"12-{day}"), **more} for r in rows(records)]
        usual, older = runs(NEW, "usual", "24"), runs(OLD, "older", "30")
        for order in (usual + older, older + usual):
            self.assertEqual(rl.latest_session(order)[0], usual)
        for cut in (usual[:2], [{**r, "decode_tps": ""} for r in usual]):                 # not whole: it stands for none
            self.assertEqual(rl.latest_session(cut + older)[0], older)
        for other in ({"engine_version": "v0.20.1"}, {"model_file": "n.litertlm"}):       # an older release, or another file
            self.assertEqual(rl.latest_session(runs(NEW, "usual", "24", **other) + older)[0], older)
        # LiteRT-LM's text tasks and llama.cpp's Gemma rows of that program had other settings, and its records name no pass
        for more in (dict(task="long-context-1024-gen256"), dict(runtime="llama.cpp", model_id="google/gemma-4-E2B-it")):
            usual, older = runs(NEW, "usual", "24", **more), runs(OLD, "older", "30", **more)
            self.assertEqual(rl.latest_session(older + usual)[0], usual, more)
        plain = dict(runtime="llama.cpp", model_id="Qwen/Qwen3-0.6B")                     # both programs ran it alike: the newer one stands
        self.assertEqual(rl.latest_session(runs(NEW, "usual", "24", **plain) + runs(OLD, "older", "30", **plain))[0][0]["campaign"], "older")

    def test_a_long_prompt_that_mlx_read_in_other_chunks_is_another_measurement(self):
        def mlx(records, split, tokens=3072):
            return rows([{**r, "runtime": "mlx-swift", "task": f"native-benchmark-{tokens}x256",
                          "conditions": {**r["conditions"], **({"mlxPrefillSplit": split} if split else {})},
                          "metrics": {**r["metrics"], "harnessStamp": STAMP, "promptTokenCount": tokens}} for r in records])
        before, now = mlx(NEW, "1024+1024+1023+1"), mlx(OLD, "768+768+768+767+1")      # OLD's runs are the later ones
        self.assertEqual([{r["harness_stamp"] for r in x} for x in (before, now)], [{STAMP + "+mlx-chunk-1024"}, {STAMP + "+mlx-chunk-768"}])
        self.assertEqual({r["harness_stamp"] for r in mlx(NEW, "1023+1", 1024) + mlx(NEW, "1024", 1024)}, {STAMP})  # rows as they were
        failed = [{**r, "timestamp": "2026-12-23T04:00:00Z"} for r in mlx(OLD[:1], None)]
        for order in (before + now, now + before, before + failed + now):               # in one set of runs: the newest way
            self.assertEqual((round(rl.arm_row(order)["warm"], 2), rl.arm_row(order)["warm_n"]), (60.76, 3))

        def step(old, new):     # from one set of runs to the next
            points = [{"campaign": c, "prompt": "", "harness": regression_watch.harness_of(x), "regime": "warm", "engine": "e",
                       "status": "measured", "vs_prev": {}, "prefill_tps": rl.arm_row(x)["prefill"]} for c, x in (("a", old), ("b", new))]
            regression_watch.link_previous(points, ("prefill_tps",), {"prefill_tps": "higher"})
            return points[1]["vs_prev"]["prefill_tps"]
        self.assertEqual((step(before, now)["pct"], step(before, now)["harness_changed"]), (None, True))
        self.assertEqual((round(step(before, mlx(OLD, "1024+1024+1023+1"))["pct"]), step(before, before)["harness_changed"]), (-40, False))

    def test_a_short_chat_has_the_context_of_the_other_tasks(self):
        runner = self.source("ios/BenchmarkApp/Sources/Benchmark/BenchmarkRunner.swift")
        self.assertIn("static let shortChatContextTokens = 2048", runner)
        self.assertIn("(isShortChat ? Self.shortChatContextTokens : derivedContextTokens)", runner)
        self.assertIn('case .mediaPipe, .llamaCpp: "+chat-ctx-', runner)

    def test_a_sitting_of_the_old_way_keeps_its_number(self):
        a = rl.arm_row(rows(OLD))
        self.assertEqual((a["warm"], a["warm_n"], a["prefill"], a["cold_n"]), (61.0, 3, 610.0, 1))

    def test_the_summary_carries_the_state(self):
        self.assertIn("pass_state", build_summary.DEVICE_FIELDS)
        self.assertEqual([r["pass_state"] for r in rows(NEW[:2] + OLD[:1])], ["first pass", "after a full pass", ""])

    def test_first_tokens_of_two_clocks_never_share_a_median(self):
        def ort(run, first, clock=None, cold=False, **device):
            return {"schemaVersion": 1, "runtime": "onnxruntime-genai-cpu", "engineVersion": "0.17.0", "task": "short-chat",
                    "timestamp": f"2026-12-23T03:00:0{run}Z", "model": {"id": "org/m", "file": "m"},
                    "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS", **device},
                    "conditions": {"firstTokenClock": clock} if clock else {},
                    "provenance": {"harness": "scripts/ortgenai_mac.py"},
                    "metrics": {"coldRun": cold, "promptTokensPerSecond": 100, "decodeTokensPerSecond": 10,
                                "promptTokenCount": 20, "generatedTokenCount": 128, "firstTokenLatencyMS": first}}

        # two launches, each with its cold pass first
        old, new = [ort(i, 200, cold=i == 1) for i in (1, 2, 3)], [ort(i, 260, "call to first text", cold=i == 4) for i in (4, 5, 6)]
        self.assertEqual([r["ttft_clock"] for r in rows(old[:1] + new[:1])], ["prompt pass and first pick", "call to first text"])
        for order in (old + new, new + old):
            self.assertEqual(rl.arm_row(rows(order))["ttft"], 260)
        self.assertEqual(rl.arm_row(rows(old))["ttft"], 200)

    def test_the_clock_of_the_other_programs(self):
        def clock(task="short-chat", system="macOS", harness=None, **metrics):
            r = {"task": task, "metrics": metrics, "provenance": {"harness": harness} if harness else {}}
            return build_summary.first_token_clock(r, {"macOS": "mac", "iOS": "ios"}.get(system, "android"))
        self.assertEqual(clock(streamedChunkCount=9), "call to first text")
        self.assertEqual(clock(system="iOS", streamedChunkCount=9), "call to first text")
        self.assertEqual(clock(harness="scripts/executorch_mac.py"), "call to first text")
        self.assertEqual(clock(harness="scripts/litertlm_npu_mac.py"), "call to first text")
        self.assertIsNone(clock(harness="scripts/another_mac.py"))
        self.assertIsNone(clock(task=TASK, streamedChunkCount=9))
        self.assertIsNone(clock(system="Android", harness="scripts/executorch_mac.py"))

    def source(self, name):
        return (ROOT / name).read_text()

    def test_a_forced_pass_carries_its_first_step(self):
        self.assertIn(("firstStepAtMostMS", "first_step_at_most_ms", float), importer.V1_METRICS)
        for name in ("apple/YardstickCLI/Sources/Yardstick.swift", "ios/BenchmarkApp/Sources/BenchmarkApp.swift"):
            text = self.source(name)
            self.assertEqual((text.count("firstStepAtMostMS:"), text.count(" first_step_at_most_ms=")), (1, 1), name)

    def test_the_app_keeps_the_whole_reply_unless_told_otherwise(self):
        runner = self.source("ios/BenchmarkApp/Sources/Benchmark/BenchmarkRunner.swift")
        self.assertIn('environment["BENCH_FULL_OUTPUT_SAMPLE"] == "0"', runner)
        self.assertNotIn('environment["BENCH_FULL_OUTPUT_SAMPLE"] == "1"', runner)
        self.assertIn("outputSample", json.loads(self.source("schema/result.v1.json"))["properties"])

    def test_the_window_cache_is_the_one_llama_cpps_own_programs_take_unless_told_otherwise(self):
        llama = self.source("ios/BenchmarkApp/Sources/Runtimes/LlamaCppRuntime.swift")
        self.assertIn('static var swaFull: Bool? = ProcessInfo.processInfo.environment["LLAMA_SWA_FULL"].map { $0 == "1" }\n', llama)   # the app has no command line
        self.assertEqual(llama.count("ctxParams.swa_full"), 1)
        self.assertIn("ctxParams.swa_full = Self.swaFull ?? false\n", llama)
        # the stamp names it for a model that has such layers, which is known once the file is read
        self.assertIn("self.slidingWindow = llama_model_n_swa(m) > 0", llama)
        tool = self.source("apple/YardstickCLI/Sources/Yardstick.swift")
        self.assertLess(tool.index("try await llama.loadModel(model)"), tool.index("harnessStamp + (await llama.harnessSuffix)"))
        app = self.source("ios/BenchmarkApp/Sources/BenchmarkApp.swift")   # its forced passes make their own stamp
        self.assertLess(app.index("try await llama.loadModel(model)"), app.index("harness += await llama.harnessSuffix"))

    def imported(self, tail):
        line = ("YARDSTICK_NATIVE_OK runtime=litert-lm run=2 runs=4 cold=0 prefill_tokens=1024 prefill_tok_s=1000 "
                "decode_tokens=256 decode_tok_s=100" + tail)
        fields = dict(kv.split("=", 1) for kv in line.split()[1:])

        def num(key, cast=float):
            return cast(fields[key]) if key in fields else None
        rec = {"fields": fields, "num": num, "model": "org/m", "prefill_cfg": 1024, "decode_cfg": 256}
        return importer.to_schema_v1(rec, Path("console.txt"), LIKE, "2026-12-23T03:00:00Z", 1, "test")["conditions"]

    def test_a_console_line_keeps_what_it_says(self):
        c = self.imported(f" harness={STAMP}{importer.ONE_ENGINE} pass_state=after_a_full_pass "
                          "sampler=model_file:_top-k_20,_top-p_0.95,_temperature_0.6")
        self.assertEqual((c["passState"], c["sampler"]),
                         ("after a full pass", "model file: top-k 20, top-p 0.95, temperature 0.6"))
        self.assertTrue(c["enginePackage"].endswith("; the engine is the released binary"))
        self.assertEqual(self.imported(f" harness={STAMP}"),
                         {"instrument": "test", "launchIndex": 1, "run": 2, "runs": 4})
        self.assertTrue(importer.engine_package(importer.ONE_ENGINE, "built from source").endswith("engineArtifact names"))

    def test_the_app_and_the_readers_use_the_same_words(self):
        runtime = (SOURCES / "Runtimes/MediaPipeRuntime.swift").read_text()
        self.assertEqual(prompt_clock.ONE_ENGINE, importer.ONE_ENGINE)
        self.assertIn(f'"{prompt_clock.ONE_ENGINE}"', runtime)
        self.assertIn(f'"{importer.ENGINE_PACKAGE}"', runtime)
        model = (SOURCES / "Models/BenchmarkResult.swift").read_text()
        words = re.findall(r'case \w+ = "([^"]+)"', model.split("enum PassState")[1].split("\n}\n")[0])
        schema = json.loads((ROOT / "schema/result.v1.json").read_text())["properties"]["conditions"]["properties"]
        self.assertEqual(words, schema["passState"]["enum"])


if __name__ == "__main__":
    unittest.main()

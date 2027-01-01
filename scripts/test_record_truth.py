#!/usr/bin/env python3
"""Device-free checks of scripts/record_truth.py: true records raise no doubt, each planted fault raises its own, and a
fault that one engine is asked about is asked of the other engine too.

  python3 scripts/test_record_truth.py
"""
import os
import copy
import hashlib
import json
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "android" / "bench"))
import parsers  # noqa: E402
import public_files  # noqa: E402
import record_truth as truth  # noqa: E402

PINS = json.loads((ROOT / "android/engine-pins.json").read_text())
REPLY = "1. **Voice commands**: The phone hears you without a network. It answers at once, and nothing leaves the device.\n" * 9
OTHER = "0" * 64     # the sha256 of no file
INT8 = next(k for k in truth.known_files() if k.startswith("c5f39b419192"))     # Qwen3-0.6B.litertlm, 8 bits
DIR = "/data/local/tmp/llmbench"
APPLE = json.loads((ROOT / "scripts/testdata/records/apple-rows.json").read_text())


def litert(place="gpu"):
    """A Galaxy S26 run of LiteRT-LM v0.21.0 on the 1K task, with the lines of its log that are read."""
    build = "v0.21.0-pregpu" if place == "gpu" else "v0.21.0"
    folder, file = f"{DIR}/engines/{build}", "litert-community_Qwen3-0.6B_Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
    log = (f"I0000 00:00:1797967239.281645   13419 litert_lm_lib.cc:917] Choose backend: {place}\n"
           f"model_assets: model_path: {folder}/models/{file}\n"
           + "VERBOSE: Replacing 436 out of 436 node(s) with delegate (LITERT_CL) node, yielding 1 partitions for subgraph 1 (prefill_1024).\n" * (place == "gpu")
           + "BenchmarkInfo:\n  Time to first token: 0.52 s\n    Prefill Turn 1: Processed 1355 tokens in 509.67ms duration.\n"
             "      Prefill Speed: 2658.60 tokens/sec.\n    Decode Turn 1: Processed 256 tokens in 2.614s duration.\n"
             "      Decode Speed: 97.90 tokens/sec.\n")
    return {"runtime": f"litert-lm-{place}", "engineVersion": "v0.21.0", "task": "long-context-1024-gen256",
            "engineArtifact": PINS["litert-lm"][build]["litert_lm_advanced_main_sha256"], "timestamp": "2026-12-22T19:20:48Z",
            "model": {"id": "litert-community/Qwen3-0.6B", "quantization": "INT4 (dynamic, block-32 weights, FP32 act; GPU-graph build 2026-08-04)",
                      "file": file, "sha256": "bf1aba9ce8d963124407353c6aa4cbf72eba78db21ae133de983eac672ce83e0", "bytes": 343490560},
            "device": {"modelIdentifier": "SM-S942Q", "systemName": "Android"},
            "conditions": {"engineBuild": build, "elapsedSeconds": 8.9, "outputTokenBudget": 256, "contextTokens": 2048,
                           "backendRegistered": [f"Choose backend: {place}", "max_tokens: 2048"],
                           "engineCommand": f"LD_LIBRARY_PATH={folder} {folder}/litert_lm_advanced_main --backend={place} --model_path={folder}/models/{file}"},
            "metrics": {"firstTokenLatencyMS": 520.0, "promptTokensPerSecond": 2658.6, "decodeTokensPerSecond": 97.9,
                        "promptTokenCount": 1355, "generatedTokenCount": 256}}, log


def llama():
    """The same phone's llama-cli on its CPU: it prints two speeds, its build and its file, and no token count."""
    file = "unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf"
    log = (f"build      : b13368-7b923e60a\nmodel      : {DIR}/models/{file}\nftype      : Q4_K - Medium\n"
           "\n[ Prompt: 78.0 t/s | Generation: 39.3 t/s ]\n")
    return {"runtime": "llama.cpp", "engineVersion": "b13368", "task": "long-context-1024-gen256", "timestamp": "2026-12-22T19:16:19Z",
            "engineArtifact": PINS["llama.cpp"]["b13368"]["llama_cli_sha256"],
            "model": {"id": "unsloth/Qwen3-0.6B-GGUF", "quantization": "Q4_K_M", "file": file, "bytes": 396705472,
                      "sha256": "ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a"},
            "device": {"modelIdentifier": "SM-S942Q", "systemName": "Android"},
            "conditions": {"elapsedSeconds": 25.0, "outputTokenBudget": 256, "contextTokens": 2048,
                           "engineCommand": f"./llama-cli -m {DIR}/models/{file} -t 4 -c 2048 -n 256 --temp 0 --top-p 1 -st"},
            "metrics": {"promptTokensPerSecond": 78.0, "decodeTokensPerSecond": 39.3}}, log


def iphone():
    """An iPhone's LiteRT-LM record: no sha256, no log; the engine's archive and the run's own clock."""
    return {"runtime": "litert-lm", "engineVersion": "v0.21.0", "task": "long-context-1024-gen256", "timestamp": "2026-12-18T03:00:00Z",
            "engineArtifact": "CLiteRTLM.xcframework.zip@v0.21.0 sha256:" + "ab" * 32,
            "model": {"id": "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32", "primaryFile": "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm",
                      "quantization": "INT4 (dynamic, block-32 weights, FP32 act; GPU-graph build 2026-08-04)"},
            "device": {"modelIdentifier": "iPhone19,2", "systemName": "iOS"}, "parameters": {"maxTokens": 256}, "outputSample": REPLY[:200],
            "metrics": {"firstTokenLatencyMS": 300, "promptTokensPerSecond": 4600.0, "decodeTokensPerSecond": 110.0, "promptTokenCount": 1355,
                        "generatedTokenCount": 256, "totalGenerationTimeSeconds": 2.7}}, None


def asked(record, log, reply=REPLY, floor=1355):
    """{rule: what it says} of one run; a question that cannot be asked is left out."""
    run = truth.Run("r.json", record, log, reply, floor)
    said = {rule: ask(run) for rule, ask in truth.QUESTIONS}
    return {rule: words for rule, words in said.items() if words is not None}


def doubts(*args, **kw):
    return {rule for rule, words in asked(*args, **kw).items() if words}


def timed(runtime="litert-lm-cpu", task="short-chat", **values):
    """Five seconds at the recorded speeds, before setup."""
    metrics = dict(promptTokenCount=128, promptTokensPerSecond=128, generatedTokenCount=32, decodeTokensPerSecond=8, coldRun=True)
    metrics.update(values)
    return truth.Run("mac.jsonl", dict(device={"modelIdentifier": "Mac16,5"}, task=task, runtime=runtime, metrics=metrics))


class RecordTruth(unittest.TestCase):
    def planted(self, made, rule, change, **kw):
        """`change` planted in one true record raises `rule` and nothing else."""
        record, log = made
        self.assertEqual(doubts(record, log), set())
        record = copy.deepcopy(record)
        log = change(record) or log
        self.assertEqual(doubts(record, log, **kw), {rule} if isinstance(rule, str) else rule)

    def test_true_records_raise_no_doubt(self):
        for record, log in (litert(), litert("cpu"), llama(), iphone()):
            self.assertEqual(doubts(record, log), set(), record["runtime"])

    def test_a_file_nobody_has_read(self):
        for made in (litert(), llama()):
            self.planted(made, "file-unknown", lambda r: r["model"].update(sha256=OTHER))
        record, log = llama()
        record["model"].update(sha256=OTHER, bytes=record["model"]["bytes"] // 2)      # half pushed
        self.assertIn("scripts/model_files.py", asked(record, log)["file-unknown"])     # the words say what to do

    def test_another_file_under_the_name(self):
        self.planted(litert(), {"file-name", "file-label"}, lambda r: r["model"].update(sha256=INT8))
        self.planted(llama(), {"file-name", "file-label"}, lambda r: r["model"].update(sha256=INT8))
        # the engine's log opened another file than the row names
        for made in (litert(), llama()):
            self.planted(made, "file-name", lambda r, log=made[1]: log.replace("Qwen3-0.6B", "Qwen3-1.7B"))

    def test_a_model_that_is_a_whole_repository(self):
        # an MLX row names no file; the record may name the folder that the repository was copied into
        sha, repo = next((sha, entry["read_from"]) for sha, entry in truth._json("models/file-bits.json").items()
                         if entry["read_from"].count("/") == 1)
        for model in ({"id": repo}, {"id": repo, "file": repo.split("/")[1]}):
            run = truth.Run("a.json", {"runtime": "mlx-swift", "model": {**model, "sha256": sha}})
            self.assertEqual(truth.file_name(run), "", model)
        other = truth.Run("a.json", {"runtime": "mlx-swift", "model": {"id": "org/another", "sha256": sha}})
        self.assertIn("the row names org/another/", truth.file_name(other))

    def test_a_model_that_no_repository_holds(self):
        # Core AI and exports of our own: the record names the id of its row, and models/public-files.tsv has that id for the same bytes
        named = {name: line["sha256"] for line in public_files.load(public_files.TABLE)[0].values()
                 for name in line["run_as"].split(", ") if name.count("/") == 1}
        self.assertIn("core-ai/gemma4-e4b-stock-ctx2048", named)
        for name, sha in named.items():
            run = truth.Run("a.json", {"runtime": "core-ai", "model": {"id": name, "sha256": sha}})
            self.assertEqual(truth.file_name(run) or "", "", name)
        sha = named["core-ai/gemma4-e4b-stock-ctx2048"]
        for name in ("core-ai/gemma4-e2b-stock-ctx2048", "core-ai/gemma4-e4b"):
            other = truth.Run("a.json", {"runtime": "core-ai", "model": {"id": name, "sha256": sha}})
            self.assertIn(f"the row names {name}/", truth.file_name(other))

    def test_mlx_granite_fetched_without_merges(self):
        repo = "mlx-community/granite-4.0-350m-8bit"
        whole = "41e6cfa4569045dc534096e6687e81b5ca5ab891010dcb2a9a1f05aadd907a86"
        fetched = "776e29ea8a3a01c29ceaecfecfe489bc203aa6e113ac1ec68ac65836c08efe7e"
        self.assertEqual(truth.known_files()[fetched], truth.known_files()[whole])
        for name in ("", repo.split("/")[1]):
            model = {"id": repo, "file": name, "quantization": "Q8", "sha256": fetched}
            run = truth.Run("a.json", {"runtime": "mlx-swift", "model": model})
            self.assertEqual((truth.file_known(run), truth.file_name(run), truth.file_label(run)), ("", "", ""))
            model["sha256"] = OTHER
            self.assertIn("has other bytes than before", truth.file_known(run))

    def test_a_windows_path_in_the_log(self):
        # LiteRT-LM prints C:\\Users\\..., llama-bench's json doubles each backslash; the check runs on a Mac or on Linux
        for (record, log), sep in ((litert(), "\\"), (llama(), "\\\\")):
            for path in {a or b for a, b in truth.MODEL_IN_LOG.findall(log)}:
                log = log.replace(path, sep.join(("C:", "Users", "USER", "models", path.rsplit("/", 1)[-1])))
            self.assertIn("C:" + sep, log)
            self.assertEqual(doubts(record, log), set(), record["runtime"])
            self.planted((record, log), "file-name", lambda r, log=log: log.replace("Qwen3-0.6B", "Qwen3-1.7B"))

    def test_the_label_names_other_bits(self):
        self.planted(litert(), "file-label", lambda r: r["model"].update(quantization="INT8 (dynamic_wi8_afp32)"))

    def test_apple_file_labels(self):
        for key in ("iphone-mlx", "mac-mlx", "iphone-onnx"):
            with self.subTest(key=key):
                record = APPLE[key]
                wrong = record["model"]["quantization"].replace("4", "8", 1)
                self.planted((record, None), "file-label", lambda r: r["model"].update(quantization=wrong))
                self.assertEqual(truth.file_label(truth.Run(key, record)), "")

    def test_whole_width_of_the_body(self):
        for label in ("body 16-bit", "BoDy 16Bit", "int16", "Fp16", "BF16", "mLx-Affine-16Bit-g64", "q16", "16BIT"):
            with self.subTest(label=label):
                self.planted((APPLE["iphone-mlx"], None), "file-label", lambda r: r["model"].update(quantization=label))
        for label in ("Int16 + int8 mixed", "fp16"):
            self.planted((APPLE["iphone-onnx"], None), "file-label", lambda r: r["model"].update(quantization=label))

    def test_component_widths(self):
        for key, wrong in (("iphone-mlx", "BODY 4-BIT; Embedding 16-bit"), ("iphone-onnx", "int4 + INT4 mixed")):
            with self.subTest(key=key):
                self.planted((APPLE[key], None), "file-label", lambda r: r["model"].update(quantization=wrong))

    def test_component_needs_agreement(self):
        for key, wrong, part, bits in (("iphone-mlx", "body 4-bit; embedding 8-bit", "embedding", "4"),
                                       ("iphone-onnx", "int4 + int4 mixed", "body", "8")):
            run = truth.Run("model", copy.deepcopy(APPLE[key]))
            run.model["quantization"] = wrong
            if part == "body":
                run.model["primaryFile"] = os.path.dirname(run.model["primaryFile"])
            groups = {"body": {"widths": {"4": 1.0}}}
            with self.subTest(key=key), patch.dict(truth.files_by_name(), {run.file: truth.files_by_name()[run.file] | {OTHER}}), \
                    patch.dict(truth.known_files(), {OTHER: {"bits": {"groups": groups}}}):
                self.assertIsNone(truth.file_label(run))
                for other in ("6", bits):
                    groups[part] = {"widths": {"4": 0.7, other: 0.3} if part == "body" else {other: 1.0}}
                    self.assertEqual(bool(truth.file_label(run)), other == bits)

    def test_mlx_snapshot_and_unknown_bits(self):
        record = copy.deepcopy(APPLE["iphone-mlx"])
        model = record["model"]
        record["runtime"] = "mlx-lm"
        model.update(file=model["id"] + "/rev", hfRevision="rev", quantization="mlx-affine-4bit-g64-+30-layer-overrides")
        self.assertEqual(truth.file_label(truth.Run("model", record)), "")
        model["quantization"] = "mlx-affine-8bit-g64"
        self.assertTrue(truth.file_label(truth.Run("model", record)))
        model["sha256"] = OTHER
        self.assertIsNone(truth.file_label(truth.Run("model", record)))
        unknown = copy.deepcopy(APPLE["iphone-onnx"])
        unknown["model"]["primaryFile"] = "unknown/genai_config.json"
        self.assertIsNone(truth.file_label(truth.Run("model", unknown)))

    def test_iphone_speeds_ten_times_too_high(self):
        for key in ("iphone-litert", "iphone-mlx"):
            with self.subTest(key=key):
                record = APPLE[key]
                sound = [truth.Run(key, record, reply=REPLY) for _ in range(3)]
                # One slow launch does not condemn a row.
                late = copy.deepcopy(record)
                late["metrics"]["totalGenerationTimeSeconds"] *= 100
                sound.append(truth.Run(key, late, reply=REPLY))
                fast = copy.deepcopy(record)
                for name in ("promptTokensPerSecond", "decodeTokensPerSecond",
                             "promptTokensPerSecondWallClock", "decodeTokensPerSecondWallClock"):
                    if name in fast["metrics"]: fast["metrics"][name] *= 10
                fast["metrics"]["firstTokenLatencyMS"] /= 10
                planted = [truth.Run(key, fast, reply=REPLY) for _ in range(3)]
                found, _ = truth.doubts({"sound": sound, "fast": planted})
                self.assertEqual([(rule, runs) for rule, _, runs in found], [("speed-clock", planted)])
                self.assertIn("10.0", found[0][1])
                self.assertIn("times as long", found[0][1])
                self.assertIn("limit 2 plus 0.1 s", found[0][1])

    def test_clock_allowances(self):
        # Five seconds of work. MLX-LM starts after loading, and the old app drained even warm passes.
        for run, clock, boundary in (
                (timed("mlx-lm", harnessStamp="mlx-lm-mac-v2-first-text", modelLoadSeconds=120,
                       promptTokensPerSecond=None, prefillTokensPerSecond=128), "launchWallSeconds", 10.1),
                (timed("executorch-mlx", loadTimeSeconds=0), "launchWallSeconds", 30.5),
                (timed(harnessStamp="2026-07-30-protocol-r4+litert-cap-drain", coldRun=False), "totalGenerationTimeSeconds", 65.5)):
            with self.subTest(runtime=run.runtime):
                run.metrics[clock] = boundary
                self.assertEqual(truth.too_long([run]), "")
                run.metrics[clock] += 0.01
                self.assertTrue(truth.too_long([run]))

    def test_clock_scope(self):
        # Even a cold pass can have a generation-only clock.
        for run in (timed(totalGenerationTimeSeconds=15),
                    timed(task="native-benchmark-128x32", wallSeconds=15, loadTimeSeconds=120,
                          harnessStamp="r4+litert-one-engine"),
                    timed("onnxruntime-genai-cpu", totalGenerationTimeSeconds=15, elapsedSeconds=135, loadTimeSeconds=120)):
            self.assertIn("limit 2", truth.too_long([run]) or "")
        self.assertFalse(truth.too_long([timed("onnxruntime-genai-cpu", totalGenerationTimeSeconds=5,
                                              elapsedSeconds=125, loadTimeSeconds=120)]))
        for runtime, clock in (("onnxruntime-genai-cpu", "elapsedSeconds"), ("executorch-mlx", "launchWallSeconds")):
            self.assertIsNone(truth.too_long([timed(runtime, **{clock: 125})]))
            self.assertEqual(truth.too_long([timed(runtime, loadTimeSeconds=120, **{clock: 125})]), "")
            self.assertTrue(truth.too_long([timed(runtime, loadTimeSeconds=120, **{clock: 170})]))

    def test_what_the_older_clocks_include(self):
        # Without the one-engine stamp even a warm native pass built a new engine.
        run = timed(task="native-benchmark-128x32", coldRun=False, wallSeconds=125)
        self.assertIsNone(truth.too_long([run]))
        run.metrics["loadTimeSeconds"] = 120
        self.assertEqual(truth.too_long([run]), "")
        run.metrics["wallSeconds"] = 170
        self.assertIn("limit 6", truth.too_long([run]))
        # Before the engine cap, the app kept draining tokens after it stopped counting.
        run = timed(totalGenerationTimeSeconds=60, harnessStamp="2026-07-30-protocol-r4")
        self.assertEqual(truth.too_long([run]), "")
        run.metrics["harnessStamp"] += "+litert-cap-engine-kvfilter-off"
        self.assertIn("limit 2", truth.too_long([run]))

    def test_mixed_clocks(self):
        slow = timed(totalGenerationTimeSeconds=15)
        wall = timed(wallSeconds=5, harnessStamp="r4+litert-one-engine")
        for runs in ([slow, wall, wall], [wall, wall, slow]):
            self.assertIn("limit 2", truth.too_long(runs) or "")
        launch = timed(launchWallSeconds=170, loadTimeSeconds=120)
        fast = timed(totalGenerationTimeSeconds=5)
        self.assertTrue(truth.too_long([fast, fast, launch]))

    def test_short_reply_has_fixed_overhead(self):
        for overhead, held in ((0.06, False), (0.3555, True)):
            run = timed("mlx-swift", promptTokenCount=19, promptTokensPerSecond=2000, generatedTokenCount=3,
                        decodeTokensPerSecond=100, totalGenerationTimeSeconds=0.0395 + overhead)
            self.assertEqual(bool(truth.too_long([run] * 3)), held)

    def test_clock_must_time_one_text_answer(self):
        for task in ("endurance-chat-30m", "vl-describe-catcouch-gen64", "asr-rtf-librispeech-82s", "tts-rtf-libri1272-2sent"):
            with self.subTest(task=task):
                run = timed(task=task, promptTokenCount=384, promptTokensPerSecond=1000, generatedTokenCount=384,
                            decodeTokensPerSecond=40, totalGenerationTimeSeconds=166.784)
                self.assertIsNone(truth.too_long([run]))
        # The whole process time is copied into every record of a multi-pass launch.
        launch = timed("executorch-mlx", launchWallSeconds=45, loadTimeSeconds=5, harnessStamp="executorch-mac-v1+passes")
        self.assertIsNone(truth.too_long([launch] * 8))

    def test_missing_clock_even_when_first_token_is_known(self):
        record = copy.deepcopy(APPLE["iphone-mlx"])
        metrics = record["metrics"]
        metrics["generationWallSeconds"] = metrics.pop("totalGenerationTimeSeconds")
        phone = truth.Run("ios.json", record)
        mac = timed("litert-lm-npu", firstTokenLatencyMS=1000)
        found, unknown = truth.doubts({"phone": [phone], "mac": [mac], "android": [truth.Run("a", *litert())]})
        self.assertNotIn("speed-clock", [rule for rule, _, _ in found])
        self.assertEqual({key[1:]: n for key, n in unknown.items() if key[0] == "speed-clock"},
                         {("ios", "mlx-swift"): 1, ("mac", "litert-lm-npu"): 1})
        self.assertEqual(unknown["speed-time", "ios", "mlx-swift"], 0)

    def test_another_engine_under_the_stamp(self):
        old = PINS["litert-lm"]["v0.19.0-pregpu"]["litert_lm_advanced_main_sha256"]
        self.planted(litert(), "engine-file", lambda r: r.update(engineArtifact=old))
        self.planted(llama(), "engine-file", lambda r: r.update(engineArtifact=PINS["llama.cpp"]["b8999"]["llama_cli_sha256"]))
        self.planted(iphone(), "engine-file", lambda r: r.update(engineArtifact="CLiteRTLM.xcframework.zip@v0.19.0 sha256:" + "cd" * 32))
        # llama.cpp's launcher is the same file in every build: only its log tells the builds apart
        self.planted(llama(), "engine-log", lambda r: llama()[1].replace("b13368", "b11721"))
        self.planted(litert(), "engine-log", lambda r: r["conditions"].update(
            engineCommand=r["conditions"]["engineCommand"].replace("v0.21.0-pregpu", "v0.19.0-pregpu")))

    def test_another_processor_than_the_rows(self):
        self.planted(litert(), "engine-place", lambda r: r["conditions"].update(backendRegistered=["Choose backend: cpu"]))
        self.planted(litert("cpu"), "engine-place", lambda r: r["conditions"].update(backendRegistered=["Choose backend: gpu"]))
        self.planted(litert(), "engine-place", lambda r: litert()[1].replace("436 out of", "300 out of"))
        for half in ("on", "off"):      # with and without a helper model: the name of the arm goes on after the processor
            self.planted(litert(), "engine-place", lambda r: r.update(runtime=f"litert-lm-gpu-drafter-{half}", conditions={**r["conditions"], "backendRegistered": ["Choose backend: cpu"]}))
        gpu, log = llama()
        gpu.update(runtime="llama.cpp-gpu", engineVersion="b13368-snapdragon", engineArtifact="")
        gpu["conditions"]["backendRegistered"] = ['llama-bench json: {"devices": "GPUOpenCL", "backends": "OpenCL,HTP", "n_gpu_layers": 99}']
        self.planted((gpu, log), "engine-place", lambda r: r["conditions"].update(
            backendRegistered=['llama-bench json: {"devices": "CPU", "backends": "CPU", "n_gpu_layers": 0}']))
        self.planted((gpu, log), "engine-place", lambda r: r["conditions"].update(backendRegistered=["load_tensors: offloaded 12/29 layers to GPU"]))

    def test_speeds_in_another_unit(self):
        # milliseconds a token for tokens a second
        self.planted(litert(), {"speed-log", "speed-time"}, lambda r: r["metrics"].update(decodeTokensPerSecond=10.21))
        self.planted(llama(), "speed-log", lambda r: r["metrics"].update(decodeTokensPerSecond=25.4))
        self.planted(iphone(), "speed-time", lambda r: r["metrics"].update(decodeTokensPerSecond=9.09))
        # a thousand times too fast, printed so by the engine itself
        self.planted(litert(), "speed-time", lambda r: r["metrics"].update(decodeTokensPerSecond=97900.0) or litert()[1].replace("97.90", "97900.0"))
        self.planted(llama(), "speed-time", lambda r: r["metrics"].update(decodeTokensPerSecond=39300.0) or llama()[1].replace("39.3", "39300.0"))
        # the first token in seconds
        for made in (litert(), iphone()):
            self.planted(made, "speed-time", lambda r: r["metrics"].update(firstTokenLatencyMS=r["metrics"]["firstTokenLatencyMS"] / 1000))
        for made in (litert(), llama(), iphone()):
            self.assertIn("speed-time", doubts({**made[0], "metrics": {**made[0]["metrics"], "decodeTokensPerSecond": -1}}, made[1]))

    def test_a_speed_the_memory_cannot_deliver(self):
        """Asked too of a file that the Hub has replaced under its name: the record's sha256 says which content ran."""
        record = litert()[0]
        record["model"].update(id="litert-community/gemma-4-E2B-it-litert-lm", file="gemma-4-E2B-it.litertlm",
                               sha256="3bbd6af6e175fec302cf1a0ebbbf13a0dd15a446215e20abec980042d9f27415")
        del record["conditions"]["elapsedSeconds"], record["metrics"]["promptTokensPerSecond"]
        for speed, said in ((50.0, ""), (200.0, "200 tokens a second would read 1.8 times what this device's memory can deliver")):
            record["metrics"].update(decodeTokensPerSecond=speed)
            self.assertEqual(asked(record, "").get("speed-time"), said)

    def test_the_speeds_of_a_launch_of_two_replies(self):
        """A phone's launch of llama.cpp replies twice, and its server prints the speeds of each reply."""
        folder = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(folder, "android/bench/testdata/llama/two-pass-b13368-stories260k-short-chat.console.txt")) as fh:
            log = fh.read()
        record, _ = llama()
        record["conditions"]["countedPass"] = 2
        replies = [one["metrics"] for one in truth.parsers.parse_llama_two_pass(log)[0]]
        self.assertEqual(len(replies), 2)
        for reply in replies:
            record["metrics"] = {k: reply[k] for k in ("promptTokensPerSecond", "decodeTokensPerSecond")}
            self.assertEqual(asked(record, log)["speed-log"], "")
        record["metrics"]["decodeTokensPerSecond"] = 3 * max(reply["decodeTokensPerSecond"] for reply in replies)
        self.assertIn("in the engine's log", asked(record, log)["speed-log"])

    def test_a_speed_written_as_text(self):
        for made in (litert(), llama(), iphone()):
            self.planted(made, "speed-time", lambda r: r["metrics"].update(decodeTokensPerSecond="97,90"))

    def test_android_times_the_second_answer_after_the_measured_rest(self):
        for runtime in ("litert-lm-cpu", "llama.cpp-gpu"):
            def run(start, **fields):
                return truth.Run("", {"runtime": runtime, "task": "long-context-1024-gen256",
                                      "device": {"systemName": "Android"},
                                      "conditions": {"passStartedAt": start, **fields},
                                      "metrics": {"promptTokenCount": 1200, "promptTokensPerSecond": 400,
                                                  "generatedTokenCount": 200, "decodeTokensPerSecond": 40}})
            first = run("2026-01-01T23:59:30.250Z")
            second = run("2026-01-02T00:01:40.750Z", elapsedSeconds=140, loadSeconds=1.5,
                         restBeforeSecondPassSeconds=120, restBeforePassSeconds=121)
            def check():
                return truth.android_pass_time(first, second)
            self.assertEqual(check(), (truth.ANDROID_SHORT, ""))
            # After the requested rest the interval leaves 10.5 seconds, independent of the second answer.
            for rate, need in ((20, "13.00"), (50, "7.00")):
                first.metrics["decodeTokensPerSecond"] = rate
                self.assertIn(f"need {need} s for the first answer, but the launch clock leaves 10.50 s", check()[1])
            first.metrics["decodeTokensPerSecond"] = 40
            for seconds in (138, 146):
                second.conditions["elapsedSeconds"] = seconds
                self.assertIn("need 8.00 s", check()[1])
            second.conditions["elapsedSeconds"] = 140
            second.metrics["decodeTokensPerSecond"] = 120
            self.assertIn("leaves 8.00 s", check()[1])
            for start in (None, "bad", "2026-01-01"):
                first.conditions["passStartedAt"] = start
                self.assertIn("passStartedAt", check()[1])

    def test_a_speed_the_runs_own_clock_does_not_allow(self):
        """The runner's clock runs from the prompt to the last token: a tenth is more than it strays, a second is far too much."""
        self.planted(iphone(), "speed-time", lambda r: r["metrics"].update(decodeTokensPerSecond=121.0, totalGenerationTimeSeconds=2.2))
        self.planted(iphone(), "speed-time", lambda r: r["metrics"].update(totalGenerationTimeSeconds=2.3))

    def test_mlx_prefill_must_fit_the_run(self):
        run = timed("mlx-lm", "native-benchmark-128x32", wallSeconds=5, firstTokenLatencyMS=1000)
        run.metrics["prefillTokensPerSecond"] = run.metrics.pop("promptTokensPerSecond")
        self.assertEqual(truth.speed_time(run), "")
        run.metrics.update(prefillTokensPerSecond=16, firstTokenLatencyMS=8000)
        self.assertIn("whole run", truth.speed_time(run) or "")

    def test_the_label_of_a_file_known_by_its_name_only(self):
        asked = 0
        for runtime, model, right, wrong in (
                ("mlx-swift", {"id": "mlx-community/Qwen3-0.6B-4bit"}, "Q4", "Q8"),
                ("litert-lm", {"id": "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32", "primaryFile": iphone()[0]["model"]["primaryFile"]}, "INT4", "INT8")):
            def say(label):
                return truth.file_label(truth.Run("r.json", {"runtime": runtime, "model": {**model, "quantization": label}}))
            if say(right) is None: continue     # no list knows this file's bits
            asked += 1
            self.assertEqual(say(right), "")
            self.assertIn("most weights of the file have 4 bits", say(wrong))
        self.assertGreater(asked, 0)
        self.assertIsNone(truth.file_label(truth.Run("r.json", {"runtime": "x", "model": {"id": "nobody/knows", "quantization": "Q4"}})))

    def test_memory_in_another_unit(self):
        record, log = iphone()
        record["device"]["physicalMemoryMB"] = 11700
        record["metrics"]["memoryMedianMB"] = 1450.0
        self.planted((record, log), "memory-size", lambda r: r["metrics"].update(memoryMedianMB=1450.0 * 1024))

    def test_two_clocks_of_one_cell(self):
        def cell(runtime, own=(4600.0, 110.0), clock=(4500.0, 109.0), tokens=1355, **over):
            out = []
            for i in range(4):
                r = iphone()[0]
                r.update({"runtime": runtime, "timestamp": f"2026-12-18T03:0{i}:00Z", **over})
                r["metrics"].update(coldRun=i == 0, promptTokenCount=tokens, **dict(zip(("promptTokensPerSecond", "decodeTokensPerSecond"), own)),
                                    **dict(zip(("promptTokensPerSecondWallClock", "decodeTokensPerSecondWallClock"), clock)))
                out.append(truth.Run("r.json", r))
            return out
        for runtime in ("litert-lm", "llama.cpp", "mlx-swift", "core-ai", "onnxruntime-genai-cpu"):
            self.assertEqual(truth.two_clocks(cell(runtime)), [], runtime)
            self.assertIn("reply speed 220 by the engine's clock, 109 by the runner's", truth.two_clocks(cell(runtime, own=(4600.0, 220.0)))[0])
            self.assertIn("prompt speed 6700 by the engine's clock", truth.two_clocks(cell(runtime, own=(6700.0, 110.0)))[0])
        self.assertEqual(truth.two_clocks(cell("litert-lm", own=(6700.0, 110.0), tokens=19)), [])       # 19 tokens give no steady prompt speed
        # beside an order the prompt is left to the order, which knows the first reply steps; the reply is not
        for own, said in (((6700.0, 110.0), []), ((4600.0, 220.0), ["reply speed 220 by the engine's clock, 109 by the runner's (2.02 times)"])):
            runs = cell("litert-lm", own=own)
            for run in runs: run.ordered = True
            self.assertEqual(truth.two_clocks(runs), said)
        # 64 rounds of 4 tokens with a helper model are 64 texts after the first: 50 texts a second are 200 tokens
        for helper, said in ((4, []), (0, ["reply speed 200 by the engine's clock, 50 by the runner's (4.00 times)"])):
            runs = cell("litert-lm-drafter-on", own=(4600.0, 200.0), clock=(4500.0, 50.0))
            for run in runs:
                run.metrics.update(generatedTokenCount=257, streamedChunkCount=65)
                run.conditions["drafter"] = {"guessedTokens": helper}
            self.assertEqual(truth.two_clocks(runs), said)
        one = cell("litert-lm")
        one[2].metrics["decodeTokensPerSecond"] = 200.0       # one pass of three is the median's to leave out
        self.assertEqual(truth.two_clocks(one), [])
        # llama.cpp's prompt clock before the app was repaired is marked, and that speed is in no number
        self.assertEqual(truth.two_clocks(cell("llama.cpp", own=(6700.0, 110.0), timestamp="2026-11-18T03:00:00Z")), [])

    def test_the_first_token_of_a_machine_that_reads_very_fast(self):
        """1,000 tokens at 50,000 a second take 20 ms. A first text after 60 ms is honest where a step of the reply takes 10. A sitting is held for a look."""
        def run(first, cold=False, **more):
            r = iphone()[0]
            r["metrics"].update(coldRun=cold, promptTokenCount=1000, promptTokensPerSecond=50000.0, decodeTokensPerSecond=100.0, generatedTokenCount=256,
                                firstTokenLatencyMS=first)
            return truth.speed_time(truth.Run("r.json", r, **more)).startswith("the first token after")
        for first, held, refused in ((25, False, False), (60, True, False), (255, True, False), (265, True, True), (9, True, True)):
            self.assertEqual((run(first), run(first, ordered=True)), (held, refused), first)
        # a first pass is in no number that is ordered, and a real one may show its first text later still; its prompt speed cannot be too low either way
        self.assertEqual((run(400, cold=True), run(400, cold=True, ordered=True), run(9, cold=True, ordered=True)), (True, False, True))
        self.assertEqual(truth.prompt_clock.latest_first_text(.02, 100), .26)

    def test_a_cut_prompt(self):
        """A third of the prompt at 1.6 times the speed: the launch is over 14 seconds sooner."""
        def cut(r):
            r["metrics"]["promptTokensPerSecond"] = 124.8
            r["conditions"]["elapsedSeconds"] = 11.0
            return llama()[1].replace("78.0", "124.8")
        self.planted(llama(), "prompt-cut", cut)

    def test_a_cut_reply(self):
        for made in (litert(), llama()):
            self.planted(made, "reply-cut", lambda r: r["metrics"].update(generatedTokenCount=40) if "generatedTokenCount" in r["metrics"] else None,
                         reply=REPLY[:190])
        self.planted(litert(), "reply-count", lambda r: None, reply=REPLY[:190])      # 256 counted, 190 letters there
        # llama-cli prints the start of the prompt before the reply: that is no part of the reply's length
        self.planted(llama(), "reply-cut", lambda r: None, reply="[1] Lorem ipsum dolor sit amet. " * 30 + " ... (truncated)\n" + REPLY[:190])
        # a launch past its budget counted its hidden thinking: gen-budget reads that, the reply's length says nothing
        past, log = litert()
        past["metrics"].update(generatedTokenCount=849)
        self.assertFalse({"reply-cut", "reply-count"} & set(asked(past, log, reply=REPLY[:595])))
        # a model that ends its answer early has not been cut
        early, log = litert()
        early["metrics"]["generatedTokenCount"] = 40
        self.assertEqual(doubts(early, log, reply=REPLY[:112]), set())

    def test_the_engine_says_that_a_reply_ended_by_itself(self):
        """A short reply may end with anything. Where the engine says that the model ended it, it is whole; where it says that a limit did, a
        sentence has to be through; where it says nothing, or the runner only counted its tokens, the last line has to look like an end."""
        said, _ = llama()
        said["conditions"]["engineCommand"] = "./llama-server -c 2048 --temp 0"
        for end, looks in (("\n- Answers without a network", True), ("\n3. Costs nothing after the download", False), (" Have a good day \U0001F642", True),
                           ("\n端末の中で動く", True), (" The sum is 42", False), ("\n```python\ntotal = 4", False), ("\nIt also works on", False)):
            reply = REPLY[:112] + end
            for stop, cut in (("stop", False), ("length", True), (None, not looks)):
                metrics, text, flags = parsers.parse_llama_server(json.dumps({
                    "choices": [{"finish_reason": stop, "message": {"content": reply}}],
                    "timings": {"prompt_n": 1355, "predicted_n": 40, "prompt_per_second": 78.0, "predicted_per_second": 39.3, "prompt_ms": 17372.0}}))
                self.assertEqual((metrics.get("stopReason"), text), (stop, reply))
                for runtime in ("llama.cpp", "llama.cpp-gpu", "onnxruntime-genai-cpu"):
                    with self.subTest(end=end, stop=stop, runtime=runtime):
                        self.assertEqual(truth.reply_whole(truth.Run("r.json", dict(said, runtime=runtime, metrics=metrics), reply=reply)) != "", cut)
            counted, log = litert()
            counted["metrics"].update(generatedTokenCount=40, stopReason="stop")
            self.assertEqual(doubts(counted, log, reply=reply), set() if looks else {"reply-cut"})
        # the engine's word is about the end only: tokens that were counted and are not there stay a fault
        said["metrics"].update(generatedTokenCount=200, stopReason="stop")
        self.assertIn("200 tokens counted, but the reply has 112 letters", truth.reply_whole(truth.Run("r.json", said, reply=REPLY[:112])))

    def of_each_engine(self, reply):
        """The verdict on one reply of 38 tokens: llama.cpp says that the model ended it, LiteRT-LM and ExecuTorch say nothing."""
        found = {}
        for runtime, says in (("llama.cpp", {"stopReason": "stop"}), ("litert-lm-cpu", {}), ("executorch-xnnpack", {})):
            record, _ = litert()
            record.update(runtime=runtime)
            record["metrics"] = {**record["metrics"], "generatedTokenCount": 38, **says}
            found[runtime] = truth.reply_whole(truth.Run("r.json", record, reply=reply))
        return found

    def test_one_whole_reply_has_one_verdict_whichever_engine_wrote_it(self):
        intro = "On-device AI helps in three ways, and none of them needs a server or an account:"
        three = ("Privacy: the text stays on the phone", "Speed: no round trip to a server", "Offline use: it works without a network")
        for lines in (*([f"{mark(n)}{line}" for n, line in enumerate(three, 1)] for mark in (
                          lambda n: f"{n}. ", lambda n: f"{n}) ", lambda n: "- ", lambda n: "* ", lambda n: "\u2022 ", lambda n: "**Way** ")),
                      ["- **Privacy.** The text stays on the phone.", "## What it needs"], ["1. Private", "2. Fast", "", "Good luck \U0001F642"], ["Ready \u2705"], ["Take care \u2764\ufe0f"],
                      ["| Way | Server |", "|---|---|", "| Offline | none |"], ["```", "total = 4", "```"], ["It works."],
                      ["端末の中で動く"], ["无需联网即可回答"], ["ทำงานได้โดยไม่ต้องใช้อินเทอร์เน็ต"], ["1. 端末の中で動く", "2. 通信が要らない"]):
            with self.subTest(end=lines[-1]):
                found = self.of_each_engine("\n".join([intro, *lines]))
                self.assertEqual(set(found.values()), {""}, found)

    def test_a_reply_that_breaks_off_is_a_doubt_where_the_engine_says_nothing(self):
        intro = "On-device AI helps in three ways, and none of them needs a server or an account."
        for lines in (["It also works on"], ["1. Privacy: the text stays on the phone.", "2. Speed: no round trip.", "3. Offline use: it works on"],
                      ["- Privacy: the text stays on the phone. It also"], ["| Way | Server |", "|---|---|", "| Offline"], ["```python", "total = 4"], ["```python", "total = 4", "# and the rest"],
                      ["1. 端末の中で動きます。", "2. 通信が要ら"], ["The sum is 42"], ["1. Private", "2. **Offl"], ["端末の中で動\ufffd"], ["Take care \U0001F468\u200d"]):
            with self.subTest(end=lines[-1]):
                found = self.of_each_engine("\n".join([intro, *lines]))
                self.assertEqual({k: v[:29] for k, v in found.items()}, {"llama.cpp": "", **dict.fromkeys(("litert-lm-cpu", "executorch-xnnpack"), "the reply stops in the middle")})

    def test_a_sample_that_is_the_whole_reply(self):
        """Most runners keep the first 200 letters of a reply as outputSample, a Linux run keeps all of it. The checksum of the whole reply
        tells the two apart: only a reply that is all there can be told from a cut one."""
        whole = REPLY[:112] + "\nIt also works on"
        for checksum_of, sample, said in ((whole, whole, "the reply stops in the middle"), (whole + " network.", whole, None), (None, whole, None)):
            with self.subTest(checksum_of=checksum_of):
                record, _ = llama()
                record.update(device={"systemName": "Linux"}, platform="linux", outputSample=sample)
                record["metrics"].update(generatedTokenCount=40, stopReason="length")
                if checksum_of:
                    record["conditions"]["textOutputSHA256"] = hashlib.sha256(checksum_of.encode()).hexdigest()
                found = truth.reply_whole(truth.Run("", record, reply=sample))
                self.assertIn(said, found) if said else self.assertIsNone(found)

    def test_a_reply_of_the_mac_or_the_iphone(self):
        """Their runners store the first 200 letters: a shorter reply is a whole one, and none at all cannot be read."""
        def say(reply, **over):
            record = iphone()[0]
            record["metrics"].update(over)
            return truth.reply_whole(truth.Run("r.json", record, reply=reply))
        self.assertEqual(say(REPLY[:200]), "")
        self.assertIn("256 tokens counted, but the reply has 61 letters", say(REPLY[:61]))
        self.assertEqual(say(REPLY[:61], generatedTokenCount=20), "")        # a short answer
        self.assertIn("no reply is stored", say(None))
        self.assertIsNone(say(""))      # an empty one: the text screen reads that

    def test_a_change_in_the_middle(self):
        for made, engine in ((litert(), PINS["litert-lm"]["v0.19.0-pregpu"]["litert_lm_advanced_main_sha256"]), (llama(), OTHER)):
            launches = [copy.deepcopy(made[0]) for _ in range(3)]
            for i, r in enumerate(launches): r["timestamp"] = f"2026-12-22T19:{20 + i}:00Z"
            runs = [truth.Run("r.json", r) for r in launches]
            self.assertEqual(truth.changed_midway(runs), [])
            launches[2]["engineArtifact"] = engine
            self.assertIn("the engine changed in the middle", truth.changed_midway(runs)[0])
            launches[2].update(engineArtifact=launches[0]["engineArtifact"])
            launches[1]["model"]["sha256"] = OTHER
            self.assertIn("the model file changed in the middle", truth.changed_midway(runs)[0])

    def test_two_forms_that_the_list_names_run_in_turns(self):
        first = PINS["litert-lm"]["v0.19.0-pregpu"]["litert_lm_advanced_main_sha256"]
        def said(files, beside):
            launches = [copy.deepcopy(litert()[0]) for _ in files]
            for i, (r, file) in enumerate(zip(launches, files)):
                r.update(timestamp=f"2026-12-22T19:{20 + i}:00Z", engineArtifact=file)
            return truth.changed_midway([truth.Run("r.json", r, beside=word) for r, word in zip(launches, beside)])
        turns = [first, OTHER, OTHER, first]
        self.assertEqual(said(turns, ["two-builds"] * 4), [])
        self.assertIn("the engine changed in the middle", said(turns, [""] * 4)[0])                 # nobody named it
        self.assertIn("the engine changed in the middle", said([first, first, OTHER, OTHER], ["two-builds"] * 4)[0])        # swapped once
        self.assertIn("the engine changed in the middle", said([*turns, "c" * 64], ["two-builds"] * 5)[0])                  # a third file
        self.assertEqual(said([first, *turns, first], ["", *["two-builds"] * 4, ""]), [])           # the launches without the word are a row of their own
        self.assertIn("the engine changed in the middle", said([first, *turns, OTHER], ["", *["two-builds"] * 4, ""])[0])

    def test_two_forms_differ_in_the_engine_or_in_the_file(self):
        first = PINS["litert-lm"]["v0.19.0-pregpu"]["litert_lm_advanced_main_sha256"]
        def runs(engines, files, builds=None, beside="two-builds"):
            out = []
            for i, (engine, file) in enumerate(zip(engines, files)):
                r = copy.deepcopy(litert()[0])
                r.update(timestamp=f"2026-12-22T19:{20 + i}:00Z", engineArtifact={"A": first, "B": OTHER}[engine])
                r["model"]["sha256"] = file * 64
                if builds: r["conditions"]["engineBuild"] = builds[i]
                out.append(truth.Run("r.json", r, beside=beside))
            return out
        self.assertEqual(truth.changed_midway(runs("ABBA", "FFFF")), [])
        self.assertEqual(truth.changed_midway(runs("AAAA", "FGGF")), [])
        for files in ("FGGF", "FFGF", "FFFG", "FFGG"):       # the second build read older bytes of the same name, or one launch did
            for builds in (None, "ABBA"):                    # the records name the build, or its sha256 alone does
                self.assertTrue(any("differ in the engine and in the bytes of" in w for w in truth.changed_midway(runs("ABBA", files, builds))), (files, builds))
        self.assertEqual(len(truth.changed_midway(runs("ABBA", "FGGF", beside=""))), 2)
        # what the two forms are is told, never passed over
        self.assertEqual([w.split(" take turns")[0].split(": ")[1] for w in truth.forms_in_turns(runs("ABBA", "FFFF"))], ["two engines"])
        self.assertEqual([w.split(" take turns")[0].split(": ")[1] for w in truth.forms_in_turns(runs("AAAA", "FGGF"))], ["two model files"])
        self.assertEqual(truth.forms_in_turns(runs("AAAA", "FFFF")) + truth.forms_in_turns(runs("ABBA", "FFFF", beside="")), [])

    def test_executorch_has_a_program_for_each_family(self):
        """llama_main for Qwen3, gemma4_e2e_runner for Gemma 4, et_native_bench for the forced counts: no change of the engine.
        Another program under one of them is."""
        pins = PINS["executorch"]["v1.5.1"]
        def launch(minute, tool, model, task="short-chat"):
            return truth.Run("r.json", {"runtime": "executorch-xnnpack", "engineVersion": "v1.5.1", "engineArtifact": pins.get(f"{tool}_sha256", OTHER),
                                        "timestamp": f"2026-12-23T19:{minute}:00Z", "task": task, "conditions": {}, "metrics": {},
                                        "device": {"systemName": "Android"}, "model": {"id": f"own-export/{model}", "file": f"{model}.pte"}})
        runs = [launch(10, "llama_main", "Qwen3-0.6B"), launch(11, "gemma4_e2e_runner", "gemma-4-E2B-it"), launch(12, "et_native_bench", "Qwen3-0.6B", "native-benchmark-1024x256"),
                launch(13, "llama_main", "Qwen3-0.6B"), launch(14, "gemma4_e2e_runner", "gemma-4-E2B-it")]
        self.assertEqual(truth.changed_midway(runs), [])
        self.assertIn("the engine changed in the middle", truth.changed_midway([*runs, launch(15, "another", "Qwen3-0.6B")])[0])

    def test_a_build_of_main_is_told_in_a_sentence(self):
        record, log = litert()
        record["engineVersion"] = "main-5dcf06020"
        record["conditions"].update(engineBuild="litert_lm_advanced_main built for macos_arm64 at 5dcf06020", engineCommand="./litert_lm_advanced_main --backend=gpu")
        self.assertIsNone(truth.engine_log(truth.Run("r.json", record, log)))
        record.update(engineVersion="main@b7c40ea81")
        for one_build in ("main-b7c40ea81", "main@b7c40ea81"):       # written in two ways (2026-10-20)
            record["conditions"]["engineBuild"] = one_build
            self.assertIsNone(truth.engine_log(truth.Run("r.json", record, log)))
        record["conditions"]["engineBuild"] = "v0.19.0-pregpu"
        self.assertIn("recorded as v0.19.0-pregpu", truth.engine_log(truth.Run("r.json", record, log)))

    def test_no_question_is_asked_of_one_engine_only(self):
        """What a LiteRT-LM record can be held for, a llama.cpp record can be held for, and the other way round."""
        sides = [set(asked(*litert())), set(asked(*llama()))]
        self.assertEqual(sides[0] ^ sides[1], {"prompt-cut", "engine-place"})
        # why these two differ: LiteRT-LM prints its count of the prompt, which prompt-tokens reads;
        # llama.cpp's CPU build has no other processor to run on

    def test_what_is_not_there_is_not_known(self):
        record, log = iphone()
        found, unasked = truth.doubts({"cell": [truth.Run("r.json", record, log, reply=REPLY[:200])]})
        self.assertEqual(found, [])
        self.assertEqual(unasked["file-unknown", "ios", "litert-lm"], 1)

    def test_a_doubt_comes_with_the_runs_of_its_row(self):
        """The check names their records: a doubt about one release's row says nothing about another's."""
        record, log = litert()
        sound, cut = ([truth.Run(f"{name}.json", record, log, reply=text, floor=1355)] for name, text in (("sound", REPLY), ("cut", REPLY[:190])))
        found, _ = truth.doubts({"one row": sound, "another": cut})
        self.assertEqual([(rule, [run.path for run in runs]) for rule, _, runs in found], [("reply-count", ["cut.json"])])


if __name__ == "__main__":
    unittest.main()

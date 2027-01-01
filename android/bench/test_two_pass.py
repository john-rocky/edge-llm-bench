#!/usr/bin/env python3
"""Offline checks of the same-state-rule on Android (methodology/fairness-rules.md): a text task runs twice in one engine
process and the second pass counts. What the engines are asked for, what is read from their logs, what the records say, the
gate, and llama_two_pass.sh itself against a stand-in for llama-server. No phone and no engine.

  python3 android/bench/test_two_pass.py

The checks of llama_two_pass.sh need mksh and toybox, a phone's shell and tools: TWO_PASS_PHONE_TOOLS names a folder with
toybox's cat, grep, kill, nc, rm, sleep and tail and mksh as sh. Without it they are skipped, and the run says so.
"""
import contextlib
import datetime
import io
import json
import os
import pathlib
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.pop("BENCH_TWO_PASS", None)  # the default form is what this file checks
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parsers  # noqa: E402
import run_campaign as campaign  # noqa: E402
import run_cell as cell  # noqa: E402
from test_thinking import expected_thinking, minicpm5_rows  # noqa: E402

sys.path.insert(1, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
import run_flags  # noqa: E402

ROOT = pathlib.Path(cell.ROOT)
SCHEDULE = ROOT / "ops/dashboard-v1/schedule.json"
GATE = ROOT / "scripts/cell_gate.py"
LONG = "long-context-1024-gen256"
# llama_two_pass.sh around the real llama-server b13368, started by the runner's own launch shell under mksh and toybox,
# with a 260K-parameter story model on a Linux host; the folder's name is a phone's
LLAMA_LOG = ROOT / "android/bench/testdata/llama/two-pass-b13368-stories260k-short-chat.console.txt"
# a stored launch of the Galaxy S26, LiteRT-LM v0.21.0 on the CPU, Qwen3 0.6B, two passes without a rest
S26_LOG = (ROOT / "results/raw/2026-12-23-dashboard-v1-s26-a-android/app-path-android"
           / ("litert-lm-cpu_litert-community_Qwen3-0.6B_long-context-1024-gen256__ctx2048_file"
              "ce1f954f9d4239c1af5cf911d6df51cbdf005c99b1ec52a749cf2409851f9f44_2026-12-22T19-18-37.441026_run1.log"))
REPLY = ("On-device AI lets a phone answer offline: the model runs locally, so private text "
         "never reaches a cloud server and replies keep coming without a network.")


def answer(prompt_n=20, predicted_n=128, prompt=80.0, reply=40.0, text=REPLY, thought="", cache_n=0, end=True):
    """One streamed answer of llama-server, as it comes through nc."""
    timings = {"cache_n": cache_n, "prompt_n": prompt_n, "prompt_ms": prompt_n / prompt * 1000, "prompt_per_second": prompt,
               "predicted_n": predicted_n, "predicted_ms": (predicted_n - 1) / reply * 1000, "predicted_per_second": reply}
    events = [{"choices": [{"index": 0, "delta": {"reasoning_content": thought}}]}] if thought else []
    events += [{"choices": [{"index": 0, "delta": {"content": part}}], "timings": {**timings, "predicted_n": 1}}
               for part in text.split("|")]
    events += [{"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}], "timings": timings}] if end else []
    lines = [f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events] + (["data: [DONE]\n\n"] if end else [])
    return "HTTP/1.1 200 OK\r\nServer: llama.cpp\r\nContent-Type: text/event-stream\r\n\r\n" + "".join(lines)


def clocks(steps):
    """The launch sampler's lines for the ceilings of cores 0-5 and 6-7: [(time, kHz of 6-7)]."""
    return ("CPUPOLICY policy0 3628800 0 1 2 3 4 5\nCPUPOLICY policy6 4742400 6 7\n"
            + "".join(f"CPUMAX 3628800 {khz}\nCPUTIME {t:.6f}\nCpus_allowed_list:\t0-7\nVmRSS:\t  500000 kB\n"
                      for t, khz in steps) + "===ENGINE_OUTPUT===\n")


def llama_console(first, second, *more, rest=120, steps=((1000.0, 4742400),), why="ok", code=0, log=""):
    """A launch: load 3 s, pass 1 of 10 s, the rest, pass 2 of 10 s. first / second / more = the answers (None: the pass never
    came), log = lines of the server's log."""
    out, t = clocks(steps) + "===TWO_PASS launch 1000.000000===\n===TWO_PASS ready 1003.000000===\n", 1003.5
    for n, one in enumerate((first, second, *more), 1):
        if one is not None:
            word = f"===TWO_PASS pass 1 word {t + 0.3:.6f}===\n" if n == 1 else ""
            out += f"===TWO_PASS pass {n} start {t:.6f}===\n{word}===TWO_PASS pass {n} end {t + 10:.6f}===\n"
            t += 10 + rest
    for n, one in enumerate((first, second, *more), 1):
        out += f"===TWO_PASS answer {n}===\n{one}\n" if one is not None else ""
    return (out + f"===TWO_PASS server log===\n{log}0.01 I srv: listening on http://127.0.0.1:40001\n"
            f"===TWO_PASS stopped 0 {why}===\nEXIT_CODE={code}\n")


def litert_console(rates=((480.0, 60.0), (470.0, 55.0)), rest=120, context=2048, text=REPLY, steps=((1000.0, 4742400),)):
    """advanced_main's log of a launch with --num_iterations, in v0.21.0's form: passes of 10 s from 1003.5 on."""
    out, t = (clocks(steps) + f"executor_settings:\nmax_tokens: {context}\n"
              "I0000 00:00:1000.100000   13069 litert_lm_lib.cc:1281] Creating engine\n"), 1003.5
    for prompt, reply in rates:
        out += (f"I0000 00:00:{t:.6f}   13069 litert_lm_lib.cc:1612] Running single-turn conversation\n{text}\n"
                f"I0000 00:00:{t + 10:.6f}   13069 litert_lm_lib.cc:582] BenchmarkInfo:\n  Init Phases (7):\n"
                f"    - Init Total: 744.73 ms\n  Time to first token: 0.05 s\n  Init to first token: {t - 1000 + 0.15:.2f} s\n"
                f"    Prefill Turn 1: Processed 20 tokens in 1s duration.\n      Prefill Speed: {prompt} tokens/sec.\n"
                f"    Decode Turn 1: Processed 128 tokens in 1s duration.\n      Decode Speed: {reply} tokens/sec.\n")
        t += 10 + rest
    return out + "EXIT_CODE=0\n"


# ------------------------------------------------------------------ the request and the answer

class Request(unittest.TestCase):
    def test_body_is_llama_clis_turn_with_the_cache_off(self):
        body = parsers.llama_server_request("a\nb\n")
        # no sampler: the server's flags and the model file set it, as they set llama-cli's
        self.assertEqual(body, {"messages": [{"role": "user", "content": "a\nb"}], "stream": True, "timings_per_token": True,
                                "cache_prompt": False})
        self.assertEqual(parsers.llama_server_request("a\nb\n", top_1=True),
                         {**body, "temperature": 0, "top_k": 1, "repeat_penalty": 1.0})
        self.assertEqual(parsers.llama_server_request("a\n\n\n")["messages"][0]["content"], "a\n")  # two newlines, no more
        self.assertEqual(parsers.llama_server_request("a", thinking=False)["chat_template_kwargs"], {"enable_thinking": False})
        self.assertIs(parsers.llama_server_request("a", stream=False)["stream"], False)

    def test_http_length_is_in_bytes(self):
        head, _, data = parsers.llama_server_http(parsers.llama_server_request("“quoted” é")).partition(b"\r\n\r\n")
        self.assertIn(b"Content-Length: %d\r\n" % len(data), head + b"\r\n")
        self.assertIn(b"Connection: close", head)
        self.assertEqual(json.loads(data)["messages"][0]["content"], "“quoted” é")

    def test_every_android_text_prompt_makes_a_request(self):
        for task in ("short-chat", LONG):
            for model, name in (("/m/unsloth_Qwen3-0.6B-GGUF_x.gguf", f"{task}.http"),
                                ("/m/unsloth_gemma-4-E2B-it-GGUF_x.gguf", f"{task}.nothink.http"),
                                ("/m/openbmb_MiniCPM5-2B-GGUF_x.gguf", f"{task}.think.http")):
                files = cell.two_pass_files(task, model)
                local, device = files["request"]
                self.assertEqual(device, f"{cell.DEV_DIR}/prompts/{name}")
                body = json.loads(pathlib.Path(local).read_bytes().partition(b"\r\n\r\n")[2])
                text = (ROOT / "prompts/text" / f"{task}.txt").read_text(encoding="utf-8")
                self.assertEqual(body["messages"][0]["content"], text)  # no prompt file ends in a newline
                self.assertEqual(body.get("chat_template_kwargs"), None if name == f"{task}.http" else
                                 {"enable_thinking": "nothink" not in name})


class Answer(unittest.TestCase):
    def test_a_stream_gives_the_final_counts_and_both_channels(self):
        metrics, reply, flags = parsers.parse_llama_server(answer(text="One| two", thought="Hm."))
        self.assertEqual(flags, [])
        self.assertEqual(reply, "Hm.\nOne two")
        self.assertEqual((metrics["promptTokenCount"], metrics["generatedTokenCount"]), (20, 128))
        self.assertEqual((metrics["promptTokensPerSecond"], metrics["decodeTokensPerSecond"]), (80.0, 40.0))
        self.assertEqual((metrics["firstTokenLatencyMS"], metrics["stopReason"]), (250.0, "length"))

    def test_a_reply_may_hold_a_character_python_takes_for_a_line_end(self):
        metrics, reply, flags = parsers.parse_llama_server(answer(text="one\u2028two\u0085three"))
        self.assertEqual((flags, reply), ([], "one\u2028two\u0085three"))
        self.assertEqual(metrics["generatedTokenCount"], 128)

    def test_what_is_wrong_is_flagged(self):
        self.assertEqual(parsers.parse_llama_server("")[2], ["server-answer-missing"])
        self.assertEqual(parsers.parse_llama_server(answer(end=False))[2], ["server-answer-incomplete"])
        self.assertEqual(parsers.parse_llama_server(answer(cache_n=19, prompt_n=1))[2], ["prompt-cache-used"])
        refused = 'HTTP/1.1 400 Bad Request\r\n\r\n{"error":{"code":400,"message":"too long"}}'
        self.assertEqual(parsers.parse_llama_server(refused)[2], ["server-error"])

    def test_one_json_answer_reads_as_the_stream(self):
        one = {"choices": [{"message": {"reasoning_content": "Hm.", "content": "One"}, "finish_reason": "stop"}],
               "timings": {"cache_n": 0, "prompt_n": 20, "prompt_ms": 250.0, "prompt_per_second": 80.0, "predicted_n": 5,
                           "predicted_ms": 100.0, "predicted_per_second": 40.0}}
        metrics, reply, flags = parsers.parse_llama_server(json.dumps(one))
        self.assertEqual((flags, reply, metrics["stopReason"], metrics["generatedTokenCount"]), ([], "Hm.\nOne", "stop", 5))


# ------------------------------------------------------------------ the launch

class Launch(unittest.TestCase):
    def test_a_real_launch_of_the_server(self):
        passes, checks = cell.two_pass_launch(LLAMA_LOG.read_text(), "llama.cpp", 512, 8, 2, mask="")
        self.assertEqual(checks["protocolFlags"], [])
        self.assertEqual([p["metrics"]["generatedTokenCount"] for p in passes], [8, 8])
        self.assertEqual(len({p["metrics"]["promptTokenCount"] for p in passes}), 1)
        self.assertEqual(passes[0]["reply"], passes[1]["reply"])
        # the first word came after the load and the first token, by the client's clock
        first = passes[0]["metrics"]
        self.assertGreater(first["startToFirstWordMS"], passes[0]["conditions"]["loadSeconds"] * 1000 + first["firstTokenLatencyMS"])
        self.assertAlmostEqual(passes[1]["conditions"]["restBeforePassSeconds"], 2, delta=0.5)
        for p in passes:
            self.assertGreater(p["conditions"]["loadSeconds"], 0)
            self.assertEqual(set(p["conditions"]["cpuMaxFreqPassMHz"]), {"policy0", "policy6"})

    def test_a_real_litert_launch(self):
        console = S26_LOG.read_text()
        passes, checks = cell.two_pass_launch(console, "litert-lm", 2048, 256, 0)
        self.assertEqual(checks["protocolFlags"], [])
        self.assertEqual([p["metrics"]["decodeTokensPerSecond"] for p in passes], [61.27, 55.01])
        self.assertEqual([p["conditions"]["loadSeconds"] for p in passes], [0.745, 0.745])
        self.assertEqual(passes[1]["conditions"]["restBeforePassSeconds"], 0.0)
        self.assertEqual(passes[0]["conditions"]["passStartedAt"], "2026-12-22T19:18:21.674Z")
        # the text check reads what it read before, up to the space around it
        self.assertEqual([p["reply"].split("[/thought]")[0].replace("[thought] ", "").strip() for p in passes],
                         [t.strip() for t in parsers.context_prompt_texts(console)])
        # a log from before the sampler wrote its times: no ceilings of a pass, and the launch's flag stands
        self.assertNotIn("cpuMaxFreqPassMHz", passes[0]["conditions"])
        self.assertEqual(cell.pass_cpu_flags(passes[1], ["cpu-capped"]), ["cpu-capped"])

    def test_the_rest_is_measured_and_a_missing_one_is_flagged(self):
        for console, runtime in ((llama_console(answer(), answer()), "llama.cpp"), (litert_console(), "litert-lm")):
            passes, checks = cell.two_pass_launch(console, runtime, 2048, 128, 120)
            self.assertEqual(checks["protocolFlags"], [], runtime)
            self.assertEqual(passes[1]["conditions"]["restBeforePassSeconds"], 120.0)
            self.assertNotIn("restBeforePassSeconds", passes[0]["conditions"])
            self.assertEqual({p["conditions"]["countedPass"] for p in passes}, {2})
        _, checks = cell.two_pass_launch(litert_console(rest=0), "litert-lm", 2048, 128, 120)
        self.assertEqual(checks["protocolFlags"], ["rest-between-passes-not-kept"])

    def test_start_to_the_first_word_is_one_wall_clock_with_the_loading_inside(self):
        for console, runtime, ms, basis in (
                (llama_console(answer(), answer()), "llama.cpp", 3800.0, "first visible text at the client"),
                (litert_console(), "litert-lm", 3750.0, "the engine's first token")):
            first, second = cell.two_pass_launch(console, runtime, 2048, 128, 120)[0]
            self.assertEqual((first["metrics"]["startToFirstWordMS"], first["conditions"]["startToFirstWordBasis"]), (ms, basis))
            self.assertNotIn("startToFirstWordMS", second["metrics"])
        # ExecuTorch writes its own times by the same clock
        stats = 'PyTorchObserver {"model_load_start_ms":1797200000100,"first_token_ms":1797200002500}\nEXIT_CODE=0\n'
        self.assertEqual(cell.start_to_first_word(clocks(((1797200000.0, 4742400),)) + stats, "executorch")["startToFirstWordMS"],
                         2500.0)
        # a log that does not say it gives nothing: an older LiteRT-LM, a log from before the sampler wrote its times
        self.assertEqual(cell.start_to_first_word(re.sub("Init to first token.*", "", litert_console()), "litert-lm"), {})
        self.assertEqual(cell.start_to_first_word(re.sub("CPUTIME.*", "", litert_console()), "litert-lm"), {})

    def test_each_pass_has_the_ceilings_it_ran_under(self):
        # full until 1010 (pass 1 runs 1003.5-1013.5), 4,000 MHz until 1100, full again before pass 2 at 1133.5
        steps = ((1000.0, 4742400), (1010.0, 4000000), (1100.0, 4742400))
        for console, runtime in ((llama_console(answer(), answer(), steps=steps), "llama.cpp"),
                                 (litert_console(steps=steps), "litert-lm")):
            first, second = cell.two_pass_launch(console, runtime, 2048, 128, 120)[0]
            self.assertEqual(first["conditions"]["cpuMaxFreqPassMHz"]["policy6"],
                             {"min": 4000, "start": 4742.4, "hw": 4742.4, "cpus": "6-7", "mean": 4482.6})
            self.assertEqual(second["conditions"]["cpuMaxFreqPassMHz"]["policy6"]["min"], 4742.4)
            self.assertEqual(cell.pass_cpu_flags(first, ["cpu-capped"]), ["cpu-capped"])
            self.assertEqual(cell.pass_cpu_flags(second, ["cpu-capped", "cpu-capped-at-start"]), ["cpu-capped-at-start"])

    def test_a_launch_that_failed_keeps_two_places_and_borrows_nothing(self):
        gone = llama_console(answer(), None, why="the server ended between the passes", code=1)
        passes, checks = cell.two_pass_launch(gone, "llama.cpp", 2048, 128, 120)
        self.assertEqual([bool(p["metrics"]) for p in passes], [True, False])
        self.assertEqual(checks["protocolFlags"], ["two-pass-launch-failed", "benchmark-iteration-count-1-expected-2"])
        passes, checks = cell.two_pass_launch(llama_console(answer(), answer(cache_n=19, prompt_n=1)), "llama.cpp", 2048, 128, 120)
        self.assertEqual(checks["protocolFlags"], ["iteration-2-prompt-cache-used", "prompt-tokens-differ-between-passes"])
        self.assertEqual(cell.two_pass_launch("", "llama.cpp", 2048, 128, 120)[1]["protocolFlags"],
                         ["two-pass-launch-failed", "benchmark-iteration-count-0-expected-2"])


# ------------------------------------------------------------------ what the engines are asked for

def weekly_text_rows():
    """The text rows of each phone's scheduled parts, with its exclusions."""
    for key, dev in json.loads(SCHEDULE.read_text())["devices"].items():
        if dev["platform"] != "android":
            continue
        for part in dev.get("split") or dev.get("parts", []):
            if part.get("own_set"):
                continue
            anchors, payload, _ = campaign.parse_cells(ROOT / part["cells"])
            for row in anchors + payload:
                if (row["runtime"] in ("litert-lm", "llama.cpp") and row["task"] in ("short-chat", LONG)
                        and key not in campaign.exclude_on(row)):
                    yield row


class Commands(unittest.TestCase):
    def test_every_weekly_text_row_makes_two_passes(self):
        rows = list(weekly_text_rows())
        self.assertEqual({(r["runtime"], r["task"]) for r in rows},
                         {(rt, t) for rt in ("litert-lm", "llama.cpp") for t in ("short-chat", LONG)})
        for task in ("short-chat", LONG):
            rows.extend(minicpm5_rows(task))
            # Command checks only. Every phone excludes these Gemma rows.
            for size, build in (("E4B", {}), ("E2B", {"engine-build": "b13642", "beside": "b13642"})):
                opts = {"file": f"gemma-4-{size}-it-Q4_K_M.gguf", "cooldown": "300", **build}
                if task == LONG:
                    opts["context-tokens"] = "2048"
                rows.append(dict(runtime="llama.cpp", model_id=f"unsloth/gemma-4-{size}-it-GGUF", task=task, opts=opts))
        for row in rows:
            command, binary, sampler = campaign.planned_command(row)
            opts, budget = row["opts"], 128 if row["task"] == "short-chat" else 256
            rest = 0 if opts.get("backend") in ("gpu", "npu") else 120
            self.assertEqual(campaign.records_per_launch(row), 2)
            if row["runtime"] == "llama.cpp":
                self.assertEqual((binary, sampler), ("llama-server", "temperature 0 (--temp 0 --top-p 1), the rest from the model file"))
                self.assertRegex(command, rf" sh {cell.DEV_DIR}/llama_two_pass\.sh \S+/{row['task']}(\.(?:no)?think)?\.http {rest} 1800 /\S+ ")
                for flag in (" -c 2048 ", f" -n {budget} ", " -np 1 ", " --no-cache-prompt ", " --cache-ram 0 ",
                             " --ctx-checkpoints 0 ", " --temp 0 --top-p 1 "):
                    self.assertIn(flag, command + " ")
                said = {None: "", False: ".nothink", True: ".think"}[expected_thinking(row)]
                self.assertIn(f"/{row['task']}{said}.http ", command)
            else:
                self.assertEqual((binary, sampler), ("litert_lm_advanced_main", "engine-default"))
                for flag in ("--max_num_tokens=2048", f"--max_output_tokens={budget}", "--num_iterations=2"):
                    self.assertIn(f" {flag}", command)
                self.assertNotIn("--sampler", command)
                self.assertEqual(" --sleep_between_iterations=120s" in command, rest == 120)

    @patch.object(cell, "script_settings", lambda _: {"threads": 6, "GGML_HEXAGON_OPPOLL": "1"})    # b1 is in no registry
    def test_the_server_gets_the_flags_llama_cli_had(self):
        model, prompt = "/m/unsloth_Qwen3-0.6B-GGUF_x.gguf", f"{cell.DEV_DIR}/prompts/{LONG}.txt"
        for kw in ({}, {"engine_dir": "/e/b1"}, {"engine_dir": "/e/b1", "backend": "gpu"}, {"engine_dir": "/e/b1", "backend": "npu"}):
            kw = {"backend": None, **kw}
            backend = kw.pop("backend")
            old = cell.engine_command("llama.cpp", backend, model, LONG, prompt, 256, None, 2048, **kw)[0].split()
            new = cell.engine_command("llama.cpp", backend, model, LONG, prompt, 256, None, 2048, two_pass=True, **kw)[0]
            taken = set(old[1:]) - {"-f", prompt, "-st"}
            self.assertEqual(taken - set(new.split()), set(), (backend, kw))
            self.assertEqual(new.split()[5], {".": cell.DEV_DIR}.get(os.path.dirname(old[0]), os.path.dirname(old[0])))

    def test_older_litert_builds_get_only_the_flags_they_know(self):
        def flags(build, backend="cpu"):
            command, _, sampler, _ = cell.engine_command("litert-lm", backend, "/m/x.litertlm", LONG, "/p/x.txt", 256, None, 2048,
                                                         engine_dir="/e/x", engine_build=build, two_pass=True)
            return ("--sampler_top_k=1" in command, "--sleep_between_iterations" in command, sampler)
        self.assertEqual(flags("v0.21.0"), (False, True, "engine-default"))
        with patch.object(cell, "SAMPLER_TOP_1", True):
            self.assertEqual(flags("v0.21.0-pregpu"), (True, True, cell.LITERT_GREEDY))
            self.assertEqual(flags("v0.19.0-pregpu"), (True, False, cell.LITERT_GREEDY))
            self.assertEqual(flags("v0.18.0"), (False, False, "engine-default"))
            command, _, sampler, _ = cell.engine_command("llama.cpp", None, "/m/x.gguf", LONG, "/p/x.txt", 256, None, 2048,
                                                         two_pass=True)
            self.assertIn(" --temp 0 --top-k 1 --repeat-penalty 1.0 ", command)
            self.assertEqual(sampler, "greedy (--temp 0 --top-k 1 --repeat-penalty 1.0)")
            body = json.loads(pathlib.Path(cell.two_pass_files("short-chat", "/m/x.gguf")["request"][0]).read_bytes()
                              .partition(b"\r\n\r\n")[2])
            self.assertEqual((body["temperature"], body["top_k"], body["repeat_penalty"]), (0, 1, 1.0))
        self.assertEqual(cell.second_pass_rest("litert-lm", "cpu", "v0.19.0-pregpu"), 0)
        self.assertEqual(cell.second_pass_rest("litert-lm", "cpu", "v0.21.0"), 120)
        npu, _, sampler, _ = cell.engine_command("litert-lm", "npu", "/m/x.litertlm", "short-chat", "/p/x.txt", 128, None, None,
                                                 engine_dir="/e/x", engine_build="v0.21.0-npu", two_pass=True)
        self.assertTrue(npu.endswith(" --num_iterations=2 --speculative_decoding=off"))
        self.assertNotIn("--max_num_tokens", npu)  # an AOT bundle's context is fixed
        self.assertEqual(sampler, "engine-default")

    def test_other_tasks_and_engines_are_not_touched(self):
        for runtime, task in (("litert-lm", "native-benchmark-1024x256"), ("litert-lm", "endurance-chat-30m"),
                              ("llama.cpp", "native-benchmark-1024x256"), ("executorch", "native-benchmark-1024x256"),
                              ("onnxruntime-genai", "endurance-chat-30m"), ("mlx-swift", "short-chat")):
            self.assertFalse(cell.counts_second_pass(runtime, task), (runtime, task))
        with patch.object(cell, "TWO_PASS", False):
            self.assertFalse(cell.counts_second_pass("llama.cpp", "short-chat"))

    def test_the_anchor_row_of_a_list_makes_its_first_pass_alone(self):
        """The list is judged by that pass; the row's number comes from the anchor sitting, whose rows make both."""
        anchor = {"runtime": "llama.cpp", "model_id": "o/m", "task": "short-chat", "opts": {"file": "x.gguf", "anchor": "1"}}
        other = {"runtime": "litert-lm", "model_id": "o/m", "task": LONG, "opts": {"file": "x.litertlm", "backend": "cpu", "context-tokens": "2048"}}
        newer = {**anchor, "opts": {"file": "x.gguf", "engine-build": "b2", "beside": "b2"}}
        litert = {**anchor, "runtime": "litert-lm", "opts": {"file": "x.litertlm", "backend": "gpu", "anchor": "1"}}
        self.assertTrue(cell.first_pass_only(anchor, [anchor, other]))
        for row, rows in ((other, [anchor, other]), (anchor, [anchor, litert]), (litert, [anchor, litert, other]), (anchor, [anchor, other, newer])):
            self.assertFalse(cell.first_pass_only(row, rows), row)
        with patch.object(cell, "TWO_PASS", False):
            self.assertFalse(cell.first_pass_only(anchor, [anchor, other]))
        for rows, passes, records, basis in (([other], " --passes=1 ", 1, "cold"), ([], " ", 2, "counted")):
            campaign.name_first_pass_only([anchor], rows)
            command, binary, _ = campaign.planned_command(anchor)
            self.assertIn(f"/llama_two_pass.sh{passes}{cell.DEV_DIR}", command)
            self.assertEqual((binary, campaign.records_per_launch(anchor)), ("llama-server", records))
            with tempfile.TemporaryDirectory() as tmp, \
                 patch.object(campaign.subprocess, "run", return_value=SimpleNamespace(stdout="OK\n")) as run, \
                 patch.object(campaign.subprocess, "call", return_value=0) as call:
                campaign.gate_verdict(anchor, tmp, 3)
                campaign.run_cell_once(anchor, tmp, 3)
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index("--basis") + 1], basis)
            self.assertEqual("--first-pass-only" in call.call_args.args[0], bool(rows))
        litert = cell.engine_command("litert-lm", "cpu", "/m/x.litertlm", LONG, "/p/x.txt", 256, None, 2048, two_pass=True, passes=1)[0]
        self.assertIn(" --num_iterations=1 ", litert)
        self.assertEqual(cell.longest_launch(100, True, 120, 1), 100)


# ------------------------------------------------------------------ the records

class Records(unittest.TestCase):
    def run_cell(self, console, runtime="llama.cpp", task="short-chat", markers="present", exit_code=0, runs=1, extra=(),
                 engines=None):
        tmp = tempfile.TemporaryDirectory(prefix="two-pass-")
        self.addCleanup(tmp.cleanup)
        folder = pathlib.Path(tmp.name)
        model = folder / "model.bin"
        model.write_bytes(b"offline fixture")
        argv = ["run_cell.py", "--runtime", runtime, "--model-id", "fixture/model", "--task", task, "--runs", str(runs),
                "--file", str(model), "--out", str(folder), "--serial", "NEVER-CONNECT", *extra]
        argv += ["--backend", "cpu"] if runtime == "litert-lm" else []
        pushed, consoles = [], list(console) if isinstance(console, (list, tuple)) else [console]     # a list: one console a launch
        with patch.object(sys, "argv", argv), \
             patch.object(cell, "ensure_model", return_value=(f"{cell.DEV_DIR}/models/fixture_model", str(model))), \
             patch.object(cell, "push_prompt", return_value=(f"{cell.DEV_DIR}/prompts/{task}.txt", 128)), \
             patch.object(cell, "push_exact", side_effect=lambda local, device, serial: pushed.append(device)), \
             patch.object(cell, "observed_engine", side_effect=lambda tool, *_: ((engines or {}).get(tool, "fixture-tag"), "fixture-sha")), \
             patch.object(cell, "adb", return_value=markers), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "OFFLINE-FIXTURE"}), \
             patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
             patch.object(cell, "screen_conditions", return_value={"screen": "on-usb", "screenSource": "measured"}), \
             patch.object(cell, "battery", return_value={"batteryLevel": 1.0, "batteryState": "charging", "temperatureC": 27.5}), \
             patch.object(cell, "run_once", side_effect=lambda *_, **__: (consoles.pop(0) if consoles[1:] else consoles[0], exit_code, 512.0)) as launch, \
             contextlib.redirect_stdout(io.StringIO()) as printed:
            rc = cell.main()
        rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
        texts = [(folder / r["provenance"]["decodedText"]).read_text() for r in rows if "decodedText" in r["provenance"]]
        return SimpleNamespace(rc=rc, rows=rows, texts=texts, launch=launch, pushed=pushed, printed=printed.getvalue())

    def test_both_engines_write_one_record_per_pass_in_one_form(self):
        steps = ((1000.0, 4742400), (1010.0, 4000000), (1100.0, 4742400))
        for runtime, console, rates in (
                ("llama.cpp", llama_console(answer(reply=40.0), answer(reply=36.0), steps=steps), [40.0, 36.0]),
                ("litert-lm", litert_console(steps=steps), [60.0, 55.0])):
            ran = self.run_cell(console, runtime)
            self.assertEqual(ran.rc, 0, ran.printed)
            self.assertRegex(ran.printed, rf"(?m)^run 1/1 .* decode={rates[1]} .* passes=2$")    # scripts/hold_eta.py RUN_LINE
            first, second = ran.rows
            self.assertEqual([r["metrics"]["decodeTokensPerSecond"] for r in ran.rows], rates)
            self.assertEqual([r["metrics"]["coldRun"] for r in ran.rows], [True, False])
            self.assertEqual([r["conditions"]["regime"] for r in ran.rows], ["cold", "warm"])
            self.assertEqual([r["conditions"]["iterationIndex"] for r in ran.rows], [1, 2])
            self.assertEqual(ran.texts, [REPLY, REPLY])
            self.assertEqual(len({r["conditions"]["launchID"] for r in ran.rows}), 1)
            for r in ran.rows:
                c = r["conditions"]
                self.assertEqual((c["countedPass"], c["restBeforeSecondPassSeconds"], c["contextTokens"]), (2, 120, 2048))
                # another stamp than a launch of one pass: no comparison crosses the change (scripts/regression_watch.py)
                self.assertEqual(r["metrics"]["harnessStamp"], "2026-08-android-cli-v1+two-pass")
                self.assertEqual(c["batteryTemperatureInitialC"], 27.5)
                self.assertEqual(c["sampler"], "engine-default" if runtime == "litert-lm" else cell.LLAMA_SAMPLER)
                self.assertEqual(c["textCheck"]["status"], "PASS")
                self.assertIs(c["launchFirstEver"], False)
            self.assertEqual(["startToFirstWordMS" in r["metrics"] for r in ran.rows], [True, False])
            # the ceiling fell in pass 1 and was back for pass 2: only pass 1's record carries the flag
            self.assertIn("cpu-capped", first["conditions"]["protocolFlags"])
            self.assertNotIn("cpu-capped", second["conditions"]["protocolFlags"])
            # both passes and the rest fit the launch's time limit
            self.assertEqual(ran.launch.call_args.args[3], 2 * 1800 + 120)

    def test_a_launch_that_ends_after_its_first_pass(self):
        """One record, and it names no counted pass: a number may read it as a first pass, never as the one that counts."""
        ran = self.run_cell(llama_console(answer(reply=40.0), None), extra=("--first-pass-only",))
        self.assertEqual(ran.rc, 0, ran.printed)
        self.assertRegex(ran.printed, r"(?m)^run 1/1 OK decode=40.0 .* passes=1$")      # scripts/hold_eta.py RUN_LINE
        (one,), metrics = ran.rows, ran.rows[0]["metrics"]
        self.assertEqual((metrics["decodeTokensPerSecond"], metrics["coldRun"], metrics["harnessStamp"]), (40.0, True, "2026-08-android-cli-v1+first-pass"))
        self.assertEqual([k for k in ("countedPass", "restBeforeSecondPassSeconds", "protocolFlags") if one["conditions"].get(k)], [])
        self.assertEqual((one["conditions"]["iterationIndex"], ran.launch.call_args.args[3]), (1, 1800))

    def test_a_pass_has_its_time_by_the_computers_clock(self):
        """The phone's own clock may be months off: these consoles say 1970. On a lab phone, where nobody sent the launch, it is what there is."""
        for runtime, console in (("llama.cpp", llama_console(answer(), answer())), ("litert-lm", litert_console())):
            before = time.time()
            first, second = [datetime.datetime.fromisoformat(r["conditions"]["passStartedAt"].replace("Z", "+00:00")).timestamp()
                             for r in self.run_cell(console, runtime).rows]
            self.assertTrue(before - 1 <= first <= time.time() + 60, (runtime, first - before))
            self.assertTrue(120 <= second - first <= 200, (runtime, second - first))
            passes, _ = cell.two_pass_launch(console, runtime, 2048, 128, 120)
            self.assertEqual(passes[0]["conditions"]["passStartedAt"][:4], "1970")

    def test_a_trial_of_three_passes_keeps_the_second_as_the_counted_one(self):
        """BENCH_PASSES=3: every pass is a record, the rest comes before each, and no number reads the third."""
        with patch.object(cell, "PASSES", 3), patch.object(campaign, "PASSES", 3):
            both = [self.run_cell(llama_console(answer(reply=40.0), answer(reply=36.0), answer(reply=35.0))),
                    self.run_cell(litert_console(rates=((480.0, 40.0), (470.0, 36.0), (460.0, 35.0))), "litert-lm")]
            command = cell.engine_command("litert-lm", "cpu", "/m/x.litertlm", "short-chat", "/p/x.txt", 128, None, None, two_pass=True)[0]
            self.assertIn(" --num_iterations=3 ", command)
            self.assertIn("--passes=3 ", cell.engine_command("llama.cpp", None, "/m/x.gguf", "short-chat", "/p/x.txt", 128, None, None, two_pass=True)[0])
            self.assertEqual(campaign.records_per_launch({"runtime": "llama.cpp", "task": "short-chat", "opts": {}}), 3)
            # a pass that did not come is missing evidence here too
            _, checks = cell.two_pass_launch(llama_console(answer(), answer()), "llama.cpp", 2048, 128, 120)
            self.assertEqual(checks["protocolFlags"], ["benchmark-iteration-count-2-expected-3"])
        for ran in both:
            self.assertEqual(ran.rc, 0, ran.printed)
            self.assertIn("decode=36.0", ran.printed)
            self.assertEqual(ran.launch.call_args.args[3], 3 * 1800 + 2 * 120)
            self.assertEqual([r["metrics"]["decodeTokensPerSecond"] for r in ran.rows], [40.0, 36.0, 35.0])
            self.assertEqual([r["conditions"]["iterationIndex"] for r in ran.rows], [1, 2, 3])
            self.assertEqual({r["conditions"]["countedPass"] for r in ran.rows}, {2})
            self.assertEqual([r["conditions"].get("restBeforePassSeconds") for r in ran.rows], [None, 120.0, 120.0])
            self.assertEqual([[f for f in r["conditions"].get("protocolFlags", []) if f.startswith("pass-")] for r in ran.rows],
                             [[], [], ["pass-3-not-counted"]])
        # two passes, the form of every week, asks for nothing new
        self.assertNotIn("--passes", cell.engine_command("llama.cpp", None, "/m/x.gguf", "short-chat", "/p/x.txt", 128, None, None, two_pass=True)[0])

    def test_the_llama_launch_names_what_it_read(self):
        ran = self.run_cell(llama_console(answer(), answer()))
        self.assertEqual(ran.pushed, [f"{cell.DEV_DIR}/llama_two_pass.sh", f"{cell.DEV_DIR}/prompts/short-chat.http"])
        self.assertEqual(ran.launch.call_args.args[1], "llama-server")
        for r in ran.rows:
            self.assertEqual(len(r["provenance"]["twoPassScriptSha256"]), 64)
            self.assertEqual(len(r["provenance"]["requestSha256"]), 64)
            self.assertIn("llama-server", r["conditions"]["chatMode"])

    def test_the_launch_that_builds_the_caches_marks_both_passes(self):
        # and one more launch takes its place, so that two are left of the two asked for
        ran = self.run_cell(litert_console(), "litert-lm", markers="absent", runs=2)
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in ran.rows], [True, True] + [False] * 4)
        self.assertEqual([r["metrics"]["firstEver"] for r in ran.rows], [True, True] + [False] * 4)
        self.assertEqual(ran.rc, 0, ran.printed)
        self.assertEqual(len(self.run_cell(litert_console(), "litert-lm", runs=2).rows), 4)
        # a round of a sitting holds one launch of every cell
        ran = self.run_cell(litert_console(), "litert-lm", markers="absent", extra=("--round-index", "1", "--launch-index", "1"))
        self.assertEqual(len(ran.rows), 2)
        # CACHES_FIRST: such a launch is in no number, also where the cache is there already
        ran = self.run_cell(litert_console(), "litert-lm", extra=("--round-index", "0", "--launch-index", "1", "--first-ever"))
        self.assertEqual([(r["conditions"]["launchFirstEver"], r["conditions"]["roundIndex"]) for r in ran.rows], [(True, 0)] * 2)

    def test_a_launch_that_builds_the_weight_cache_again_counts_no_pass(self):
        """The phone's marker says the cache is there, the engine's log says it built it: no pass of that launch counts, and one
        more launch takes its place."""
        built = litert_console().replace("Creating engine\n", f"Creating engine\n{parsers.WEIGHT_CACHE_BUILD} 'model.xnnpack_cache'\n")
        self.assertIn(parsers.WEIGHT_CACHE_BUILD, built)
        ran = self.run_cell([built, litert_console()], "litert-lm")
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in ran.rows], [True, True, False, False])
        self.assertEqual((ran.rc, ran.printed.count("weight-cache-rebuilt ")), (0, 1), ran.printed)
        ran = self.run_cell([built, litert_console()], "litert-lm", extra=("--round-index", "1", "--launch-index", "1"))
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in ran.rows], [True, True])     # a round: one launch of every cell

    def test_a_forced_count_row_on_the_cpu_makes_up_for_the_launch_that_wrote_the_weight_cache(self):
        """The summary leaves that launch out by the engine's log, with or without a marker on the phone, so one more is made."""
        built = litert_console().replace("Creating engine\n", f"Creating engine\n{parsers.WEIGHT_CACHE_BUILD} 'model.xnnpack_cache'\n")
        row = {"task": "native-benchmark-1024x256", "extra": ("--regime", "warm", "--context-tokens", "2048")}
        for markers in ("present", "absent"):
            self.assertEqual(self.run_cell([built, litert_console()], "litert-lm", markers=markers, **row).launch.call_count, 2)
            self.assertEqual(self.run_cell(litert_console(), "litert-lm", markers=markers, **row).launch.call_count, 1)
        in_round = {**row, "extra": (*row["extra"], "--round-index", "1", "--launch-index", "1")}
        self.assertEqual(self.run_cell([built, litert_console()], "litert-lm", **in_round).launch.call_count, 1)

    def test_the_launch_that_replaces_a_cache_building_one_rests_before_it(self):
        """A weekly row asks for one run and names its rest; its record says the rest that was made."""
        row = {"runtime": "litert-lm", "model_id": "fixture/model", "task": "short-chat", "opts": {"backend": "gpu", "cooldown": "300"}}
        asked = []
        with tempfile.TemporaryDirectory() as tmp, patch("builtins.print"), \
             patch.object(campaign.subprocess, "call", side_effect=lambda cmd, **_: asked.append(cmd) or 0):
            campaign.run_cell_once(row, tmp, 1)
            campaign.run_cell_once({**row, "opts": {"backend": "gpu"}}, tmp, 1)
            campaign.run_cell_once(row, tmp, 1, 1, 1)                               # a round of a sitting: no such launch
            campaign.run_cell_once({**row, "task": "native-benchmark-1024x256"}, tmp, 1)
            campaign.run_cell_once({**row, "task": "native-benchmark-1024x256", "opts": {"backend": "cpu"}}, tmp, 1)
        given = [cmd[cmd.index("--cooldown") + 1] if "--cooldown" in cmd else None for cmd in asked]
        self.assertEqual(given, ["300", str(campaign.COOLDOWN), None, None, str(campaign.COOLDOWN)])
        with patch.object(cell.time, "sleep") as sleep, \
             patch.dict(os.environ, {"BENCH_REST_BEFORE": json.dumps({"seconds": 420, "from": "neighbour"})}):
            ran = self.run_cell(litert_console(), "litert-lm", markers="absent", extra=("--cooldown", given[0]))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [300])
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in ran.rows], [True, True, False, False])
        self.assertEqual([r["conditions"]["restBeforeLaunch"] for r in ran.rows],
                         [{"seconds": 420, "from": "neighbour"}] * 2 + [{"seconds": 300, "from": "own"}] * 2)

    def test_a_launch_whose_time_ran_out_is_ended_as_a_whole(self):
        for binary, ended in (("llama-server", ["llama_two_pass.sh", "llama-server"]), ("litert_lm_advanced_main", ["litert_lm_advanced_main"])):
            asked = []

            def adb(args, *_, **__):
                asked.append(args[1])
                if len(asked) == 1:
                    raise subprocess.TimeoutExpired("adb", 1)
                return ""
            with self.subTest(binary), patch.object(cell, "adb", adb), self.assertRaises(subprocess.TimeoutExpired):
                cell.run_once("x", binary, "NEVER-CONNECT", 1)
            self.assertEqual([f"{m[1]}{m[2]}" for m in re.finditer(r"pkill -(?:9|TERM) -f '\[(.)\](\S+) '", asked[1])], ended)

    def test_a_server_of_another_release_beside_llama_cli_is_named_and_not_started(self):
        console, stray = llama_console(answer(), answer()), "unknown (on-device llama-server sha unmatched)"
        ran = self.run_cell(console, engines={"llama-server": stray, "llama-cli": "b13368"})
        self.assertEqual((ran.rc, ran.rows), (5, []))
        ran.launch.assert_not_called()
        self.assertIn("WRONG FILE, not started: llama-server (fixture-sha) is not the one of b13368", ran.printed)
        # an own build is unknown as a whole: it runs, and its records say so
        ran = self.run_cell(console, engines={"llama-server": stray, "llama-cli": "unknown (on-device llama-cli sha unmatched)"})
        self.assertEqual((ran.rc, len(ran.rows)), (0, 2), ran.printed)

    def test_a_second_pass_with_a_reply_of_another_length_does_not_count(self):
        def litert(tokens):
            first, second = litert_console().split("Running single-turn conversation")[1:]
            return litert_console().replace(second, second.replace("Processed 128 tokens", f"Processed {tokens} tokens"))
        flag = "reply-tokens-differ-between-passes"
        self.assertFalse(run_flags.counts(flag))
        for tokens, counts in ((128, True), (127, True), (9, False)):
            for runtime, console in (("llama.cpp", llama_console(answer(), answer(predicted_n=tokens))), ("litert-lm", litert(tokens))):
                with self.subTest(runtime, tokens=tokens):
                    rows = self.run_cell(console, runtime).rows
                    self.assertEqual([r["metrics"]["generatedTokenCount"] for r in rows], [128, tokens])
                    self.assertEqual([flag in r["conditions"]["protocolFlags"] for r in rows], [not counts] * 2)

    def test_a_row_that_names_no_context_keeps_its_records(self):
        rows = self.run_cell(litert_console(), "litert-lm", task=LONG).rows
        self.assertEqual([r["conditions"]["iterationIndex"] for r in rows], [1, 2])
        self.assertNotIsInstance(rows[0]["conditions"]["contextTokens"], int)
        self.assertNotIn("iteration-2-context-budget-exceeded", rows[1]["conditions"]["protocolFlags"])

    def test_a_failed_second_pass_fails_the_run(self):
        ran = self.run_cell(llama_console(answer(), None, why="the server ended in pass 2", code=1), exit_code=1)
        self.assertEqual(ran.rc, 1)
        self.assertEqual(len(ran.rows), 2)
        self.assertNotIn("decodeTokensPerSecond", ran.rows[1]["metrics"])
        for r in ran.rows:
            self.assertIn("engine-exit-1", r["conditions"]["protocolFlags"])

    def test_the_form_before_is_one_pass_of_llama_cli(self):
        with patch.object(cell, "TWO_PASS", False):
            old = cell.engine_command("llama.cpp", None, "/m/x.gguf", "short-chat", "/p/x.txt", 128, None, None)
            self.assertEqual(old, ("./llama-cli -m /m/x.gguf -t 4 -c 4096 -f /p/x.txt -n 128 --temp 0 --top-p 1 -st --spec-type none",
                                   "llama-cli", "greedy", 4096))
            self.assertEqual(campaign.records_per_launch({"runtime": "llama.cpp", "task": "short-chat", "opts": {}}), 1)


# ------------------------------------------------------------------ the gate

def write_launches(folder, launches):
    """Records of launches [(pass 1, pass 2)] as run_cell writes them, reply rates only."""
    files = []
    for minute, rates in enumerate(launches):
        for n, rate in enumerate(rates, 1):
            rec = {"timestamp": f"2026-12-23T01:{minute:02d}:00Z",
                   "metrics": {"decodeTokensPerSecond": rate, "coldRun": n == 1, "initialThermalState": "nominal"},
                   "conditions": {"iterationIndex": n, "countedPass": 2}}
            path = pathlib.Path(folder) / f"r{minute:02d}_iter{n}.json"
            path.write_text(json.dumps(rec))
            files.append(str(path))
    return files


class Gate(unittest.TestCase):
    def verdict(self, launches, basis="counted", previous=None):
        with tempfile.TemporaryDirectory(prefix="two-pass-gate-") as now, tempfile.TemporaryDirectory() as before:
            cmd = [sys.executable, str(GATE), "--runs", str(len(launches)), "--basis", basis, *write_launches(now, launches)]
            cmd += ["--previous", *write_launches(before, previous)] if previous else []
            return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()

    def test_the_second_pass_is_judged_and_the_first_is_not(self):
        self.assertEqual(self.verdict([(30, 30), (10, 30), (30, 30)]), "OK")
        self.assertEqual(self.verdict([(30, 30), (30, 30), (30, 10)]), "COLLAPSE 33")
        self.assertEqual(self.verdict([(30, 30), (30, 30), (30, 10)], basis="cold"), "OK")

    def test_launches_apart_by_what_android_launches_are_apart_pass(self):
        self.assertEqual(self.verdict([(30, 30), (30, 26), (30, 28)]), "OK")

    def test_a_missing_second_pass_is_dead_and_a_slow_retry_shows(self):
        self.assertEqual(self.verdict([(30, 30), (30, None), (30, 30)]), "DEAD 1")
        self.assertEqual(self.verdict([(30, 12), (30, 12), (30, 13)], previous=[(30, 30), (30, 30), (30, 9)]), "LEVEL 40")

    def test_the_campaign_asks_for_it(self):
        for runtime, task, basis in (("llama.cpp", "short-chat", "counted"), ("litert-lm", LONG, "counted"),
                                     ("llama.cpp", "native-benchmark-1024x256", None), ("executorch", "short-chat", "counted")):
            row = {"runtime": runtime, "model_id": "o/m", "task": task,
                   "opts": {"file": "x", "context-tokens": "2048", **({"backend": "cpu"} if runtime == "litert-lm" else {})}}
            with tempfile.TemporaryDirectory() as tmp, \
                 patch.object(campaign.subprocess, "run", return_value=SimpleNamespace(stdout="OK\n")) as run:
                campaign.gate_verdict(row, tmp, 3)
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index("--basis") + 1] if "--basis" in argv else None, basis)


# ------------------------------------------------------------------ llama_two_pass.sh

TOOLS = os.environ.get("TWO_PASS_PHONE_TOOLS")
# answers as llama-server does, and like it takes a client that closed its sending side for one that left. It says that it is ready
# in b13368's words, or in those that STAND_IN gives (PORT: its port, |: the line is written in pieces)
SERVER = '''#!%s
import json, os, select, signal, socket, sys, time
mode = os.environ["STAND_IN"]
if mode == "no-start":
    sys.exit(3)
signal.signal(signal.SIGTERM, signal.SIG_IGN if mode == "deaf" else lambda *a: sys.exit(0))
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
time.sleep(0.3)
print("0.1 I a text in the model's file that has the words listening on in it", flush=True)
if mode != "never-ready":
    port = str(s.getsockname()[1])
    said = mode if mode.startswith("listening") else "listening on http://127.0.0.1:PORT"
    said = said.replace("PO|RT", port[:2] + "|" + port[2:]).replace("PORT", port)
    for part in f"0.2 I srv  server_on_li: {said}\\n".split("|"):
        print(part, end="", flush=True)
        if "|" in said: time.sleep(0.4)
n = 0
while True:
    c, _ = s.accept(); n += 1
    data = b""
    while b"\\r\\n\\r\\n" not in data: data += c.recv(65536)
    head, _, body = data.partition(b"\\r\\n\\r\\n")
    want = int(head.lower().split(b"content-length: ")[1].split(b"\\r\\n")[0])
    while len(body) < want: body += c.recv(65536)
    if mode == "refuse":
        c.sendall(b"HTTP/1.1 400 Bad Request\\r\\n\\r\\n{}"); c.close(); continue
    c.sendall(b"HTTP/1.1 200 OK\\r\\n\\r\\n")
    if mode == "die" and n == 2: os._exit(9)
    if mode == "die-late" and n == 2: c.close(); time.sleep(0.2); os._exit(9)
    for i in range({"slow": 600, "long": 30}.get(mode, 5)):
        if select.select([c], [], [], 0.1)[0] and c.recv(1) == b"":
            print("srv stop: cancel task", flush=True); break
        # the first events hold no word: the role, a line break, and from 0.3 s on the thinking
        delta = {0: '"role":"assistant","content":null', 1: '"content":"\\\\n"'}.get(i, '"reasoning_content":"Hm"')
        c.sendall(('data: {"choices":[{"index":0,"delta":{%%s}}]}\\n\\n' %% delta).encode())
    else:
        c.sendall(b"data: [DONE]\\n\\n")
    c.close()
'''


@unittest.skipUnless(TOOLS, "TWO_PASS_PHONE_TOOLS is not set: llama_two_pass.sh is not run here")
class Script(unittest.TestCase):
    def start(self, mode, rest=1, limit=20, passes=()):
        tmp = tempfile.TemporaryDirectory(prefix="two-pass-sh-")
        self.addCleanup(tmp.cleanup)
        # started from the engine's folder of pinned libraries, as a launch is; what the script writes lies beside the script
        folder = pathlib.Path(tmp.name)
        for name in ("bin", "lib", "dev"):
            (folder / name).mkdir()
        (folder / "dev/req").write_bytes(parsers.llama_server_http(parsers.llama_server_request("Hello")))
        server = folder / "bin/llama-server"
        server.write_text(SERVER % sys.executable)
        server.chmod(0o755)
        script = folder / "dev" / cell.TWO_PASS_SCRIPT
        script.write_bytes((ROOT / "android/bench" / cell.TWO_PASS_SCRIPT).read_bytes())
        return folder, Script.launch_in(folder, mode, rest, limit, passes)

    @staticmethod
    def launch_in(folder, mode, rest, limit=20, passes=()):
        return subprocess.Popen([f"{TOOLS}/sh", str(folder / "dev" / cell.TWO_PASS_SCRIPT), *passes, f"{folder}/dev/req", str(rest),
                                 str(limit), f"{folder}/bin", "-m", "x"],
                                cwd=folder / "lib", env={"PATH": TOOLS, "STAND_IN": mode}, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def finish(self, folder, process):
        out, err = process.communicate(timeout=60)
        left = subprocess.run(["pgrep", "-f", str(folder)], capture_output=True, text=True).stdout.split()
        self.assertEqual(left, [], "a process stayed")
        self.assertEqual(sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()),
                         ["bin/llama-server", "dev/llama_two_pass.sh", "dev/req"], "a file stayed")
        self.assertEqual(err, "")
        return process.returncode, out, parsers.parse_llama_two_pass(out)

    def test_two_whole_answers_and_the_rest_between_them(self):
        code, out, (passes, launch) = self.finish(*self.start("ok", rest=2))
        self.assertEqual((code, launch["why"], launch["stopped"]), (0, "ok", 0), out)
        self.assertEqual(out.count("data: [DONE]"), 2)
        self.assertNotIn("cancel task", out)
        self.assertAlmostEqual(passes[1]["startedAt"] - passes[0]["endedAt"], 2, delta=0.7)
        self.assertEqual(out.count("===TWO_PASS pass 1 word "), 1)
        self.assertAlmostEqual(launch["firstWordAt"] - passes[0]["startedAt"], 0.3, delta=0.15)

    def test_a_server_is_found_by_either_name_it_gives_itself(self):
        # b13368 says 127.0.0.1, b13642 says localhost where that name leads there. In pieces: read while it is being written
        for said in ("listening on http://127.0.0.1:PORT", "listening on http://localhost:PORT", "listening on http://loc|alhost:PO|RT"):
            with self.subTest(said):
                code, out, (passes, launch) = self.finish(*self.start(said, limit=10))
                self.assertEqual((code, launch["why"], len(passes), out.count("data: [DONE]")), (0, "ok", 2, 2), out)

    def test_a_server_that_gives_another_address_is_told_at_once(self):
        for where in ("http://0.0.0.0:40001", "http://[::1]:40001", "http://ip6-localhost:40001", "https://localhost:40001", "port 40001",
                      "http://localhost", "http://localhost:"):
            with self.subTest(where):
                t0 = time.time()
                code, _, (passes, launch) = self.finish(*self.start(f"listening on {where}", limit=50))
                self.assertEqual((code, passes, launch["why"]),
                                 (1, [], f"the server gives an address that this script does not know: {where}"))
                self.assertLess(time.time() - t0, 25)

    def test_the_script_sleeps_through_both_passes(self):
        """It runs on the engine's own cores, where a loop without a pause takes the time of one of four threads."""
        folder, process = self.start("long", rest=1)
        seen, before = [], None
        for _ in range(30):
            time.sleep(0.2)
            fields = pathlib.Path(f"/proc/{process.pid}/stat").read_text().rsplit(") ", 1)[1].split()
            seen.append(fields[0])
        used = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
        code, out, (passes, _) = self.finish(folder, process)
        self.assertEqual((code, len(passes), out.count("data: [DONE]")), (0, 2, 2), out)
        self.assertGreater(passes[0]["endedAt"] - passes[0]["startedAt"], 2.5)
        self.assertLess(used, 0.3)
        self.assertLessEqual(seen.count("R"), 3, seen)

    def test_a_launch_that_was_given_up_in_its_rest_leaves_the_next_ones_answers(self):
        folder, first = self.start("ok", rest=5)
        time.sleep(2.5)     # its first pass is over; the runner's time ran out and it ended the engine
        servers = subprocess.run(["pgrep", "-f", f"{folder}/bin/llama-server"], capture_output=True, text=True).stdout.split()
        for pid in servers:
            with contextlib.suppress(ProcessLookupError):
                if pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0] == sys.executable.encode():
                    os.kill(int(pid), signal.SIGKILL)
        second = self.launch_in(folder, "ok", rest=5)
        out, _ = first.communicate(timeout=60)
        self.assertEqual(parsers.parse_llama_two_pass(out)[1]["why"], "the server ended between the passes")
        self.assertIsNone(second.poll())
        code, out, (passes, launch) = self.finish(folder, second)
        self.assertEqual((code, launch["why"], out.count("data: [DONE]")), (0, "ok", 2), out)
        self.assertIn("listening on", launch["log"])

    def test_what_a_killed_script_left_is_taken_away_by_the_next(self):
        folder, first = self.start("slow", rest=1)
        time.sleep(1.5)
        first.kill()
        first.communicate(timeout=10)
        self.assertTrue(list((folder / "dev").glob("two_pass_*")))
        subprocess.run(["pkill", "-9", "-f", f"{folder}/bin/llama-server"], check=False)
        code, _, (passes, _) = self.finish(folder, self.launch_in(folder, "ok", rest=1))
        self.assertEqual((code, len(passes)), (0, 2))

    def test_three_passes_rest_before_each(self):
        code, out, (passes, launch) = self.finish(*self.start("ok", rest=2, passes=("--passes=3",)))
        self.assertEqual((code, launch["why"], out.count("data: [DONE]"), len(passes)), (0, "ok", 3, 3), out)
        for before, after in zip(passes, passes[1:]):
            self.assertAlmostEqual(after["startedAt"] - before["endedAt"], 2, delta=0.7)

    def test_every_way_to_fail_says_why_and_leaves_nothing(self):
        for mode, limit, why in (("no-start", 20, "the server ended before it was ready"),
                                 ("never-ready", 2, "the server did not say where it listens within 2 s"),
                                 ("slow", 2, "pass 1 was not complete after 2 s"),
                                 ("die", 20, "the server ended in pass 2"),
                                 ("die-late", 20, "the server ended in pass 2"),
                                 ("refuse", 20, "pass 1 was refused: HTTP/1.1 400 Bad Request")):
            with self.subTest(mode):
                code, _, (_, launch) = self.finish(*self.start(mode, limit=limit))
                self.assertEqual((code, launch["why"]), (1, why))

    def test_a_time_limit_from_outside_stops_the_server_within_two_seconds(self):
        # `timeout -k 2` sends TERM and kills the script two seconds later; a server that ignores TERM is gone before that. The
        # shortest of up to four launches counts: a computer busy with other work adds its own delay
        for mode in ("slow", "deaf"):
            with self.subTest(mode):
                took = []
                while not took or min(took) >= 2 and len(took) < 4:
                    folder, process = self.start(mode, rest=30)
                    time.sleep(1.5)
                    process.send_signal(signal.SIGTERM)
                    t0 = time.time()
                    code, _, (_, launch) = self.finish(folder, process)
                    took.append(time.time() - t0)
                    self.assertEqual((code, launch["why"]), (143, "ended by a signal"))
                self.assertLess(min(took), 2)


class SideBuildTools(unittest.TestCase):
    def test_a_text_row_needs_the_server_and_the_push_sends_it(self):
        opts = {"file": "m.gguf", "engine-build": "b11469-snapdragon", "backend": "npu"}
        tool = lambda task: cell.tool_in_own_folder("llama.cpp", "o/m", task, opts)  # noqa: E731
        folder = f"{cell.ENGINES_DIR}/b11469-snapdragon"
        self.assertEqual([tool(t) for t in ("short-chat", "long-context-1024-gen256", "native-benchmark-1024x256")],
                         [f"{folder}/bin/{t}" for t in ("llama-server", "llama-server", "llama-bench")])
        with patch.object(cell, "TWO_PASS", False):
            self.assertEqual(tool("short-chat"), f"{folder}/bin/llama-cli")
        # every llama.cpp build a list of ours runs has the server and its library in the registry, so both are sent
        pins = cell.load_pins()
        for tag in ("b11469-snapdragon", "b13368-snapdragon"):
            names = cell.side_build_pins(cell.side_build(f"{cell.ENGINES_DIR}/{tag}/bin/llama-server"), pins)
            self.assertLessEqual({"bin/llama-server", "lib/libllama-server-impl.so"}, set(names))

    # the lists also name builds of another harness, which this registry does not hold
    @patch.object(cell, "script_settings", lambda _: {"threads": 6, "GGML_HEXAGON_OPPOLL": "1"})
    def test_the_command_of_a_side_build_names_every_path_in_full(self):
        # so that the folder a launch starts in decides only which libraries the engine finds beside it: a llama.cpp build's own
        rows, folders = 0, set()
        for path in sorted((ROOT / "matrices").glob("*.cells")):
            try:
                anchors, payload, _ = campaign.parse_cells(str(path))
            except (ValueError, SystemExit):
                continue  # a list of another platform's runner
            for row in anchors + payload:
                if row["runtime"] not in ("litert-lm", "llama.cpp") or not row["opts"].get("engine-build") \
                        or not row["opts"].get("file"):
                    continue
                rows += 1
                tag, (start, command) = row["opts"]["engine-build"], campaign.planned_command(row)[0].split(" && ", 1)
                own = f"{cell.ENGINES_DIR}/{tag}/{'bin' if tag.endswith('-snapdragon') else 'lib'}"
                self.assertEqual(start, f"cd {own if row['runtime'] == 'llama.cpp' else cell.DEV_DIR}", f"{path.name}: {command}")
                folders.add(start)
                values = [v for word in shlex.split(command) for v in word.split("=", 1)[-1].split(":")]
                self.assertEqual([v for v in values if v.startswith(".") or re.match(r"[\w.-]+/[\w./-]+\.\w+$", v)], [],
                                 f"{path.name}: {command}")
        self.assertGreater(rows, 100)
        self.assertGreater(len(folders), 1)


if __name__ == "__main__":
    if not TOOLS:
        print("note: TWO_PASS_PHONE_TOOLS is not set, llama_two_pass.sh itself is not checked", file=sys.stderr)
    unittest.main(verbosity=2)

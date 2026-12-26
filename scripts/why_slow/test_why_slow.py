#!/usr/bin/env python3
"""Tests of `./bench profile`: no phone, no network. Fake engines print what the real ones print, a fake simpleperf writes the
real file format, and the script that runs on the phone runs here under sh.

  python3 scripts/why_slow/test_why_slow.py
"""
import contextlib
import datetime
import html
import io
import json
import os
import pathlib
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from unittest import mock
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import legs as legs_mod  # noqa: E402
import orders  # noqa: E402
import read_ops  # noqa: E402
import read_stacks  # noqa: E402
import report  # noqa: E402
import rows as rows_mod  # noqa: E402
import words  # noqa: E402

DATA = os.path.join(HERE, "testdata")


# ---- fakes -----------------------------------------------------------------------------------------------------------

def varint(n):
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        out.append((n & 0x7F) | (0x80 if n > 0x7F else 0))
        n >>= 7
        if not n:
            return bytes(out)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def sample_file(samples, event="cpu-clock:u", lost=0):
    """samples: [(time ns, tid, weight, [(function, file), ... outermost first])] -> the bytes report-sample --protobuf writes."""
    files, out = {}, []

    def number(name, path):
        symbols = files.setdefault(path, [])
        if name not in symbols:
            symbols.append(name)
        return list(files).index(path), symbols.index(name)
    for when, tid, weight, frames in samples:
        body = field(1, when) + field(2, tid)
        for name, path in reversed(frames):
            file_id, symbol = number(name, path) if name else (0, -1)
            body += field(3, field(1, 0x1000) + field(2, file_id) + field(3, symbol))
        out.append(field(1, body + field(4, weight) + field(5, 0)))
    out.append(field(2, field(1, len(samples)) + field(2, lost)))
    for n, (path, symbols) in enumerate(files.items()):
        out.append(field(3, field(1, n) + field(2, path) + b"".join(field(3, s) for s in symbols)))
    for tid in sorted({s[1] for s in samples}):
        out.append(field(4, field(1, tid) + field(2, 100) + field(3, "litert_lm_advan")))
    out.append(field(5, field(1, event)))
    return b"SIMPLEPERF" + struct.pack("<H", 1) + b"".join(struct.pack("<I", len(r)) + r for r in out) + struct.pack("<I", 0)


ENGINE = "/data/local/tmp/llmbench/why/a/litert_lm_advanced_main"
LIBC = "/apex/com.android.runtime/lib64/bionic/libc.so"
MAIN = [("main", ENGINE), ("litert::lm::RunLiteRtLm(litert::lm::LiteRtLmSettings const&)", ENGINE)]
PREFILL = MAIN + [("litert::lm::Tasks::Prefill(litert::lm::LlmExecutor&, std::optional<litert::lm::BenchmarkInfo>&)", ENGINE)]
DECODE = MAIN + [("litert::lm::Tasks::Decode(litert::lm::LlmExecutor&, litert::lm::ExecutorPrefillParams const&)", ENGINE)]
GEMM = [("xnn_compute_qp8gemm", ENGINE), ("xnn_qd8_f32_qb4w_gemm_minmax_ukernel_1x16c8__neoni8mm", ENGINE)]
WORKER = [("thread_main", ENGINE)]


def two_phase_samples(prefill_ms=1000, decode_ms=4000, load_ms=500, step_ms=10):
    """A main thread and one worker. Decode: main 60 % gemm, 20 % memmove, 20 % off the CPU; worker 50 % gemm, 50 % spinning."""
    out, t = [], 0
    ns = step_ms * 1_000_000
    for _ in range(load_ms // step_ms):
        out.append((t, 100, ns, MAIN + [("litert::lm::LoadModel()", ENGINE)]))
        t += ns
    for _ in range(prefill_ms // step_ms):
        out += [(t, 100, ns, PREFILL + GEMM), (t, 101, ns, WORKER + GEMM)]
        t += ns
    for i in range(decode_ms // step_ms):
        if i % 5 < 3:
            out.append((t, 100, ns, DECODE + GEMM))
        elif i % 5 == 3 or i == decode_ms // step_ms - 1:
            out.append((t, 100, ns, DECODE + [("__memmove_aarch64_simd", LIBC)]))
        out.append((t, 101, ns, WORKER + GEMM if i % 2 else WORKER))
        t += ns
    return out


def litert_output(prompt_tokens, prefill_ms, tokens, step_ms, prefill_ops=None, step_ops=None, dropped=False, after_ms=0, after_tokens=2):
    """What litert_lm_advanced_main prints; with ops {name: (ms, calls)} also the table of --enable_profiling."""
    text = ["I0000 00:00:1789195090.612591   12790 litert_lm_lib.cc:868] Running single-turn conversation"]
    if dropped:
        text.append("INFO: Warning: Dropping ProfileBuffer event.")
    text += ["BenchmarkInfo:", "  Time to first token: 1.06 s", "  Prefill Turns (Total 1 turns):",
             f"    Prefill Turn 1: Processed {prompt_tokens} tokens in {prefill_ms / 1000}s duration.",
             f"      Prefill Speed: {prompt_tokens / prefill_ms * 1000:.2f} tokens/sec."]
    text += [f"    Prefill Turn 2: Processed {after_tokens} tokens in {after_ms}ms duration."] if after_ms else []
    text += ["  Decode Turns (Total 1 turns):",
             f"    Decode Turn 1: Processed {tokens} tokens in {tokens * step_ms / 1000}s duration.",
             f"      Decode Speed: {1000 / step_ms:.2f} tokens/sec."]
    if step_ops:
        names = sorted(set(prefill_ops) | set(step_ops))
        row = {n: (prefill_ops.get(n, (0, 0))[0] + tokens * step_ops.get(n, (0, 0))[0],
                   prefill_ops.get(n, (0, 0))[1] + tokens * step_ops.get(n, (0, 0))[1]) for n in names}
        whole = sum(ms for ms, _ in row.values())
        text += ["  Profile Summary:", "=" * 20 + " Summary by node type " + "=" * 20,
                 "%60s %10s %10s %10s %10s %10s %14s" % ("[Node type]", "[count]", "[avg ms]", "[avg %]", "[cdf %]", "[mem KB]", "[times called]")]
        done = 0
        for name, (ms, calls) in sorted(row.items(), key=lambda r: -r[1][0]):
            done += ms
            text.append("%60s %10d %10.3f %9.3f%% %9.3f%% %10.3f %14d" % (name, 1, ms / calls, 100 * ms / whole, 100 * done / whole, 0, calls))
        text += ["", f"Timings (microseconds): count={len(row)} curr={round(whole * 1000)}", "Memory (bytes): count=0"]
    return "\n".join(text) + "\n"


FC, BMM, COPY_OP = "Delegate/Fully Connected (NC, QD8, F32, QB4W) GEMM", "Delegate/Batch Matrix Multiply (NC, F32) GEMM", "DYNAMIC_UPDATE_SLICE"
PRE_OPS = {FC: (700.0, 280), BMM: (200.0, 56), COPY_OP: (20.0, 56)}
STEP_OPS = {FC: (12.0, 280), BMM: (4.0, 56), COPY_OP: (1.0, 56)}


def record(runtime="litert-lm-cpu", engine="v0.21.0", model="litert-community/Qwen3-0.6B", file="Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm",
           task="long-context-1024-gen256"):
    return {"runtime": runtime, "engineVersion": engine, "model": {"id": model, "file": f"{model.replace('/', '_')}_{file}", "sha256": "ab" * 32},
            "task": task, "device": {"modelIdentifier": "Pixel 8a", "systemName": "Android"}, "conditions": {"contextTokens": 2048},
            "metrics": {"promptTokenCount": 1355, "generatedTokenCount": 256}}


def csv_row(runtime, model, file, campaign, when, decode, task="long-context-1024-gen256", device="Pixel 8a", context="2048", **more):
    return {"source": f"results/raw/{campaign}/app-path-android/{runtime}-{when}.json", "campaign": f"results/raw/{campaign}", "platform": "android",
            "timestamp": when, "runtime": runtime, "engine_version": "v0.21.0", "model_id": model, "model_file": f"{model.replace('/', '_')}_{file}",
            "quantization": "INT4", "task": task, "decode_tps": str(decode), "prefill_tps": "100", "context_tokens": context, "device": device, "cold_run": "True", "ttft_ms": "", "gen_tokens": "256", "prompt_tokens": "1355",
            "mem_footprint_median_mb": "", "mem_resident_median_mb": "", **more}


# ---- the engine's timers ---------------------------------------------------------------------------------------------

class Timers(unittest.TestCase):
    def test_durations(self):
        for text, want in (("1.234567891s", 1234.567891), ("850.2ms", 850.2), ("1m2.5s", 62500), ("12.345us", .012345)):
            self.assertAlmostEqual(read_ops.duration_ms(text), want, places=6)
        self.assertRaises(ValueError, read_ops.duration_ms, "about 3s")

    def test_prompt_and_decode_are_taken_apart(self):
        short = litert_output(1355, 1000, 2, 20, PRE_OPS, STEP_OPS)
        long = litert_output(1355, 1000, 66, 20, PRE_OPS, STEP_OPS)
        got = read_ops.litert(short, long)
        self.assertAlmostEqual(got["decode"]["parts"][FC], 12, delta=.05)
        self.assertAlmostEqual(got["prefill"]["parts"][FC], 700, delta=.7)
        self.assertAlmostEqual(got["decode"]["calls"][BMM], 56)
        self.assertEqual(got["prefill"]["calls"][BMM], 56)
        self.assertAlmostEqual(got["decode"]["wall"], 20, places=6)
        self.assertAlmostEqual(got["decode"]["between"], 3, delta=.05)
        self.assertAlmostEqual(got["prefill"]["between"], 80, delta=1)

    def test_a_prompt_turn_after_the_answer_is_taken_off(self):
        """The engine's table is read after the last turn. Two tokens more for Qwen3, the whole prompt again for LFM3 1.7B."""
        for tokens, ms in ((2, 100), (1355, 1000)):
            with self.subTest(tokens=tokens):
                ops = {k: (spent * (1000 + ms) / 1000, n * 2) for k, (spent, n) in PRE_OPS.items()}
                launches = [litert_output(1355, 1000, n, 20, ops, STEP_OPS, after_ms=ms, after_tokens=tokens) for n in (2, 66)]
                got = read_ops.litert(*launches)
                self.assertAlmostEqual(got["prefill"]["wall"], 1000)
                self.assertAlmostEqual(got["prefill"]["parts"][FC], 700, delta=1)
                self.assertAlmostEqual(got["prefill"]["parts"][BMM], 200, delta=1)
                self.assertAlmostEqual(got["prefill"]["between"], 80, delta=2)
                self.assertIsNone(got["prefill"]["calls"][FC])                      # both turns' count is not the prompt's
                self.assertAlmostEqual(got["decode"]["parts"][FC], 12, delta=.05)   # the answer has no part in it
                self.assertEqual(got["prefill"]["after"], {"tokens": tokens, "ms": float(ms)})

    def test_a_slower_prompt_in_one_launch_is_no_part_of_the_answer(self):
        """The two launches are told apart by their tokens. 10 % on a prompt of a second would be 1.6 ms on each of 64 tokens."""
        for after in (0, 1000):
            for slower in (1.1, 0.9):
                with self.subTest(after=after, slower=slower):
                    turns = 2 if after else 1
                    launches = [litert_output(1355, 1000 * f, n, 20, {k: (ms * f * turns, c * turns) for k, (ms, c) in PRE_OPS.items()}, STEP_OPS,
                                              after_ms=after * f, after_tokens=1355) for n, f in ((2, 1), (66, slower))]
                    got = read_ops.litert(*launches)
                    self.assertAlmostEqual(got["decode"]["parts"][FC], 12, delta=.05)
                    self.assertAlmostEqual(got["decode"]["parts"][BMM], 4, delta=.05)
                    self.assertAlmostEqual(got["prefill"]["parts"][FC], 700, delta=1)
                    self.assertAlmostEqual(got["decode"]["calls"][FC], 280)

    def test_on_a_gpu_a_second_prompt_turn_is_no_slow_timer(self):
        """The whole prompt twice in the table looked like 184 % of the launch without timers."""
        ops = {k: (spent * 2, n * 2) for k, (spent, n) in PRE_OPS.items()}
        launches = [{"kind": "timers", "side": "a", "tokens": n, "exit": 0,
                     "output": litert_output(1355, 1000, n, 60, ops, STEP_OPS, after_ms=1000, after_tokens=1355)} for n in (2, 66)]
        got = report.operations({"key": "a", "backend": "gpu"}, launches, {"prefill": {"ms": 1000, "tokens": 1355}, "decode": {"ms": 256 * 20, "tokens": 256}})
        self.assertAlmostEqual(got["prefill"]["covered"], .92, delta=.01)
        self.assertAlmostEqual(got["prefill"]["groups"][0]["items"][0]["ms"], 700, delta=1)

    def test_a_gpu_is_held_against_the_launch_without_timers(self):
        """Timed kernels run one by one: that launch takes three times as long, the kernels' own times do not."""
        launches = [{"kind": "timers", "side": "a", "tokens": n, "exit": 0, "output": litert_output(1355, 3000, n, 60, PRE_OPS, STEP_OPS)} for n in (2, 66)]
        got = report.operations({"key": "a", "backend": "gpu"}, launches, {"prefill": {"ms": 1000, "tokens": 1355}, "decode": {"ms": 256 * 20, "tokens": 256}})
        self.assertAlmostEqual(got["decode"]["ms"], 20)
        self.assertAlmostEqual(got["decode"]["covered"], .85, delta=.01)
        self.assertAlmostEqual(got["decode"]["timedMs"], 60)
        self.assertEqual(report.leading({"backend": "gpu", "operations": got, "functions": {"decode": {}}}), "operations")

    def test_a_table_with_missing_steps_is_refused(self):
        short = litert_output(1355, 1000, 2, 20, PRE_OPS, STEP_OPS)
        long = litert_output(1355, 1000, 66, 20, PRE_OPS, STEP_OPS, dropped=True)
        with self.assertRaisesRegex(read_ops.NoTimers, "buffer"):
            read_ops.litert(short, long)

    def test_a_reply_that_ended_early_is_refused(self):
        short = litert_output(1355, 1000, 2, 20, PRE_OPS, STEP_OPS)
        with self.assertRaisesRegex(read_ops.NoTimers, "ended early"):
            read_ops.litert(short, litert_output(1355, 1000, 5, 20, PRE_OPS, STEP_OPS))

    def test_no_table(self):
        with self.assertRaises(read_ops.NoTimers):
            read_ops.table("BenchmarkInfo:\n")

    def test_a_container_is_not_added_to_what_it_contains(self):
        ops = dict(STEP_OPS, LITERT_METAL=(17.0, 1))
        parts, inside = read_ops.table(litert_output(1355, 1000, 66, 20, {}, ops))
        self.assertNotIn("LITERT_METAL", parts)
        self.assertAlmostEqual(inside["LITERT_METAL"], 17 * 66, delta=.1)

    def test_a_partial_table(self):
        text = litert_output(128, 1000, 256, 20, {}, {"SLICE": (10.0, 1)}, dropped=True)
        parts, inside = read_ops.table(text)
        self.assertEqual(inside, {})
        self.assertAlmostEqual(sum(ms for ms, _ in parts.values()), 2560, delta=1)
        self.assertEqual(max(parts, key=lambda n: parts[n][0]), "SLICE")
        self.assertIn(read_ops.DROPPED, text)
        self.assertEqual(read_ops.turns(text)["decode"][0], 256)


# ---- samples ---------------------------------------------------------------------------------------------------------

class Stacks(unittest.TestCase):
    def test_simpleperf_file(self):
        samples, info = read_stacks.simpleperf(sample_file(two_phase_samples(), lost=3))
        self.assertEqual(info["event"], "cpu-clock:u")
        self.assertEqual(info["lost"], 3)
        self.assertEqual(samples[0].frames[-1], ("litert::lm::LoadModel()", "litert_lm_advanced_main"))
        self.assertEqual(samples[-1].thread, "litert_lm_advan")

    def test_a_function_without_a_name_keeps_its_address(self):
        samples, _ = read_stacks.simpleperf(sample_file([(1, 100, 5, [("main", ENGINE), ("", "")])]))
        self.assertEqual(samples[0].frames[-1][0], "[no name] +0x1000")

    def test_stacks_are_settled(self):
        """As v0.21.0's own look on a phone: assembly labels, a wait loop's own check, kernel addresses without names."""
        kernel = "[kernel.kallsyms]"
        for frames, last in (([("kai_run_matmul_x", ""), ("label_opt_3", "")], "kai_run_matmul_x"),
                             ([("slinky::thread_pool_impl::wait_for(int)", ""), ("slinky::function_ref<bool ()>::get_impl<int>(void*)", "")], "slinky::thread_pool_impl::wait_for(int)"),
                             ([("ynn::run_dot", ""), ("slinky::function_ref<bool ()>::get_impl<int>(void*)", "")], "slinky::function_ref<bool ()>::get_impl<int>(void*)"),
                             ([("madvise", "libc.so"), ("[no name] +0xffff1", kernel), ("[no name] +0xffff2", kernel)], read_stacks.KERNEL),
                             ([("label_4", "")], "label_4")):
            self.assertEqual(read_stacks.settled(frames)[-1][0], last)
        self.assertEqual(len(read_stacks.settled([("madvise", "libc.so"), ("a", kernel), ("b", kernel)])), 2)
        self.assertEqual(words.of_function(read_stacks.bare(read_stacks.KERNEL), kernel), words.KERNEL)

    def test_the_thread_that_gives_the_answer(self):
        """llama.cpp names no phase: it is the thread that hands the graph out, not a worker that was busier."""
        rows = [(n * 1000, 7, 1000, [("llama_decode", ""), ("ggml_graph_compute_thread", "")]) for n in range(5)]
        rows += [(n * 1000, 8, 1000, [("ggml_graph_compute_secondary_thread", ""), ("ggml_graph_compute_thread", "")]) for n in range(9)]
        samples, _ = read_stacks.simpleperf(sample_file(rows))
        self.assertEqual(read_stacks.caller(samples), 7)

    def test_groups_only_one_side_splits_are_compared_as_one(self):
        def table(**groups):
            return {"groups": [{"words": w, "ms": ms, "items": [{"name": n, "ms": ms}]} for n, (w, ms) in groups.items()]}
        first = table(gemm=(words.MATMUL, 60), idle=(report.IDLE_OR_MISSING, 10))
        other = table(flash_attn=(words.ATTENTION, 90), vec_dot=(words.MATMUL, 20), idle=(report.IDLE, 1))
        got = {r["name"]: (r["a"], r["b"]) for r in report.differences(first, other, "groups")}
        self.assertEqual(got, {report.WITH_ATTENTION: (60, 110), report.IDLE_OR_MISSING: (10, 1)})
        self.assertEqual(report.differences(first, other, "items")[0]["name"], "flash_attn")
        got = {r["name"] for r in report.differences(first, table(gemm=(words.MATMUL, 50), idle=(report.IDLE, 1)), "groups")}
        self.assertEqual(got, {words.MATMUL, report.IDLE_OR_MISSING})

    def test_the_flame_graph_parts_the_threads(self):
        samples, _ = read_stacks.simpleperf(sample_file([(1, 1, 10, DECODE + GEMM), (1, 2, 30, WORKER + GEMM)]))
        self.assertEqual([(k["n"], k["v"]) for k in report.flame_tree(samples, 1)["c"]],
                         [("the other threads", .75), ("the thread that gives the answer", .25)])

    def test_a_gpu_rows_idle_time_names_the_gpu(self):
        leg = {"kind": "functions", "side": "a", "phase": None, "mask": None, "speeds": {"decode": {"ms": 1000, "tokens": 10, "tps": 10}},
               "samples": lambda: read_stacks.simpleperf(sample_file([(n * 10**6, 1, 10**5, DECODE + GEMM) for n in range(1000)]))}
        tables, _, _ = report.functions({"key": "a", "backend": "gpu", "label": "x"}, [leg], {})
        self.assertEqual(tables["decode"]["groups"][0]["words"], report.IDLE_ON_GPU)

    def test_two_thread_pools_on_fewer_cores(self):
        rows = []
        for n in range(1000):
            rows.append((n * 10**6, 1, 10**6, DECODE + GEMM))
            rows += [(n * 10**6, tid, 10**6 // 2, WORKER + (GEMM if tid < 4 else [])) for tid in range(2, 8)]
        samples, _ = read_stacks.simpleperf(sample_file(rows))
        table, _ = report.phase_table(samples, (0, 10**9), "cpu-clock", {"ms": 1000, "tokens": 10}, "decode", report.cores_of("f0"), read_stacks.NAMES)
        self.assertEqual((table["others"]["threads"], table["others"]["cores"]), (6, 3))
        self.assertAlmostEqual(table["others"]["worked"], 2 * .5 / 3, delta=.01)

    def test_not_a_sample_file(self):
        with self.assertRaises(read_stacks.NoSamples):
            read_stacks.simpleperf(b"PERFILE2" + b"\0" * 50)

    def test_bare_names(self):
        for name, want in ((DECODE[-1][0], "litert::lm::Tasks::Decode"), ("void tflite::ops::Run<bool, int>(bool const*)", "tflite::ops::Run"),
                           ("(anonymous namespace)::Go()", "{anon}::Go"), ("xnn_f32_gemm", "xnn_f32_gemm")):
            self.assertEqual(read_stacks.bare(name), want)

    def test_phases_from_the_names_on_the_stacks(self):
        samples, _ = read_stacks.simpleperf(sample_file(two_phase_samples()))
        found, how = read_stacks.windows(samples, {})
        self.assertEqual(how, "names on the stacks")
        self.assertAlmostEqual((found["prefill"][1] - found["prefill"][0]) / 1e6, 1000, delta=10)
        self.assertAlmostEqual((found["decode"][1] - found["decode"][0]) / 1e6, 4000, delta=20)

    def test_phases_from_the_engines_durations(self):
        raw = [(t * 1_000_000, 100, 1_000_000, [("main", "llama-cli"), ("ggml_graph_compute_thread", "libggml-cpu.so")]) for t in range(0, 6000, 5)]
        raw += [(t * 1_000_000, 100, 1_000_000, [("main", "llama-cli"), ("exit", LIBC)]) for t in range(6000, 6400, 5)]
        samples, _ = read_stacks.simpleperf(sample_file(raw))
        found, how = read_stacks.windows(samples, {"prefill": 1000, "decode": 4500})
        self.assertIn("durations", how)
        self.assertEqual(found["decode"], (1_495_000_000, 5_995_000_000))
        self.assertEqual(found["prefill"], (495_000_000, 1_495_000_000))

    def test_perf_script(self):
        text = ("llama-bench  4242/4243  1234.500000:    1000000 cpu-clock:u: \n"
                "\t    7f12 ggml_vec_dot_q4_0_q8_0+0x12 (/x/libggml-cpu.so)\n\t    7f00 ggml_compute_forward_mul_mat+0x100 (/x/libggml-cpu.so)\n"
                "\t    5500 [unknown] (/x/llama-bench)\n\n").replace("4242/4243", "4243")
        samples, info = read_stacks.perf(text)
        self.assertEqual(info["event"], "cpu-clock:u")
        self.assertEqual([f[0] for f in samples[0].frames], ["[no name] +0x5500", "ggml_compute_forward_mul_mat", "ggml_vec_dot_q4_0_q8_0"])
        self.assertEqual(samples[0].tid, 4243)

    def test_macos_sample(self):
        text = ("Analysis of sampling yardstick\nCall graph:\n"
                "    100 Thread_7   DispatchQueue_1: com.apple.main-thread  (serial)\n"
                "    + 100 start  (in dyld) + 6000  [0x1]\n"
                "    +   90 main  (in yardstick) + 4  [0x2]\n"
                "    +   ! 60 litert::lm::Tasks::Decode(int)  (in yardstick) + 4  [0x3]\n"
                "    +   ! 30 __ulock_wait  (in libsystem_kernel.dylib) + 8  [0x4]\n"
                "    40 Thread_8\n    + 40 start_wqthread  (in libsystem_pthread.dylib) + 8  [0x5]\n\n"
                "Total number in stack (recursive counted multiple, when >=5):\n")
        samples, info = read_stacks.macos_sample(text)
        got = {(s.tid, s.frames[-1][0]): s.weight for s in samples}
        self.assertEqual(got, {(7, "litert::lm::Tasks::Decode(int)"): 60_000_000, (7, "__ulock_wait"): 30_000_000, (7, "start"): 10_000_000,
                               (8, "start_wqthread"): 40_000_000})
        self.assertEqual(info["recorded"], 140)


# ---- names -----------------------------------------------------------------------------------------------------------

class Words(unittest.TestCase):
    def test_functions(self):
        for name, file, want in (("xnn_qd8_f32_qb4w_gemm_minmax_ukernel_1x16c8__neoni8mm", "", words.MATMUL), ("thread_main", "", words.WAIT),
                                 ("__memmove_aarch64_simd", "libc.so", words.COPY), ("xnn_x32_packw_gemm_goi_ukernel_x8__neon", "", words.PACK),
                                 ("xnn_f32_raddstoreexpminusmax_ukernel__neonfma", "", words.SOFTMAX), ("ggml_vec_dot_q4_0_q8_0", "", words.MATMUL),
                                 ("clSetKernelArg", "libGLES_mali.so", words.DRIVER), ("ggml_barrier", "", words.WAIT),
                                 ("__aarch64_swp4_acq", "", words.WAIT), ("litert::lm::TopPSampler::Sample", "", words.SAMPLE),
                                 ("xnn_f32_vadd_ukernel__neon_u8", "", words.MATH), ("xnn_qs8_f32_vcvt_ukernel__neon_u32", "", words.CONVERT),
                                 ("something_new", "", words.OTHER)):
            self.assertEqual(words.of_function(name, file), want, name)

    def test_operations(self):
        for name, want in ((FC, words.WEIGHTS), (BMM, words.ATTENTION), (COPY_OP, words.CACHE), ("SLICE", words.MOVE), ("Delegate/Add (ND)", words.MATH),
                           ("Delegate/fc1x1_int4_weights -> sigmoid -> mul", words.WEIGHTS), ("Delegate/UploadOrBindTensorBuffer", words.TRANSFER),
                           ("TfLiteYnnpackDelegate", words.YNN), ("Delegate/Softmax (NC, F32)", words.SOFTMAX), ("Delegate/Copy (NC, X32)", words.MOVE)):
            self.assertEqual(words.of_operation(name), want, name)

    def test_ggml_operation(self):
        frames = [("ggml_graph_compute_thread", ""), ("ggml_compute_forward_mul_mat_one_chunk(ggml_compute_params const*)", ""), ("ggml_vec_dot_q4_0_q8_0", "")]
        self.assertEqual(words.ggml_operation(frames, read_stacks.bare), "mul_mat")


# ---- rows and launches -----------------------------------------------------------------------------------------------

class WithoutTheRecords(unittest.TestCase):
    """The README's clone has the tables and no results/raw/."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="why-clone-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.addCleanup(setattr, rows_mod, "ROOT", rows_mod.ROOT)
        rows_mod.ROOT = self.tmp
        self.rows = []
        for name, rec in (("a.json", record()), ("b.jsonl", record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "q.gguf"))):
            source = f"results/raw/2026-12-01-x-android/app-path-android/{name}"
            path = os.path.join(self.tmp, source)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            OnThePhone.write(path, "\n".join(json.dumps(dict(rec, timestamp=t)) for t in (("1", "2") if name.endswith("l") else ("1",))))
            self.rows.append({"source": source, "timestamp": "1", "runtime": rec["runtime"], "device": rec["device"]["modelIdentifier"],
                              "model_id": rec["model"]["id"], "model_file": rec["model"]["file"], "context_tokens": "", "task": rec["task"]})

    def test_the_record_comes_from_git(self):
        def git(*argv):
            subprocess.run(["git", "-C", self.tmp, "-c", "user.name=t", "-c", "user.email=t@example.com", *argv], check=True, capture_output=True)
        git("init", "-q")
        git("add", "-A")
        git("commit", "-qm", "x")
        shutil.rmtree(os.path.join(self.tmp, "results"))
        self.assertEqual(rows_mod.read_record(self.rows[0])["runtime"], "litert-lm-cpu")
        self.assertEqual(rows_mod.read_record(self.rows[1])["timestamp"], "1")
        self.assertEqual(legs_mod.sides_for(record(), ["llama.cpp"], self.rows, {})[1]["engine"], "b13368")

    def test_and_a_clone_that_cannot_get_it_says_how(self):
        shutil.rmtree(os.path.join(self.tmp, "results"))
        with self.assertRaisesRegex(rows_mod.CannotProfile, r"run `git sparse-checkout add '/results/raw/2026-12-01-x-android/'` first"):
            rows_mod.read_record(self.rows[0])


class OlderPairs(unittest.TestCase):
    """scripts/profile: the tables of the pairs that were stored before `./bench profile`."""

    def test_both_tables_draw_one_line_between_prompt_and_decode(self):
        sys.path.insert(0, os.path.join(rows_mod.ROOT, "scripts", "profile"))
        self.addCleanup(sys.path.remove, os.path.join(rows_mod.ROOT, "scripts", "profile"))
        import prof_cmp
        folder = tempfile.mkdtemp(prefix="why-pairs-")
        self.addCleanup(shutil.rmtree, folder)
        rows = [("Fully Connected", 2.0, 256), ("SLICE", 1.0, 225), ("PAD", 3.0, 4)]        # 256 steps asked for, 225 of them recorded
        table = "".join(f"  {name}  0.0  {ms:.3f}  {ms:.3f}  1.0%  1.0%  0.0  {n}  [{name}]:0\n" for name, ms, n in rows)
        OnThePhone.write(os.path.join(folder, "x_cpu_prof.log"), f"===== Run Order =====\n  [node type]\n{table}===== Top =====\n")
        text = prof_cmp.compare(folder, "x", 256)
        self.assertIn("profiled sum decode 737 ms, prefill 12 ms", text)
        self.assertIn("SLICE", text.split("prefill: ms summed")[0].split("decode: ms summed")[1])


class Rows(unittest.TestCase):
    table = [csv_row("litert-lm-cpu", "litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-12-01-x", "2026-12-01T00:00:00Z", 15),
             csv_row("litert-lm-cpu", "litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-12-08-x", "2026-12-08T00:00:00Z", 16),
             csv_row("litert-lm-cpu", "litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-12-08-x", "2026-12-08T01:00:00Z", 18),
             csv_row("litert-lm-cpu-ynnpack", "litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-12-08-x", "2026-12-08T02:00:00Z", 19),
             csv_row("llama.cpp", "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf", "2026-12-08-x", "2026-12-08T03:00:00Z", 30),
             csv_row("litert-lm-cpu", "litert-community/Qwen3-1.7B", "Qwen3-1.7B.litertlm", "2026-12-08-x", "2026-12-08T04:00:00Z", 8)]

    def test_words_find_the_newest_campaign(self):
        runs = rows_mod.find("Pixel 8a litert-lm-cpu Qwen3-0.6B long-context-1024-gen256", self.table)
        self.assertEqual({r["campaign"] for r in runs}, {"results/raw/2026-12-08-x"})
        self.assertEqual(rows_mod.stored(runs)["decode"], 17)
        self.assertEqual({r["runtime"] for r in runs}, {"litert-lm-cpu"})

    def test_the_stored_speed_is_the_one_of_the_tables(self):
        def runs(platform, *rows):
            return [dict(csv_row("litert-lm-cpu", "litert-community/Qwen3-0.6B", "q.litertlm", "c", f"2026-12-08T0{n}:00:00Z", decode, task="short-chat", **more),
                         platform=platform, prefill_tps=prefill) for n, (decode, prefill, more) in enumerate(rows)]
        cold = [(20, "100", {}), (22, "110", {}), (21, "105", {})]
        warm = [(30, "300", {"cold_run": "False"}), (32, "320", {"cold_run": "False"})]
        spoilt = [(2, "9", {"first_ever": "True"}), (3, "9", {"text_check": "FAIL:reply-loop"}), (4, "9", {"cpu_capped": "true", "cpu_cap_drop_pct": "40"})]
        got = rows_mod.stored(runs("android", *cold, *warm, *spoilt))
        self.assertEqual((got["decode"], got["prefill"], got["runs"], got["regime"]), (21, 105, 3, "cold"))
        got = rows_mod.stored(runs("mac", *cold, *warm))
        self.assertEqual((got["decode"], got["prefill"], got["runs"], got["regime"]), (31, 310, 2, "warm"))
        for platform, there, want in (("mac", cold[:1], (20, 100, 1, "cold")), ("mac", cold + spoilt, (21, 105, 3, "cold")), ("android", warm, (31, 310, 2, "warm"))):
            got = rows_mod.stored(runs(platform, *there))             # only runs of the kind that the tables do not show for it
            self.assertEqual((got["decode"], got["prefill"], got["runs"], got["regime"]), want)
        got = rows_mod.stored(runs("mac", (20, "100", {"run_flags": "prompt-clock-early"}), (22, "110", {})))
        self.assertEqual((got["decode"], got["prefill"], got["runs"]), (21, 110, 2))
        got = rows_mod.stored(runs("android", *spoilt))
        self.assertEqual((got["decode"], got["prefill"], got["runs"]), (None, None, 0))
        self.assertEqual(sum(got["left_out"].values()), 3)
        self.assertTrue(any(why.startswith("its text check failed") for why in got["left_out"]), got["left_out"])
        import page
        self.assertIn("no run counts", page.speed_section({"stored": got, "sides": []}))
        # a run on another build's CPU library: another speed than this version's, so it stands beside no other engine's
        foreign = {"run_flags": "engine-part-of-another-build-b7"}
        got = rows_mod.stored(runs("android", *cold, (90, "900", foreign)))
        self.assertEqual((got["decode"], got["prefill"], got["runs"], list(got["left_out"].values())), (21, 105, 3, [1]))
        got = rows_mod.stored(runs("android", (90, "900", foreign), (91, "900", foreign)))
        self.assertEqual((got["decode"], got["prefill"], got["runs"], list(got["left_out"].values())), (None, None, 0, [2]))
        self.assertIn("another build (b7)", next(iter(got["left_out"])))
        self.assertIn("no run counts", page.speed_section({"stored": got, "sides": []}))
        self.assertIn("median of 3 cold", page.speed_section({"stored": rows_mod.stored(runs("android", *cold)), "sides": []}))

    def test_a_launch_of_two_passes_is_read_by_the_one_that_counts(self):
        first, second = self.table[1:3]
        passes = [dict(first, counted_pass="2", launch_pass="1", cold_run="True"), dict(second, counted_pass="2", launch_pass="2", cold_run="False")]
        self.assertEqual((rows_mod.stored(passes)["decode"], rows_mod.stored(passes)["runs"]), (18, 1))

    def test_a_summary_source_can_name_a_pass_in_a_first_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "run.jsonl.attempt1")
            record = {"device": {"modelIdentifier": "fixture"}, "runtime": "litert-lm", "task": "short-chat",
                      "model": {"id": "fixture/model"}}
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(record, id="first")) + "\n\n" + json.dumps(dict(record, id="second")) + "\n")
            row = {"source": path, "source_record": "second", "timestamp": ""}
            self.assertEqual(rows_mod.read_record(row)["id"], "second")
            self.assertEqual(rows_mod.record_of(path + ":second", [])[0]["id"], "second")

    def test_a_full_name_finds_its_own_row(self):
        for row in self.table:
            found = rows_mod.find(rows_mod.name_of(row), self.table)
            self.assertEqual(found[0]["model_file"], row["model_file"])
            self.assertEqual(found[0]["runtime"], row["runtime"])

    def test_a_name_that_fits_several_is_not_guessed(self):
        with self.assertRaisesRegex(rows_mod.NoRow, r'2 configurations.*\n  ./bench profile "'):
            rows_mod.find("Pixel 8a litert-lm-cpu long-context-1024-gen256", self.table)

    def test_a_file_that_is_no_record(self):
        import why
        folder = tempfile.mkdtemp(prefix="why-file-")
        self.addCleanup(shutil.rmtree, folder)
        no_device = record()
        del no_device["device"]
        for name, text in (("profile.json", '{"complete": true, "sides": []}'), ("a.json", json.dumps(no_device)), ("b.json", "[1]"), ("c.json", "{"),
                           ("d.json", ""), ("e.jsonl", ""), ("f.jsonl", '{"device": null}\n')):
            path, said = os.path.join(folder, name), io.StringIO()
            OnThePhone.write(path, text)
            with self.subTest(name), contextlib.redirect_stderr(said):
                self.assertEqual(why.main([path]), 2)
                self.assertIn(f"{path} is not the record of a run", said.getvalue())
        OnThePhone.write(path, json.dumps(dict(record(), engineVersion="")))        # the table has such rows
        self.assertEqual(rows_mod.record_of(path, [])[0]["engineVersion"], "")
        OnThePhone.write(path, json.dumps(no_device) + "\n" + json.dumps(record()) + "\n\n")
        self.assertEqual(rows_mod.record_of(path, [])[0], json.loads(json.dumps(record())))

    def test_no_such_row(self):
        with self.assertRaisesRegex(rows_mod.NoRow, "no row at all has: qwen9"):
            rows_mod.find("Pixel 8a Qwen9", self.table)

    def test_another_runtime_beside(self):
        name, _ = rows_mod.beside_runtime(record(), "llama.cpp", self.table)
        self.assertIn("Qwen3-0.6B-Q4_K_M.gguf", name)
        with self.assertRaises(rows_mod.NoRow):
            rows_mod.beside_runtime(record(), "executorch-xnnpack", self.table)


class SameFolder(unittest.TestCase):
    """`--beside llama.cpp` on a comparison's record means the other side of that comparison."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="why-folder-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.mine = self.put("litert.jsonl", record())

    def put(self, name, rec, when="2026-12-23T01:00:00", **more):
        path = os.path.join(self.tmp, name)
        OnThePhone.write(path, "\n".join(json.dumps(dict(rec, timestamp=when, run=n, **more)) for n in (1, 2)) + "\n")
        return path

    def rival(self, **more):
        return dict(record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "q.gguf"), **more)

    def find(self, runtime="llama.cpp"):
        return rows_mod.in_same_folder(self.mine, record(), runtime)

    def test_the_other_side_of_a_comparison(self):
        OnThePhone.write(os.path.join(self.tmp, "compare.json"), '{"files": []}')
        OnThePhone.write(os.path.join(self.tmp, "cut.json"), '{"runtime": "llama')
        self.assertIsNone(self.find())
        self.put("a.jsonl", self.rival(task="native-benchmark-1024x256"), "2026-12-23T09:00:00")
        self.put("b.jsonl", self.rival(device={"modelIdentifier": "SM-S942Q", "systemName": "Android"}), "2026-12-23T09:00:00")
        self.put("c.jsonl", self.rival(conditions={"profiling": True}), "2026-12-23T09:00:00")
        self.assertIsNone(self.find())
        want = self.put("d.jsonl", self.rival())
        self.put("e.jsonl", self.rival(), "2026-12-22T01:00:00")
        self.put("f.jsonl", dict(self.rival(), model={"id": "unsloth/Qwen3-1.7B-GGUF"}), "2026-12-23T09:00:00")
        self.assertEqual(self.find(), want)
        self.assertIsNone(self.find("executorch-xnnpack"))

    def test_a_model_the_repository_has_no_name_for(self):
        mine = dict(record(), model={"id": "me/tiny-litert"})
        self.mine = self.put("litert.jsonl", mine)
        want = self.put("d.jsonl", dict(self.rival(), model={"id": "me/tiny-GGUF"}))
        self.assertIsNone(rows_mod.in_same_folder(self.mine, mine, "llama.cpp"))         # a campaign's folder: it is some other model
        OnThePhone.write(os.path.join(self.tmp, "compare.json"), '{"files": []}')
        self.assertEqual(rows_mod.in_same_folder(self.mine, mine, "llama.cpp"), want)    # ./bench compare ran one model
        self.put("e.jsonl", dict(self.rival(), model={"id": "me/other-GGUF"}))
        self.assertIsNone(rows_mod.in_same_folder(self.mine, mine, "llama.cpp"))         # which one is not known

    def test_a_file_that_is_no_record_is_passed_over(self):
        want = self.put("d.jsonl", self.rival())
        for name in ("d.json.attempt1", "x.json.gz", "d.jsonl.tmp"):
            OnThePhone.write(os.path.join(self.tmp, name), json.dumps(self.rival()))
        self.assertEqual(self.find(), want)
        old = rows_mod.record_of
        self.addCleanup(setattr, rows_mod, "record_of", old)

        def no_row(path, rows=None):
            if path.endswith("e.json"):
                raise rows_mod.NoRow("not found")
            return old(path, rows)
        rows_mod.record_of = no_row
        OnThePhone.write(os.path.join(self.tmp, "e.json"), "{}")
        self.assertEqual(self.find(), want)

    def test_two_models_are_named(self):
        import host
        other = self.put("d.json", dict(record("llama.cpp", "b13368", "unsloth/Qwen3-1.7B-GGUF", "q.gguf")))
        with open(other, encoding="utf-8") as fh:
            one = json.loads(fh.readline())
        OnThePhone.write(other, json.dumps(one))
        for sides in (legs_mod.sides_for(record(), [other], [], {}), host.sides_for(record(), [other], [])):
            self.assertRegex(sides[0]["label"], r"^litert-lm-cpu v0\.21\.0 \(Qwen3-0\.6B\)$")
            self.assertRegex(sides[1]["label"], r"^llama\.cpp b13368 \(Qwen3-1\.7B-GGUF\)$")
        self.assertNotIn("(", legs_mod.sides_for(record(), [self.put("e.jsonl", self.rival())], [], {})[1]["label"])

    def test_the_command_takes_it(self):
        import why
        want, seen = self.put("d.jsonl", self.rival()), []
        old = why.on_phone
        self.addCleanup(setattr, why, "on_phone", old)
        self.addCleanup(setattr, why.shutil, "which", why.shutil.which)
        why.shutil.which = lambda tool, *a, **k: tool                # gcloud need not be installed here
        why.on_phone = lambda record, stored, name, args, all_rows, out: seen.append(args.beside)
        with unittest.mock.patch.object(why.shutil, "which", lambda tool: f"/bin/{tool}"), \
                unittest.mock.patch.dict(os.environ, BENCH_CLOUD_PROJECT="my-project"):       # not every computer has gcloud
            self.assertEqual(why.main([self.mine, "--beside", "llama.cpp", "--beside", "v0.20.2", "--beside", "executorch-xnnpack", "--ddp", "akita-35"]), 0)
        self.assertEqual(seen, [[want, "v0.20.2", "executorch-xnnpack"]])


class WhereTheRowStands(unittest.TestCase):
    def setUp(self):
        import where
        self.where, self.tmp = where, tempfile.mkdtemp(prefix="why-where-")
        self.real = where.SCHEDULE, where.MATRICES
        self.addCleanup(shutil.rmtree, self.tmp)
        os.makedirs(os.path.join(self.tmp, "matrices"))
        for name, value in (("SCHEDULE", os.path.join(self.tmp, "schedule.json")), ("MATRICES", os.path.join(self.tmp, "matrices")),
                            ("today", lambda: datetime.date(2026, 12, 24))):       # a Thursday
            self.addCleanup(setattr, where, name, getattr(where, name))
            setattr(where, name, value)
        self.line = "android litert-lm litert-community/Qwen3-0.6B long-context-1024-gen256 backend=cpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048"
        self.schedule(split=[{"cells": "matrices/t.cells"}], extra_cells=[{"cells": "matrices/x.cells", "tag": "x"}], monthly=[{"cells": "matrices/m.cells"}])

    def schedule(self, for_now=None, **device):
        OnThePhone.write(self.where.SCHEDULE, json.dumps({"for_now": for_now, "devices": {
            "pixel8a": dict(device, identifier="Pixel 8a", display="Pixel 8a", platform="android"),
            "s26": {"identifier": "SM-S942Q", "display": "Galaxy S26", "platform": "android", "split": [{"cells": "matrices/s.cells"}]}}}))

    def put(self, name, *lines):
        OnThePhone.write(os.path.join(self.tmp, "matrices", name), "\n".join(("# a list",) + lines) + "\n")

    def said(self, rec=None, **stored):
        return self.where.lines(rec or record(), dict({"campaign": "results/raw/c", "date": "2026-12-14"}, **stored))

    def test_a_list_of_this_device(self):
        self.put("t.cells", self.line.replace("1024-gen256", "4096-gen256"), self.line)
        self.put("s.cells", self.line)
        place, again = self.said()
        now = f"echo {shlex.quote(self.line)} > /tmp/row.cells && ./bench matrix /tmp/row.cells --platform android"
        self.assertEqual(place, "This row on the page of ./bench page: Pixel 8a, CPU, Qwen 3 0.6B, long-context-1024-gen256. Last measured 2026-12-14.")
        self.assertEqual(again, "On the schedule: Pixel 8a, once a week, planned by 27 December 2026 (matrices/t.cells:3). "
                                f"To measure it now, on a phone of your own: {now}")
        alone = os.path.join(self.tmp, "row.cells")
        subprocess.run(["sh", "-c", now.partition(" > ")[0] + f" > {shlex.quote(alone)}"], check=True)       # the line is a list of its own
        self.assertEqual(self.where.line_of(record(), alone), 1)
        self.put("m.cells", self.line)
        self.put("x.cells", self.line)
        self.schedule(split=[{"cells": "matrices/t.cells"}, {"cells": "matrices/x.cells"}], monthly=[{"cells": "matrices/m.cells"}])
        self.assertIn("On the schedule: Pixel 8a, once a week, planned by 27 December 2026 (matrices/t.cells:3, matrices/x.cells:2); Pixel 8a, only when a person",
                      self.said()[1])
        self.assertIn("; Pixel 8a, only when a person starts it (matrices/m.cells:2). To measure", self.said()[1])

    def test_the_day_of_the_next_turn(self):
        """A week runs from Monday to Sunday, a month from its first Monday to the day before the next one's. What was measured in this week or
        month is planned again in the next one."""
        self.schedule(split=[{"cells": "matrices/t.cells"}], extra_cells=[{"cells": "matrices/x.cells", "tag": "x"}])
        for name, last, want in (("t.cells", "2026-12-20", "once a week, planned by 27 December 2026"), ("t.cells", "2026-12-21", "once a week, planned by 3 January 2027"),
                                 ("x.cells", "2026-12-01", "once a week if a night is left for it, planned by 27 December 2026")):
            with self.subTest(list=name, last=last):
                self.put(name, self.line)
                self.assertEqual(self.where.scheduled(record(), last), [(f"Pixel 8a, {want}", f"matrices/{name}:2")])
                self.put(name)
        self.schedule(parts=[{"cells": "matrices/t.cells"}], monthly=[{"cells": "matrices/m.cells"}])
        self.put("m.cells", self.line)
        for now, last, want in ((datetime.date(2026, 12, 24), "2026-12-02", "3 January 2027"), (datetime.date(2026, 12, 24), "2026-12-07", "31 January 2027"),
                                (datetime.date(2027, 1, 2), "2026-12-02", "3 January 2027"), (datetime.date(2027, 1, 2), "2027-01-02", "31 January 2027")):
            with self.subTest(today=now, last=last), unittest.mock.patch.object(self.where, "today", lambda: now):
                self.assertEqual(self.where.scheduled(record(), last)[0][0], f"Pixel 8a, once a month if a night is left for it, planned by {want}")
        self.schedule(split=[{"cells": "matrices/t.cells"}], monthly=[{"cells": "matrices/m.cells"}])          # the job reads no monthly list there
        self.assertEqual(self.where.scheduled(record(), "2026-12-02")[0][0], "Pixel 8a, only when a person starts it")
        self.put("m.cells")
        self.put("t.cells", self.line)
        for now, want in ((datetime.date(2026, 12, 21), "27 December 2026"), (datetime.date(2026, 12, 27), "27 December 2026"),
                          (datetime.date(2026, 12, 28), "3 January 2027")):
            with unittest.mock.patch.object(self.where, "today", lambda: now):
                self.assertEqual(self.where.scheduled(record(), "2026-12-14")[0][0], f"Pixel 8a, once a week, planned by {want}")
        self.assertIn("Last measured 2026-12-22.", self.said(newest="2026-12-22")[0])          # the reader named an older record
        self.assertIn("by 3 January 2027", self.said(newest="2026-12-22")[1])

    def test_a_night_after_midnight_is_the_new_day(self):
        """02:00 on a Monday in Tokyo is Sunday in the record."""
        import rows
        import time
        rows_ =[{"timestamp": f"2026-12-{at}", "campaign": f"c{at[:2]}", "platform": "", "source": "x.json", "decode_tps": "10", "prefill_tps": "",
                  **{k: "" for k in rows.CONFIG if k != "platform"}} for at in ("13T17:30:00Z", "20T17:30:00Z", "02T17:30:00.500000+00:00")]
        self.addCleanup(time.tzset)
        with unittest.mock.patch.dict(os.environ, TZ="Asia/Tokyo"):
            time.tzset()
            self.assertEqual(rows._stored(rows_[:1], rows_)["newest"], "2026-12-21")
            self.assertEqual(rows._stored(rows_[2:], rows_[2:])["newest"], "2026-12-03")

    def test_the_row_was_measured_again_since(self):
        """row.json keeps what the table had on the day of the profile. The terminal's last lines are of today's table."""
        import rows
        rows_ = [dict({k: "" for k in rows.CONFIG}, platform="android", device="Pixel 8a", runtime=runtime, model_id="m/x", task="short-chat",
                      timestamp=f"2026-12-{day}T03:00:00Z", source=source) for runtime, day, source in
                 (("litert-lm-cpu", "14", "a.jsonl"), ("litert-lm-gpu", "15", "a.jsonl"), ("litert-lm-cpu", "20", "b.json"), ("litert-lm-gpu", "22", "c.json"))]
        mine = dict(record(), model={"id": "m/x"}, task="short-chat", runtime="litert-lm-cpu", conditions={}, metrics={})
        with unittest.mock.patch.object(rows, "load", lambda: rows_):
            self.assertEqual(rows.of_today(mine, {"source": "a.jsonl", "date": "2026-12-14"}), {"source": "a.jsonl", "date": "2026-12-14", "newest": "2026-12-20"})
            self.assertEqual(rows.of_today(mine, {"source": "c.json"})["newest"], "2026-12-22")
            self.assertEqual(rows.of_today(mine, {"source": "own.json"}), {"source": "own.json"})
        with unittest.mock.patch.object(rows, "RUNS", os.path.join(self.tmp, "none.csv")):
            self.assertEqual(rows.of_today(mine, {"source": "a.jsonl"}), {"source": "a.jsonl"})

    def test_a_change_of_the_schedule(self):
        """While it holds, some lists rest, by their own name or because one of the change has their rows, and the change has lists of its own."""
        self.put("x.cells", self.line)
        self.put("y.cells", self.line)
        self.put("n.cells", self.line)
        lists = dict(extra_cells=[{"cells": "matrices/x.cells", "tag": "x"}, {"cells": "matrices/y.cells", "tag": "y"}])
        change = {"until": "2026-12-27T12:00", "devices": {"pixel8a": {"rests": {"x": "no newer release"},
                                                                       "first": [{"cells": "matrices/n.cells", "tag": "n", "instead_of": ["y"]}]}}}
        self.schedule(for_now=change, **lists)
        self.assertEqual(self.where.scheduled(record(), "2026-12-14"), [("Pixel 8a, on a list for the nights until 27 December 2026", "matrices/n.cells:2"),
                                                                        ("Pixel 8a, rests until 27 December 2026", "matrices/x.cells:2"),
                                                                        ("Pixel 8a, rests until 27 December 2026", "matrices/y.cells:2")])
        with unittest.mock.patch.object(self.where, "today", lambda: datetime.date(2026, 12, 28)):
            self.assertEqual({words for words, _ in self.where.scheduled(record(), "2026-12-14")},
                             {"Pixel 8a, once a week if a night is left for it, planned by 3 January 2027"})
        self.schedule(auto=False, **lists)
        self.assertEqual(self.where.scheduled(record(), "2026-12-14")[0][0], "Pixel 8a, only when a person starts it")

    def test_a_phone_of_a_lab(self):
        """Its record has the kind of the phone in modelIdentifier, as the phone on the bench has. It is another device all the same."""
        self.put("t.cells", self.line)
        self.put("d.cells", self.line)
        lab = dict(record(), device=dict(record()["device"], ddp={"deviceId": "akita-35"}))
        self.assertEqual(self.where.scheduled(lab, "2026-12-14"), [])
        self.assertIn("Pixel 8a (DDP akita-35), CPU, ", self.said(lab)[0])
        self.assertIn("Nothing measures it again by itself. Now: echo ", self.said(lab)[1])
        schedule = {"devices": {"pixel8a": {"identifier": "Pixel 8a", "display": "Pixel 8a", "split": [{"cells": "matrices/t.cells"}]},
                                "lab": {"identifier": "Pixel 8a (DDP akita-35)", "display": "Pixel 8a (lab)", "cells": "matrices/d.cells", "interval_days": 6}}}
        OnThePhone.write(self.where.SCHEDULE, json.dumps(schedule))
        self.assertEqual(self.where.scheduled(lab, "2026-12-14"),
                         [("Pixel 8a (lab), at most once in 6 days, and only while its paid lab session is switched on", "matrices/d.cells:2")])
        self.assertEqual([place for _, place in self.where.scheduled(record(), "2026-12-14")], ["matrices/t.cells:2"])

    def test_the_schedule_of_this_repository(self):
        """Every list in it has words: a day, or whose hand starts it."""
        self.where.SCHEDULE, self.where.MATRICES = self.real
        with open(self.where.SCHEDULE, encoding="utf-8") as fh:
            schedule = json.load(fh)
        for key, dev in schedule["devices"].items():
            for part, kind, words in self.where.lists_of(key, dev, schedule.get("for_now")):
                self.assertRegex(words or self.where.turn(part, kind, dev, datetime.date(2026, 12, 1)), r" \d{1,2} [A-Z][a-z]+ 20\d\d$|^only when a person starts it$")

    def test_a_line_that_is_not_this_row(self):
        for other in (self.line.replace("backend=cpu", "backend=gpu"), self.line.replace("wi4b32", "wi8"), self.line.replace("tokens=2048", "tokens=4096"),
                      self.line.replace("0.6B long", "1.7B long"), self.line + " exclude=too-large", self.line + " exclude-on=pixel8a:too-hot"):
            self.put("t.cells", other)
            self.assertEqual(self.where.scheduled(record(), "2026-12-14"), [], other)

    def test_a_list_nobody_schedules(self):
        self.put("s.cells", self.line)                                # another phone's
        self.put("tracked-onchange.cells", self.line)
        self.assertEqual(self.said()[1], f"Nothing measures it again by itself. Now: echo {shlex.quote(self.line)} > /tmp/row.cells && "
                                         "./bench matrix /tmp/row.cells --platform android")

    def test_a_list_that_leaves_this_phone_out(self):
        """By the schedule's name of the phone: `bench matrix` would measure nothing there."""
        key = next(iter(self.where.devices(record())))
        self.put("onchange-a.cells", f"{self.line} exclude-on={key}:too-big")
        self.assertIn("no list in matrices/ has this row for this device", self.said()[1])
        self.put("onchange-b.cells", self.line)
        self.assertIn("Now: echo ", self.said()[1])
        self.assertNotIn("exclude-on", self.said()[1])

    def test_no_list_and_no_table(self):
        self.put("t.cells", "not a line of a list")
        self.assertEqual(self.said(campaign=""), ["This run is in no table of this repository.",
                                                     "Nothing measures it again by itself: no list in matrices/ has this row for this device."])

    def test_a_new_file_beside_this_one(self):
        source = "results/raw/c/app-path-android/x.json"
        for rec, more in ((record(), " --controls 2"), (record("litert-lm-gpu"), " --controls 3")):
            self.assertEqual(self.said(rec, source=source)[0], "Changed the model file? This runs the new one beside this row's, on the same machine: "
                             f"./bench profile {source} --beside path/to/the/new.litertlm{more}")
        self.assertIn("--beside path/to/the/new.gguf", self.said(record("llama.cpp"), source=source)[0])
        linux = dict(record("litert-lm"), device={"systemName": "Linux", "modelIdentifier": "Example CPU"})
        self.assertTrue(self.said(linux, source=source)[0].endswith("--beside path/to/the/new.litertlm"))          # one launch a side there
        for rec in (record("litert-lm-npu"), dict(record(), device={"systemName": "macOS", "modelIdentifier": "Mac16,9"})):
            self.assertNotIn("Changed the model file", self.said(rec, source=source)[0])
        self.assertEqual(len(self.said(source=source)), 3)

    def test_a_run_of_a_comparison(self):
        folder = os.path.join(self.tmp, "c w")
        os.makedirs(os.path.join(folder, "app-path-android"))
        plan = {"base": "test/toy", "set": "w8", "files": [{"runtime": "litert-lm", "local": "/m/old.litertlm"}, {"runtime": "llama.cpp", "local": "/m/x.gguf"}]}
        source = os.path.join(folder, "app-path-android", "x.json")
        for more, device in (({"platform": "android", "device": "s26"}, " --device s26"), ({"platform": "linux-cpu"}, ""), ({}, "")):
            OnThePhone.write(os.path.join(folder, "compare.json"), json.dumps(dict(plan, **more)))
            new, report_, again = self.said(source=source)
            self.assertIn(f"./bench profile {shlex.quote(source)} --beside path/to/the/new.litertlm", new)
            self.assertTrue(report_.endswith(f"./bench compare --report {shlex.quote(folder)}"), report_)
            self.assertTrue(again.endswith(f": ./bench compare test/toy --set w8{device} --file llama.cpp=/m/x.gguf --file litert-lm=path/to/the/new.litertlm"), again)
            self.assertIn("(with litert-lm=/m/old.litertlm there: with the old one)", again)
        plan = {"base": "test/toy", "set": "w8", "files": [{"runtime": "litert-lm", "file": "old.litertlm"}]}      # a file of the Hub
        self.assertEqual(self.where.compare_again(plan, "litert-lm"), (
            "Nothing measures it again by itself. The same comparison now, with the new file (without the last --file: with the old one):",
            "./bench compare test/toy --set w8 --file litert-lm=path/to/the/new.litertlm"))


class FromAComparison(unittest.TestCase):
    """The way from a comparison's report to the profile: one line to copy, or the comparison's folder."""

    def setUp(self):
        import test_compare
        self.kinds = test_compare.CompareTest, test_compare.PhoneCompareTest

    def case(self, kind=0):
        """A comparison of compare's own tests, in its own folder."""
        case = self.kinds[kind]("cli")
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def linux(self, **speeds):
        case = self.case()
        case.on_linux()
        import run_linux_cpu
        run_linux_cpu.machine.return_value[0].update(systemName="Linux")
        rc, screen, error, _ = case.linux_run("test/toy", replies=("fits",) * 4, **speeds)
        self.assertEqual((rc, error), (0, ""))
        return case, case.private_record_dir(), screen

    def profile(self, *argv):
        """(exit code, what it printed) of a dry run."""
        import host
        import run_linux_cpu
        import why
        out = io.StringIO()
        with unittest.mock.patch.object(why.rows_mod, "load", lambda path=None: []), unittest.mock.patch.object(host, "perf_allowed", lambda: None), \
                unittest.mock.patch.object(run_linux_cpu, "machine", lambda: ({}, {"cpuThreads": 3, "cpusAllowedList": "1,3,5"})), \
                unittest.mock.patch.object(run_linux_cpu, "RUNS", run_linux_cpu.RUNS), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return why.main([*argv, "--dry-run"]), out.getvalue()

    def the_line(self, text):
        """(its words, its command) of a report. Under it stands only what every report ends with."""
        above, _, rest = text.partition(" Where the time goes")
        command, *end = rest.split("\n", 1)[1].strip("\n").splitlines()
        self.assertRegex(end[-1], "^(All checks passed|Not all checks passed|Every)", text)
        self.assertLessEqual(len([line for line in end if line]), 2, text)          # where the log is, and the last line
        return above.splitlines()[-1] + " Where the time goes" + rest.split("\n", 1)[0], command

    def test_the_report_of_a_linux_computer_has_the_line(self):
        case, folder, screen = self.linux(llama=(4, 4, 4))
        report_again = case.cli("--report", str(folder))[1]
        for text in (screen, report_again):
            words, command = self.the_line(text)
            self.assertEqual(words, "LiteRT-LM is furthest behind at reading the prompt in native-benchmark-1024x256: the number of llama.cpp is 2.00 times "
                                    "as high. Where the time goes, in both:")
            self.assertRegex(text, r"On the CPU, llama\.cpp (?:is|gives) 2\.00 times ")       # the report's own words
            argv = shlex.split(command)
            self.assertEqual((argv[:2], argv[3:]), (["./bench", "profile"], ["--beside", "llama.cpp"]))
        rc, said = self.profile(*argv[2:])
        self.assertEqual(rc, 0, said)
        self.assertIn("The row: Example CPU litert-lm test/toy-litert", said)
        self.assertIn(" native-benchmark-1024x256 ctx2048\n", said)
        self.assertIn("litert-lm ", said)
        self.assertIn("llama-server -m ", said)                       # the model file is found without --model-file
        by_folder = self.profile(str(folder))
        self.assertEqual(by_folder[0], 0, by_folder[1])
        self.assertTrue(by_folder[1].startswith(words.partition(" Where the time goes")[0] + "\n"), by_folder[1])
        self.assertEqual(by_folder[1].splitlines()[1:], said.splitlines())

    def test_nowhere_behind(self):
        case, folder, screen = self.linux()
        self.assertNotIn("bench profile", screen + case.cli("--report", str(folder))[1])
        rc, said = self.profile(str(folder))
        self.assertEqual(rc, 2)
        self.assertIn("names no place where LiteRT-LM is behind: either it is not, or the report gives no order. One of these profiles a row of it:\n"
                      "  ./bench profile ", said)
        rc, said = self.profile(*shlex.split(said.splitlines()[-1])[2:])
        self.assertEqual((rc, said.count("The row: ")), (0, 1), said)

    def test_no_order_no_line(self):
        """A number that may not be called the worse one leads nowhere: here the starts overlap."""
        case, folder, _ = self.linux(llama=(4, 1, 4))
        self.assertNotIn("bench profile", case.cli("--report", str(folder))[1])

    def test_a_report_without_an_order_is_not_called_ahead(self):
        """llama.cpp's number is twice as high here, but one start gives no order."""
        case, folder, _ = self.linux(llama=(4, 4, 4))
        plan = json.loads((folder / "compare.json").read_text())
        (folder / "compare.json").write_text(json.dumps(dict(plan, starts=1)))
        self.assertNotIn("bench profile", case.cli("--report", str(folder))[1])
        rc, said = self.profile(str(folder))
        self.assertEqual(rc, 2)
        self.assertIn("either it is not, or the report gives no order.", said)

    def test_a_phone(self):
        case = self.case(1)
        folder = case.phone_records()
        listed = {f["runtime"]: f["file"] for f in json.loads((folder / "compare.json").read_text())["files"]}
        for path in (folder / "app-path-android").glob("l*.json"):
            rec = json.loads(path.read_text())
            rec["model"]["file"] = listed[rows_mod.arm(rec["runtime"])[0]]
            rec["metrics"].update(decodeTokensPerSecond=rec["metrics"]["decodeTokensPerSecond"] * {"litert-lm-cpu": 1, "litert-lm-gpu": 1, "llama.cpp": 9}[rec["runtime"]])
            path.write_text(json.dumps(rec))
        with unittest.mock.patch("render_leaderboard.order", lambda plat, task, one, other, metric, digits=2: (1, "same bits") if metric == "decode_tps" else None):
            rc, report_, error = case.cli("--report", str(folder))
            self.assertEqual(rc, 0, error)
            words, command = self.the_line(report_)
            self.assertEqual(words, "LiteRT-LM is furthest behind at writing the answer in long-context-1024-gen256: the number of llama.cpp is 4.09 to 5.40 "
                                    "times as high. Where the time goes, in both:")
            self.assertIn(", 4.09 to 5.40 times\n", report_)              # a rough number: the report has the same range
            self.assertRegex(command, r"^  \./bench profile \S+/app-path-android/litert-lm-cpu-long-context-1024-gen256-2\.json --beside llama\.cpp$")
            self.assertIn("The row: Example litert-lm-cpu ", self.profile(*shlex.split(command)[2:])[1])
            self.assertIn("The row: Example litert-lm-cpu ", self.profile(str(folder))[1])

    def test_a_row_that_cannot_be_profiled_gives_way_to_the_next(self):
        import profile_next
        case = self.case(1)
        folder = case.phone_records()
        far, near, rival = (profile_next.Behind(times, "android", "long-context-1024-gen256", "decode_tps", ours, theirs, f"{times:.2f}") for times, ours, theirs in (
            (3.0, "litert-lm-npu", "llama.cpp"), (2.0, "litert-lm-cpu", "llama.cpp"), (4.0, "litert-lm-gpu", "llama.cpp-gpu")))
        self.assertEqual([profile_next.place(folder, places)[0] for places in ([far, near], [near])], [
            f"LiteRT-LM is {word}behind at writing the answer in long-context-1024-gen256: the number of llama.cpp is 2.00 times as high." for word in ("", "furthest ")])
        self.assertEqual(profile_next.place(folder, [rival])[2], [])       # profile runs llama.cpp on a phone's CPU only
        self.assertIsNone(profile_next.place(folder, [far]))
        with unittest.mock.patch("compare.report_campaign", lambda directory: profile_next._heard.append(far)):
            self.assertIn("where this comparison's report has LiteRT-LM behind, `profile` cannot run its row. One of these", self.profile(str(folder))[1])

    def test_an_iphone_and_a_mac_have_no_line_yet(self):
        case = self.case(1)
        folder = case.iphone_records({})
        with unittest.mock.patch("render_leaderboard.order", lambda plat, task, one, other, metric, digits=2: (1, "same bits") if metric == "decode_tps" else None):
            text = case.cli("--report", str(folder))[1]
            rc, said = self.profile(str(folder))
        self.assertRegex(text, r"\n\nLiteRT-LM is furthest behind at writing the answer in \S+: the number of \S+ is \S+ times as high\. `\./bench profile` does "
                               r"not run on an iPhone yet; to see where the time goes, attach Instruments by hand, as (\S+) says\.\n")
        self.assertNotIn("  ./bench profile", text)
        self.assertTrue(os.path.isfile(os.path.join(rows_mod.ROOT, re.search(r"as (skills/\S+) says", text)[1])))
        self.assertEqual(rc, 2)
        self.assertIn("has no row of LiteRT-LM that `profile` can run", said)
        import profile_next
        mac, npu = (profile_next.Behind(2, plat, "short-chat", "prefill_tps", "litert-lm", "mlx-swift", "2.00") for plat in ("mac", "android"))
        self.assertIn("is furthest behind at reading the prompt in short-chat: the number of mlx-swift is 2.00 times as high. `./bench profile` does not run on "
                      "a Mac yet;", profile_next.by_hand([mac]))
        self.assertIn("LiteRT-LM is behind at", profile_next.by_hand([npu, mac]))
        self.assertIsNone(profile_next.by_hand([npu]))

    def test_a_folder_that_is_no_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            rc, said = self.profile(folder)
            self.assertEqual(rc, 2)
            self.assertIn("no comparison is in this folder", said)
            self.assertNotIn("no stored row", said)


class ANewModelFile(unittest.TestCase):
    """--beside <file>: the row's own command with another model file, and the lines after a profile that lead there."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="why-new-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.file = os.path.join(self.tmp, "new.litertlm")
        OnThePhone.write(self.file, "other weights")

    def test_on_a_phone(self):
        import phone
        rec = record()
        rec["model"].update(bytes=5, hfRepoId="litert-community/Qwen3-0.6B")
        sides = legs_mod.sides_for(rec, [self.file], [], {})
        self.assertEqual([s["label"] for s in sides], ["litert-lm-cpu v0.21.0 with the row's file", "litert-lm-cpu v0.21.0 with new.litertlm"])
        self.assertEqual({k for k in sides[0] if sides[0][k] != sides[1].get(k)}, {"label", "key", "file", "modelSha256", "modelBytes", "repo"})
        self.assertEqual(phone.own_model(sides[1], "/not/this"), self.file)
        more = os.path.join(self.tmp, "newer.litertlm")
        OnThePhone.write(more, "still other weights")
        self.assertEqual([s["label"] for s in legs_mod.sides_for(rec, [self.file, more], [], {})],
                         [f"litert-lm-cpu v0.21.0 with {file}" for file in ("the row's file", "new.litertlm", "newer.litertlm")])

    def test_two_files_of_one_name(self):
        """The repaired file often has the old one's name: on the phone they lie apart, and both are pushed."""
        import phone
        rec = record()
        same = os.path.join(self.tmp, os.path.basename(legs_mod.raw_file(rec)))
        OnThePhone.write(same, "other weights")
        sides = legs_mod.sides_for(rec, [same], [], {})
        with unittest.mock.patch.object(legs_mod, "engine_files", lambda *a: []):
            import why
            args = why.options(["x"])[1]
            args.around = []
            push, _ = phone.prepare(sides, args, {}, "f0")
        models = [entry for entry in push if entry["kind"] == "model"]
        self.assertEqual(len({entry["device"] for entry in models}), 2, models)
        self.assertEqual(models[1]["local"], same)
        self.assertNotEqual(sides[0]["modelSha256"], sides[1]["modelSha256"])

    def test_the_second_run_of_a_day_has_a_folder_of_its_own(self):
        import why
        folder = os.path.join(self.tmp, "2026-12-23-profile-x")
        self.assertEqual(why.next_folder(folder), folder)
        os.makedirs(folder)
        self.assertEqual(why.next_folder(folder), folder)              # a try without a page: start_folder judges it
        for name in ("", "-2"):
            os.makedirs(folder + name, exist_ok=True)
            OnThePhone.write(os.path.join(folder + name, "profile.html"), "a page")
        self.assertEqual(why.next_folder(folder), folder + "-3")
        rec, seen = os.path.join(self.tmp, "r.json"), []
        OnThePhone.write(rec, json.dumps(record()))
        with unittest.mock.patch.object(why, "default_folder", lambda record: folder), unittest.mock.patch.object(why, "on_phone", lambda *a: seen.append(a[-1])), \
                contextlib.redirect_stdout(io.StringIO()):
            why.profile_row(rec, why.options([rec])[1], [])
            why.profile_row(rec, why.options([rec, "--out", folder])[1], [])
        self.assertEqual(seen, [folder + "-3", folder])

    def test_a_file_that_does_not_fit(self):
        import host
        rec = record()
        for text, said in ((self.file + "x.litertlm", "no such file"), (os.path.join(self.tmp, "m.gguf"), "does not run such a file")):
            if said.startswith("does"):
                OnThePhone.write(text, "x")
            with self.assertRaisesRegex(legs_mod.CannotProfile, said):
                legs_mod.sides_for(rec, [text], [], {})
        rec["device"] = {"modelIdentifier": "Mac16,9", "systemName": "macOS"}
        with self.assertRaisesRegex(legs_mod.CannotProfile, "on Android and Linux"):
            host.sides_for(rec, [self.file], [])

    def test_on_linux(self):
        import host
        rec = record()
        rec["device"] = {"modelIdentifier": "Example CPU", "systemName": "Linux"}
        first, second = host.sides_for(rec, [self.file], [])
        self.assertEqual((first["key"], second["key"], second["modelPath"], second["file"]), ("a", "b", self.file, "new.litertlm"))
        self.assertNotIn("modelPath", first)
        self.assertEqual(second["engine"], first["engine"])


class Lines(unittest.TestCase):
    """The one function that writes a finished command, for a report, a page and the terminal."""

    def row(self, **changes):
        return dict({"platform": "android", "runtime": "litert-lm-cpu", "engine_version": "v0.21.0", "source": "results/raw/c/app-path-android/a b.json", "source_record": ""}, **changes)

    def test_a_build_that_nobody_else_can_get(self):
        """As `profile` itself: where it says "not published", no page names it."""
        for changes, want in (({"engine_version": "main@b7c40ea81", "_build": "main-b7c40ea81"}, False), ({"engine_version": "main-25016d6ef-pregpu"}, False),
                              ({"_build": "v0.21.0-pregpu"}, True), ({"_build": "v0.18.0-pregpu"}, False), ({"_build": ""}, True), ({"engine_version": "v0.3.0"}, False),
                              ({"runtime": "llama.cpp", "engine_version": "b13368"}, True), ({"runtime": "llama.cpp", "engine_version": "own"}, False),
                              ({"runtime": "litert-lm", "platform": "linux"}, True), ({"runtime": "litert-lm", "platform": "linux", "engine_version": "main-1"}, False)):
            row = self.row(**changes)
            with self.subTest(changes):
                self.assertEqual(bool(rows_mod.command_of(row)), want)
                if row["platform"] == "android":
                    tag = row.get("_build") or row["engine_version"]
                    self.assertEqual(bool(legs_mod.how_to_get(rows_mod.arm(row["runtime"])[0], tag, "/b")), want)

    def test_which_rows_have_one(self):
        self.assertEqual(rows_mod.command_of(self.row()), "./bench profile 'results/raw/c/app-path-android/a b.json'")
        self.assertEqual(rows_mod.command_of(self.row(source="results/raw/x.jsonl", source_record="ID7")), "./bench profile results/raw/x.jsonl:ID7")
        for changes in ({"runtime": "litert-lm-npu"}, {"runtime": "llama.cpp-gpu"}, {"platform": "ios"}, {"platform": "windows"}, {"platform": "mac"},
                        {"runtime": "mlx-swift"}, {"runtime": "executorch-xnnpack"}, {"source": ""}):
            self.assertIsNone(rows_mod.command_of(self.row(**changes)), changes)

    def test_a_shared_page_names_no_folder_of_this_computer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "raw", "c", "x.json")
            self.assertIn(shlex.quote(path), rows_mod.command_of(self.row(source=path)))
            self.assertNotIn(f" {folder}", rows_mod.command_of(self.row(source=path), shared=True))
            self.assertEqual(os.path.normpath(os.path.join(rows_mod.ROOT, rows_mod.command_of(self.row(source=path), shared=True).split()[2])), path)

    def test_one_record_of_a_file_with_many(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "x.jsonl")
            made = []
            for n, task in enumerate(("short-chat", "long-context-1024-gen256")):
                made.append(dict(record(), id=f"ID{n}", task=task))
            OnThePhone.write(path, "\n".join(map(json.dumps, made)) + "\n")
            self.assertEqual([rows_mod.record_of(name, [])[0]["task"] for name in (path, path + ":ID0", path + ":ID1")],
                             ["long-context-1024-gen256", "short-chat", "long-context-1024-gen256"])
            with self.assertRaisesRegex(rows_mod.CannotProfile, "has no record ID9"):
                rows_mod.record_of(path + ":ID9", [])
            with self.assertRaises(rows_mod.NoRow):
                rows_mod.record_of(os.path.join(folder, "y.jsonl:ID0"), [])


class Launches(unittest.TestCase):
    pins = {"litert-lm": {"v0.21.0": {}, "v0.20.2": {}}, "llama.cpp": {"b13368": {}}}

    def sides(self, *beside, rec=None):
        sides = legs_mod.sides_for(rec or record(), beside, [], self.pins)
        for s in sides:
            s["modelDevice"] = f"/data/local/tmp/llmbench/models/{s['file']}"
        return sides

    def test_a_gpu_row_runs_the_gpu_build_it_was_measured_with(self):
        row = record("litert-lm-gpu", "v0.21.0")
        row["conditions"] = dict(row.get("conditions", {}), engineBuild="v0.21.0-pregpu")
        pins = {"litert-lm": {"v0.20.2": {}, "v0.20.2-pregpu": {}, "v0.21.0": {}, "v0.21.0-pregpu": {}, "v0.18.0": {}}}
        sides = legs_mod.sides_for(row, ["v0.20.2", "v0.20.2-pregpu", "v0.18.0"], [], pins)
        self.assertEqual([s["engine"] for s in sides], ["v0.21.0-pregpu", "v0.20.2-pregpu", "v0.20.2-pregpu", "v0.18.0"])
        self.assertEqual(sides[0]["label"], "litert-lm-gpu v0.21.0-pregpu")
        self.assertEqual([s["engine"] for s in legs_mod.sides_for(record(), ["v0.20.2"], [], pins)][1], "v0.20.2")
        row = record("llama.cpp", "b2-snapdragon")
        for has, want in ({"b1": {}, "b1-snapdragon": {}}, "b1-snapdragon"), ({"b1": {}}, "b1"):
            self.assertEqual(legs_mod.sides_for(row, ["b1"], [], {"llama.cpp": {"b2-snapdragon": {}, **has}})[1]["engine"], want)

    def test_a_side_knows_the_cores_of_its_row(self):
        rec = record()
        rec["conditions"]["cpuAffinity"] = "taskset 7c"
        self.assertEqual(self.sides(rec=rec)[0]["cores"], "taskset 7c")

    def test_a_version_beside(self):
        a, b = self.sides("v0.20.2")
        self.assertEqual((a["engine"], b["engine"]), ("v0.21.0", "v0.20.2"))
        self.assertEqual({k: v for k, v in a.items() if k not in ("engine", "label", "key")}, {k: v for k, v in b.items() if k not in ("engine", "label", "key")})

    def test_the_launches(self):
        legs = legs_mod.make(self.sides("v0.20.2"), "f0", 20, 150, {"long-context-1024-gen256": 256})
        self.assertEqual([leg["kind"] for leg in legs], ["warm"] * 2 + ["control"] * 2 + ["functions"] * 2 + ["timers"] * 4)
        by = {leg["name"]: leg["command"] for leg in legs}
        control, functions = by["03-control-a"], by["05-functions-a"]
        self.assertEqual(control, functions)
        self.assertIn("--num_iterations=1 ", control)
        self.assertIn("--max_output_tokens=256 ", control)
        self.assertNotIn("--enable_profiling", control)
        self.assertEqual(by["07-timers-a-2"].replace("--max_output_tokens=2 ", ""), by["09-timers-a-66"].replace("--max_output_tokens=66 ", ""))
        self.assertTrue(by["09-timers-a-66"].endswith("--enable_profiling"))
        self.assertIn("/why/a/", control)
        for line in legs_mod.tsv(legs).splitlines():
            self.assertEqual(len(line.split("\t")), 9)

    def test_forced_token_counts(self):
        legs = legs_mod.make(self.sides(rec=record(task="native-benchmark-1024x256")), "", 20, 150, {})
        long = [leg for leg in legs if leg["kind"] == "timers"][-1]
        self.assertIn("--benchmark_prefill_tokens=1024 --benchmark_decode_tokens=66 ", long["command"])
        self.assertEqual(long["mask"], "none")

    def test_llama_bench_times_prompt_and_decode_in_two_launches(self):
        rec = record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf", "native-benchmark-1024x256")
        legs = legs_mod.make(self.sides(rec=rec), "f0", 20, 150, {})
        self.assertEqual([(leg["kind"], leg["phase"]) for leg in legs],
                         [("control", "prefill"), ("control", "decode"), ("functions", "prefill"), ("functions", "decode")])

    def test_llama_cli_prints_its_durations(self):
        rec = record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf")
        legs = legs_mod.make(self.sides(rec=rec), "f0", 20, 150, {"long-context-1024-gen256": 256})
        self.assertTrue(all(leg["command"].endswith(" -lv 3") for leg in legs))
        log = ("0.40.1 I slot print_timing: id  0 | task 0 | prompt eval time =   20000.00 ms /  1000 tokens (   20.00 ms per token,    50.00 tokens per second)\n"
               "0.40.1 I slot print_timing: id  0 | task 0 |        eval time =    8000.00 ms /   200 tokens (   40.00 ms per token,    25.00 tokens per second)\n"
               "[ Prompt: 50.0 t/s | Generation: 25.0 t/s ]\n")
        got = report.speeds("llama.cpp", log)
        self.assertEqual((got["prefill"]["ms"], got["prefill"]["tokens"], got["decode"]["ms"], got["decode"]["tokens"]), (20000, 1000, 8000, 200))
        self.assertEqual(report.speeds("llama.cpp", log.splitlines()[-1])["decode"], {"tokens": None, "tps": 25.0, "ms": None})

    def test_llama_bench_counts_the_repetition_the_row_counts(self):
        """-r 1 for the prompt, -r 2 for the decode, whose second repetition counts (parsers.LLAMA_BENCH_COUNTED_PASS)."""
        rec = record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf", "native-benchmark-1024x256")
        by = {leg["phase"]: leg["command"] for leg in legs_mod.make(self.sides(rec=rec), "f0", 20, 150, {}) if leg["kind"] == "functions"}
        self.assertIn(" -p 1024 -n 0 -r 1 ", by["prefill"])
        self.assertIn(" -p 0 -n 256 -d 1024 -r 2 ", by["decode"])
        out = json.dumps([{"n_prompt": 0, "n_gen": 256, "n_depth": 1024, "avg_ts": 25.0, "samples_ts": [20.0, 30.0]}])
        self.assertAlmostEqual(report.speeds("llama.cpp", out, "decode")["decode"]["ms"], 256 / 30 * 1000)

    def test_control_launches_take_turns_that_change_direction(self):
        legs = legs_mod.make(self.sides("v0.20.2"), "f0", 20, 150, {"long-context-1024-gen256": 256}, controls=3)
        self.assertEqual("".join(leg["side"] for leg in legs if leg["kind"] == "control"), "abbaab")
        self.assertEqual([leg["round"] for leg in legs if leg["kind"] == "control"], [0, 0, 1, 1, 2, 2])
        self.assertEqual("".join(leg["side"] for leg in legs if leg["kind"] == "functions"), "ab")

    def test_the_model_file_is_found_under_its_repository(self):
        """A comparison's record: the id says the recipe too, the Hub's cache folder has the repository's name."""
        import phone
        with tempfile.TemporaryDirectory() as cache:
            for repo, folder in (("litert-community/Qwen3-0.6B", ""), ("unsloth/Qwen3-0.6B-GGUF", "Q4/")):
                path = os.path.join(cache, f"models--{repo.replace('/', '--')}", "snapshots", "abc", folder, "m[1].bin")
                os.makedirs(os.path.dirname(path))
                OnThePhone.write(path, "weights")
            self.addCleanup(os.environ.update, {k: os.environ[k] for k in ("HF_HUB_CACHE",) if k in os.environ})
            self.addCleanup(os.environ.pop, "HF_HUB_CACHE", None)
            os.environ["HF_HUB_CACHE"] = cache

            def own(model, repo):
                return phone.own_model({"modelId": model, "repo": repo, "file": "m[1].bin", "modelSha256": None, "modelBytes": None})
            self.assertTrue(own("litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32", "litert-community/Qwen3-0.6B"))
            self.assertTrue(own("litert-community/Qwen3-0.6B", None))
            self.assertTrue(own("unsloth/Qwen3-0.6B-GGUF", None))                # in a folder of the repository
            self.assertIsNone(own("litert-community/Qwen3-1.7B", "litert-community/Qwen3-1.7B"))
        rec = record()
        rec["model"]["hfRepoId"] = "litert-community/Qwen3-0.6B"
        self.assertEqual(legs_mod.side_of(rec)["repo"], "litert-community/Qwen3-0.6B")

    def test_a_fresh_clone_says_which_build_to_get(self):
        """No engine on this computer: nothing to run (exit 2), and what is missing by name."""
        import contextlib
        import io
        import why
        rows = {"litert-lm-cpu v0.21.0": record(), "llama.cpp b13368": record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "q.gguf")}
        for label, row in rows.items():
            said = io.StringIO()
            with self.subTest(label), tempfile.TemporaryDirectory() as empty:
                path = os.path.join(empty, "row.json")
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(row, fh)
                with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(why.main([path, "--dry-run", "--bin-dir", empty, "--ddp", "akita-35"]), 2)
                self.assertIn(f"{label}: its build is not on this computer. This gets it", said.getvalue())
                self.assertIn(f"BENCH_BIN_ROOT={empty} android/scripts/fetch_llama_android.sh" if "llama" in label else f"mv {empty}/litert-lm-v0.21.0", said.getvalue())

    def test_two_missing_builds_are_named_at_once(self):
        import contextlib
        import io
        import why
        said = io.StringIO()
        with tempfile.TemporaryDirectory() as empty:
            path = os.path.join(empty, "row.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(record(), fh)
            with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(why.main([path, "--beside", "v0.20.2", "--dry-run", "--bin-dir", empty, "--ddp", "akita-35"]), 2)
        for version in ("v0.21.0", "v0.20.2"):
            self.assertIn(f"litert-lm-cpu {version}: its build is not on this computer. This gets it", said.getvalue())

    def test_the_command_that_gets_a_build(self):
        here = os.path.join(legs_mod.ROOT, "android", "bin")
        self.assertEqual(legs_mod.how_to_get("litert-lm", "v0.20.2", here), "mkdir -p android/bin && curl -fL https://github.com/john-rocky/edge-llm-bench/"
                         "releases/download/android-litert-lm-v0.20.2/litert-lm-v0.20.2-android-arm64.tar.gz | tar xz -C android/bin && "
                         "mv android/bin/litert-lm-v0.20.2-android-arm64 android/bin/v0.20.2")
        self.assertIn("android-litert-lm-v0.21.0-pregpu/litert-lm-v0.21.0-pregpu-android-arm64.tar.gz", legs_mod.how_to_get("litert-lm", "v0.21.0-pregpu", here))
        self.assertEqual(legs_mod.how_to_get("llama.cpp", "b11721", here), "LLAMA_TAG=b11721 android/scripts/fetch_llama_android.sh")
        self.assertEqual(legs_mod.how_to_get("llama.cpp", "b13368-snapdragon", here), "LLAMA_TAG=b13368 LLAMA_FLAVOR=snapdragon android/scripts/fetch_llama_android.sh")
        for runtime, tag in (("litert-lm", "main-3c2837cfe"), ("executorch", "v1.5.1"), ("llama.cpp", "own")):
            self.assertIsNone(legs_mod.how_to_get(runtime, tag, here))

    def test_a_registered_build_leaves_the_registry_alone(self):
        """The printed command must not change a tracked file: the fetch writes a pin only when it is new or differs."""
        script = os.path.join(legs_mod.ROOT, "android", "scripts", "fetch_llama_android.sh")
        with tempfile.TemporaryDirectory() as tmp:
            build = os.path.join(tmp, "llama-b1")
            os.makedirs(build)
            for name in ("llama-bench", "llama-cli", "llama-server", "libggml-cpu-x.so"):
                OnThePhone.write(os.path.join(build, name), name, 0o755)
            pins = os.path.join(tmp, "pins.json")
            OnThePhone.write(pins, '{\n  "android_pins": {}\n}\n')

            def fetch():
                done = subprocess.run(["bash", script], env=dict(os.environ, LLAMA_TAG="b1", LLAMA_FLAVOR="", BENCH_BIN_ROOT=tmp, LLAMA_PINS_FILE=pins),
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                with open(pins, encoding="utf-8") as fh:
                    return done.stdout, fh.read()
            said, first = fetch()
            self.assertIn("pins updated", said)
            self.assertTrue(first.endswith("}\n"))
            OnThePhone.write(pins, first.replace("\n  ", "\n      "))         # another layout, the same pins
            said, second = fetch()
            self.assertIn("pins unchanged", said)
            self.assertEqual(second, first.replace("\n  ", "\n      "))
            OnThePhone.write(os.path.join(build, "llama-cli"), "a new build", 0o755)
            self.assertIn("pins updated", fetch()[0])

    def test_a_build_with_other_bytes_is_not_called_missing(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            os.makedirs(os.path.join(bin_dir, "v0.21.0"))
            OnThePhone.write(os.path.join(bin_dir, "v0.21.0", "litert_lm_main"), "other")
            with self.assertRaisesRegex(legs_mod.CannotProfile, "its build cannot be used: .*sha256 .* is not the pin's"):
                legs_mod.engine_files(dict(legs_mod.side_of(record()), key="a"), bin_dir, legs_mod.run_cell.load_pins())

    def test_a_missing_tool_is_said_before_anything_is_made(self):
        import contextlib
        import io
        import why
        with tempfile.TemporaryDirectory() as empty:
            path, out = os.path.join(empty, "row.json"), os.path.join(empty, "out")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(record(), fh)
            which, why.shutil.which = why.shutil.which, lambda name: None
            try:
                for lab, tool in (([], "adb"), (["--ddp", "akita-35", "--project", "my-project"], "gcloud")):
                    said = io.StringIO()
                    with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.dict(os.environ):
                        self.assertEqual(why.main([path, "--out", out, *lab]), 2)
                    self.assertIn(f"error: {tool} is not on the PATH", said.getvalue())
                    self.assertFalse(os.path.exists(out))
            finally:
                why.shutil.which = which

    def test_a_clone_without_the_summary_says_how_to_get_it(self):
        import why
        with tempfile.TemporaryDirectory() as tmp:
            def git(*argv):
                subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.com", *argv], check=True, capture_output=True)
            summary = os.path.join(tmp, "results", "summary", "device-runs.csv")
            os.makedirs(os.path.dirname(summary))
            for path in (summary, os.path.join(tmp, "README.md")):
                pathlib.Path(path).write_text("source,decode_tps\n", encoding="utf-8")
            for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"], ["sparse-checkout", "set", "--no-cone", "/*", "!/results/"]):
                git(*argv)
            root, runs = rows_mod.ROOT, rows_mod.RUNS
            rows_mod.ROOT, rows_mod.RUNS = tmp, summary
            try:
                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    self.assertEqual(why.main(["Pixel 8a", "litert-lm-cpu"]), 2)
                self.assertEqual(said.getvalue(), "error: this clone leaves out results/summary/device-runs.csv: "
                                                  "run `git sparse-checkout add '/results/summary/'` first\n")
                subprocess.run(said.getvalue().split("`")[1], shell=True, cwd=tmp, check=True)
                self.assertEqual(rows_mod.load(), [])
                with self.assertRaisesRegex(rows_mod.CannotProfile, "there is no .*none.csv; python3 scripts/build_summary.py writes it"):
                    rows_mod.load(os.path.join(tmp, "none.csv"))
            finally:
                rows_mod.ROOT, rows_mod.RUNS = root, runs

    def test_a_record_this_clone_does_not_have_says_how_to_get_it(self):
        with self.assertRaises(rows_mod.CannotProfile) as caught:
            rows_mod.read_record({"source": "results/raw/none/none.json", "timestamp": ""})
        self.assertIn("git sparse-checkout add '/results/raw/none/'", str(caught.exception))

    def test_what_cannot_be_profiled_says_so(self):
        for runtime in ("litert-lm-npu", "mlx-swift"):
            with self.assertRaises(legs_mod.CannotProfile):
                legs_mod.side_of(record(runtime))


class Orders(unittest.TestCase):
    """Which side is faster is said from the launches without a profiler, by render_leaderboard's rule, or not at all."""
    NEAR = "no more than 10 % apart, and one program has been that far from itself here inside one set of runs"       # the line of a phone's processor (methodology/widths.tsv)

    def made(self, one, other, clock=1000, turns="abba", file="Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", shas=(None, None), threads={}):
        """(the two sides, their launches). one, other: tokens a second of each side's launches in their order."""
        sides = [{"key": k, "label": f"build {k}", "arm": "litert-lm-cpu", "engine": v, "modelId": "litert-community/Qwen3-0.6B",
                  "file": file, "modelSha256": sha, "context": 2048, "task": "long-context-1024-gen256"} for k, v, sha in zip("ab", ("v0.20.2", "v0.21.0"), shas)]
        left, launches, count = {"a": list(one), "b": list(other)}, [], {"a": 0, "b": 0}
        for n, key in enumerate(turns):
            if left[key]:
                tps = left[key].pop(0)
                text = f"STATE before epoch={1_800_000_000 + 60 * n} policy0=500/1000 policy4={clock}/1000 policy8=1000/1000 thermal=0"
                launches.append({"kind": "control", "side": key, "round": count[key], "mask": "f0", "started": orders.started(text),
                                 "command": "./litert_lm_advanced_main --backend=cpu" + threads.get(key, ""),
                                 "speeds": {p: {"tps": tps, "tokens": 256 if p == "decode" else 1355, "ms": 1} for p in ("decode", "prefill")}})
                count[key] += 1
        # a sampled launch is never asked
        launches += [{"kind": "functions", "side": k, "mask": "f0", "started": orders.started("STATE before epoch=1800009999 policy4=1000/1000"),
                      "speeds": {"decode": {"tps": 9999, "tokens": 256}}} for k in "ab"]
        for side in sides:
            side["speeds"] = {"control": report.typical([leg["speeds"] for leg in launches if leg["kind"] == "control" and leg["side"] == side["key"]])}
        return sides, launches

    def said(self, one, other, **how):
        sides, launches = self.made(one, other, **how)
        return orders.between(*sides, launches, "decode", "Pixel 8a")

    def test_only_launches_without_a_profiler_are_asked(self):
        sides, launches = self.made([19.3, 19.1], [25.8, 25.5])
        self.assertEqual([[r["decode_tps"] for r in orders.rows(s, launches, "Pixel 8a", None)] for s in sides], [[19.3, 19.1], [25.8, 25.5]])

    def test_a_clock_that_was_not_read_stays_unknown(self):
        """Neither free, nor what the cluster beside it was held at."""
        sides, launches = self.made([19.3], [25.8], clock="-")
        self.assertEqual([r["cpu_cap_start_drop_pct"] for r in orders.rows(sides[0], launches, "Pixel 8a", None)], [""])

    def test_one_launch_a_side_names_no_order(self):
        said = self.said([19.3], [25.8])
        self.assertTrue(said.startswith("build b 25.8, build a 19.3 tokens a second. No order: "), said)
        self.assertNotIn("faster", said)

    def test_the_clock_of_the_cores_in_use(self):
        start = orders.started("STATE before epoch=5 policy0=500/1000 policy4=900/1000 policy8=1000/1000 thermal=0")
        self.assertAlmostEqual(orders.drop(start, "f0"), 10)
        self.assertAlmostEqual(orders.drop(start, "none"), 50)
        self.assertIsNone(orders.drop(orders.started("STATE before epoch=5 policy4=-/-"), "f0"))
        self.assertIsNone(orders.drop(orders.started("STATE before epoch=5 thermal=0"), "f0"))

    def test_the_rule_decides(self):
        self.assertIn("single launch", self.said([19.3], [25.8]))
        self.assertIn("No order: not the number of threads its maker names for a phone.",
                      self.said([19.3, 19.1], [25.8, 25.5], threads={"b": " --num_cpu_threads=8"}))
        self.assertIn(": build b is faster (medians of 2 and 2 launches in turns).", self.said([19.3, 19.1], [25.8, 25.5]))
        self.assertIn(": build a is faster (", self.said([30.3, 30.1], [25.8, 25.5]))
        for words_, got in (("not measured in turns", self.said([19.3, 19.1], [25.8, 25.5], turns="aabb")),
                            (self.NEAR, self.said([25.0, 25.4], [25.8, 25.1])),
                            ("the starts of the two overlap: 48.0 to 50.0 against 21.0 to 53.0 tok/s", self.said([48, 50, 49], [21, 53, 21.5])),
                            ("clock was already lowered", self.said([19.3, 19.1], [25.8, 25.5], clock=800)),
                            ("clock at the start was not recorded", self.said([19.3, 19.1], [25.8, 25.5], clock="-"))):
            self.assertIn("No order: ", got)
            self.assertIn(words_, got)

    def test_two_builds_on_one_file_say_nothing_about_files(self):
        """The file is in no list of files whose bits are known; its sha256 says that both sides ran the same."""
        far, near = ([19.3, 19.1], [25.8, 25.5]), ([25.0, 25.4], [25.8, 25.1])
        self.assertIn("is faster, each with its own file of the model (", self.said(*far, file="own.litertlm", shas=("x", "y")))
        self.assertIn("is faster (", self.said(*far, file="own.litertlm", shas=("x", "x")))
        self.assertIn("the model files", self.said(*near, file="own.litertlm", shas=("x", "y")))
        self.assertTrue(self.said(*near, file="own.litertlm", shas=("x", "x")).endswith(
            f"No order: {self.NEAR}; the starts of the two overlap: 25.0 to 25.4 against 25.1 to 25.8 tok/s."))


# ---- the script on the phone, then the page --------------------------------------------------------------------------

FAKE_ENGINE = """#!/bin/sh
n=256; p=0
for a in "$@"; do case "$a" in --max_output_tokens=*) n=${a#*=};; --enable_profiling) p=1;; esac; done
[ -f "$FAKES/fail-$n" ] && { echo broken; exit 7; }
cat "$FAKES/out-$p-$n.txt"
"""
FAKE_SIMPLEPERF = """#!/bin/sh
case "$1" in
  --version) echo "Simpleperf version 1.fake";;
  record) shift; f=; while [ $# -gt 0 ]; do case "$1" in -o) f=$2; shift 2;; -e) ev=$2; shift 2;; -f|--call-graph) shift 2;; *) break;; esac; done
    [ "$ev" = cpu-clock ] && { echo "simpleperf E: Can't record kernel samples."; exit 1; }
    echo data > "$f"; if [ -f "$FAKES/dies-sampled" ]; then cat "$FAKES/dies-sampled"; ec=0; [ -f "$FAKES/child" ] && cat "$FAKES/child" >&2; else "$@"; ec=$?; fi; echo "I cmd_record.cpp:927] Samples recorded: 971. Samples lost: 0."; exit $ec;;
  report-sample) [ -f "$FAKES/strict" ] && { echo "$@" >> "$FAKES/asked"; case "$*" in *--remove-gaps*) exit 1;; esac; }
    while [ $# -gt 0 ]; do [ "$1" = -o ] && cp "$FAKES/samples" "$2"; shift; done;;
esac
"""


class OnThePhone(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="why-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fakes, self.bin, self.out = (os.path.join(self.tmp, n) for n in ("fakes", "bin", "run"))
        for d in (self.fakes, self.bin, os.path.join(self.out, "phone")):
            os.makedirs(d)
        for name, body in (("simpleperf", FAKE_SIMPLEPERF), ("dumpsys", "#!/bin/sh\necho 'Thermal Status: 0'\n"),
                           ("getprop", "#!/bin/sh\n[ \"$1\" = security.perf_harden ] && cat \"$FAKES/harden\" || echo x\n"),
                           ("setprop", "#!/bin/sh\necho \"$2\" > \"$FAKES/harden\"\necho \"$2\" >> \"$FAKES/harden.log\"\n"),
                           ("taskset", "#!/bin/sh\nshift\nexec \"$@\"\n"), ("sleep", "#!/bin/sh\nexit 0\n")):
            self.write(os.path.join(self.bin, name), body, 0o755)
        self.write(os.path.join(self.fakes, "harden"), "1\n")
        for profiled in (0, 1):
            for tokens in (2, 8, 66, 256):
                ops = (PRE_OPS, STEP_OPS) if profiled else (None, None)
                self.write(os.path.join(self.fakes, f"out-{profiled}-{tokens}.txt"), litert_output(1355, 1000, tokens, 20 if profiled else 15.625, *ops))
        with open(os.path.join(self.fakes, "samples"), "wb") as fh:
            fh.write(sample_file(two_phase_samples()))

    @staticmethod
    def write(path, text, mode=0o644):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, mode)

    def run_all(self, *beside, budget=0):
        sides = legs_mod.sides_for(record(), beside, [], Launches.pins)
        for s in sides:
            s["modelDevice"] = os.path.join(self.tmp, s["file"])
        self.write(sides[0]["modelDevice"], "model")
        launches = legs_mod.make(sides, "f0", 0, 60, {"long-context-1024-gen256": 256})
        for leg in launches:
            leg["dir"] = os.path.join(self.tmp, leg["side"])
            os.makedirs(leg["dir"], exist_ok=True)
            self.write(os.path.join(leg["dir"], "litert_lm_advanced_main"), FAKE_ENGINE)   # pushed without its execute bit
        self.write(os.path.join(self.out, "legs.tsv"), legs_mod.tsv(launches))
        self.write(os.path.join(self.out, "legs.json"), json.dumps({"sides": [{k: v for k, v in s.items() if k != "commands"} for s in sides], "legs": launches}))
        self.write(os.path.join(self.out, "row.json"), json.dumps({"name": "Pixel 8a <row>", "record": record(), "ddp": None,
                   "stored": {"decode": 15.0, "prefill": 100.0, "runs": 6, "date": "2026-12-15", "campaign": "x", "source": "y"}}))
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKES=self.fakes)
        done = subprocess.run(["sh", os.path.join(HERE, "why_unit.sh"), f"--output_dir={self.out}/phone", f"--legs={self.out}/legs.tsv",
                               f"--budget={budget}"], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return report.build(self.out)

    def test_a_whole_run(self):
        result = self.run_all("v0.20.2")
        self.assertTrue(result["complete"], result["notes"])
        side = result["sides"][0]
        self.assertAlmostEqual(side["speeds"]["control"]["decode"]["tps"], 64, delta=.01)
        decode = side["functions"]["decode"]
        by = {g["words"]: g["share"] for g in decode["groups"]}
        self.assertAlmostEqual(by[words.MATMUL], .60, delta=.01)            # the calling thread alone
        self.assertAlmostEqual(by[words.COPY], .20, delta=.01)
        self.assertAlmostEqual(by[report.IDLE], .20, delta=.01)
        self.assertEqual((decode["others"]["threads"], decode["others"]["cores"]), (1, 1))
        self.assertAlmostEqual(decode["others"]["worked"], .5, delta=.01)   # the worker spins half of the time
        self.assertAlmostEqual(sum(by.values()), 1, delta=.001)
        self.assertAlmostEqual(decode["covered"], 1, delta=.02)
        self.assertAlmostEqual(decode["ms"], 4000 / 256, delta=.1)
        self.assertRegex(result["headline"], r"^60 % of the decode time of the thread that gives the answer is spent in matrix multiplication\.$")
        ops = side["operations"]["decode"]
        self.assertAlmostEqual(sum(g["share"] for g in ops["groups"]), 1, delta=.001)
        self.assertAlmostEqual(ops["covered"], 17 / 20, delta=.005)
        self.assertTrue(any("cover 85 %" in n for n in result["notes"]), result["notes"])

    def test_a_new_model_file_beside_the_rows_own(self):
        new = os.path.join(self.tmp, "new.litertlm")
        self.write(new, "other weights")
        result = self.run_all(new)
        self.assertTrue(result["complete"], result["notes"])
        self.assertEqual([s["label"] for s in result["sides"]], ["litert-lm-cpu v0.21.0 with the row's file", "litert-lm-cpu v0.21.0 with new.litertlm"])
        self.assertIn("decode", result["differences"][0]["speeds"])
        with open(os.path.join(self.out, "profile.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn("<h2>litert-lm-cpu v0.21.0 with the row&#x27;s file beside litert-lm-cpu v0.21.0 with new.litertlm</h2>", page)
        self.assertNotIn(self.tmp, page.partition("What ran")[0])

    def test_the_page_says_what_comes_next(self):
        """Three steps, each command alone in a box to copy. What another day would change is in the terminal only."""
        import report
        import rows
        import where
        import why
        self.run_all()
        with open(os.path.join(self.out, "row.json"), encoding="utf-8") as fh:
            row = json.load(fh)
        with open(os.path.join(self.out, "profile.html"), encoding="utf-8") as fh:
            page = fh.read()
        section = page.partition("<h2>What comes next</h2>")[2].partition("</section>")[0]
        on_page = where.steps(row["record"], row["stored"], kept=self.out)
        for words_, command in on_page:
            self.assertIn(html.escape(words_), section)
            self.assertIn(f"<code>{html.escape(command)}</code>" if command else "", section)
        self.assertEqual(on_page[-1][1], "./bench profile --page path/to/the/folder/of/this/page")
        self.assertNotIn(self.tmp, section)
        inside = os.path.join(why.ROOT, "results", "raw", "2026-12-24-profile-x")
        self.assertEqual(where.steps(row["record"], row["stored"], kept=inside)[-1][1], "./bench profile --page results/raw/2026-12-24-profile-x")
        self.assertEqual(on_page[:-2], where.steps(row["record"], row["stored"])[:-2])
        said = set()
        for day, last, schedule in ((datetime.date(2026, 12, 24), "2026-12-01", where.SCHEDULE), (datetime.date(2027, 3, 1), "2027-03-01", where.SCHEDULE),
                                    (datetime.date(2027, 3, 1), "2027-03-01", os.path.join(self.tmp, "none.json"))):
            with unittest.mock.patch.object(where, "today", lambda: day), unittest.mock.patch.object(where, "SCHEDULE", schedule), \
                    unittest.mock.patch.object(rows, "of_today", lambda record, stored: dict(stored, newest=last)):
                self.assertEqual(report.made(self.out)[1]["profile.html"], page)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    why.make_page(self.out)
                said.add(out.getvalue().splitlines()[-1])
        self.assertEqual(len(said), 3, said)

    def test_the_profile_page_can_be_rebuilt(self):
        self.run_all()
        folder = self.out
        for name, text in report.made(folder)[1].items():
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                self.assertTrue(fh.read() == text, f"{name} is not what ./bench profile --page {folder} makes")

    def test_the_page_says_that_a_second_prompt_turn_is_taken_off(self):
        ops = {k: (ms * 2, n * 2) for k, (ms, n) in PRE_OPS.items()}
        for tokens in (2, 66):
            self.write(os.path.join(self.fakes, f"out-1-{tokens}.txt"), litert_output(1355, 1000, tokens, 20, ops, STEP_OPS, after_ms=1000, after_tokens=1355))
        said = ("litert-lm-cpu v0.21.0, prompt per operation: the engine read 1,355 more prompt tokens after the answer (1,000 ms), in the same table. "
                "That time is taken off here, from each operation by its share.")
        self.assertIn(said, self.run_all()["notes"])
        with open(os.path.join(self.out, "profile.html"), encoding="utf-8") as fh:
            self.assertIn(said, fh.read())

    def test_the_kernel_event_is_left_out_where_it_is_refused(self):
        self.run_all()
        with open(os.path.join(self.out, "phone", "unit.txt"), encoding="utf-8") as fh:
            self.assertIn("event: cpu-clock:u\n", fh.read())

    def test_the_phones_setting_is_put_back(self):
        self.run_all()
        with open(os.path.join(self.fakes, "harden.log"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().split(), ["0", "1"])

    def test_a_launch_on_another_backend_is_no_profile_of_the_row(self):
        for name in ("out-0-256", "out-1-2", "out-1-66"):
            path = os.path.join(self.fakes, name + ".txt")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.write(path, "Choose backend: gpu\n" + text)
        result = self.run_all()
        self.assertFalse(result["complete"])
        self.assertIn("No profile", result["headline"])
        self.assertTrue(any("chose backend gpu" in n for n in result["notes"]), result["notes"])

    def test_an_engine_that_ends_without_its_speeds_is_no_result(self):
        """simpleperf ends with 0 when the engine under it dies: its table would be of the whole answer, the other side's of a token."""
        dead = "I0000 litert_lm_lib.cc:868] Running single-turn conversation\n"
        for file, kind in (("dies-sampled", "functions"), ("out-0-256.txt", "control"), ("out-1-66.txt", "timers")):
            with self.subTest(kind):
                path, whole = os.path.join(self.fakes, file), None
                if os.path.exists(path):
                    with open(path, encoding="utf-8") as fh:
                        whole = fh.read()
                self.write(path, dead)
                result = self.run_all("v0.20.2")
                self.write(path, whole) if whole else os.remove(path)
                self.assertFalse(result["complete"])
                said = [n for n in result["notes"] if "the engine printed no speeds" in n]
                self.assertTrue(any(f"-{kind}-a" in n for n in said), result["notes"])
                if kind == "functions":
                    self.assertEqual(result["sides"][0]["functions"], {})
                    self.assertNotIn("functions/decode", result["differences"][0]["tables"])

    def test_how_the_engine_under_the_sampler_ended(self):
        """simpleperf writes it into its own log and ends with 0. An engine that died after its speeds is no result either."""
        with open(os.path.join(self.fakes, "out-0-256.txt"), encoding="utf-8") as fh:
            self.write(os.path.join(self.fakes, "dies-sampled"), fh.read())
        for line, want in (("simpleperf W workload.cpp:220] child process exited with exit code 134", "ended with exit code 134"),
                           ("simpleperf W workload.cpp:214] child process was terminated by signal Segmentation fault", "ended with the signal Segmentation fault")):
            with self.subTest(want):
                self.write(os.path.join(self.fakes, "child"), line + "\n")
                result = self.run_all("v0.20.2")
                self.assertFalse(result["complete"])
                self.assertTrue([n for n in result["notes"] if "-functions-a" in n and "the engine under the sampler " + want in n], result["notes"])
                self.assertEqual(result["sides"][0]["functions"], {})

    def test_tables_of_different_measure_are_not_subtracted(self):
        self.run_all("v0.20.2")
        row, sides, launches, unit = report.load(self.out)
        real = report.functions

        def functions(side, mine, control):
            tables, flames, notes = real(side, mine, control)
            if side["key"] == "b":
                tables["decode"]["per"] = "answer"
            return tables, flames, notes
        self.addCleanup(setattr, report, "functions", real)
        report.functions = functions
        tables = report.analyse(row, sides, launches, unit)["differences"][0]["tables"]
        self.assertNotIn("functions/decode", tables)
        self.assertIn("functions/prefill", tables)

    def test_a_failed_launch_is_named(self):
        self.write(os.path.join(self.fakes, "fail-66"), "")
        result = self.run_all()
        self.assertFalse(result["complete"])
        self.assertEqual(result["sides"][0]["operations"], {})
        self.assertTrue(any("exit code 7" in n for n in result["notes"]), result["notes"])
        self.assertIn("decode", result["sides"][0]["functions"])

    def test_the_time_limit_starts_no_launch_it_cannot_finish(self):
        result = self.run_all(budget=30)
        self.assertFalse(result["complete"])
        self.assertTrue(all("time limit" in n for n in result["notes"] if "has no result" in n))
        self.assertIn("No profile", result["headline"])

    def test_samples_the_report_left_out_are_said(self):
        path = os.path.join(self.bin, "simpleperf")
        self.write(path, FAKE_SIMPLEPERF.replace("Samples recorded: 971", "Samples recorded: 2,000"), 0o755)
        result = self.run_all()
        self.assertTrue(any("of the launch's 2,000 samples are missing" in n for n in result["notes"]), result["notes"])
        self.assertIn(report.IDLE_OR_MISSING, [g["words"] for g in result["sides"][0]["functions"]["decode"]["groups"]])

    def test_every_sample_is_asked_for(self):
        self.write(os.path.join(self.fakes, "strict"), "")
        self.run_all()
        with open(os.path.join(self.fakes, "asked"), encoding="utf-8") as fh:
            self.assertEqual(["--remove-gaps 0" in line for line in fh], [True, False])       # an older one refuses the option

    def test_the_summary_leaves_it_out(self):
        self.run_all()
        with open(os.path.join(self.out, "profile.json"), encoding="utf-8") as fh:
            self.assertIs(json.load(fh)["conditions"]["profiling"], True)
        import build_summary
        rec = dict(record(), metrics={"decodeTokensPerSecond": 9.0}, id="x")
        self.assertIsNotNone(build_summary.device_row(os.path.join(self.tmp, "app-path-android", "x.json"), rec, {}))
        rec["conditions"]["profiling"] = True
        self.assertIsNone(build_summary.device_row(os.path.join(self.tmp, "app-path-android", "x.json"), rec, {}))

    def test_the_page_calls_neither_side_faster(self):
        """Both sides ran once without a profiler and once with the sampler on: no order from either."""
        self.run_all("v0.20.2")
        with open(os.path.join(self.out, "profile.html"), encoding="utf-8") as fh:
            page = fh.read()
        text = re.sub(r"<[^>]+>", " ", page[:page.index("Flame graph")])
        self.assertEqual(text.count("one launch each: no order"), 1)
        self.assertEqual(text.count("No order: "), 2)                      # decode, prompt
        self.assertIsNone(re.search(r"faster than|(?<!which side) is faster|slower| takes [0-9.,]+ ms| ms less| ms more", text))

    def test_equal_differences_have_one_order(self):
        names = [f"f{n}" for n in range(40)]
        table = {"groups": [{"words": "w", "ms": 40.0, "items": [{"name": n, "ms": 1.0} for n in names]}]}
        self.assertEqual([r["name"] for r in report.differences(table, {"groups": []}, "items")], sorted(names))

    def test_a_row_beside_that_ran_on_other_cores_is_named(self):
        self.run_all("v0.20.2")
        row, sides, launches, unit = report.load(self.out)

        def notes(own, here="f0"):
            for leg in launches:
                leg["mask"] = here
            return " ".join(report.analyse(row, [sides[0], dict(sides[1], cores=own)], launches, unit)["notes"])
        self.assertIn("v0.20.2: its own row was measured on the cores 7c, and it ran on the cores f0 here, as the first row did.", notes("taskset 7c"))
        self.assertIn("its own row was measured without a core mask, and it ran on the cores f0 here", notes("none"))
        self.assertIn("its own row was measured on the cores 7c, and it ran without a core mask here", notes("taskset 7c", "none"))
        for own, here in (("taskset f0", "f0"), ("none", "none"), (None, "f0")):
            self.assertNotIn("its own row", notes(own, here))

    def test_what_the_stored_row_counts_is_said(self):
        self.run_all()
        row, sides, launches, unit = report.load(self.out)

        def notes(**stored):
            return " ".join(report.analyse(dict(row, stored=dict(row["stored"], **stored)), sides, launches, unit)["notes"])
        self.assertIn("at 15.0 in the stored row. The profile", notes(regime="cold"))
        self.assertIn("which counts warm runs; the one of now is the first of its process", notes(regime="warm"))
        self.assertIn("read the prompt at 1355.0 tokens a second now and at 100.0 in the stored row", notes(regime="cold"))
        self.assertNotIn("read the prompt", notes(prefill=1300))
        self.assertIn("no speed that counts: its text check failed (3 runs).", notes(decode=None, left_out={"its text check failed": 3}))

    def test_the_page_is_one_file(self):
        self.run_all("v0.20.2")
        with open(os.path.join(self.out, "profile.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertNotRegex(page, r"(src|href)\s*=|@import|url\(|https?://")
        self.assertIn("Pixel 8a", page)
        self.assertNotIn("<row>", page)
        self.assertIn("beside litert-lm-cpu v0.20.2", page)
        flames = json.loads(re.search(r"id=flames>(.*?)</script>", page).group(1))
        self.assertEqual(set(flames), {"a-decode", "a-prefill", "b-decode", "b-prefill"})
        self.assertIn("thread_main", flames["a-decode"]["quiet"])


class OnALabPhone(unittest.TestCase):
    """One session, asked for once; what is in the bucket is not sent again; a run cut off here is fetched later."""

    def setUp(self):
        import phone
        self.phone, self.ddp = phone, phone.run_ddp
        self.out = tempfile.mkdtemp(prefix="why-lab-")
        self.addCleanup(shutil.rmtree, self.out)
        self.asked, self.copied, self.polls = [], [], 0
        for name, fake in (("rest", self.rest), ("gcloud", self.gcloud)):
            self.addCleanup(setattr, self.ddp, name, getattr(self.ddp, name))
            setattr(self.ddp, name, fake)
        self.args = type("A", (), {"bucket": "gs://lab-bucket", "project": "lab-project", "endpoint": "https://lab", "poll_seconds": 0})()
        legs_file = os.path.join(self.out, "legs.tsv")
        OnThePhone.write(legs_file, "x\n")
        engine = self.phone.plain_entry(os.path.join(HERE, "legs.py"), "/data/local/tmp/llmbench/why/a/engine", "engine")
        self.engine = f"gs://lab-bucket/{engine['object']}"
        self.job = self.phone.lab_job("akita-35", "2026-12-23-why-x", [engine], legs_file, 900, 400)

    def rest(self, method, url, body=None, again=None):
        if method == "POST":
            self.asked.append(body)
            return 200, {"name": "projects/lab-project/operations/1"}
        self.assertNotIn("$", url)   # asked by the real names
        if url.endswith("projects/lab-project/operations/1"):
            self.polls += 1
            if self.polls == self.cut_at:
                raise ConnectionError("cut off")
            return 200, {"done": self.polls > 2, "metadata": {"target": "projects/lab-project/sessions/s1"}}
        return 200, {"sessionReport": {}}
    cut_at = 0

    def gcloud(self, argv, check=True):
        done = subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1] == "ls":
            done.stdout = self.engine if self.engine in argv else ""
            done.returncode = 0 if argv[2:] == [self.engine] else 1
        elif argv[2] == "-r":
            folder = os.path.join(argv[4], "s1", "job", "execution-000", "artifacts", "data", "out")
            os.makedirs(folder)
            OnThePhone.write(os.path.join(folder, "progress.txt"), "1 all launches finished\n")
        else:
            self.copied.append(os.path.basename(argv[2]))
        return done

    def test_one_session(self):
        phone = self.phone.run_lab(self.job, self.out, self.args)
        self.assertEqual(os.listdir(phone), ["progress.txt"])
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(sorted(self.copied), ["legs.tsv", "why_unit.sh"])
        binary = self.asked[0]["sessionConfig"]["jobConfigs"][0]["action"]["androidNativeBinary"]
        self.assertEqual(binary["executionTimeout"], "900s")
        self.assertIn("--budget=810", binary["args"])

    def test_a_run_cut_off_here_is_fetched_not_asked_for_again(self):
        self.cut_at = 2
        with self.assertRaises(ConnectionError):
            self.phone.run_lab(self.job, self.out, self.args)
        self.phone.finish_lab(self.out, self.args)
        self.assertEqual(len(self.asked), 1)
        for path in pathlib.Path(self.out, "ddp").glob("*.json"):   # what is stored names neither the project nor the bucket
            self.assertNotRegex(path.read_text(encoding="utf-8"), "lab-project|lab-bucket", path.name)
        self.assertTrue(os.path.isfile(os.path.join(self.out, "phone", "progress.txt")))


class ABilledSession(unittest.TestCase):
    """`--ddp` says what it starts, for whom and for how long, before the lab is asked; without a Cloud project it asks nothing."""

    def setUp(self):
        import phone
        import why
        self.why, self.tmp, self.started, self.prepare = why, tempfile.mkdtemp(prefix="why-bill-"), [], phone.prepare
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out, self.said, self.wrong = os.path.join(self.tmp, "run"), io.StringIO(), io.StringIO()
        self.row = os.path.join(self.tmp, "row.json")
        OnThePhone.write(self.row, json.dumps(record()))
        for target, name, value in ((phone, "prepare", lambda *a: ([], [])), (phone, "run_lab", self.run_lab),
                                    (phone, "finish_lab", lambda *a: self.started.append("fetched")),
                                    (why, "make_page", lambda out: {"complete": True}),
                                    (why.shutil, "which", lambda tool, *a, **k: tool)):    # gcloud need not be installed here
            self.addCleanup(setattr, target, name, getattr(target, name))
            setattr(target, name, value)
        self.accounts = []
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in ("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET", "BENCH_DDP_PROJECT", "BENCH_DDP_BUCKET"):
            os.environ.pop(name, None)
        os.environ["BENCH_LOCAL_PATHS"] = "/no-such-folder/local-paths.json"      # nor what this computer's own file names

    def run_lab(self, job, out, args):
        self.accounts.append((args.project, args.bucket))
        self.started.append((job, self.said.getvalue()))        # what was on the screen when the lab was asked

    def main(self, *argv):
        with contextlib.redirect_stdout(self.said), contextlib.redirect_stderr(self.wrong):
            return self.why.main(list(argv))

    def test_without_a_project_nothing_starts(self):
        self.assertEqual(self.main(self.row, "--ddp", "akita-35", "--out", self.out), 2)
        self.assertRegex(self.wrong.getvalue(), r"^error: BENCH_CLOUD_PROJECT is not set, and there is no --project\. .*--project <Cloud project>.*\n$")
        self.assertEqual(self.started, [])
        self.assertFalse(os.path.exists(self.out))              # nothing in the way of the next try
        os.makedirs(os.path.join(self.out, "ddp"))
        for name in ("legs.json", "row.json", "ddp/operation-create-1.json"):
            OnThePhone.write(os.path.join(self.out, name), "{}")
        self.assertEqual(self.main("--page", self.out), 2)      # nor is a cut-off run looked for under "None"
        self.assertEqual(self.started, [])

    def test_what_is_billed_is_said_before_it_starts(self):
        def line(minutes):      # not on a terminal: without the names
            return (f"This starts one billed session on lab phone akita-35: at most {minutes} device minutes, "
                    "Cloud project $PROJECT, files in gs://$BUCKET.\n")
        os.environ.update(BENCH_CLOUD_PROJECT="of-the-week")
        self.assertEqual(self.main(self.row, "--ddp", "akita-35", "--out", self.out), 0)
        self.assertTrue(self.said.getvalue().startswith("Billed to Cloud project $PROJECT (BENCH_CLOUD_PROJECT). "), self.said.getvalue())
        os.environ.update(BENCH_CLOUD_PROJECT="of-the-shell", BENCH_CLOUD_BUCKET="gs://own/")
        self.assertEqual(self.main(self.row, "--ddp", "akita-35", "--out", self.out + "2", "--max-minutes", "7"), 0)
        self.assertEqual(self.main(self.row, "--ddp", "akita-35", "--out", self.out + "3", "--project", "given", "--bucket", "gs://lab-bucket"), 0)
        self.assertEqual(self.accounts, [("of-the-week", "gs://of-the-week-devicerun"), ("of-the-shell", "gs://own"), ("given", "gs://lab-bucket")])
        want = [(900, line(15)), (420, line(7)), (900, line(15))]
        self.assertEqual([job["executionTimeout"] for job, _ in self.started], [seconds for seconds, _ in want])
        for (_, screen), (_, told) in zip(self.started, want):
            self.assertTrue(screen.endswith(told), screen)

    def test_another_phone_than_the_rows_is_refused(self):
        import phone
        given = ("--project", "lab-project", "--out", self.out)
        self.assertEqual(self.main(self.row, "--ddp", "grizzly-37", *given), 2)
        self.assertIn("this row was measured on a Pixel 8a, and lab phone grizzly-37 is a Pixel 11 Pro.", self.wrong.getvalue())
        for name in ("run_attached", "lock"):
            self.addCleanup(setattr, phone, name, getattr(phone, name))
        phone.lock = lambda args: contextlib.nullcontext(True)
        phone.run_attached = lambda *a: self.started.append("attached")
        tools = tempfile.mkdtemp(prefix="why-adb-")
        self.addCleanup(shutil.rmtree, tools)
        self.addCleanup(os.environ.__setitem__, "PATH", os.environ["PATH"])
        os.environ["PATH"] = f"{tools}:{os.environ['PATH']}"
        OnThePhone.write(os.path.join(tools, "adb"), "#!/bin/sh\n[ \"$*\" = \"-s s shell getprop ro.product.model\" ] && echo SM-X000\n", 0o755)
        self.assertEqual(self.main(self.row, "--serial", "s", *given), 2)
        self.assertIn("and the attached phone is a SM-X000.", self.wrong.getvalue())
        self.assertEqual(self.started, [])
        self.assertFalse(os.path.exists(self.out))
        OnThePhone.write(os.path.join(tools, "adb"), "#!/bin/sh\necho 'Pixel 8a'\n", 0o755)
        self.assertEqual(self.main(self.row, "--serial", "s", *given), 0)
        self.assertEqual(self.started, ["attached"])

    def test_a_lab_phone_that_is_not_in_the_catalog(self):
        self.assertEqual(self.main(self.row, "--ddp", "akita-99", "--project", "lab-project", "--out", self.out), 2)
        self.assertRegex(self.wrong.getvalue(), r"--ddp akita-99: not in .*akita-35")
        self.assertFalse(os.path.exists(self.out))

    def test_a_model_that_the_matrix_uploaded_is_not_uploaded_again(self):
        import phone
        for target, name, value in ((phone, "own_model", lambda side, given=None, around=(): None), (phone.legs_mod, "engine_files", lambda side, folder, pins: [])):
            self.addCleanup(setattr, target, name, getattr(target, name))
            setattr(target, name, value)
        side = dict(legs_mod.sides_for(record(), [], [], phone.run_cell.load_pins())[0], modelSha256="ab" * 32, modelBytes=5)
        push, _ = self.prepare([side], types.SimpleNamespace(model_file=None, bin_dir=None, cool=0, limit=150, controls=1), phone.run_cell.load_pins(), "f0")
        model = next(f for f in push if f["kind"] == "model")
        self.assertEqual(model["object"], f"{phone.run_ddp.INPUTS}/models/{'ab' * 32}/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm")
        self.assertTrue(model["device"].endswith("/models/litert-community_Qwen3-0.6B_Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"), model["device"])

    def test_the_names_of_one_phone(self):
        import phone
        self.addCleanup(setattr, phone, "adb", phone.adb)
        pools = [p for p in phone.run_ddp.load_json(phone.run_ddp.DEVICES) if not p.startswith("_")]

        def fits(device, **args):
            try:
                phone.same_phone({"device": {"modelIdentifier": device}}, types.SimpleNamespace(**args))
            except legs_mod.CannotProfile:
                return False
            return True
        for device, own in (("SM-S942Q", "m1q-36"), ("SM-S942U1 (DDP m1q-36)", "m1q-36"), ("SM-S942U1", "m1q-36"), ("SM-S938U1 (DDP pa3q-35)", "pa3q-35 pa3q-36"),
                            ("Pixel 8a", "akita-34 akita-35"), ("Pixel 8a (DDP akita-34)", "akita-34 akita-35"), ("Pixel 9 (DDP tokay-35)", "tokay-35"),
                            ("Pixel 11 Pro", "grizzly-37")):
            with self.subTest(device):
                self.assertEqual([p for p in pools if fits(device, ddp=p)], own.split())
                phone.adb = lambda argv, serial, says=device.split(" (")[0]: says + "\n"
                self.assertTrue(fits(device, ddp=None, serial="s"))
                phone.adb = lambda argv, serial: "SM-S938B\n"
                self.assertFalse(fits(device, ddp=None, serial="s"))

    def test_the_launches_run_on_the_rows_cores(self):
        import phone
        masks = []

        def prepare(sides, args, pins, mask):
            for side in sides:
                side["modelDevice"] = "/m/x.gguf"
            masks.append([leg["mask"] for leg in legs_mod.make(sides, mask, 20, 150, {side["task"]: 256}) if leg["kind"] == "control"])
            return [], []
        phone.prepare = prepare
        rival = os.path.join(os.path.dirname(self.row), "rival.json")

        def row(path, said, *what):
            rec = record(*what)
            rec["conditions"].update({"cpuAffinity": said} if said else {})
            OnThePhone.write(path, json.dumps(rec))
        llama = ("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf")
        for said in ("taskset 7c", "none", None):
            row(self.row, said, *llama)
            self.assertEqual(self.main(self.row, "--ddp", "akita-35", "--out", self.out, "--dry-run"), 0)
        self.assertTrue(self.said.getvalue().endswith("\nDry run: nothing was run and no page was made.\n"))
        self.assertEqual(masks, [["7c"], ["none"], ["f0"]])        # the lab's own only for a record that does not say
        # LiteRT-LM sets its own cores on this phone; the engine beside it keeps its own row's
        for said, want in (("taskset f0", "f0"), ("taskset 7c", "7c"), (None, "f0")):
            row(self.row, "none")
            row(rival, said, *llama)
            for where in (("--ddp", "akita-35"), ()):
                with self.subTest(said=said, where=where):
                    masks.clear()
                    self.assertEqual(self.main(self.row, "--beside", rival, *where, "--out", self.out, "--dry-run"), 0)
                    self.assertEqual(masks, [["none", want]])

    def test_the_snapdragon_file_stays_on_the_cpu_as_in_its_row(self):
        for engine, task, flags in (("b13368-snapdragon", "long-context-1024-gen256", 1), ("b13368-snapdragon", "native-benchmark-1024x256", 2),
                                    ("b13368", "long-context-1024-gen256", 0)):
            side = legs_mod.side_of(record("llama.cpp", engine, "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf", task))
            commands = [command for _, command, _ in legs_mod.commands(side, "/m/x.gguf", "/p.txt", 256)]
            self.assertEqual(sum(" -ngl 0 --device none" in c for c in commands), flags, commands)
            self.assertTrue(all(" -t 4 " in c for c in commands), commands)

    def test_the_snapdragon_file_finds_the_phones_own_libraries(self):
        """As the row does (android/phone-settings.json, libs); every other side keeps its folder alone."""
        for phone, engine, want in (("one", "b1-snapdragon", "LD_LIBRARY_PATH=.:/vendor/lib64"), ("one", "b1", "LD_LIBRARY_PATH=."),
                                    ("two", "b1-snapdragon", "LD_LIBRARY_PATH=.")):
            side = dict(legs_mod.side_of(record("llama.cpp", engine, "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf", "long-context-1024-gen256")),
                        phone=phone, key="a", modelDevice="/m/x.gguf")
            with patch.dict(legs_mod.phone_settings.LLAMA_CPU, {"one": {"file": "snapdragon", "ubatch": None, "libs": "/vendor/lib64"}}, clear=True):
                made = legs_mod.make([side], None, 0, 60, {side["task"]: 256})
            self.assertEqual({leg["env"] for leg in made}, {want})

    def test_a_folder_without_a_run_gets_one_sentence(self):
        def said(folder):
            self.wrong.truncate(0)
            self.wrong.seek(0)
            self.assertEqual(self.main("--page", folder), 2)
            return self.wrong.getvalue()
        self.assertEqual(said(self.out), f"error: {self.out}: no such folder\n")
        os.makedirs(self.out)
        self.assertIn("no run of ./bench profile is in it", said(self.out))
        OnThePhone.write(os.path.join(self.out, "x_cpu_prof.log"), "")
        self.assertIn(f"python3 scripts/profile/profile_report.py {self.out} makes their table", said(self.out))
        OnThePhone.write(os.path.join(self.out, "PROFILE.md"), "")
        self.assertIn(f"which have no page; {self.out}/PROFILE.md has their table", said(self.out))
        for name in ("legs.json", "row.json"):
            OnThePhone.write(os.path.join(self.out, name), "{}")
        self.assertIn("no launch ran for it; run the row again", said(self.out))
        self.assertEqual(self.started, [])

    def test_minutes_the_lab_does_not_take(self):
        for minutes in ("0", "-3", "0.5", "181", "nan", "ten"):
            with self.subTest(minutes), self.assertRaises(SystemExit) as stop:
                self.main(self.row, "--ddp", "akita-35", "--project", "lab-project", "--out", self.out, f"--max-minutes={minutes}")
            self.assertEqual(stop.exception.code, 2)
        self.assertEqual(self.started, [])
        self.assertFalse(os.path.exists(self.out))

    def test_a_try_that_never_started_is_not_in_the_way(self):
        import phone
        again = (self.row, "--ddp", "akita-35", "--project", "lab-project", "--out", self.out)
        ddp = os.path.join(self.out, "ddp")
        options = types.SimpleNamespace(endpoint="e", project="lab-project", bucket="gs://b", poll_seconds=1)
        self.addCleanup(setattr, phone.run_ddp, "rest", phone.run_ddp.rest)

        def asked(status, body="said"):                          # the lab code's own POST, with this answer
            os.makedirs(ddp, exist_ok=True)
            if os.path.exists(os.path.join(ddp, "creates.json")):  # each answer is the first of its folder: run_ddp asks once
                os.remove(os.path.join(ddp, "creates.json"))
            phone.run_ddp.rest = lambda *a, **k: (status, body)
            try:
                phone.run_ddp.create_session({"index": 1, "displayName": "d", "request": {}}, self.out, options)
            except SystemExit:
                self.assertTrue(os.path.exists(os.path.join(ddp, "error-1.json")))
        self.assertEqual(self.main(*again), 0)
        OnThePhone.write(os.path.join(ddp, "request-1.json"), "{}") if os.path.isdir(ddp) else os.makedirs(ddp)      # the upload failed
        self.assertEqual(self.main(*again), 0)
        for status in (400, 403, 429):                           # the lab said no
            asked(status)
            self.assertEqual(self.main(*again), 0, status)
            self.assertFalse(os.path.exists(os.path.join(ddp, "error-1.json")))
        self.assertEqual(len(self.started), 5)
        for status in (500, 503, 408, 0):                        # an answer that does not say whether there is a session
            asked(status)
            self.assertEqual(self.main(*again), 2, status)
            self.assertIn("may have run and been billed", self.wrong.getvalue())
            self.wrong.truncate(0)
        asked(200, {"name": "projects/lab-project/operations/o"})          # a session of its own
        self.assertEqual(self.main(*again), 2)
        self.assertIn(f"--page {self.out} makes its page again", self.wrong.getvalue())
        self.assertEqual(len(self.started), 5)

    def test_a_dry_run_needs_no_project(self):
        self.assertEqual(self.main(self.row, "--ddp", "akita-35", "--out", self.out, "--dry-run"), 0)
        self.assertEqual((self.started, self.wrong.getvalue()), ([], ""))


# ---- a cells file ----------------------------------------------------------------------------------------------------

CELLS = """# comment
android litert-lm litert-community/Qwen3-0.6B short-chat backend=cpu file=a.litertlm anchor=1
android litert-lm litert-community/Qwen3-0.6B native-benchmark-128x256 backend=cpu file=a.litertlm context-tokens=1024 cooldown=0
android litert-lm litert-community/Qwen3-0.6B native-benchmark-128x256 backend=npu file=a.litertlm
android mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat
"""


class CellsFile(unittest.TestCase):
    def setUp(self):
        import cells
        self.cells = cells
        self.tmp = tempfile.mkdtemp(prefix="why-cells-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.file = os.path.join(self.tmp, "x.cells")
        OnThePhone.write(self.file, CELLS)
        os.environ["BENCH_RAW_ROOT"] = self.tmp
        self.addCleanup(os.environ.pop, "BENCH_RAW_ROOT")
        self.controls, self.first_ever, self.profiled, self.whole = 0, False, [], True
        for name, fake in (("wait_nominal", lambda folder: None), ("apply_gate", lambda *a: None), ("run_cell_once", self.run_cell),
                           ("cell_records", lambda cell, folder: sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".json")))):
            self.addCleanup(setattr, cells.run_campaign, name, getattr(cells.run_campaign, name))
            setattr(cells.run_campaign, name, fake)

    def run_cell(self, cell, folder, runs):
        self.controls += 1
        rec = record()
        rec["conditions"]["exitCode"] = 0
        rec["metrics"].update(decodeTokensPerSecond=20.0, firstEver=self.first_ever and self.controls == 1)
        OnThePhone.write(os.path.join(folder, f"{self.controls}.json"), json.dumps(rec))

    def profile(self, path, out):
        self.profiled.append((path, out))
        os.makedirs(out)
        result = {"complete": self.whole, "headline": "62 % of decode time is spent in x.", "stored": {"decode": 20.0}}
        OnThePhone.write(os.path.join(out, "profile.json"), json.dumps(result))
        return result

    def run_file(self, *extra):
        import why
        _, args = why.options([self.file, "--campaign", "c", *extra])
        return self.cells.main(self.file, args, self.profile)

    def test_the_control_is_a_speed_row_and_the_row_that_is_profiled(self):
        self.assertEqual(self.run_file(), 0)
        root = os.path.join(self.tmp, "c-android")
        self.assertEqual(os.listdir(os.path.join(root, "app-path-android")), ["1.json"])
        self.assertEqual(self.profiled[0][0], os.path.join(root, "app-path-android", "1.json"))
        with open(os.path.join(root, "profiles", "PROFILE.md"), encoding="utf-8") as fh:
            self.assertIn("| 20.0 | 62 % of decode time is spent in x. |", fh.read())
        with open(os.path.join(root, "profiles", "SKIPPED.txt"), encoding="utf-8") as fh:
            skipped = fh.read()
        for reason in ("anchor-row", "litert-lm-row-needs-backend-cpu-or-gpu", "no-profile-for-mlx-swift"):
            self.assertIn(reason, skipped)
        self.assertEqual(self.run_file(), 0)            # a second time: nothing is overwritten
        self.assertEqual(len(self.profiled), 1)

    def test_a_run_that_built_the_cache_is_repeated(self):
        self.first_ever = True
        self.assertEqual(self.run_file(), 0)
        self.assertEqual(self.controls, 2)
        self.assertTrue(self.profiled[0][0].endswith("2.json"))

    def test_context_sizes(self):
        self.assertEqual(self.run_file("--max-num-tokens", "1024,16384"), 2)
        self.assertEqual(self.run_file("--max-num-tokens", "1024,4096"), 0)
        self.assertEqual([os.path.basename(os.path.dirname(p)) for p, _ in self.profiled], ["controls-ctx1024", "controls-ctx4096"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "c-android", "app-path-android")))

    def test_a_row_that_fails_is_listed_and_the_next_goes_on(self):
        def fails(path, out):
            raise legs_mod.CannotProfile("no engine")
        self.profile = fails
        self.assertEqual(self.run_file(), 1)
        with open(os.path.join(self.tmp, "c-android", "profiles", "FAILURES.txt"), encoding="utf-8") as fh:
            self.assertIn("no engine", fh.read())

    def test_a_second_try_does_what_the_first_one_could_not(self):
        with open(self.file, "a", encoding="utf-8") as fh:
            fh.write("android litert-lm litert-community/Qwen3-1.7B native-benchmark-128x256 backend=cpu file=b.litertlm context-tokens=1024 cooldown=0\n")
        offline = [True]

        def profile(path, out):
            if "1.7B" in out and offline[0]:
                os.makedirs(out)
                OnThePhone.write(os.path.join(out, "row.json"), "{}")       # it got as far as its folder
                raise SystemExit("adb: device offline")
            os.makedirs(out, exist_ok=True)
            result = {"complete": True, "headline": f"about {os.path.basename(out)}", "stored": {"decode": 20.0}}
            OnThePhone.write(os.path.join(out, "profile.json"), json.dumps(result))
            self.profiled.append(out)
            return result
        self.profile = profile
        self.assertEqual(self.run_file(), 1)
        self.assertEqual(len(self.profiled), 1)
        offline[0] = False
        self.assertEqual(self.run_file(), 0)
        self.assertEqual(len(self.profiled), 2)                             # the one that failed, not the one that is there
        self.assertIn("1.7B", self.profiled[1])
        with open(os.path.join(self.tmp, "c-android", "profiles", "PROFILE.md"), encoding="utf-8") as fh:
            self.assertEqual(len([line for line in fh if "| about " in line]), 2)

    def test_a_page_that_is_incomplete_stays_so_on_a_second_try(self):
        self.whole = False
        self.assertEqual([self.run_file(), self.run_file()], [1, 1])
        self.assertEqual(len(self.profiled), 1)

    def test_a_control_on_the_wrong_backend_is_not_used(self):
        path = os.path.join(self.tmp, "r.json")
        for flags, want in (([], True), (["backend-not-registered"], False)):
            OnThePhone.write(path, json.dumps({"conditions": {"exitCode": 0, "protocolFlags": flags}, "metrics": {"decodeTokensPerSecond": 31}}))
            self.assertEqual(self.cells.usable_control(path), want)


# ---- a Mac and a Linux machine ---------------------------------------------------------------------------------------

class OnThisComputer(unittest.TestCase):
    def setUp(self):
        import host
        self.host = host
        self.tmp = tempfile.mkdtemp(prefix="why-host-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.addCleanup(os.environ.__setitem__, "PATH", os.environ["PATH"])
        os.environ["PATH"] = f"{self.bin}:{os.environ['PATH']}"

    def patch(self, target, name, value):
        self.addCleanup(setattr, target, name, getattr(target, name))
        setattr(target, name, value)

    def program(self, name, body):
        OnThePhone.write(os.path.join(self.bin, name), f"#!{sys.executable}\n{body}", 0o755)
        return os.path.join(self.bin, name)

    def args(self, *extra):
        import why
        return why.options(["x", "--cool", "0", "--limit", "20", *extra])[1]

    def test_a_run_that_was_refused_is_not_in_the_way_of_the_next(self):
        import why
        out, row = os.path.join(self.tmp, "run"), os.path.join(self.tmp, "row.json")
        rec = record()
        rec["device"].update(systemName="Linux", modelIdentifier="x86_64")
        OnThePhone.write(row, json.dumps(rec))
        self.patch(self.host.platform, "system", lambda: "Linux")
        self.patch(self.host, "perf_allowed", lambda: "this machine lets no user record")
        self.patch(why.rows_mod, "load", lambda: [])
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual([why.main([row, "--out", out]) for _ in range(2)], [2, 2])
            self.assertEqual(why.main(["--page", out]), 2)
            self.patch(self.host, "perf_allowed", lambda: None)
            import run_linux_cpu

            def other_machine():
                raise ValueError("the pinned binaries require Linux x86-64")
            self.patch(run_linux_cpu, "machine", other_machine)
            self.assertEqual(why.main([row, "--out", out]), 2)
        self.assertIn("error: the pinned binaries require Linux x86-64", said.getvalue())
        self.assertEqual(said.getvalue().count("this machine lets no user record"), 2, said.getvalue())
        self.assertNotIn("exists", said.getvalue())

    def test_a_row_of_a_cells_file(self):
        rec = record("litert-lm-cpu-ynnpack")
        rec["device"] = {"modelIdentifier": "Mac16,9", "systemName": "macOS"}
        side, = self.host.sides_for(rec, [], [])
        self.assertEqual(self.host.cells_line(side), "mac litert-lm litert-community/Qwen3-0.6B long-context-1024-gen256 runs=1 context-tokens=2048 backend=cpu ynnpack=1")

    def test_a_signal_leaves_no_engine_and_no_sampler(self):
        for name, var in (("sample", "SAMPLER"), ("engine", "ENGINE")):
            self.program(name, f"import os, time\nopen(os.environ['{var}'], 'w').write(str(os.getpid()))\ntime.sleep(300)")
        temporary, files = os.path.join(self.tmp, "t"), {var: os.path.join(self.tmp, var) for var in ("SAMPLER", "ENGINE")}
        os.makedirs(temporary)
        code = f"import sys; sys.path.insert(0, {HERE!r}); import host; host.end_cleanly(); host.mac_launch([{os.path.join(self.bin, 'engine')!r}], 300, host.slices)"
        run = subprocess.Popen([sys.executable, "-c", code], env=dict(os.environ, TMPDIR=temporary, **files))
        for _ in range(2000):
            if all(os.path.exists(path) and open(path).read() for path in files.values()):
                break
            time.sleep(.1)
        run.terminate()
        self.assertEqual(run.wait(timeout=100), 128 + 15)
        self.assertEqual(os.listdir(temporary), [])
        for path in files.values():
            with self.assertRaises(ProcessLookupError):
                os.kill(int(open(path).read()), 0)

    def test_a_mac_run(self):
        """A runner that stands still until its sampler is there, sampled a second at a time to its end."""
        yardstick = self.program("yardstick", """import json, sys, time
time.sleep(.3)
out = sys.argv[sys.argv.index('--output') + 1]
json.dump({'engineVersion': 'v0.21.0', 'metrics': {'promptTokensPerSecond': 1000, 'promptTokenCount': 1355, 'decodeTokensPerSecond': 500, 'generatedTokenCount': 256}}, open(out, 'a'))
""")
        self.program("sample", """import sys, time
time.sleep(.1)
open(sys.argv[sys.argv.index('-file') + 1], 'w').write('Call graph:\\n    100 Thread_7\\n    + 100 main  (in y) + 4  [0x2]\\n'
    '    + ! 100 litert::lm::Tasks::Decode(int)  (in y) + 4  [0x3]\\n    + ! : 100 xnn_qs8_gemm  (in libCLiteRTLM_mac.dylib) + 4  [0x4]\\n\\nTotal number in stack\\n')
""")
        self.patch(self.host, "mac_command", lambda side, given: [yardstick, "run"])
        rec = record("litert-lm-cpu")
        rec["device"] = {"modelIdentifier": "Mac16,9", "systemName": "macOS"}
        out = os.path.join(self.tmp, "run")
        os.makedirs(out)
        sides = self.host.sides_for(rec, [], [])
        self.host.mac(sides, self.args(), self.host.Keep(out))
        OnThePhone.write(os.path.join(out, "row.json"), json.dumps({"name": "x", "record": rec, "stored": {}}))
        result = report.build(out)
        self.assertEqual(result["sides"][0]["speeds"]["control"]["decode"]["tps"], 500)
        self.assertIn(words.MATMUL, [g["words"] for g in result["sides"][0]["functions"]["decode"]["groups"]], result["notes"])
        self.assertTrue(result["complete"], result["notes"])           # LiteRT-LM's library for a computer has no timers: nothing is missing

    def test_a_macs_row_starts_nothing_yet(self):
        """Neither an engine nor a recorder: whatever stands on the PATH is not touched."""
        import why
        touched, row = os.path.join(self.tmp, "touched"), os.path.join(self.tmp, "row.json")
        for name in ("xcrun", "xctrace", "sample"):
            self.program(name, f"open({touched!r}, 'w')")
        rec = record()
        rec["device"] = {"modelIdentifier": "Mac16,9", "systemName": "macOS"}
        OnThePhone.write(row, json.dumps(rec))
        self.patch(self.host.platform, "system", lambda: "Darwin")
        self.patch(self.host, "mac_command", lambda *a: self.fail("the runner was asked"))
        self.patch(why.rows_mod, "load", lambda: [])
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual([why.main([row, "--out", os.path.join(self.tmp, "run"), *more]) for more in ([], ["--dry-run"])], [2, 2])
        self.assertIn("a Mac's row cannot be profiled yet, so nothing was started", said.getvalue())
        self.assertFalse(os.path.exists(touched) or os.path.exists(os.path.join(self.tmp, "run")))
        for name in os.listdir(HERE):
            if name.endswith((".py", ".sh")) and not name.startswith("test_"):
                with open(os.path.join(HERE, name), encoding="utf-8") as fh:
                    self.assertNotRegex(fh.read(), r"[\"']xc(run|trace)[\"']", name)

    def test_sample_in_slices(self):
        """Without Xcode: a second at a time, and a second belongs to the phase most of it was in."""
        def one(prefill, decode):
            return ("Call graph:\n    100 Thread_7\n    + 100 main  (in y) + 4  [0x2]\n" +
                    (f"    + ! {prefill} litert::lm::Tasks::Prefill(int)  (in y) + 4  [0x3]\n" if prefill else "") +
                    (f"    + ! {decode} litert::lm::Tasks::Decode(int)  (in y) + 4  [0x3]\n" if decode else "") + "\nTotal number in stack\n")
        samples, info = read_stacks.sample_slices("\f".join([one(100, 0), one(30, 70), one(0, 100)]))
        self.assertEqual([(s.time, read_stacks.mark(s)) for s in samples], [(0, "prefill"), (10**9, "decode"), (2 * 10**9, "decode")])
        self.assertEqual(info["event"], "wall clock")

    def test_linux_says_which_setting_is_missing(self):
        self.program("perf", "import sys; sys.exit(255)")
        self.assertRegex(self.host.perf_allowed(), r"perf_event_paranoid is .*sudo sysctl kernel.perf_event_paranoid=2")
        self.program("perf", "import sys; sys.exit(0)")
        self.assertIsNone(self.host.perf_allowed())

    def test_a_linux_run(self):
        """The row's own server functions, with perf in front of the command the second time."""
        import phone
        import run_linux_cpu as runner
        self.program("perf", f"""import sys
if sys.argv[1] == 'script': print(open({self.tmp!r} + '/script').read())
""")
        rows = []
        for ms in range(0, 3000, 5):
            for tid in (1, 2):
                rows.append(f"llama-server {tid} {ms / 1000:.6f}: 5000000 cpu-clock:u:\n\t7f12 ggml_vec_dot_q4_0_q8_0+0x12 (/x/libggml-cpu.so)\n"
                            f"\t7f00 ggml_compute_forward_mul_mat+0x1 (/x/libggml-cpu.so)\n")
        OnThePhone.write(os.path.join(self.tmp, "script"), "\n".join(rows))
        asked = []

        def runs(argv, env, task, thinking, log, wait, cpus):
            self.assertEqual(cpus, "0,1")
            asked.append(argv)
            log.write_text("server log")
            for speed in (1, 2):
                yield {"promptTokensPerSecond": 1355 * speed, "promptTokenCount": 1355, "decodeTokensPerSecond": 100 * speed, "generatedTokenCount": 256}, "", {}, {}, speed == 1
        self.patch(runner, "llama_runs", runs)
        self.patch(runner, "machine", lambda: ({}, {"cpuThreads": 2, "cpusAllowedList": "0,1"}))
        self.patch(runner.engines, "releases", lambda: {"llama.cpp": {"tag": "b13368"}})
        self.patch(runner.engines, "install", lambda runtime, asset, folder: (folder / "llama-server", "b13368"))
        self.patch(phone, "own_model", lambda side, given=None, around=(): "/models/q.gguf")
        rec = record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "q.gguf")
        rec["device"] = {"modelIdentifier": "Xeon", "systemName": "Linux"}
        out = os.path.join(self.tmp, "run")
        os.makedirs(out)
        self.host.linux(self.host.sides_for(rec, [], []), self.args(), self.host.Keep(out))
        self.assertEqual(asked[0][0], "taskset")
        self.assertEqual(asked[1][:2], ["perf", "record"])
        self.assertEqual(asked[1][asked[1].index("--") + 1:], asked[0])
        OnThePhone.write(os.path.join(out, "row.json"), json.dumps({"name": "x", "record": rec, "stored": {}}))
        result = report.build(out)
        decode = result["sides"][0]["functions"]["decode"]
        self.assertAlmostEqual(decode["ms"], 5, delta=.05)         # the last run: 256 tokens at 200 a second
        self.assertEqual(decode["groups"][0]["words"], words.MATMUL)
        self.assertAlmostEqual(decode["groups"][0]["share"], 1, delta=.01)

    def test_linux_profile_uses_the_same_prepared_weights(self):
        import phone
        import run_linux_cpu as runner
        model = runner.Path(self.tmp) / "a.litertlm"
        model.write_bytes(b"model")
        self.patch(runner.cpu_weights, "root", lambda: runner.Path(self.tmp) / "weights")
        self.patch(self.host, "perf_allowed", lambda: None)
        self.patch(runner, "machine", lambda: ({}, {"cpuThreads": 2, "cpusAllowedList": "0,1"}))
        self.patch(runner.engines, "install", lambda runtime, asset, folder: (folder, asset["tag"]))
        self.patch(phone, "own_model", lambda *args: str(model))
        self.program("perf", "print('profile')")
        logs = []

        def runs(argv, env, log, wait, cpus):
            path = runner.Path(argv[argv.index("--cache-dir") + 1]) / "a.xnnpack_cache"
            logs.append(log.name)
            if path.exists():
                log.write_text(f"XNNPack weight cache loaded from '{path}'")
            else:
                path.write_bytes(b"weights")
                log.write_text(f"XNNPack weight cache build for '{path}'")
            yield {}, None, {}, {}, False
        self.patch(runner, "litert_runs", runs)
        rec = record("litert-lm", runner.engines.releases()["litert-lm"]["tag"], "org/a", model.name)
        rec["device"] = {"modelIdentifier": "Xeon", "systemName": "Linux"}
        out = os.path.join(self.tmp, "run")
        self.host.linux(self.host.sides_for(rec, [], []), self.args(), self.host.Keep(out))
        self.assertEqual(logs, ["a-cache.log", "a-control.log", "a-functions.log"])

    def test_a_dry_run_on_linux_goes_past_perf_and_downloads_nothing(self):
        import phone
        import run_linux_cpu as runner
        self.program("perf", "import sys; sys.exit(255)")
        self.patch(self.host.platform, "system", lambda: "Linux")
        self.patch(runner, "machine", lambda: ({}, {"cpuThreads": 2, "cpusAllowedList": "0,1"}))
        self.patch(runner.engines, "releases", lambda: {"llama.cpp": {"tag": "b13368"}, "litert-lm": {"tag": "v0.21.0"}})
        self.patch(runner.engines, "install", lambda *a: self.fail("a dry run downloads an engine"))
        self.patch(phone, "own_model", lambda side, given=None, around=(): "/models/" + side["file"])
        rec = record("llama.cpp", "b13368", "unsloth/Qwen3-0.6B-GGUF", "q.gguf")
        rec["device"] = {"modelIdentifier": "Xeon", "systemName": "Linux"}
        sides, said = self.host.sides_for(rec, [], []), io.StringIO()
        with contextlib.redirect_stdout(said):
            self.host.main(sides, self.args("--dry-run"), "/nowhere/run")
        self.assertRegex(said.getvalue(), r"control and profile of: taskset -c 0,1 llama-b13368/llama-server -m /models/\S*q.gguf")
        self.assertTrue(said.getvalue().startswith("On Linux the page says which functions the time went to, for LiteRT-LM only which library."))
        self.assertRegex(said.getvalue(), r"First, on this computer: .*sudo sysctl kernel.perf_event_paranoid=2")
        with self.assertRaisesRegex(self.host.CannotProfile, "perf_event_paranoid"):         # the run itself stops
            self.host.linux(self.host.sides_for(rec, [], []), self.args(), None)

    def test_doctor_names_the_setting(self):
        import doctor
        self.patch(doctor, "_RESULTS", [])
        for code, status in ((255, doctor.WARN), (0, doctor.OK)):
            self.program("perf", f"import sys; sys.exit({code})")
            doctor.check_perf()
            self.assertEqual(doctor._RESULTS[-1][0], status)
        self.assertIn("sudo sysctl kernel.perf_event_paranoid=2", doctor._RESULTS[0][2])

    def test_a_row_of_another_system(self):
        rec = record()
        for system, message in (("iOS", "Instruments over USB"), ("macOS", "cannot be profiled yet"), ("Windows", "`profile` runs on Android and Linux")):
            rec["device"] = {"modelIdentifier": "x", "systemName": system}
            with self.assertRaisesRegex(self.host.CannotProfile, message):
                self.host.check(self.host.sides_for(rec, [], []))


if __name__ == "__main__":
    unittest.main(buffer=True)

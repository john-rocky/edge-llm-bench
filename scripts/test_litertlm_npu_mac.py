#!/usr/bin/env python3
"""Run the Mac matrix with a fake LiteRT-LM package and a tiny local Hub snapshot.

  python3 scripts/test_litertlm_npu_mac.py
"""
import csv
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from jsonschema import Draft7Validator, FormatChecker
except ImportError:  # the Mac's python3 has no jsonschema: the shape checks still run
    Draft7Validator = None

import build_summary
import litertlm_npu_mac as npu
import render_dashboard
import render_leaderboard
import session_check as sc
import validate_cells

ROOT = npu.REPO
CELLS = ROOT / "matrices/dashboard-coreai-v1-mac.cells"
VALIDATOR = (Draft7Validator(json.loads((ROOT / "schema/result.v1.json").read_text()), format_checker=FormatChecker())
             if Draft7Validator else None)

# Log through fd 2 like the C++ library. Only the first engine in a process
# announces Apple CoreAI. Each engine logs the graphs it delegates. The lines
# below are from the 2026-12-19 Mac capture (including the unrelated verify).
FAKE = r'''
import os
import time
from pathlib import Path
from types import SimpleNamespace
from gen_task_prompts import PROMPTS

assert os.environ["USE_OS_COREAI"] == "1"
Backend = SimpleNamespace(NPU=lambda: "npu")
SamplerConfig = SimpleNamespace
fault = os.getenv("FAULT")
created = 0
conversations = 0

class Engine:
    def __init__(self, model, *, backend, max_num_tokens, cache_dir, enable_benchmark):
        assert Path(model).read_bytes() == b"fake" and backend == "npu"
        assert max_num_tokens == 4096 and enable_benchmark
        self.cache = Path(cache_dir)
        self.ready = False

    def _get_or_create_engine(self):
        global created, opened
        created += 1
        if fault != "no-signature":
            size = 256 if fault == "other-size" else 128
            os.write(2, (f'I0000 00:00:1797654817.184628 1513344319 llm_litert_npu_compiled_model_executor.cc:4069] '
                         f'Detected NPU prefill size: {size} (signature "prefill_{size}").\n').encode())
        if created == 1 and fault != "gpu":
            os.write(2, b"INFO: [dispatch_api.cc:47] Initializing Apple CoreAI Dispatch backend\n")
        if fault != "no-decode":
            os.write(2, b"INFO: [dispatch_delegate.cc:133] DispatchDelegate::Initialize decode\n")
        os.write(2, b"INFO: [dispatch_delegate.cc:133] DispatchDelegate::Initialize verify\n")
        if fault in ("wrong-prefill", "other-size"):
            os.write(2, b"INFO: [dispatch_delegate.cc:133] DispatchDelegate::Initialize prefill_256\n")
        elif fault != "no-prefill":
            os.write(2, b"INFO: [dispatch_delegate.cc:133] DispatchDelegate::Initialize prefill_128\n")
        os.write(2, f"INFO: [compiled_model.cc:1161] NPU JIT compilation caching enabled with cache dir: {self.cache}\n".encode())
        if fault == "fallback":
            os.write(2, b"WARNING: [delegate.cc:9] Op not supported; falling back to CPU.\n")
        bundle = self.cache / "litert_coreai_cache_0f" / "main.aimodel"
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "model.mil").write_bytes(b"compiled")
        self.ready = True
        opened = time.perf_counter()

    def __enter__(self):
        self._get_or_create_engine()
        return self

    def __exit__(self, *exc):
        self.ready = False

    def create_conversation(self, *, sampler_config, max_output_tokens, enable_speculative_decoding):
        time.sleep(.01)
        assert self.ready and created == 1 and not enable_speculative_decoding
        assert sampler_config.top_k == 1 and sampler_config.temperature == 0 and max_output_tokens in (128, 256)
        return Conversation(max_output_tokens)

class Conversation:
    def __init__(self, cap):
        self.cap = cap

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def send_message_stream(self, prompt):
        global conversations
        conversations += 1
        assert (prompt, self.cap) == PROMPTS[os.getenv("TEXT_TASK", "long-context-1024-gen256")]
        if fault == f"loop-{conversations}":
            yield "handling" * 40
            return
        if fault in (f"late-loop-{conversations}", "uneven-loop"):
            yield LATE_LOOP
            return
        if fault == "separators":
            yield SEPARATORS
            return
        if fault == "off-task":
            yield OFF_TASK
            return
        yield ""  # a chunk without text is not the first text
        time.sleep(.05)
        yield REPLY[:20]
        yield REPLY[20:]

    def get_benchmark_info(self):
        speed, first = 3., Path(os.environ["HOME"], "measured-once")
        if fault == "uneven-loop" and conversations == 4 and not first.exists():  # the first capture's last run
            first.parent.mkdir(parents=True, exist_ok=True)
            first.touch()
            speed = 9.
        return SimpleNamespace(last_prefill_token_count=int(os.getenv("TEXT_COUNT", "1123")), last_decode_token_count=7,
                               last_prefill_tokens_per_second=11., last_decode_tokens_per_second=speed)

class Benchmark(Engine):
    def __init__(self, model, *, prefill_tokens, decode_tokens, enable_speculative_decoding, **kw):
        assert (prefill_tokens, decode_tokens) == (1024, 256) and not enable_speculative_decoding
        super().__init__(model, enable_benchmark=True, **kw)

    def __enter__(self):
        return self

    def run(self):
        assert self.ready and created == 1  # every pass on the one engine
        return SimpleNamespace(last_prefill_token_count=1023 if fault == "prompt" else 1024,
                               last_decode_token_count=255 if fault == "count" else 256,
                               last_prefill_tokens_per_second=13., last_decode_tokens_per_second=5.,
                               init_time_in_second=9., time_to_first_token_in_second=.25,
                               init_to_first_token_time_in_second=9. + time.perf_counter() - opened + 1024 / 13. + .04)
'''
# Replies long enough for parsers.text_integrity (10 distinct words, 32 letters).
REPLY = "A phone can work offline, keep private data local, and answer without a network."
SEPARATORS = "On-device AI\u2028also works offline\u2029and keeps private data on the phone."
OFF_TASK = "The recipe needs two eggs, some flour, warm milk and butter for the batter."
# Its first 200 characters look healthy, and no line of it comes twice.
LATE_LOOP = REPLY + " The phone can take a photo and send it to a friend." * 8
FAKE += f"REPLY = {REPLY!r}\nSEPARATORS = {SEPARATORS!r}\nOFF_TASK = {OFF_TASK!r}\nLATE_LOOP = {LATE_LOOP!r}\n"


class NpuTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        scripts = self.root / "scripts"
        (scripts / "lib").mkdir(parents=True)
        for name in ("bench_matrix_mac.sh", "lib/matrix_common.sh", "validate_cells.py", "bench_common.py", "cell_gate.py",
                     "asr_rtf_mac.py", "gen_task_prompts.py", "measured_files.py", "import_native_benchmark.py", "program_names.py",
                     "stored_reply.py", "run_flags.py", "engine_settings.py"):
            shutil.copy(ROOT / "scripts" / name, scripts / name)
        (self.root / "android/bench").mkdir(parents=True)
        shutil.copy(ROOT / "android/bench/parsers.py", self.root / "android/bench/parsers.py")
        # Only the test copy accepts the fixture's digest. Exercise the actual hash check.
        self.driver = scripts / "litertlm_npu_mac.py"
        self.digest = hashlib.sha256(b"fake").hexdigest()
        self.driver.write_text(Path(npu.__file__).read_text().replace(npu.SHA256, self.digest))
        (scripts / "litert_lm.py").write_text(FAKE)
        # The runner waits for a heavy program beside it, such as a model export. The test has a process list of its own, so that
        # what else runs on this computer does not hold it back.
        listing = self.root / "bin/ps"
        listing.parent.mkdir()
        listing.write_text('#!/bin/sh\ncase "$1" in -Awwo) echo "S init" ;; *) echo "0.0 1 0 init" ;; esac\n')
        listing.chmod(0o755)
        for package, version in npu.PACKAGES.items():
            dist = scripts / f"{package.replace('-', '_')}-{version}.dist-info"
            dist.mkdir()
            (dist / "METADATA").write_text(f"Name: {package}\nVersion: {version}\n")
        self.rows = [line.replace("cooldown=300", "cooldown=0") for line in CELLS.read_text().splitlines()
                     if line.startswith("mac ") and " backend=npu " in line]
        self.cells = self.root / "test.cells"
        self.cells.write_text("\n".join(self.rows) + "\n")
        self.out = self.root / "results/raw/test"
        self.env = dict(os.environ, HOME=str(self.root / "Users/alice"), PATH=f"{listing.parent}{os.pathsep}{os.environ['PATH']}",
                        HF_HUB_CACHE=str(self.root / "hub"), HF_HUB_OFFLINE="1",
                        LITERTLM_NPU_PYTHON=sys.executable, LITERTLM_NPU_CACHE_DIR=str(self.root / "compiled"),
                        USE_OS_COREAI="0", CAMPAIGN="test", GATE_COOLDOWN="0", ROUNDS="1", GATE_RETRY="1",
                        LITERTLM_NPU_PAUSE="0", FAULT="")
        with patch.dict(os.environ, self.env):
            self.model = npu.model_path()
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b"fake")

    def invoke(self, *cmd, rc=0, **env):
        proc = subprocess.run(cmd, cwd=self.root, env={**self.env, **env}, capture_output=True, text=True, timeout=900)
        self.assertEqual(proc.returncode, rc, proc.stdout + proc.stderr)
        return proc.stdout

    def matrix(self, *args, **env):
        return self.invoke("scripts/bench_matrix_mac.sh", "run", self.cells, *args, **env)

    def driver_run(self, rc, *args, task=npu.NATIVE, **env):
        self.invoke(sys.executable, self.driver, "--model-id", npu.MODEL, "--file", npu.FILE,
                    "--revision", npu.REVISION, "--backend", "npu", "--task", task,
                    "--runs", "2", "--context-tokens", "4096", "--output", self.out / f"{task}.jsonl",
                    *args, rc=rc, **env)

    def records(self):
        records = list(build_summary.iter_device_records([str(self.out)]))
        for _, rec in records:
            if VALIDATOR:
                VALIDATOR.validate(rec)
        return records

    def test_matrix_to_summary(self):
        self.assertEqual(validate_cells.validate_file(self.cells, catalog={}), ([], []))
        cells = render_dashboard.load_cells(self.cells)
        self.assertEqual([c["arm"] for c in cells], ["litert-lm-npu"] * 2)
        self.assertEqual(self.matrix("--dry-run").count("DRY-RUN litert-lm-npu"), 2)
        self.assertFalse(self.out.exists())
        log = self.matrix()
        self.assertFalse((self.out / "FAILURES.txt").exists(), log)
        records = self.records()
        self.assertEqual(len(records), 8, log)
        for task in (npu.TEXT, npu.NATIVE):
            runs = [r for _, r in records if r["task"] == task]
            self.assertEqual([r["metrics"]["coldRun"] for r in runs], [True, False, False, False])
            self.assertEqual(len({r["provenance"]["enginePid"] for r in runs}), 1)
            for k, r in enumerate(runs):
                c, m, p = r["conditions"], r["metrics"], r["provenance"]
                self.assertEqual((r["status"], r["runtime"], c["backend"]), ("ok", "litert-lm-npu", "npu"))
                self.assertEqual((r["model"]["hfRevision"], r["model"]["sha256"]), (npu.REVISION, self.digest))
                self.assertEqual(r["engineVersion"], "0.21.0")
                for fact in ("int4 in the large decoder matrices and the output head", "int8 in the per-layer projections",
                             "16-bit scales", "fp16", "embedding INT2", "per-layer embedding INT4"):
                    self.assertIn(fact, r["model"]["quantization"])
                for wrong in ("compiled", "unreadable"):
                    self.assertNotIn(wrong, r["model"]["quantization"])
                self.assertEqual(c["warm"], k > 0)
                self.assertEqual(c["cacheDir"], self.env["LITERTLM_NPU_CACHE_DIR"])
                self.assertTrue((self.root / p["rawLog"]).is_file())
                self.assertEqual(len(c["backendRegistered"]), 5)
                self.assertEqual(m["firstEver"], task == npu.TEXT and k == 0)
                self.assertEqual("engineCreateSeconds" in m, k == 0)
                self.assertEqual(c["engineReused"], k > 0)
                self.assertEqual(c["passState"], "after a full pass" if k else "after a start-up run")
                self.assertEqual("cacheHit" in c, k == 0)  # no load on a reused engine
                self.assertEqual(m["harnessStamp"], npu.STAMP + (npu.ONE_ENGINE if task == npu.NATIVE else ""))
                if task == npu.TEXT:
                    self.assertEqual(c["promptVersion"], npu.VERSIONS[task])
                    self.assertEqual(p["promptSha256"], hashlib.sha256(npu.PROMPTS[task][0].encode()).hexdigest())
                    if k == 0:
                        self.assertFalse(c["cachePopulatedBefore"])
                        self.assertFalse(c["cacheHit"])
                    self.assertEqual(m["promptTokenCount"], 1123)
                    self.assertEqual(m["generatedTokenCount"], 7)
                    self.assertEqual(r["outputSample"], REPLY)
                    self.assertEqual(c["textCheck"]["status"], "PASS")
                    self.assertEqual(m["decodeTokensPerSecond"], 3.)
                    self.assertEqual(c["firstTokenClock"], "call to first text")
                    self.assertGreaterEqual(m["conversationMS"], 10)
                    self.assertGreaterEqual(m["firstTokenLatencyMS"], m["conversationMS"] + 50)
                else:
                    self.assertIs(c.get("cachePopulatedBefore"), True if k == 0 else None)
                    self.assertEqual((m["promptTokenCount"], m["generatedTokenCount"]), (1024, 256))
                    self.assertEqual((m.get("engineInitSeconds"), m["firstTokenLatencyMS"]), (None if k else 9., 250.))
                    self.assertEqual((m["promptTokensPerSecond"], m["decodeTokensPerSecond"]), (13., 5.))
                    self.assertGreaterEqual(m["firstStepAtMostMS"], 40 - 1e-6)  # the stand-in's step, 40 ms, on every pass
                    self.assertLess(m["firstStepAtMostMS"], 1024 / 13 * 1000)   # and never the 79 s of its prompt
                    self.assertNotIn("outputSample", r)
                    self.assertNotIn("firstTokenClock", c)  # the engine's own arithmetic, not a clock
        path, n = build_summary.build_device([str(self.out.parent)], self.root / "summary")
        self.assertEqual(n, 8)
        with open(path) as f:
            for row in csv.DictReader(f):
                self.assertEqual((row["platform"], row["runtime"], row["context_tokens"], row["backend_registered"]),
                                 ("mac", "litert-lm-npu", "4096", "true"))
                self.assertEqual(row["model_file"], npu.FILE)
        self.assertEqual(len(sc.load_records(str(self.out))), 8)
        self.assertTrue(sc.registry_pin("mac", npu.RUNTIME, {}, {})[1].startswith("side build"))
        self.assertNotIn(npu.RUNTIME, sc.LITERT_RUNTIMES)
        self.assertEqual(sc.Check.cell_records(f"FAIL litert-lm {npu.MODEL} {npu.TEXT}", records), 0)
        self.assertEqual(sc.Check.cell_records(f"FAIL {npu.RUNTIME} {npu.MODEL} {npu.TEXT}", records), 4)

    def test_the_first_step_at_most(self):
        def info(span=3.42, opening=2.0, prompt=1024, speed=1024 / .3):
            return SimpleNamespace(init_time_in_second=opening, init_to_first_token_time_in_second=span,
                                   last_prefill_token_count=prompt, last_prefill_tokens_per_second=speed)
        # The engine opened from 100 to 102 on our clock; the pass was sent at 103 and its first token came at 103.42.
        self.assertAlmostEqual(npu.first_step_at_most(102., 103., info()), 120.)
        # A later pass on the same engine is not charged for the ones before it.
        self.assertAlmostEqual(npu.first_step_at_most(102., 110., info(span=10.42)), 120.)
        self.assertIsNone(npu.first_step_at_most(102., 103., info(span=0)))   # an engine without that counter
        self.assertIsNone(npu.first_step_at_most(102., 103., info(speed=0)))

    def test_incomplete_dispatch(self):
        for fault in ("gpu", "no-decode", "no-signature", "no-prefill", "wrong-prefill"):
            with self.subTest(fault=fault):
                self.driver_run(1, FAULT=fault)
                rec = self.records()[-1][1]
                self.assertEqual(rec["status"], "failed")
                self.assertIn("backend-not-registered", rec["conditions"]["protocolFlags"])
                self.assertEqual(build_summary.backend_registered_of(rec), "false")
                self.assertNotIn("decodeTokensPerSecond", rec["metrics"])

    def test_prefill_matches_detected_size(self):
        self.driver_run(0, FAULT="other-size")
        self.assertEqual([build_summary.backend_registered_of(r) for _, r in self.records()], ["true", "true"])

    def test_native_only_empty_cache_then_relaunch(self):
        Path(self.env["LITERTLM_NPU_CACHE_DIR"]).mkdir()
        self.driver_run(0)
        self.driver_run(0)
        self.driver_run(0, "--first-ever")
        runs = [r for _, r in self.records()]
        self.assertEqual([r["metrics"]["firstEver"] for r in runs], [True, False, False, False, True, False])
        self.assertEqual([r["conditions"].get("cacheHit") for r in runs], [False, None, True, None, True, None])
        self.assertEqual(self.pool()["cold_n"], 1)

    def pool(self):
        path, _ = build_summary.build_device([str(self.out.parent)], self.root / "summary")
        with open(path) as f:
            return render_leaderboard.arm_row(list(csv.DictReader(f)))

    def test_default_cache_path(self):
        self.env.pop("LITERTLM_NPU_CACHE_DIR")
        self.driver_run(0)
        rec = self.records()[0][1]
        self.assertEqual(rec["conditions"]["cacheDir"], f"~/.cache/edge-llm-bench/litert-lm-npu/{npu.REVISION}")
        self.assertTrue((Path(self.env["HOME"]) / ".cache/edge-llm-bench/litert-lm-npu" /
                         npu.REVISION / "litert_coreai_cache_0f/main.aimodel/model.mil").exists())
        check = sc.Check(str(self.out), {"repos": {}, "user": "alice"})
        check.kind = "job payload"
        check.check_files([(p.name, str(p), "untracked") for p in self.out.rglob("*") if p.is_file()])
        self.assertEqual(check.findings, [])

    def test_wrong_native_counts(self):
        for fault in ("prompt", "count"):
            with self.subTest(fault=fault):
                self.driver_run(1, FAULT=fault)
                rec = self.records()[-1][1]
                self.assertIn("unexpected token counts", rec["failureDetail"])
                self.assertNotIn("promptTokensPerSecond", rec["metrics"])

    def test_text_prompt_minimum(self):
        self.driver_run(1, task=npu.TEXT, TEXT_COUNT="999")
        self.driver_run(0, task=npu.TEXT, TEXT_COUNT="1000")
        runs = [r for _, r in self.records()]
        self.assertEqual([r["status"] for r in runs], ["failed", "ok", "ok"])
        self.assertIn("unexpected token counts", runs[0]["failureDetail"])
        self.assertNotIn("decodeTokensPerSecond", runs[0]["metrics"])

    def test_part_c_runs_only_the_two_benchmark_tasks(self):
        self.assertEqual([row.split()[3] for row in self.rows], [npu.TEXT, npu.NATIVE])
        stock = [row.split() for row in CELLS.read_text().splitlines() if row.startswith("mac core-ai ")]
        self.assertEqual(len(stock), 10)
        self.assertEqual({row[2] for row in stock}, {
            f"core-ai/{name}-stock-ctx2048" for name in
            ("qwen3-0.6b", "qwen3-1.7b", "qwen3-4b", "gemma4-e2b", "gemma4-e4b")})
        for model in {row[2] for row in stock}:
            self.assertEqual([row[3] for row in stock if row[2] == model], [npu.TEXT, npu.NATIVE])

    def test_short_chat_by_hand(self):
        self.cells.write_text(self.rows[0].replace(npu.TEXT, npu.SHORT))
        self.assertEqual(validate_cells.validate_file(self.cells, catalog={}), ([], []))
        self.driver_run(1, task=npu.SHORT, TEXT_TASK=npu.SHORT, TEXT_COUNT="9")
        self.driver_run(0, task=npu.SHORT, TEXT_TASK=npu.SHORT, TEXT_COUNT="19")
        runs = [r for _, r in self.records()]
        self.assertEqual([r["status"] for r in runs], ["failed", "ok", "ok"])
        for k, r in enumerate(runs[1:]):
            c, m = r["conditions"], r["metrics"]
            self.assertEqual((r["task"], m["promptTokenCount"], c["maxOutputTokens"]), ("short-chat", 19, 128))
            self.assertEqual((c["engineReused"], "engineCreateSeconds" in m), (k > 0, k == 0))
            self.assertEqual(c["engineSettings"]["max_output_tokens"], 128)
            self.assertEqual(c["engineSettings"]["max_num_tokens"], npu.CONTEXT)
            self.assertNotIn("promptVersion", c)  # its text never changed
            self.assertEqual(r["provenance"]["promptSha256"], hashlib.sha256(npu.PROMPTS["short-chat"][0].encode()).hexdigest())

    def test_a_short_chat_is_counted_with_a_short_prompt_only(self):
        for count, rc in (("10", 0), ("100", 0), ("101", 1), ("1123", 1)):
            self.driver_run(rc, task=npu.SHORT, TEXT_TASK=npu.SHORT, TEXT_COUNT=count)
        self.driver_run(1, task=npu.SHORT, TEXT_COUNT="19")      # the engine is handed the other text

    def test_repetition_is_flagged_without_retry(self):
        self.cells.write_text(self.rows[0] + "\n")
        log = self.matrix(FAULT="loop-4")
        self.assertIn("DEGENERATE 1", (self.out / "FLAGGED.txt").read_text(), log)
        self.assertFalse(list(self.out.glob("*.attempt1")))
        runs = [r for _, r in self.records()]
        self.assertEqual([r["status"] for r in runs], ["ok", "ok", "ok", "failed"])
        self.assertIn("text-repetition-loop", build_summary.text_check_of(runs[-1]))
        self.assertEqual(runs[-1]["metrics"]["decodeTokensPerSecond"], 3.)
        self.assertEqual(runs[-1]["metrics"]["promptTokensPerSecond"], 11.)
        pool = self.pool()
        self.assertEqual((pool["warm_n"], pool["text_fail_n"]), (2, 1))

    def test_off_task_sibling_fails_its_own_check(self):
        self.driver_run(1, task=npu.TEXT, FAULT="off-task")
        runs = [r for _, r in self.records()]
        self.assertEqual([r["status"] for r in runs], ["failed", "failed"])
        self.assertIn("text-off-task-screen", build_summary.text_check_of(runs[0]))
        self.assertEqual(runs[0]["metrics"]["decodeTokensPerSecond"], 3.)

    def test_cpu_fallback_line_fails_the_run(self):
        self.driver_run(1, FAULT="fallback")
        rec = self.records()[0][1]
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(build_summary.backend_registered_of(rec), "false")
        self.assertTrue(npu.backend_registered([npu.DISPATCH], [
            'x] Detected NPU prefill size: 128 (signature "prefill_128").',
            npu.DELEGATE + "decode", npu.DELEGATE + "prefill_128",
            "W] Falling back to CPU sampling. To use GPU sampling, ..."]))

    def test_stray_cache_entry_is_no_hit(self):
        cache = Path(self.env["LITERTLM_NPU_CACHE_DIR"])
        (cache / "litert_coreai_cache_ab" / "main.aimodel").mkdir(parents=True)
        (cache / "notes.txt").write_text("x")
        self.driver_run(0)
        rec = self.records()[0][1]
        self.assertFalse(rec["conditions"]["cacheHit"])
        self.assertTrue(rec["metrics"]["firstEver"])

    def test_a_loop_after_the_first_200_characters(self):
        self.driver_run(1, task=npu.TEXT, FAULT="late-loop-2")
        runs = [r for _, r in self.records()]
        self.assertEqual([(r["status"], r["conditions"]["textCheck"]["flags"]) for r in runs],
                         [("ok", []), ("failed", ["text-repetition-loop"])])
        self.assertEqual(len(runs[1]["outputSample"]), 200)

    def test_a_loop_in_an_uneven_capture(self):
        """The capture is measured again for its speeds, and the loop of the one that stands is said."""
        self.cells.write_text(self.rows[0] + "\n")
        log = self.matrix(FAULT="uneven-loop")
        self.assertEqual(len(list(self.out.glob("*.attempt1"))), 1, log)
        flagged = [line for line in (self.out / "FLAGGED.txt").read_text().splitlines() if line]
        self.assertEqual([re.search("verdict='([^']*)'", line)[1] for line in flagged], ["DEGENERATE 4"], log)

    def test_early_repetition_finishes_capture(self):
        self.driver_run(1, task=npu.TEXT, FAULT="loop-1")
        self.assertEqual([r["status"] for _, r in self.records()], ["failed", "ok"])

    def test_unicode_line_separators_round_trip(self):
        self.driver_run(0, task=npu.TEXT, FAULT="separators")
        raw = next(self.out.glob("*.jsonl")).read_text(encoding="ascii")
        self.assertEqual(len(raw.splitlines()), 2)
        for records in (self.records(), sc.load_records(str(self.out))):
            self.assertEqual([r["outputSample"] for _, r in records], [SEPARATORS] * 2)

    def test_crlf_backend_last(self):
        rows = [row.replace(" backend=npu", "") + " backend=npu\r\n" for row in self.rows]
        self.cells.write_bytes("".join(rows).encode())
        self.assertEqual(self.matrix("--dry-run").count("DRY-RUN litert-lm-npu"), 2)

    def test_capture_exit_75(self):
        # Leave a record the real gate can judge, even when the ORT launcher fails.
        ort = (ROOT / "matrices/dashboard-ortgenai-v1.cells").read_text().splitlines()
        row = next(line for line in ort if line.startswith("mac onnxruntime-genai "))
        self.cells.write_text(row + " runs=1 cooldown=0\n" + self.rows[1] + "\n")
        launcher = self.root / "launcher"
        launcher.write_text("""#!/usr/bin/env python3
import json, sys
if "--check" in sys.argv:
    sys.exit(0)
if sys.argv[1].endswith("ortgenai_mac.py"):
    with open(sys.argv[sys.argv.index("--output") + 1], "w") as f:
        print(json.dumps({"metrics": {"decodeTokensPerSecond": 5}, "outputSample": "handling"*25}), file=f)
sys.exit(75)
""")
        launcher.chmod(0o755)
        self.matrix(ORTGENAI_PYTHON=str(launcher), LITERTLM_NPU_PYTHON=str(launcher))
        failures = (self.out / "FAILURES.txt").read_text()
        skipped = (self.out / "SKIPPED.txt").read_text()
        self.assertIn("FAIL onnxruntime-genai", failures)
        self.assertNotIn(npu.RUNTIME, failures)
        self.assertIn("SKIPPED litert-lm-npu", skipped)
        self.assertNotIn("onnxruntime-genai", skipped)
        self.assertIn("GATE_FAIL onnxruntime-genai", (self.out / "FLAGGED.txt").read_text())

    def test_header_documents_python_arm(self):
        header = CELLS.read_text().split("# ---- session anchors")[0]
        for phrase in ("Gemma 4 E2B", "Neural Engine", "LiteRT-LM NPU", "scripts/litertlm_npu_mac.py",
                       "both instruments", npu.TEXT, npu.NATIVE, "schema-v1 records"):
            self.assertIn(phrase, header)

    def test_staging_and_pin(self):
        self.model.write_bytes(b"wrong")
        self.driver_run(2)
        self.model.unlink()
        self.driver_run(75)
        self.assertIn("model-file-not-staged", self.matrix())
        self.assertIn("venv-missing", self.matrix(LITERTLM_NPU_PYTHON=str(self.root / "missing")))
        self.assertEqual(len((self.out / "SKIPPED.txt").read_text().splitlines()), 4)
        self.assertFalse((self.out / "FAILURES.txt").exists())
        self.assertFalse(self.records())

    def test_schedule_still_checks_device_keys(self):
        self.cells.write_text("android litert-lm org/m short-chat backend=cpu exclude-on=unknown:reason")
        self.assertTrue(validate_cells.validate_file(self.cells)[0])
        schedule = self.root / "schedule.json"
        schedule.write_text(json.dumps({"devices": {"unknown": {"platform": "android"}}}))
        self.assertEqual(validate_cells.validate_file(self.cells, schedule_path=schedule), ([], []))

    def test_reject_other_cells(self):
        for old, new in (("4096", "2048"), (npu.FILE, "gpu.litertlm"), (npu.REVISION, "0" * 40),
                         (npu.TEXT, "long-context-2048-gen256"), ("mac ", "ios "), ("backend=npu", "backend=gpu")):
            self.cells.write_text(self.rows[0].replace(old, new))
            self.assertTrue(validate_cells.validate_file(self.cells)[0], new)


if __name__ == "__main__":
    unittest.main()

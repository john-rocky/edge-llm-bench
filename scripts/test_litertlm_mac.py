#!/usr/bin/env python3
"""Mac LiteRT-LM Python rows with local stand-ins for the package and process readings."""
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import unittest

import litertlm_mac as driver
from model_bits_selftest import flat
from test_mlxlm_mac import RUSAGE_STUB, stage_repo
import validate_cells as cells

MODEL, FILE, REV = "tester/small", "model.litertlm", "a" * 40
ROW = f"mac litert-lm-python {MODEL} short-chat file={FILE} revision={REV} runs=3"
STUB = '''
from enum import Enum
import json
import os
import time
from types import SimpleNamespace

def log(*args):
    with open(os.environ["CALLS"], "a") as f:
        print(json.dumps(args), file=f)

log("import")
Backend = SimpleNamespace(GPU=lambda: "gpu")
SpeculativeDecodingMode = Enum("Mode", "OFF ON ADAPTIVE")
def SpeculativeDecodingConfig(*, mode):
    return mode.name

def SamplerConfig(*, top_k, top_p, temperature, seed):
    assert (top_k, top_p, temperature, seed) == (1, 1, 1, 0)
    return "greedy"

class Engine:
    def __init__(self, path, **options):
        log("load", path, options)
        self.opts, self.n = options, 0
    def __enter__(self):
        return self
    def __exit__(self, *args):
        log("close")
    def create_conversation(self, **options):
        log("chat", options)
        self.n += 1
        return Chat(self.n, self.opts.get("speculative_decoding_config"))

class Message(dict):
    pass

class Chat(Engine):
    def __init__(self, n, mode):
        self.n, self.mode = n, mode
    def __exit__(self, *args):
        log("end")
    def send_message_stream(self, prompt):
        log("prompt", prompt)
        yield {}
        time.sleep(.015)
        yield {"content": [{"text": "On-device AI can work offline "}]}
        yield {"content": [{"text": "by keeping all the data on your phone."}]}
        end = Message()
        end.finish_reason = os.environ.get("FINISH", "stop") or None
        if self.mode in ("ON", "ADAPTIVE"):
            end.executor_stats = SimpleNamespace(metrics=dict(mtp_rounds=2, mtp_num_draft_tokens=5,
                                                              mtp_num_accepted_tokens=3, mtp_emitted_tokens=5))
        if "STATS" in os.environ:
            end.executor_stats = SimpleNamespace(metrics=json.loads(os.environ["STATS"]))
        yield end
    def get_benchmark_info(self):
        return info(self.n, 20 + self.n, 80 + self.n)

def info(n, p, d):
    if str(n) == os.environ.get("INVALID"):
        os.write(2, b"Invalid decode and sample result")
    return SimpleNamespace(last_prefill_token_count=p, last_decode_token_count=d,
        last_prefill_tokens_per_second=400+n, last_decode_tokens_per_second=30+n,
        prefill_token_count=999, decode_token_count=999, decode_tokens_per_second=999,
        time_to_first_token_in_second=.42, init_time_in_second=.8)

class Benchmark(Engine):
    if not os.environ.get("NO_PRELOAD"):
        def _get_or_create_engine(self):
            log("preload")
    def run(self):
        log("run")
        self.n += 1
        count = self.opts["decode_tokens"] - int(os.environ.get("SHORT_NATIVE", 0))
        return info(self.n, self.opts["prefill_tokens"], count)
'''


def header(kind="TF_LITE_ARTISAN_TEXT_DECODER", constraint=None):
    items = {"model_type": kind}
    if constraint is not None:
        items["backend_constraint"] = constraint
    sections = [{0: [{0: k, 2: {0: v}} for k, v in items.items()]},
                {0: [{0: "model_type", 2: {0: "tf_lite_mtp_drafter"}}]}]
    vt, table = flat({1: {0: sections}})
    return b"LITERTLM" + bytes(16) + struct.pack("<QI", 36 + len(vt + table), 4 + len(vt)) + vt + table


class Rows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = cls.root = Path(tmp.name)
        repo = cls.repo = stage_repo(root, {}, {"engine_version": "test"})
        (repo / "scripts/mac_rusage.py").write_text(RUSAGE_STUB)
        (repo / "models").mkdir()
        (repo / "models/drafters.json").write_text(json.dumps({"litert-lm": {MODEL: {FILE: {"where": "inside"}}}}))
        site = root / "env/site"
        lib = cls.lib = site / driver.LIBRARY
        lib.parent.mkdir(parents=True)
        lib.write_bytes(b"library")
        (lib.parent / "__init__.py").write_text(STUB)
        meta = site / "litert_lm_api-0.21.0.dist-info"
        meta.mkdir()
        (meta / "METADATA").write_text("Metadata-Version: 2.1\nName: litert-lm-api\nVersion: 0.21.0\n")
        py = cls.python = root / "env/bin/python"
        py.parent.mkdir()
        py.write_text(f'#!/bin/sh\nPYTHONPATH="{site}" exec "{sys.executable}" -B "$@"\n')
        py.chmod(0o755)
        lock = repo / "environment.lock.json"
        data = json.loads(lock.read_text())
        entry = data["arms"][driver.RUNTIME]["mac"]
        entry.update(venv=str(root / "env"), python=platform.python_version())
        entry["engine_libraries"][driver.LIBRARY] = dict(sha256=hashlib.sha256(b"library").hexdigest(), bytes=7)
        lock.write_text(json.dumps(data))
        cls.model = root / "hub/models--tester--small/snapshots" / REV / FILE
        cls.model.parent.mkdir(parents=True)
        ps = py.parent / "ps"
        ps.write_text('#!/bin/sh\necho "S init"\n')
        ps.chmod(0o755)
        cls.env = dict(os.environ, PATH=f"{ps.parent}:{os.environ['PATH']}", HOME=str(root), HF_HUB_CACHE=str(root / "hub"),
                       GUARD_WAIT="0", BASE_COOLDOWN="0", GATE_RETRY="0", LITERTLM_PYTHON="", ROUNDS="1")
        cls.env.pop("BENCH_WEEK_MAC_DRAFTER_TABLE", None)

    def setUp(self):
        self.model.write_bytes(header())
        self.calls = self.root / (self._testMethodName + ".calls")
        self.out = self.calls.with_suffix(".jsonl")
        self.env["CALLS"] = str(self.calls)

    def instrument(self, *options, code=0):
        proc = subprocess.run([str(self.python), str(self.repo / "scripts/litertlm_mac.py"), "--model-id", MODEL,
                               "--file", FILE, "--revision", REV, "--runs", "2", "--task", "short-chat",
                               "--output", str(self.out), *options], env=self.env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)

    def read(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_matrix(self):
        import build_summary
        import mac_week_import
        folder = self.root / "raw/2026-12-29-trial-mac"
        path = self.root / "list.cells"
        row = ROW + " context-tokens=4096"
        path.write_text(row + "\n")
        self.model.write_bytes(header(constraint="cpu, GPU:metal"))
        cmd = ["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(path)]
        for extra in (["--dry-run"], [], []):  # preflight, one launch, resume
            proc = subprocess.run(cmd + extra, env=dict(self.env, BENCH_OUT_DIR=str(folder)), text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertNotIn("SKIPPED", proc.stdout)
            if extra:
                self.assertFalse(self.calls.exists())
        capture = folder / cells.mac_capture_name(*cells.parse_line(row)[1:])
        first, second, last = self.read(capture)
        calls = self.read(self.calls)
        self.assertEqual([c[0] for c in calls], ["import", "load"] + ["chat", "prompt", "end"] * 3 + ["close"])
        self.assertEqual(calls[1][2], dict(backend="gpu", cache_dir=":nocache", enable_benchmark=True, max_num_tokens=4096,
                                          use_ringbuffers_local_attention=True))
        self.assertEqual(calls[2][1], dict(sampler_config="greedy", max_output_tokens=128,
                                          filter_channel_content_from_kv_cache=False))
        self.assertEqual(calls[3][1], driver.mac.task_text("short-chat"))
        self.assertTrue(mac_week_import.of_its_capture(first, capture.name))
        self.assertTrue(mac_week_import.of_its_programs(first, {"engines": {"litert-lm": ["v0.20.0"]}}))
        for i, rec in enumerate((first, second, last), 1):
            self.assertEqual((rec["runtime"], rec["engineVersion"], rec["status"]), (driver.RUNTIME, "v0.21.0", "ok"))
            self.assertEqual((rec["model"]["file"], rec["model"]["hfRevision"]), (FILE, REV))
            m, c = rec["metrics"], rec["conditions"]
            self.assertEqual((m["coldRun"], c["warm"], c["run"]), (i == 1, i > 1, i))
            self.assertEqual((c["contextTokens"], c["thinking"]), (4096, "template-default"))
            self.assertIs(c["engineSettings"]["filter_channel_content_from_kv_cache"], False)
            self.assertTrue(c["useRingbuffersLocalAttention"])
            self.assertEqual((m["generatedTokenCount"], m["promptTokenCount"], m["stopReason"]), (80 + i, 20 + i, "stop"))
            self.assertEqual((m["promptTokensPerSecond"], m["decodeTokensPerSecond"]), (400 + i, 30 + i))
            self.assertGreater(m["memoryPeakDuringDecodeMB"], 1000)
            self.assertGreaterEqual(m["firstTokenLatencyMS"], 10)
            self.assertNotEqual(m["firstTokenLatencyMS"], 420)
            self.assertEqual(m["streamedChunkCount"], 2)
            rec["device"]["modelIdentifier"] = "Mac16,9"
        capture.write_text("".join(json.dumps(r) + "\n" for r in (first, second, last)))
        summary, _ = build_summary.build_device([str(folder.parent)], str(self.root / "summary"))
        with open(summary, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([r["runtime"] for r in rows], [driver.RUNTIME] * 3)

    def test_other_decoders_and_pairs(self):
        for half, data in (("on", header(constraint="CPU, npu")), ("off", header("tf_lite_prefill_decode", "GPU")),
                           ("adaptive", header())):
            self.model.write_bytes(data)
            self.instrument("--drafter", half, "--task", "short-chat-code-gen256")
            load, chat = [c for c in self.read(self.calls) if c[0] in ("load", "chat")][-3:-1]
            self.assertEqual(load[2]["speculative_decoding_config"], half.upper())
            self.assertEqual("use_ringbuffers_local_attention" in load[2], half == "adaptive")
            self.assertEqual(chat[1]["extra_context"], {"enable_thinking": False})
            rec = self.read(self.out)[-1]
            self.assertEqual(rec["runtime"], f"{driver.RUNTIME}-drafter-{half}")
            self.assertEqual(rec["conditions"]["speculativeDecoding"], half != "off")
            if half == "off":
                self.assertNotIn("drafter", rec["conditions"])
            else:
                self.assertEqual(rec["conditions"]["drafter"]["acceptedPct"], 60)

    def test_helper_counters(self):
        for half, guesses, flag in ((None, 5, "drafter-ran-unasked"), ("off", 5, "drafter-ran-unasked"),
                                   ("on", None, "drafter-did-not-run"), ("adaptive", 0, None), ("on", 5, None)):
            with self.subTest(half=half, guesses=guesses):
                stats = {} if guesses is None else dict(mtp_num_draft_tokens=guesses, mtp_rounds=2)
                self.env = dict(self.env, STATS=json.dumps(stats))
                self.instrument(*(["--drafter", half] if half else []), code=int(bool(flag)))
                c = self.read(self.out)[-1]["conditions"]
                if flag:
                    self.assertIn(flag, c["protocolFlags"])
                if guesses:
                    self.assertEqual(c["drafter"], {"where": "inside", "guessedTokens": guesses})

    def test_stream_end(self):
        for reason, stop, flag in (("", "error", "stop-error"), ("max_tokens", "max_length", "context-budget-exceeded")):
            with self.subTest(reason=reason):
                self.env = dict(self.env, FINISH=reason)
                self.instrument(code=1)
                rec = self.read(self.out)[-1]
                self.assertEqual(rec["metrics"]["stopReason"], stop)
                self.assertIn(flag, rec["conditions"]["protocolFlags"])

    def test_invalid_decode(self):
        for task in ("short-chat", "native-benchmark-512x128"):
            with self.subTest(task=task):
                self.env = dict(self.env, INVALID="1")
                self.out = self.root / (task + ".jsonl")
                self.instrument("--task", task, code=1)
                first, second = self.read(self.out)
                self.assertIn("invalid-decode", first["conditions"]["protocolFlags"])
                self.assertEqual(second["status"], "ok")
                self.assertIn("Invalid decode", self.out.with_suffix(".1.native.log").read_text())

    def test_native(self):
        self.instrument("--task", "native-benchmark-1024x256")
        self.assertEqual(self.read(self.calls)[1][2], dict(backend="gpu", cache_dir=":nocache", max_num_tokens=2048,
                                                          prefill_tokens=1024, decode_tokens=256, use_ringbuffers_local_attention=True))
        first, second = self.read(self.out)
        self.assertEqual([r["status"] for r in (first, second)], ["ok", "ok"])
        self.assertEqual([c[0] for c in self.read(self.calls)][2:5], ["preload", "run", "run"])
        self.assertNotIn("decodedText", second)
        self.assertEqual(second["metrics"]["decodeTokensPerSecond"], 32)
        self.assertEqual(second["metrics"]["firstTokenLatencyMS"], 420)

    def test_no_preload(self):
        self.env = dict(self.env, NO_PRELOAD="1")
        self.instrument("--task", "native-benchmark-512x128")
        first, second = self.read(self.out)
        self.assertIn("includes model loading", first["conditions"]["memoryBasis"])
        self.assertNotIn("includes model loading", second["conditions"]["memoryBasis"])

    def test_fixed_count_mismatch(self):
        self.env["SHORT_NATIVE"] = "1"
        try:
            self.instrument("--task", "native-benchmark-512x128", code=1)
        finally:
            del self.env["SHORT_NATIVE"]
        for rec in self.read(self.out):
            self.assertEqual(rec["status"], "failed")
            self.assertIn("decode-token-count-mismatch", rec["conditions"]["protocolFlags"])

    def test_context_and_header(self):
        self.assertEqual(driver.task_inputs("short-chat", None)[2:], (128, 2048))
        for task in ("long-context-1024-gen256", *driver.TEXT_KINDS):
            text, _, cap, context = driver.task_inputs(task, None)
            self.assertEqual((cap, context), (256, len(text) // 3 + 16 + 256 + 512))
        self.assertEqual([driver.task_inputs(f"native-benchmark-{size}x256", None)[-1] for size in (128, 1024, 8192)], [2048, 2048, 8448])
        artisan = {"model_type": driver.model_bits.ARTISAN_SECTION}
        self.assertTrue(driver.gpu_artisan([{"items": dict(artisan, backend_constraint="")}]))
        self.assertFalse(driver.gpu_artisan([{"items": dict(artisan, backend_constraint="cpu")}, {"items": artisan}]))

    def test_not_staged(self):
        lock = self.root / "wrong.json"
        for key, value in (("python", "3.0.0"), ("packages", {driver.PACKAGE: "0.20.0"})):
            data = json.loads((self.repo / "environment.lock.json").read_text())
            data["arms"][driver.RUNTIME]["mac"][key] = value
            lock.write_text(json.dumps(data))
            self.instrument("--lock", str(lock), code=75)
        self.lib.write_bytes(b"changed")
        try:
            self.instrument(code=75)
        finally:
            self.lib.write_bytes(b"library")
        self.instrument("--revision", "b" * 40, code=75)
        self.model.unlink()
        self.instrument(code=75)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.out.exists())

    def test_prefetch(self):
        import prefetch_models
        path = self.root / "python.cells"
        path.write_text(ROW)
        row, = prefetch_models.resolve_rows(path, "mac", {})
        self.assertEqual(row.target, prefetch_models.Target(MODEL, (FILE,), FILE, REV))

    def test_validation(self):
        path = self.root / "test.cells"
        for bad in (" backend=cpu", " context-tokens=0", " drafter-file=other", " beside=v1"):
            path.write_text(ROW + bad)
            self.assertTrue(cells.validate_file(path)[0], bad)
        path.write_text(ROW + "\n" + ROW.replace(REV, "b" * 40))
        self.assertFalse(cells.validate_file(path, catalog={})[0])
        path.write_text("\n".join(ROW + " drafter=" + mode for mode in ("off", "adaptive")))
        self.assertFalse(cells.validate_file(path, drafter_table={"litert-lm": {MODEL: {FILE: {"where": "inside"}}}})[0])

    def test_tables(self):
        import render_leaderboard as board
        import where_row
        name = "LiteRT-LM (Python)"
        row = where_row.Row("mac", "Mac16,9", driver.RUNTIME, MODEL, FILE, "short-chat", "2048", "Mac")
        self.assertEqual((row.runtime, row.processor), (name, "GPU"))
        self.assertEqual(board.runtime_name(driver.RUNTIME), name)
        a = dict(lab_phone="", model_file=FILE, model_id=MODEL, quant="int4", records=[])
        line = board._one_form("mac", "short-chat", {arm: (arm, a) for arm in ("litert-lm", driver.RUNTIME)})
        self.assertEqual(board.form_name("litert-lm", dict(engine="v0.21.0", artifact="")), "")
        self.assertIn("its Python package", line[driver.RUNTIME][1]["other_file"])
        self.assertIn("its Swift package", line[driver.RUNTIME][1]["other_file"])
        self.assertTrue(line[driver.RUNTIME][1]["replaced"])
        self.assertNotIn("other_file", line["litert-lm"][1])


if __name__ == "__main__":
    unittest.main()

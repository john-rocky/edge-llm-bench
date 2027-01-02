"""A local llama-server and tiny files exercise the Mac list without a Mac or the Hub."""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

import build_summary
import drafters
import llama_server_mac as runner
import run_flags

ROOT = Path(__file__).resolve().parents[1]
PAIR = ROOT / "matrices/mac-llama-helper.cells"
MODEL = PAIR.read_text().split()[2]
REPO, NAME = MODEL.rsplit("/", 1)
HELPER = "mtp-" + NAME + ".gguf"
TASK = "short-chat-code-gen256"

SERVER = r'''#!/usr/bin/env python3
import json, os, signal, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

args = sys.argv[1:]
mode = os.getenv("MODE")
if args == ["--version"]:
    if os.getenv("VERSION_LOG"):
        with open(os.environ["VERSION_LOG"], "a") as log:
            print("version", file=log)
    print("build 133680, commit 123" if mode == "wrong" else "build 13368, commit 7b923e60a", file=sys.stderr)
    sys.exit()
folder = Path(os.environ["HOME"])
def save(value):
    with (folder / "calls").open("a") as log:
        print(json.dumps(value), file=log)
save(args)
if os.getenv("SLOW_EXIT"):
    def slow_stop(*_):
        (folder / "stopping").touch()
        time.sleep(60)
    signal.signal(signal.SIGTERM, slow_stop)
(folder / "pid").write_text(str(os.getpid()))
print("loading model", args[1], file=sys.stderr, flush=True)
if mode == "refuse":
    sys.exit("common_speculative_init_result: failed to create MTP context")
class Handler(BaseHTTPRequestHandler):
    def send(self, data):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data.encode())))
        self.end_headers()
        self.wfile.write(data.encode())
    def do_GET(self):
        self.send(json.dumps({"/health": {"status": "ok"}, "/props": {"default_generation_settings": {"n_ctx": 2048}}}[self.path]))
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        save(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        n = self.server.turn
        self.server.turn += 1
        if mode == "die" and n:
            os._exit(7)
        if mode == "wait" or (mode == "wait-later" and n):
            (folder / "waiting").touch()
            time.sleep(60)
        timings = dict(cache_n=0, prompt_n=27, prompt_ms=624.839, prompt_per_second=43.21113118739387,
                       predicted_n=64, predicted_ms=7877.786, predicted_per_second=7.997170778693405)
        if args[args.index("--spec-type") + 1] != "none":
            if mode != "ignored":
                timings.update(draft_n=55, draft_n_accepted=44)
            print(f"slot print_timing: id  0 | task {n} | draft acceptance = 0.80000 (   44 accepted /    55 generated), mean len =  {3.32+n}", file=sys.stderr, flush=True)
        word = {"choices": [{"delta": {"content": "A Library class has a list of books and a method to add a book to that list."}}]}
        last = {"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": timings}
        self.send("".join("data: " + json.dumps(event) + "\n\n" for event in (word, last)) + "data: [DONE]\n\n")
if os.getenv("TEST_HTTP_PIPES"):
    server = SimpleNamespace(turn=0)
    Handler.setup = lambda self: vars(self).update(rfile=sys.stdin.buffer, wfile=sys.stdout.buffer)
    Handler.finish = lambda self: self.wfile.flush()
    while True:
        Handler(None, ("127.0.0.1", 0), server)
server = HTTPServer((args[args.index("--host")+1], int(args[args.index("--port")+1])), Handler)
server.turn = 0
server.serve_forever()
'''


def digest(data):
    return hashlib.sha256(data).hexdigest()


# Some offline test hosts deny even a local bind. Keep the same HTTP client,
# handler and separate process, with anonymous pipes in place of TCP there.
PIPES = r'''
import http.client, os, socket, subprocess, sys
if sys.argv[0].endswith("/llama_server_mac.py"):
    class Pipe:
        def sendall(self, data):
            child.stdin.write(data)
            child.stdin.flush()
        def makefile(self, mode):
            return os.fdopen(os.dup(child.stdout.fileno()), mode)
        def close(self):
            pass

    class Launch(subprocess.Popen):
        def __init__(self, cmd, *args, **kw):
            global child
            if isinstance(cmd, list) and cmd[0] == os.environ["LLAMA_SERVER"] and "-m" in cmd:
                kw.update(stdin=subprocess.PIPE, stderr=kw["stdout"], stdout=subprocess.PIPE)
                child = self
            super().__init__(cmd, *args, **kw)

    class Port:
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            pass
        def bind(self, where):
            assert where == ("127.0.0.1", 0)
        def getsockname(self):
            return ("127.0.0.1", 8123)

    subprocess.Popen = Launch
    socket.socket = Port
    http.client.HTTPConnection.connect = lambda self: setattr(self, "sock", Pipe())
'''


class ServerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.binary = self.home / "llama-server"
        self.binary.write_text(SERVER)
        self.binary.chmod(0o755)
        ps = self.home / "ps"
        ps.write_text('#!/bin/sh\necho "S init"\n')
        ps.chmod(0o755)
        self.out = self.home / "results"
        table = self.home / "drafters.json"
        file = drafters.mac_gguf(MODEL)
        draft = drafters.gguf_helper(REPO, HELPER)
        for spec, revision in ((file, "a" * 40), (draft, "b" * 40)):
            folder = self.home / "hub" / ("models--" + REPO.replace("/", "--")) / "snapshots" / revision
            folder.mkdir(parents=True)
            data = spec["file"].encode()
            (folder / spec["file"]).write_bytes(data)
            spec.update(revision=revision, bytes=len(data), sha256=digest(data))
        table.write_text(json.dumps({"llama.cpp": {REPO: {HELPER: draft}}}))
        table.with_name("tracked-models.json").write_text(json.dumps({"models": [{"thinking": None, "files": [file]}]}))
        bits = {file["sha256"]: {"groups": {"weights": {"forms": {"Q4_0": 1.0}}}}}
        table.with_name("file-bits.json").write_text(json.dumps(bits))
        self.env = dict(os.environ, HOME=str(self.home), VERSION_LOG=str(self.home / "versions"), LLAMA_SERVER=str(self.binary), BENCH_OUT_DIR=str(self.out),
                        PATH=f"{self.home}:{os.environ['PATH']}", HF_HUB_CACHE=str(self.home / "hub"), GUARD_WAIT="0",
                        BASE_COOLDOWN="0", GATE_RETRY="0", BENCH_WEEK_MAC_DRAFTER_TABLE=str(table))
        try:
            with socket.socket() as port:
                port.bind(("127.0.0.1", 0))
        except PermissionError:
            (self.home / "sitecustomize.py").write_text(PIPES)
            self.env.update(TEST_HTTP_PIPES="1", PYTHONPATH=str(self.home))
        self.capture = self.out / "trial.jsonl"
        self.cmd = [sys.executable, runner.__file__, "--model-id", MODEL, "--task", TASK, "--context-tokens", "2048",
                    "--drafter", "on", "--drafter-file", HELPER, "--runs", "2", "--output", str(self.capture)]

    def trial(self, mode, code):
        result = subprocess.run(self.cmd, env=dict(self.env, MODE=mode), text=True, capture_output=True, timeout=40)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if (self.home / "pid").exists():
            self.assert_gone()
        return result

    def assert_gone(self):
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.home / "pid").read_text()), 0)

    def test_both_halves_use_one_server_each(self):
        result = subprocess.run(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(PAIR)],
                                env=self.env, text=True, capture_output=True, timeout=240)
        said = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, said)
        self.assertIn("yardstick: not needed", said)
        self.assertEqual((self.home / "versions").read_text(), "version\n")
        calls = list(map(json.loads, (self.home / "calls").read_text().splitlines()))
        self.assertEqual(len(calls), 12, said)
        for half, start in (("off", 0), ("on", 6)):
            args = calls[start]
            model = self.home / "hub" / ("models--" + REPO.replace("/", "--")) / "snapshots"
            self.assertGreater(int(args[5]), 0)
            self.assertEqual(args, ["-m", str(model / ("a" * 40) / (NAME + ".gguf")), "--host", "127.0.0.1", "--port", args[5],
                                    "--offline", "-ngl", "99", "-np", "1", "-c", "2048", "--no-warmup", "--no-cache-prompt",
                                    "--cache-ram", "0", "--no-context-shift", "--ctx-checkpoints", "0", "--jinja", "--reasoning-format", "none", "--spec-type"]
                             + (["draft-mtp", "-md", str(model / ("b" * 40) / HELPER), "-ngld", "99"] if start else ["none"]))
            question = (ROOT / "prompts/text" / (TASK + ".txt")).read_text().rstrip("\n")
            self.assertEqual(calls[start + 1:start + 6], [dict(messages=[dict(role="user", content=question)],
                             stream=True, timings_per_token=True, cache_prompt=False, temperature=0, top_k=1, repeat_penalty=1.0,
                             chat_template_kwargs=dict(enable_thinking=False), max_tokens=256)] * 5)
            capture, = self.out.glob(f"*_drafter-{half}_*.jsonl")
            self.assertNotIn(str(self.home), capture.read_text() + capture.with_suffix(".log").read_text())
            records = list(map(json.loads, capture.read_text().splitlines()))
            self.assertEqual(len(records), 5)
            for index, rec in enumerate(records):
                metrics, cond = rec["metrics"], rec["conditions"]
                build_summary.check_engine_settings(rec, str(capture))
                self.assertEqual((rec["runtime"], rec["engineVersion"], rec["status"]), ("llama.cpp-drafter-" + half, "b13368", "ok"))
                server = Path(self.env["LLAMA_SERVER"])     # its own file, not the published archive
                self.assertEqual(cond["engineLibraries"], {server.name: digest(server.read_bytes())})
                import mac_week_import
                session = {"mac": {"llama_server": "b13368"}, "engines": {"llama.cpp": ["b12986"]}}
                self.assertTrue(mac_week_import.of_its_programs(rec, session))
                self.assertFalse(mac_week_import.of_its_programs(dict(rec, engineVersion="b12986"), session))
                self.assertTrue(mac_week_import.of_its_capture(rec, capture.name))
                self.assertEqual((cond["program"], cond["runIndex"], metrics["coldRun"]), ("llama-server", index, index == 0))
                self.assertEqual((metrics["promptTokensPerSecond"], metrics["firstTokenLatencyMS"], metrics["decodeTokensPerSecond"]),
                                 (43.21113118739387, 624.839, 7.997170778693405))
                self.assertEqual((metrics["generatedTokenCount"], metrics["stopReason"]), (64, "stop"))
                self.assertEqual(cond["textCheck"]["status"], "PASS")
                self.assertEqual((rec["model"]["sha256"], rec["modelRevision"]), (digest((NAME + ".gguf").encode()), "a" * 40))
                self.assertEqual(cond["speculativeDecoding"], bool(start))
                helper = cond["drafter"]
                self.assertEqual((helper["where"], helper["repo"], helper["file"], helper["revision"]), ("beside", REPO, HELPER, "b" * 40))
                self.assertEqual([helper[k] for k in ("guessedTokens", "acceptedTokens", "acceptedPct", "tokensPerRound")],
                                 [55, 44, 80, 3.32 + index] if start else [0] * 4)
        self.assert_gone()

    def test_inside_uses_the_one_staged_file_and_its_own_bits(self):
        from model_list_selftest import gguf
        repo, name = "other/weights", "tiny.gguf"
        revision = "c" * 40
        folder = self.home / "hub/models--other--weights/snapshots" / revision
        folder.mkdir(parents=True)
        gguf(folder / name, [("blk.0.attn.weight", [256, 256], 2), ("blk.1.attn.weight", [256, 256], 8),
                             ("blk.1.nextn.eh_proj.weight", [256, 256], 8)],
             {"toy.block_count": 2, "toy.nextn_predict_layers": 1})
        data = (folder / name).read_bytes()
        entry = dict(where="inside", model="toy", revision=revision, bytes=len(data), sha256=digest(data), draftMax=6)
        (self.home / "drafters.json").write_text(json.dumps({"llama.cpp": {repo: {name: entry}}}))
        (self.home / "tracked-models.json").write_text(json.dumps({"models": [dict(id="toy", files=[], thinking=False)]}))
        cells = self.home / "pair.cells"
        cells.write_text("".join(f"mac llama.cpp {repo}/tiny {TASK} runs=2 drafter={half}\n" for half in ("off", "on")))
        result = subprocess.run(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(cells)],
                                env=self.env, text=True, capture_output=True, timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = list(map(json.loads, (self.home / "calls").read_text().splitlines()))
        for half, args in (("off", calls[0]), ("on", calls[4])):
            self.assertEqual(args[:2], ["-m", str(folder / name)])
            self.assertNotIn("-md", args)
            self.assertNotIn("-ngld", args)
            self.assertEqual(args[args.index("--spec-type") + 1:],
                             ["draft-mtp", "--spec-draft-n-max", "6"] if half == "on" else ["none"])
            capture, = self.out.glob(f"*_drafter-{half}*.jsonl")
            for rec in map(json.loads, capture.read_text().splitlines()):
                build_summary.check_engine_settings(rec, str(capture))
                self.assertEqual(rec["model"]["quantization"], "body Q4_0")
                self.assertEqual(rec["provenance"]["modelWeights"], [dict(name=name, bytes=len(data))])
                cond = rec["conditions"]
                self.assertIs(cond["thinking"], False)
                self.assertEqual(cond["engineSettings"].get("--spec-draft-n-max"), "6" if half == "on" else None)
                self.assertEqual(cond["drafter"], dict(where="inside", guessedTokens=55, acceptedTokens=44, acceptedPct=80,
                                                      tokensPerRound=3.32 + cond["runIndex"]) if half == "on" else
                                 dict(where="inside", guessedTokens=0, acceptedTokens=0, acceptedPct=0, tokensPerRound=0))

    def test_inside_without_a_limit_uses_the_server_default(self):
        plan = runner.settings("server", "mac", inside=True)
        self.assertEqual(plan.args[plan.args.index("--spec-type"):], ["--spec-type", "draft-mtp"])
        self.assertEqual(plan.record["--spec-type"], "draft-mtp")

    def test_other_helper_pages_set_the_kind_and_limit_only_when_on(self):
        for repo, expected, limit in (("LiquidAI/LFM2.5-2.6B-GGUF", "draft-dspark", 10),
                                      ("openbmb/MiniCPM5-2B-GGUF", "draft-dspark", 7),
                                      ("LiquidAI/LFM3-1.7B-GGUF", "draft-dflash2", 15)):
            name, = drafters.load_table()["llama.cpp"][repo]
            helper = drafters.gguf_helper(repo, name)
            for path in ("draft.gguf", None):
                plan = runner.settings("server", "mac", helper=path, spec_type=helper["specType"], draft_max=helper["draftMax"])
                self.assertEqual(plan.args[plan.args.index("--spec-type") + 1:],
                                 [expected, "-md", path, "-ngld", "99", "--spec-draft-n-max", str(limit)] if path else ["none"])

    def test_server_footprint_and_runner_parent(self):
        import mac_footprint
        from unittest.mock import Mock, call
        usage = Mock()
        usage.pid_rusage.return_value = Mock(ri_phys_footprint=31 << 20, ri_lifetime_max_phys_footprint=50 << 20)
        with patch.dict(sys.modules, mac_rusage=usage), patch("os.read", side_effect=[b"+", b"-", b""]), \
                patch("select.select", return_value=([0], [], [])), patch("sys.stdout", new_callable=io.StringIO) as out:
            mac_footprint.sample(987, parent=os.getppid())
        self.assertEqual(usage.pid_rusage.call_args_list, [call(987), call(987)])
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["memoryMedianMB"], 31)

    def test_the_servers_processor_time_is_counted_in_mach_ticks(self):
        import ctypes
        import importlib.util
        from unittest.mock import Mock
        spec = importlib.util.spec_from_file_location("mac_rusage_here", ROOT / "scripts/mac_rusage.py")
        rusage = importlib.util.module_from_spec(spec)
        with patch.object(ctypes, "CDLL"):      # libSystem is on a Mac only
            spec.loader.exec_module(rusage)

        def timebase(base):
            base._obj.numer, base._obj.denom = 125, 3
            return 0
        rusage.libc.mach_timebase_info.side_effect = timebase
        self.assertEqual(rusage.cpu_seconds(Mock(ri_user_time=24_000_000, ri_system_time=12_000_000)), 1.5)

    def test_no_draft_count_even_with_a_log_line(self):
        self.trial("ignored", 0)
        for rec in map(json.loads, self.capture.read_text().splitlines()):
            self.assertIn("drafter-did-not-run", run_flags.flags_of(rec))

    def test_refused_before_listening(self):
        self.assertIn("failed to create MTP context", self.trial("refuse", 1).stderr)
        self.assertFalse(self.capture.exists())

    def test_dies_during_first_counted_pass(self):
        self.trial("die", 1)
        cold, failed = map(json.loads, self.capture.read_text().splitlines())
        self.assertEqual((cold["status"], failed["status"]), ("ok", "failed"))
        self.assertNotIn("decodeTokensPerSecond", failed["metrics"])

    def test_another_build_is_not_staged(self):
        self.assertIn("expected llama-server b13368", self.trial("wrong", 75).stderr)
        self.assertFalse((self.home / "pid").exists())

    def test_external_stop_reaps_server(self):
        self.stop_during_pass(self.cmd)

    def test_stop_sent_only_to_the_list_reaps_server(self):
        self.stop_during_pass(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(PAIR)])

    def test_stop_reaps_a_slow_server(self):
        self.env["SLOW_EXIT"] = "1"
        self.stop_during_pass(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(PAIR)])
        self.assertTrue((self.home / "stopping").exists())

    def test_timeout_during_a_later_pass_reaps_the_server(self):
        cells = self.home / "row.cells"
        cells.write_text(PAIR.read_text().splitlines()[1] + "\n")
        cmd = ["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(cells)]
        for slow in ("", "1"):
            with self.subTest(slow=slow):
                env = dict(self.env, MODE="wait-later", CELL_TIMEOUT="15", SLOW_EXIT=slow, BENCH_LIST_LAID="1")
                result = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((self.home / "waiting").exists(), result.stdout + result.stderr)
                self.assert_gone()
                self.assertEqual((self.home / "stopping").exists(), bool(slow))
                log, = self.out.glob("*.log")
                self.assertIn(f"drafter=on capture={log.stem}.jsonl round=1 exit=124", result.stdout)
                self.assertFalse(list(self.out.glob("*.jsonl")))
                (self.home / "waiting").unlink()

    def stop_during_pass(self, cmd):
        with subprocess.Popen(cmd, env=dict(self.env, MODE="wait")) as process:
            try:
                deadline = time.monotonic() + 120
                while not (self.home / "waiting").exists():
                    self.assertIsNone(process.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
            finally:
                process.terminate()
                process.wait(timeout=120)
        self.assert_gone()

    def test_plain_row_runs_the_app_without_preparing_the_server(self):
        cells = self.home / "plain.cells"
        cells.write_text("mac llama.cpp unsloth/gemma-4-E2B-it-GGUF/Q4_K_M short-chat runs=1\n")
        app = self.home / "yardstick"
        app.write_text('#!/bin/sh\necho "$@" >> "$HOME/app"\n')
        app.chmod(0o755)
        result = subprocess.run(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(cells)],
                                env=dict(self.env, YS_BIN=str(app)), text=True, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("run --runtime llama.cpp --model-id unsloth/gemma-4-E2B-it-GGUF/Q4_K_M", (self.home / "app").read_text())
        self.assertFalse((self.home / "versions").exists())

    def test_week_leaves_out_only_the_server_rows_on_failure(self):
        from cloud_week import this_mac
        from types import SimpleNamespace
        cells = self.home / "week.cells"
        app = f"mac llama.cpp {MODEL} short-chat runs=2"
        cells.write_text(PAIR.read_text().replace("mac ", "mac  ") + app + "\n")
        ctx = SimpleNamespace(settings={"lists": {"this-mac": str(cells)}}, own_list=False, results=self.out, run="1",
                              log=lambda message: None, less=[])
        with patch.object(this_mac.compare, "memory_bytes", return_value=64 << 30), \
                patch.object(this_mac, "choose_program", return_value={"mode": "pinned", "tag": ""}), \
                patch.object(runner, "prepare", side_effect=runner.mac.NotStaged("download failed")) as prepare:
            _, _, _, (item,), _ = this_mac.list_for(ctx, setup=True)
        prepare.assert_called_once_with()
        self.assertEqual([item.why_not(row) for row in item.rows], ["download failed", "download failed", ""])
        self.assertEqual([file["model_id"] for file in item.files], [MODEL])

    def test_a_capture_that_lost_a_pass_is_refused(self):
        import mac_week_import
        rows = [line for line in PAIR.read_text().splitlines() if line.startswith("mac ")]
        names = [mac_week_import.helper_capture(row) for row in rows]
        job = dict(name="G", state="done", rows=rows, captures=names, launches=[dict(row=row, state="measured") for row in rows])
        session = dict(jobs=[job], mac={}, rows_planned=len(rows), rows_with_records=len(rows))
        for lost in (0, 1):
            found = {name: [{}] * (5 - lost) for name in names}
            self.assertEqual(bool(mac_week_import.row_faults(session, found, rows)), bool(lost))

    def test_dry_run_needs_the_question_and_its_budget(self):
        import contextlib
        for missing in ("text", "budget"):
            with self.subTest(missing=missing), patch.dict(os.environ, self.env), contextlib.redirect_stderr(io.StringIO()) as err, \
                    patch.object(runner.mac, "REPO", self.home if missing == "text" else ROOT), \
                    patch.dict(runner.mac.TEXT_BUDGETS, {}, clear=missing == "budget"):
                self.assertEqual(runner.main(self.cmd[2:] + ["--dry-run"]), runner.mac.EXIT_NOT_STAGED)
                self.assertIn(TASK + ".txt" if missing == "text" else "budgets.tsv", err.getvalue())
        self.assertFalse(self.capture.exists())

    def test_wrong_program_skips_both_halves(self):
        subprocess.run(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(PAIR)],
                       env=dict(self.env, MODE="wrong"), check=True, capture_output=True, timeout=25)
        skipped = (self.out / "SKIPPED.txt").read_text()
        self.assertEqual(skipped.count("expected llama-server b13368"), 2)
        self.assertFalse((self.home / "pid").exists())

    def test_no_network_means_a_reason_after_retries(self):
        with patch.object(runner, "cache", return_value=self.home / "cache"), patch.dict(os.environ, LLAMA_SERVER=""), \
                patch.object(runner.time, "sleep"), patch.object(runner.bench_setup.pin_bump, "urlopen",
                side_effect=TimeoutError("timed out")) as tried:
            with self.assertRaisesRegex(runner.mac.NotStaged, runner.release()[1]["name"]):
                runner.prepare()
            self.assertEqual(tried.call_count, runner.model_bits.TRIES)

    def test_archive_checked_and_reused(self):
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as archive:
            archive.add(self.binary, "llama-b13368/llama-server")
        content = packed.getvalue()
        spec = dict(name="test.tar.gz", bytes=len(content), sha256=digest(content))
        cache = self.home / "cache"
        with patch.object(runner, "cache", return_value=cache), patch.object(runner, "release", return_value=("b13368", spec)), \
                patch.dict(os.environ, LLAMA_SERVER=""), patch.object(runner.bench_setup.pin_bump, "urlopen",
                side_effect=[io.BytesIO(b"x" * len(content)), io.BytesIO(content)]) as fetch:
            with self.assertRaisesRegex(runner.mac.NotStaged, "SHA-256"):
                runner.prepare()
            runner.prepare()
            runner.prepare()
            (cache / "b13368" / spec["name"]).write_bytes(b"x" * len(content))
            with self.assertRaisesRegex(runner.mac.NotStaged, "SHA-256"):
                runner.prepare()
            self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()

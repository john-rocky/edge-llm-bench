#!/usr/bin/env python3
"""Offline checks of scripts/llama_release_check.py: a new llama.cpp release tried beside the pinned one. The releases here are stand-ins
that answer as llama-server does and differ in one thing each. No network, no engine, no model.

  python3 scripts/test_llama_release_check.py

The launches need a phone's shell and tools (TWO_PASS_PHONE_TOOLS, android/bench/test_two_pass.py); without them they are skipped, and
the run says so.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llama_release_check as check  # noqa: E402

TOOLS = os.environ.get("TWO_PASS_PHONE_TOOLS")
OLD, NEW = "b1", "b2"
# llama-server as far as the check sees it. SAYS: how it tells its address; MORE: tokens beyond the pinned one's count for the long prompts
SERVER = '''#!%s
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
SAYS, MORE, LEAVES_OUT, STUMBLES, DIES, WAITS = %r, %d, %r, %r, %r, %r
if STUMBLES and not os.path.exists(__file__ + ".seen"):
    open(__file__ + ".seen", "w").close(); sys.exit(1)

class Call(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self): self.said(b"{}")
    def said(self, body, code=200):
        self.send_response(code); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        text = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"][0]["content"]
        tokens = len(text.split()) + (MORE if len(text) > 1000 else 0)
        if DIES and self.path.endswith("input_tokens"): os._exit(9)
        if self.path.endswith("input_tokens"): return self.said(json.dumps({"input_tokens": tokens}).encode())
        timings = {"cache_n": 0, "prompt_n": tokens, "prompt_ms": 10.0, "prompt_per_second": 100.0, "predicted_n": 8,
                   "predicted_ms": 80.0, "predicted_per_second": 100.0}
        timings.pop(LEAVES_OUT, None)
        for event in ({"choices": [{"index": 0, "delta": {"content": "Once upon"}}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}], "timings": timings}):
            self.wfile.write((b"HTTP/1.1 200 OK\\r\\n\\r\\n" if "timings" not in event else b"") + f"data: {json.dumps(event)}\\n\\n".encode())
        self.wfile.write(b"data: [DONE]\\n\\n")

port = int(sys.argv[sys.argv.index("--port") + 1])
time.sleep(WAITS[bool(port)])       # seconds before it is ready: in a launch, and where it is asked for a count (a port of its own)
server = HTTPServer(("127.0.0.1", port), Call)
print("0.1 I srv  server_on_li: " + SAYS.replace("PORT", str(server.server_port)), flush=True)
server.serve_forever()
'''


def gguf(tensors=2, align=None, word=b"long word"):
    """A small GGUF file's head, with every kind of value that a tokenizer's metadata has."""
    text = lambda s: struct.pack("<Q", len(s)) + s  # noqa: E731
    keys = [text(b"general.name") + struct.pack("<I", 8) + text(b"small"),
            text(b"tokenizer.tokens") + struct.pack("<IIQ", 9, 8, 3) + text(b"a") + text(b"") + text(word),
            text(b"tokenizer.scores") + struct.pack("<IIQ3f", 9, 6, 3, 1, 2, 3),
            text(b"tokenizer.add_bos") + struct.pack("<I?", 7, True)]
    keys += [text(b"general.alignment") + struct.pack("<II", 4, align)] if align else []
    named = [text(b"t%d" % n) + struct.pack("<IQQIQ", 2, 4, 8, 0, 128 * n) for n in range(tensors)]
    return b"GGUF" + struct.pack("<IQQ", 3, tensors, len(keys)) + b"".join(keys + named)


class Head(unittest.TestCase):
    def test_the_head_ends_where_the_weights_begin(self):
        for align in (None, 64):
            head = gguf(align=align)
            whole = -(-len(head) // (align or 32)) * (align or 32)
            self.assertEqual(check.read_head(head + bytes(4096)), (whole, check.read_head(gguf(tensors=5))[1]))
            for cut in (3, 10, 60, len(head) - 1):
                with self.assertRaises(check.Cut):
                    check.read_head(head[:cut])
        self.assertNotEqual(check.read_head(gguf())[1], check.read_head(gguf(word=b"new word."))[1])
        with self.assertRaisesRegex(check.NotTried, "no GGUF file"):
            check.read_head(b"PK\3\4" + bytes(99))

    def test_the_files_are_those_of_the_phones_weekly_text_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ops/dashboard-v1").mkdir(parents=True)
            (root / "ops/dashboard-v1/schedule.json").write_text(json.dumps({"devices": {
                "phone": {"platform": "android", "parts": [{"cells": "a.cells"}], "monthly": [{"cells": "no.cells"}]},
                "mac": {"platform": "mac", "parts": [{"cells": "no.cells"}]}}}))
            (root / "a.cells").write_text("""# a list
android llama.cpp o/one short-chat file=one.gguf    # the pinned build
android llama.cpp o/one short-chat file=one.gguf engine-build=b2
android llama.cpp o/files long-context-1024-gen256 file=Two/two.gguf
android llama.cpp o/three native-benchmark-1024x256 file=three.gguf
android litert-lm o/four short-chat file=four.litertlm
""")
            self.assertEqual(check.weekly_files(root), [("o/one", "one.gguf"), ("o/files", "Two/two.gguf")])


class Answer(unittest.TestCase):
    CHAT = check.TASKS[0]

    def launch(self, port="4000", **other):
        return {"end": "ok", "exit code of the server": 0, "flags": [], "values read": [["a"], ["a"]], "prompt tokens": [9, 9],
                "reply tokens": [8, 8], **other}, port

    def test_every_difference_is_said(self):
        check.compare_launches(NEW, OLD, self.CHAT, self.launch(), self.launch(port="4001"))
        for now, words in (
                (self.launch(end="pass 1 was refused: HTTP/1.1 400"),
                 "llama_two_pass.sh does not come through short-chat with b2, and does with b1: pass 1 was refused: HTTP/1.1 400"),
                (self.launch(**{"prompt tokens": [9, 10]}), r"prompt tokens \[9, 10\] with b2, \[9, 9\] with b1"),
                (self.launch(**{"values read": [["a"], []]}), "values read"),
                (self.launch(**{"exit code of the server": 1}), "exit code of the server 1 with b2, 0 with b1"),
                (self.launch(port=None), "windows/run_job.ps1 does not find the server of b2 in its log")):
            with self.subTest(words), self.assertRaisesRegex(check.Different, words):
                check.compare_launches(NEW, OLD, self.CHAT, self.launch(), now)
        check.compare_counts(NEW, OLD, "o/one", "one.gguf", {self.CHAT: 20}, {self.CHAT: 20})
        for now, words in ((27, "the prompt of short-chat with o/one one.gguf: 27 tokens with b2, 20 tokens with b1"),
                           ("no count (HTTPError 404)", r"no count \(HTTPError 404\) with b2")):
            with self.subTest(words), self.assertRaisesRegex(check.Different, words):
                check.compare_counts(NEW, OLD, "o/one", "one.gguf", {self.CHAT: 20}, {self.CHAT: now})

    def test_a_pinned_build_that_fails_here_says_nothing_of_the_new_one(self):
        for before in (self.launch(end="the server ended before it was ready"), self.launch(flags=["invalid-decode"]), self.launch(port=None)):
            with self.assertRaises(check.NotTried):
                check.compare_launches(NEW, OLD, self.CHAT, before, before)
        with self.assertRaises(check.NotTried):
            check.compare_counts(NEW, OLD, "o/one", "one.gguf", {self.CHAT: "no count"}, {self.CHAT: "no count"})

    def test_the_pattern_of_the_windows_job_is_the_one_tried(self):
        self.assertEqual(check.windows_finds("0.1 I srv  server_on_li: listening on http://127.0.0.1:4711\n"), "4711")
        self.assertIsNone(check.windows_finds("0.1 I srv  server_on_li: ready at http://127.0.0.1:4711\n"))


class Program(unittest.TestCase):
    """The program from its command line to its last line."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="release-check-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name in ("one.gguf", "small.gguf"):
            (self.tmp / name).write_bytes(b"")

    def release(self, tag, says="listening on http://127.0.0.1:PORT", more=0, leaves_out="", stumbles=False, dies=False, waits=(0, 0)):
        body = (SERVER % (sys.executable, says, more, leaves_out, stumbles, dies, waits)).encode()
        with tarfile.open(self.tmp / f"{tag}.tar.gz", "w:gz") as tar:
            entry = tarfile.TarInfo(f"llama-{tag}/llama-server")
            entry.size, entry.mode = len(body), 0o755
            tar.addfile(entry, io.BytesIO(body))

    def run_it(self, *more, tools=TOOLS, **patches):
        out = io.StringIO()
        with patch.object(check, "archive_of", lambda tag, index: {"name": f"{tag}.tar.gz"}), \
             patch.object(check, "fetched", lambda url, file, cache: self.tmp / ("small.gguf" if file is check.SMALL else file["name"])), \
             patch.object(check, "weekly_files", lambda root: [("o/one", "one.gguf"), ("o/one", "the-same.gguf")]), \
             patch.object(check, "head_of", lambda model, file, cache: (self.tmp / "one.gguf", ".1")), \
             patch.object(check, "LAUNCH_LIMIT", 10), \
             patch.object(check.platform, "system", lambda: patches.get("system", "Linux")), \
             patch.object(check.platform, "machine", lambda: "x86_64"), \
             patch.dict(os.environ, {"TWO_PASS_PHONE_TOOLS": str(tools)}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = check.main([NEW, "--pinned", OLD, "--cache", str(self.tmp / "cache"), *more])
        left = subprocess.run(["pgrep", "-f", str(self.tmp)], capture_output=True, text=True).stdout.split()
        self.assertEqual(left, [], "a process stayed")
        last = out.getvalue().splitlines()[-1]
        self.assertNotIn(str(Path.home()), last)
        self.assertNotIn(tempfile.gettempdir(), last)
        return code, last

    def test_where_it_cannot_be_tried(self):
        self.assertEqual(self.run_it(system="Darwin"), (2, "b2 was not tried: the release's Linux build does not run here (Darwin x86_64)"))
        code, last = self.run_it(tools=self.tmp / "nothing")
        self.assertEqual((code, last), (2, "b2 was not tried: a phone's shell is missing here: TWO_PASS_PHONE_TOOLS has no sh, cat, grep, "
                                           "kill, nc, rm, sleep"))
        for error in (IndexError(str(self.tmp)), SystemExit(str(self.tmp))):
            with patch.object(check, "phone_tools", side_effect=error):
                self.assertEqual(self.run_it(), (2, f"b2 was not tried: {type(error).__name__}"))
        with patch.object(check, "phone_tools", side_effect=OSError(28, "No space left on device", str(self.tmp))):
            self.assertEqual(self.run_it(), (2, "b2 was not tried: OSError No space left on device"))
        with patch.object(check.tempfile, "mkdtemp", side_effect=OSError(28, "No space left on device", str(self.tmp))):
            self.assertEqual(self.run_it(), (2, "b2 was not tried: OSError No space left on device"))
        with patch.dict(os.environ):
            os.environ.pop("TWO_PASS_PHONE_TOOLS", None)
            with self.assertRaisesRegex(check.NotTried, "phone-tools in the home folder has no sh"):
                check.phone_tools(self.tmp)

    @unittest.skipUnless(TOOLS, "TWO_PASS_PHONE_TOOLS is not set: no launch is made here")
    def test_a_release_that_does_as_the_pinned_one(self):
        self.release(OLD)
        self.release(NEW)
        code, last = self.run_it()
        self.assertEqual((code, last), (0, "b2 does as b1 in the launches of the text rows: 3 tasks in two passes, and the same prompt "
                                           "lengths for 2 model files with 1 different tokenizers or templates"))

    @unittest.skipUnless(TOOLS, "TWO_PASS_PHONE_TOOLS is not set: no launch is made here")
    def test_a_release_that_changed_one_thing(self):
        self.release(OLD)
        for change, words in (({"says": "ready at http://127.0.0.1:PORT"}, "llama_two_pass.sh does not come through short-chat with b2"),
                              ({"more": 1}, "long-context-1024-gen256 with llama_two_pass.sh: prompt tokens"),
                              ({"leaves_out": "predicted_per_second"}, "does with b1: the runner cannot read the answer (KeyError"),
                              ({"dies": True}, "the prompt of short-chat with o/one one.gguf: the server ended with exit code 9 with b2"),
                              ({"waits": (0, 99)}, "one.gguf: the server was not ready after 10 s with b2")):
            with self.subTest(words):
                self.release(NEW, **change)
                code, last = self.run_it()
                self.assertEqual(code, 1, last)
                self.assertIn(words, last)

    @unittest.skipUnless(TOOLS, "TWO_PASS_PHONE_TOOLS is not set: no launch is made here")
    def test_one_stumble_of_the_machine_holds_no_release(self):
        self.release(OLD)
        self.release(NEW, stumbles=True)
        code, last = self.run_it()
        self.assertEqual(code, 0, last)

    @unittest.skipUnless(TOOLS, "TWO_PASS_PHONE_TOOLS is not set: no launch is made here")
    def test_no_server_stays_when_the_program_was_killed(self):
        for tag in (OLD, NEW):
            self.release(tag, waits=(3, 0))     # the kill comes before the server is ready: the script still has lines to say

        def running():
            return [int(pid) for pid in subprocess.run(["pgrep", "-f", str(self.tmp)], capture_output=True, text=True).stdout.split()]

        def until(there, seconds):
            end = time.time() + seconds
            while bool(running()) != there and time.time() < end:
                time.sleep(0.2)
            return running()
        program = os.fork()
        if not program:
            try:
                tempfile.tempdir = str(self.tmp)    # its own folder lies there, so its processes have that name
                self.run_it()
            finally:
                os._exit(0)
        self.assertTrue(until(True, 30))
        time.sleep(1)
        os.kill(program, signal.SIGKILL)
        os.waitpid(program, 0)
        left = until(False, 30)
        for pid in left:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        self.assertEqual(left, [], "a process stayed")

    def test_a_difference_has_to_come_twice(self):
        def ask(*answers):
            left = list(answers)

            def compare(got):
                if got:
                    raise check.Different(got)
            with contextlib.redirect_stdout(io.StringIO()):
                return check.twice(lambda: left.pop(0), compare)
        ask("")
        ask("full for a moment", "")
        with self.assertRaisesRegex(check.Different, "^another count$"):
            ask("another count", "another count")
        with self.assertRaisesRegex(check.NotTried, r"another way each time \(it was killed; it was slow\)"):
            ask("it was killed", "it was slow")

    @unittest.skipUnless(TOOLS, "TWO_PASS_PHONE_TOOLS is not set: no launch is made here")
    def test_it_ends_with_its_servers_when_it_is_told_to_and_when_its_time_is_over(self):
        self.release(OLD, says="nothing yet")
        self.release(NEW)
        t0 = time.time()
        with patch.object(check, "TIME", 2):
            code, last = self.run_it()
        self.assertEqual((code, last), (2, "b2 was not tried: it was not over after 0 minutes"))
        subprocess.Popen(["/bin/sh", "-c", f"sleep 1; kill -TERM {os.getpid()}"])
        self.assertEqual(self.run_it(), (2, "b2 was not tried: it was told to end"))
        self.assertLess(time.time() - t0, 40)
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)


if __name__ == "__main__":
    if not TOOLS:
        print("note: TWO_PASS_PHONE_TOOLS is not set, no launch is made", file=sys.stderr)
    unittest.main(verbosity=2)

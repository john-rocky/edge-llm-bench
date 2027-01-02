"""The programs of next/programs, started by the words of the entries that name them, with stand-ins for the engines."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import engines

HERE = Path(__file__).resolve().parent
QUESTION = 'What does "on-device" mean?\r\nSay it with an \u00e9.'      # no program changes the end of a line
WORDS = ["On", "-device: \u00e9", "\n{\"a\": 1}", " done."]
BOX = shutil.which("toybox") or shutil.which("busybox")
TOLD = dict(threads=4, context=640, thinking=False, draft=False)

SERVER = r'''
import http.server, json, os, signal, sys
signal.signal(signal.SIGTERM, lambda *more: sys.exit(0))      # as the real one ends when it is told to
said = dict(argv=sys.argv[1:], libraries=os.environ.get("LD_LIBRARY_PATH"), bodies=[])
how = json.loads(os.environ["STANDIN"])
loading = [503, 503]
if how.get("dies"):
    print("cannot load the file", flush=True)
    sys.exit(3)
class Answer(http.server.BaseHTTPRequestHandler):
    def log_message(self, *more): pass
    def do_GET(self):
        self.send_response(loading.pop() if loading else 200); self.end_headers()
    def do_POST(self):
        if how.get("leaves") == len(said["bodies"]) + 1: os._exit(4)
        said["bodies"].append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        with open(how["told"], "w") as file: json.dump(said, file)
        n = len(said["bodies"])
        if how.get("refuses") == n:
            self.send_response(500); self.end_headers(); self.wfile.write(b"no room"); return
        self.send_response(200); self.end_headers()
        if not said["bodies"][-1]["stream"]:
            timings = dict(cache_n=how.get("cached", 0) if n > 1 else 0, prompt_n=9, predicted_n=4, prompt_per_second=100. * n, predicted_per_second=10. * n, prompt_ms=5. * n)
            reply = dict(choices=[dict(message=dict(content="".join(how["words"])))], timings=timings)
            return self.wfile.write(json.dumps(reply, separators=(",", ":")).encode())
        for word in how["words"]:
            self.wfile.write(b"data: " + json.dumps(dict(choices=[dict(delta=dict(content=word))])).encode() + b"\n\n")
        timings = dict(prompt_n=9, predicted_n=4, prompt_per_second=100. * n, predicted_per_second=10. * n, prompt_ms=5. * n, cache_n=how.get("cached", 0) if n > 1 else 0)
        self.wfile.write(b"data: " + json.dumps(dict(choices=[], timings=timings)).encode() + b"\n\ndata: [DONE]\n\n")
port = int(sys.argv[sys.argv.index("--port") + 1])
print("srv    load_model: initializing, n_slots = 1, n_ctx_slot = 768, kv_unified = 'false'", flush=True)
print("listening on http://127.0.0.1:%d" % port, flush=True)
http.server.HTTPServer(("127.0.0.1", port), Answer).serve_forever()
'''

# The two packages run on a clock of their own: 2 s to load, 160 ms to read the question, 300 ms for the first step of the reply and 10 ms for
# every other one. The other engine takes 40 ms to write the question in its chat form and 420 ms to the first token, which has no text yet.
LITERT = r'''
import enum, json, os, time
how = json.loads(os.environ["STANDIN"])
clock = [500.]
time.perf_counter = lambda: clock[0]
def passes(seconds): clock[0] += seconds
said = dict(conversations=[], questions=[])
class LogSeverity(enum.Enum): VERBOSE = 0
class SpeculativeDecodingMode(enum.Enum): OFF, ON = 0, 1
def set_min_log_severity(level): said["log"] = level.name
class Told:
    def __init__(self, **words): self.__dict__.update(words)
class ThinkingConfig(Told): pass
class SpeculativeDecodingConfig(Told): pass
class Backend:
    class CPU(Told): pass
    class GPU(Told): pass
class Piece(str):
    channels = {}
class Conversation:
    _lib, _ptr = Told(litert_lm_conversation_get_benchmark_info=lambda chat: chat, litert_lm_benchmark_info_delete=lambda info: None,
                      litert_lm_benchmark_info_get_num_prefill_turns=lambda info: len(info.turns),
                      litert_lm_benchmark_info_get_prefill_token_count_at=lambda info, n: info.turns[n][0],
                      litert_lm_benchmark_info_get_prefill_tokens_per_sec_at=lambda info, n: info.turns[n][1]), property(lambda self: self)
    def __enter__(self): return self
    def __exit__(self, *more): said["conversations"][-1]["closed"] = True
    def send_message_stream(self, text):
        said["questions"].append(text)
        self.turns = [(9, 9 / .16), *([(2, 10.)] if how.get("again") else [(0, 0.)] if how.get("idle") else [])]
        passes(.46)
        self.first = clock[0]
        for n, word in enumerate(how["words"]):
            passes(.01 if n else 0)
            yield Piece(word)
        passes(.2 if how.get("again") else 0)
    def get_benchmark_info(self):
        with open(how["told"], "w") as file: json.dump(said, file)
        (count, speed) = self.turns[-1]
        return Told(last_prefill_token_count=count, last_decode_token_count=4, last_prefill_tokens_per_second=speed, last_decode_tokens_per_second=4 / .33,
                    init_time_in_second=0. if how.get("unloaded") else 2., **({} if how.get("older") else dict(init_to_first_token_time_in_second=self.first - began[0])))
class _ffi:
    def create_checked(lib, name, chat): return getattr(lib, name)(chat)
    def get_checked(lib, name, kind, info, *where): return getattr(lib, name)(info, *where)
if how.get("older"):
    del _ffi.create_checked, _ffi.get_checked, SpeculativeDecodingConfig
    Conversation.send_message_async = Conversation.send_message_stream
    del Conversation.send_message_stream
if how.get("strange"): del _ffi
began = []
class Engine:
    def __init__(self, file, backend, max_num_tokens, cache_dir, enable_benchmark, speculative_decoding_config=None, enable_speculative_decoding=None):
        began.append(clock[0])
        passes(2.)
        said.update(file=file, backend=type(backend).__name__, threads=getattr(backend, "thread_count", None), context=max_num_tokens, cache=cache_dir,
                    draft=speculative_decoding_config.mode.name if speculative_decoding_config else enable_speculative_decoding)
    def __enter__(self): return self
    def __exit__(self, *more): pass
    def create_conversation(self, max_output_tokens, thinking_config):
        passes(.25)
        said["conversations"].append(dict(tokens=max_output_tokens, thinking=thinking_config and thinking_config.enable_thinking))
        return Conversation()
'''

MLX = r'''
import json, os, time
how = json.loads(os.environ["STANDIN"])
clock = [500.]
time.perf_counter = lambda: clock[0]
def passes(seconds): clock[0] += seconds
said = dict(loaded=[], templates=[], options=[])
class Told:
    def __init__(self, **words): self.__dict__.update(words)
class Tokenizer:
    def apply_chat_template(self, messages, add_generation_prompt, **more):
        passes(.04)
        said["templates"].append(dict(messages=messages, more=more, open=add_generation_prompt))
        return [1, 2, 3]
def load(folder):
    said["loaded"].append(folder)
    return "model of " + folder, Tokenizer()
def stream_generate(model, tokenizer, prompt, max_tokens, **options):
    said["options"].append(dict(options, max_tokens=max_tokens, model=model, prompt=prompt))
    with open(how["told"], "w") as file: json.dump(said, file)
    for n, word in enumerate(["", *how["words"]][:how.get("tokens")]):
        passes(.01 if n else .42)
        yield Told(text=word, prompt_tokens=9, generation_tokens=n + 1, prompt_tps=9 / .42, generation_tps=(n + 1) / (.01 * n or 1e-7))
'''


class Programs(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        (self.root / "question.txt").write_bytes(QUESTION.encode())
        for name, text in (("litert_lm.py", LITERT), ("mlx_lm.py", MLX), ("llama-server", "#!" + sys.executable + "\n" + SERVER)):
            (self.root / name).write_text(text, encoding="utf-8")
        (self.root / "llama-server").chmod(0o755)

    def test_mac_reply_commands(self):
        import io, run
        from contextlib import redirect_stdout
        from unittest.mock import Mock
        host = "mac-arm64"
        for path in (HERE/"lists/runtimes").glob("*.json"):
            entry = json.loads(path.read_bytes())
            if host not in entry["programs"]: continue
            engine = engines.on(entry, host)
            if "replies" not in engine: continue
            name, cpu = engine["id"], next(iter(engine["processors"]))
            for task in ["short"] + (["native"] if "native" in engine else []):
                with self.subTest(name=name,task=task):
                    lines = dict(runtimes={name:entry}, models={"model":{"chat":"{prompt}"}}, files={"file":{"from":"model","with":{"tokenizer":"tokens"}}}, machine={},
                                 tasks={task:dict(family=task,text="ask",prompt_tokens=20)})
                    q = dict(runtime=name, processor=cpu, release=None, model="model", file="file", file_mark=None,
                             settings={}, conditions={}, replies=3, task=task)
                    def command(**more):
                        doc = dict(platform=host,lines=lines,**more)
                        with redirect_stdout(io.StringIO()) as out:
                            run.launch(Mock(),doc,q,None,self.root/"prompt",run.preview(),None,None)
                        return json.loads(out.getvalue())
                    usual = command()
                    if name=="litert-lm":
                        kept = command(keep_litert=True)
                        self.assertEqual(kept.count("--cache-dir"),1)
                        self.assertNotIn(":nocache",kept)
                    self.assertNotIn("--rest",usual)
                    delayed = command(reply_wait=.2)
                    if task=="native" or name=="executorch-mlx":     # its --rest takes whole seconds
                        self.assertEqual(delayed,usual)
                        continue
                    at = delayed.index("--rest")
                    self.assertEqual(delayed[at+1],"0.2")
                    self.assertEqual(delayed[:at]+delayed[at+2:],usual)
                    q["replies"] = 1
                    self.assertEqual(command(),command(reply_wait=.2))

    def ask(self, name, settings=TOLD, processor="cpu", replies=3, code=0, platform="mac-arm64", extra=(), **how):
        """The replies as the runner reads them, and what the engine was told."""
        entry = engines.on(json.loads((HERE / "lists/runtimes" / (name + ".json")).read_text(encoding="utf-8")), platform)
        entry["run"].extend(extra)
        self.told = self.root / "told.json"
        program = self.root / "llama-server" if name == "llama.cpp" else sys.executable
        argv, around = engines.command(entry, self.root, dict(file="a model", prompt_file=self.root / "question.txt", tokens=32, program=program, replies=replies,
                                                         draft="a draft"), {k: v for k, v in settings.items() if k in entry["settings"]}, processor)
        env = dict(os.environ, **around, PATH=str(self.root) + os.pathsep + os.environ["PATH"], PYTHONPATH=str(self.root), PYTHONDONTWRITEBYTECODE="1", STANDIN=json.dumps(dict(how, words=how.get("words", WORDS), told=str(self.told))))
        self.done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
        self.assertEqual(code, self.done.returncode, self.done.stderr.decode("utf-8", "replace"))
        self.assertEqual(["--replies", str(replies)] if replies > 1 else [], argv[argv.index("--replies"):] if "--replies" in argv else [])
        self.parts = [engines.reads(entry, part, b"") for _, part, _ in engines.parts(entry, self.done.stdout, self.done.stderr)]
        self.outside = [fields.pop("outside", None) for _, fields, _, _ in self.parts]
        return json.loads(self.told.read_text(encoding="utf-8")) if self.told.exists() else None

    def whole(self, replies=3, tokens=4, **same):
        self.assertEqual([("".join(WORDS), dict(prompt_tokens=9, reply_tokens=tokens), same or dict(prefill_tps=100. * n, decode_tps=10. * n, ttft_ms=5. * n), [])
                          for n in range(1, replies + 1)],
                         [(reply, counts, {k: round(v, 3) for k, v in m.items()}, notes) for m, counts, reply, notes in self.parts])

    def test_reply_rest(self):
        from contextlib import nullcontext
        from unittest.mock import patch, Mock
        from programs import llama_server_replies as wrapper
        import places
        events, report = [], self.root / "memory"
        def answer(*args):
            events.append("reply")
            return dict(prompt_n=9, predicted_n=4, prompt_per_second=100, predicted_per_second=10, prompt_ms=5), None
        argv = ["ask", "server", "--prompt-file", str(self.root / "question.txt"), "--replies", "3", "--rest", "17"]
        with patch.object(sys, "argv", argv), patch.object(wrapper.socket, "socket") as free, patch.object(wrapper, "ready"), \
                patch.object(wrapper, "say"), patch.object(wrapper.subprocess, "Popen") as start, patch.object(wrapper, "ask", answer), \
                patch.object(wrapper.time, "sleep", events.append), patch.object(sys, "stderr", Mock()), patch.object(sys, "path", sys.path.copy()), \
                patch.dict(os.environ, BENCH_SERVER_MEMORY=str(report)), patch.object(places, "high_power", return_value=None), \
                patch.object(places, "monitor", return_value=nullcontext([(1, 200, 80)])) as monitor:
            free.return_value.__enter__.return_value.getsockname.return_value = ("", 1)
            start.return_value.poll.return_value = None
            wrapper.main()
            start.return_value.terminate.assert_called_once()
        monitor.assert_called_once_with(start.return_value)
        self.assertEqual([[[1, 200, 80]], None], json.loads(report.read_bytes()))
        self.assertNotIn("--rest", start.call_args.args[0])
        self.assertEqual(["reply", 17, "reply", 17, "reply"], events)

    @unittest.skipUnless(sys.platform == "linux", "the phone shell reads /proc")
    def test_shell_rest(self):
        for name, script in {
            "server": 'echo "$@" >args; exec /bin/sleep 10',
            "sleep": 'echo "$1" >>events',
            "nc": """read -r method rest
printf 'HTTP/1.1 200 OK\\r\\n\\r\\n'
if [ "$method" = POST ]; then echo reply >>events; echo '{"cache_n":0,"tokens":1}'; fi"""
        }.items():
            program = self.root / name
            program.write_text("#!/bin/sh\n" + script + "\n")
            program.chmod(0o755)
        result = subprocess.run(["sh", HERE / "programs/llama_server_replies.sh", "server", "--prompt-file", "question.txt",
                                 "--replies", "3", "--rest", "17"], cwd=self.root, timeout=120, capture_output=True,
                                env=dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"]))
        self.assertNotIn("--rest", (self.root / "args").read_text())
        self.assertEqual(3, result.stdout.count(b"<<< reply"), result.stderr)
        self.assertEqual(["reply", "17", "reply", "17", "reply"],
                         [s for s in (self.root / "events").read_text().splitlines() if s != "0.2"])

    def test_server_text(self):
        import places, run
        from io import BytesIO
        from unittest.mock import patch
        from programs import llama_server_replies as wrapper
        for words, end in ((["", None, "On", "", " device", ""], b"data: [DONE]\n"), (["", None], b"data: [DONE]\n"), (["On", " device"], b"")):
            lines = [dict(choices=[dict(delta=dict(content=word))]) for word in words]
            answer = BytesIO(b"".join(b"data: " + json.dumps(line).encode() + b"\n\n" for line in lines + [dict(timings=dict(prompt_n=9))]) + end)
            answer.status = 200
            with patch.object(wrapper.http.client, "HTTPConnection") as link, patch.object(wrapper, "say"), patch.object(wrapper.time, "monotonic", side_effect=[2, 3, 5, 6]):
                link.return_value.getresponse.return_value = answer
                if not end:
                    with self.assertRaisesRegex(SystemExit, "DONE") as error:
                        wrapper.ask(1, {}, 10)
                    entry = engines.on(json.loads((HERE / "lists/runtimes/llama.cpp.json").read_bytes()), "mac-arm64")
                    done = places.Done(1, b"", str(error.exception).encode(), 0, [], 6, False, None)
                    record = run.measure(entry, "cpu", done, 32, [], False)
                    self.assertIn("[DONE]", record["broken"])
                    continue
                _, clock = wrapper.ask(1, {}, 10)
            self.assertEqual(dict(first_text_ms=1000, last_text_ms=3000, texts=3, end_ms=4000) if "On" in words else None, clock)

    @unittest.skipIf(os.name == "nt", "the stand-in is a script")
    def test_every_counted_reply_of_a_computer_has_the_clock(self):
        """Each counted reply needs external timing data to compute wall-clock speed.
        Count empty chunks between the first and last text chunks and ignore trailing empty chunks."""
        import places, run
        for name, processor in (("litert-lm", "cpu"), ("llama.cpp", "cpu"), ("mlx", "gpu")):
            with self.subTest(name):
                self.ask(name, processor=processor, words=["A phone can answer", "", " without a server", "", "", " because the model runs on its own chip.", ""])
                entry = engines.on(json.loads((HERE / "lists/runtimes" / (name + ".json")).read_text(encoding="utf-8")), "mac-arm64")
                done = places.Done(0, self.done.stdout, self.done.stderr, 0, [(len(self.done.stdout), 5)], 6, False, None)
                record = run.measure(dict(entry, processors={processor: []}), processor, done, 32, [], False, replies=3)
                self.assertEqual([(True, 6)] * 3, [(p["counts"], p.get("outside", {}).get("texts")) for p in record["passes"]], record["broken"])

    @unittest.skipIf(os.name == "nt", "the stand-in is a script")
    def test_llama_server(self):
        told = self.ask("llama.cpp")
        self.whole()
        for clock in self.outside:
            self.assertEqual(4, clock["texts"])
            self.assertTrue(0 < clock["first_text_ms"] <= clock["last_text_ms"] <= clock["end_ms"] < 60000, clock)
        self.assertEqual([dict(messages=[dict(role="user", content=QUESTION)], max_tokens=32, temperature=0, cache_prompt=False, stream=True,
                               chat_template_kwargs=dict(enable_thinking=False))] * 3, told["bodies"])
        words = " ".join(told["argv"])
        for word in ("-np 1", "--no-cache-prompt", "--cache-ram 0", "--ctx-checkpoints 0", "--no-warmup", "-m a model", "-c 640", "-t 4 -tb 4", "--device none -ngl 0", "--spec-type none",
                     "--host 127.0.0.1", "--offline", "--no-context-shift", "--jinja", "--reasoning-format none"):
            self.assertIn(word, words)
        self.assertIn(b"n_ctx_slot = 768", self.done.stderr)
        self.assertNotRegex(self.done.stderr, rb"127\.0\.0\.1:\d")
        self.ask("llama.cpp", dict(TOLD, draft=True, draft_kind="model"), replies=1)
        self.whole(1)
        self.assertIn("-md a draft --spec-type draft-simple", " ".join(json.loads(self.told.read_text())["argv"]))

    @unittest.skipIf(os.name == "nt", "the stand-in is a script")
    def test_llama_server_fails(self):
        for how, words, whole in ((dict(cached=5), b"took 5 tokens of reply 2 from a cache", 1), (dict(refuses=3), b"refused the question: 500 b'no room'", 2),
                                  (dict(dies=True), b"did not get ready, exit code 3", 0)):
            with self.subTest(how):
                self.ask("llama.cpp", code=1, **how)
                self.assertIn(words, self.done.stderr)
                self.assertEqual(whole, sum("decode_tps" in m for m, *_ in self.parts))
                self.assertIn(b"cannot load the file" if how.get("dies") else b"listening on", self.done.stderr)       # its own words are never lost

    @unittest.skipUnless(BOX, "needs the nc of toybox or busybox, which ends when the server does")
    def test_llama_server_from_the_shell(self):
        """The same for a phone, which has a shell and no Python."""
        has = subprocess.run([BOX, "--list"] if "busybox" in BOX else [BOX], stdout=subprocess.PIPE, universal_newlines=True).stdout.split()
        for name in {"nc", "sed", "tr", "wc", "tail", "printf", "sleep"} & {"nc", *has}:
            (self.root / name).symlink_to(BOX)
        # Not every shell has a printf of its own, and a program takes no word longer than 128 KB.
        shell = shutil.which("mksh") or "/bin/sh"
        (self.root / "sh").write_text("#!/bin/sh\nexec " + shell + " -c 'printf() { env printf \"$@\"; }; . \"$0\"' \"$@\"\n")
        (self.root / "sh").chmod(0o755)
        hard = 'A \\ and a "word",\ta tab, 100% of $HOME\n\n\u00e9 `x` \\n.\n'
        for question in (QUESTION, hard, hard[:-1], "\r\n", "Read this. " * 20000):
            with self.subTest(question[:9]):
                (self.root / "question.txt").write_bytes(question.encode())
                told = self.ask("llama.cpp", platform="android-arm64")
                self.whole()
                self.assertEqual([None] * 3, self.outside)
                self.assertEqual([dict(messages=[dict(role="user", content=question)], max_tokens=32, temperature=0, cache_prompt=False, stream=False,
                                       chat_template_kwargs=dict(enable_thinking=False))] * 3, told["bodies"])
        words = " ".join(told["argv"])
        self.assertNotIn("--no-warmup", told["argv"])
        for word in ("-np 1", "--no-cache-prompt", "--cache-ram 0", "--ctx-checkpoints 0", "-m a model", "-c 640", "-t 4 -tb 4", "--device none -ngl 0", "--spec-type none",
                     "--host 127.0.0.1", "--offline", "--no-context-shift", "--jinja", "--reasoning-format none"):
            self.assertIn(word, words)
        self.assertNotIn("--thinking", words)
        self.assertEqual(str(self.root), told["libraries"])
        self.assertIn(b"n_ctx_slot = 768", self.done.stderr)
        self.ask("llama.cpp", dict(TOLD, draft=True, draft_kind="model"), replies=1, platform="android-arm64")
        self.whole(1)
        self.assertIn("-md a draft --spec-type draft-simple", " ".join(json.loads(self.told.read_text())["argv"]))
        # A launch that did not go well does not end well, as on a computer.
        for how, code, words, whole in ((dict(cached=5), -9, b"took tokens of reply 2 from a cache", 1), (dict(refuses=3), -9, b"reply 3 was refused: HTTP/1.0 500", 2),
                                        (dict(dies=True), 3, b"cannot load the file", 0), (dict(leaves=2), 4, b"reply 2 was refused", 1)):
            with self.subTest(how):
                self.ask("llama.cpp", code=code, platform="android-arm64", **how)      # ends only when nothing of it is left
                self.assertIn(words, self.done.stderr + self.done.stdout)
                self.assertEqual(whole, sum("decode_tps" in m for m, *_ in self.parts))
        self.assertEqual([], [p.name for p in Path.cwd().glob("*.in")])
        # Where no pipe can be held open the launch ends at once. Without a word it would wait until its time is over.
        shut = self.root / "shut.sh"
        shut.write_text((HERE / "programs/llama_server_replies.sh").read_text(encoding="utf-8").replace("/proc/self/fd/0", "/no such place"), encoding="utf-8")
        env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"], STANDIN=json.dumps(dict(words=WORDS, told=str(self.told))))
        done = subprocess.run(["sh", str(shut), str(self.root / "llama-server"), "--prompt-file", str(self.root / "question.txt")], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=120)
        self.assertEqual((-9, b""), (done.returncode, done.stdout))
        self.assertIn(b"no pipe can be held open here", done.stderr)

    def clock(self, first, last, end):
        self.assertEqual([dict(first_text_ms=first, last_text_ms=last, texts=4, end_ms=end)] * 3,
                         [{k: round(v, 3) for k, v in clock.items()} for clock in self.outside])

    def test_wait_outside_clocks(self):
        for name, module, cpu, clock in [("litert-lm","litert_lm","cpu",(460,490,490)), ("mlx","mlx_lm","gpu",(470,500,500))]:
            with (self.root / (module + ".py")).open("a") as file:
                file.write("def rest(seconds):\n    said.setdefault('waits', []).append(seconds)\n    passes(seconds)\ntime.sleep = rest\n")
            cache = ["--cache-dir","kept"] if name=="litert-lm" else []
            told = self.ask(name, processor=cpu, extra=["--rest","0.2",*cache])
            self.assertEqual(told["waits"], [.2,.2])
            if cache: self.assertEqual(told["cache"],"kept")
            self.clock(*clock)
            for values, _, _, _ in self.parts:
                self.assertAlmostEqual(values["ttft_ms"],460.)
                self.assertAlmostEqual(values["decode_tps"],100.)

    def test_ort_wait(self):
        from programs import ortgenai_replies as wrapper
        from unittest.mock import patch, Mock
        og, events = Mock(), []
        og.Model.return_value.device_type = "CPU"
        (self.root / "genai_config.json").write_text('{"model":{"eos_token_id":5}}')
        argv = ["ask",str(self.root),"--provider","cpu","--prompt-file",str(self.root/"question.txt"),
                "--tokens","20","--replies","3","--rest","0.2"]
        with patch.dict(sys.modules,onnxruntime_genai=og), patch.object(sys,"argv",argv), patch.dict(os.environ), \
                patch.object(wrapper,"reply",side_effect=lambda *a:events.append("reply")), patch.object(wrapper,"say"), \
                patch.object(wrapper.time,"sleep",events.append), patch.object(sys,"stderr",Mock()):
            wrapper.main()
        self.assertEqual(events, ["reply",.2,"reply",.2,"reply"])

    def test_litert_lm(self):
        """Its numbers are those up to the first token and behind it, whatever its own clocks leave to the reply."""
        same = dict(prefill_tps=round(9 / .46, 3), decode_tps=100., ttft_ms=460.)
        told = self.ask("litert-lm")
        self.whole(**same)
        self.clock(460, 490, 490)
        self.assertEqual([QUESTION] * 3, told.pop("questions"))
        self.assertEqual([dict(tokens=32, thinking=False, closed=True)] * 2 + [dict(tokens=32, thinking=False)], told.pop("conversations"))
        self.assertEqual(dict(log="VERBOSE", file="a model", backend="CPU", threads=4, context=640, cache=":nocache", draft="OFF"), told)
        # It can read a short turn more behind the reply. The question is the first turn, and the reply ends before the last.
        self.ask("litert-lm", again=True)
        self.whole(**same)
        self.clock(460, 490, 690)
        self.ask("litert-lm", idle=True)       # nothing read, at no speed
        self.whole(**same)
        # An older package has other words for the draft, the reply and its turns. It does not time the first token either, which gives an estimate.
        # So does one that says 0 for a time of loading that it did not take.
        for how in dict(older=True, again=True), dict(unloaded=True):
            with self.subTest(how):
                self.assertEqual(False if how.get("older") else "OFF", self.ask("litert-lm", **how)["draft"])
                for m, counts, _, notes in self.parts:
                    self.assertEqual((None, 56.25, 160., None, []), (m["prefill_tps"]["low"], round(m["prefill_tps"]["high"], 3), round(m["ttft_ms"]["low"], 3), m["ttft_ms"]["high"], notes))
        # One that does not say which of its turns is the question has no speed. That of the last turn could be another one's.
        self.ask("litert-lm", strange=True, again=True)
        self.assertEqual([({}, dict(reply_tokens=4), "".join(WORDS), ["The program does not say enough to tell the speeds up to the first token and behind it."])] * 3, self.parts)
        told = self.ask("litert-lm", dict(draft=True), "gpu", replies=1)
        self.whole(1, **same)
        self.assertEqual(("GPU", None, None, "ON", None), (told["backend"], told["threads"], told["context"], told["draft"], told["conversations"][0]["thinking"]))

    def test_mlx(self):
        """The first token has no text yet, and mlx-lm divides all tokens by the time of the steps behind the first."""
        same = dict(tokens=5, prefill_tps=round(9 / .42, 3), decode_tps=100., ttft_ms=460.)
        told = self.ask("mlx", dict(TOLD, kv_cache=4), "gpu")
        self.whole(**same)
        self.clock(470, 500, 500)
        self.assertEqual(["a model"], told["loaded"])
        self.assertEqual([dict(messages=[dict(role="user", content=QUESTION)], more=dict(enable_thinking=False), open=True)] * 3, told["templates"])
        self.assertEqual([dict(max_tokens=32, kv_bits=4, model="model of a model", prompt=[1, 2, 3])] * 3, told["options"])
        # One token has no speed behind it.
        self.ask("mlx", processor="gpu", replies=1, tokens=1)
        self.assertEqual([None], self.outside)
        self.assertEqual([({"prefill_tps", "ttft_ms"}, dict(prompt_tokens=9, reply_tokens=1), [])], [(set(m), counts, notes) for m, counts, _, notes in self.parts])
        told = self.ask("mlx", dict(draft=True), "gpu", replies=1)
        self.whole(1, **same)
        self.assertEqual((["a model", "a draft"], {}, "model of a draft"), (told["loaded"], told["templates"][0]["more"], told["options"][0]["draft_model"]))


if __name__ == "__main__":
    unittest.main()

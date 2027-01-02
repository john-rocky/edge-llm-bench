"""Ask stand-ins through the five chat paths. No program, network or model file is needed."""
import concurrent.futures
import contextlib
import copy
import datetime
import errno
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import signal
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
import urllib.error
from unittest.mock import call, patch, MagicMock, Mock

import answer_check as check
import answers
from answers import asked, compare, maths, right_answers, selected

HUB_FILES = answers.model_bits.hub_files
KIND = answers.kind


class Tokens:
    """A tokenizer whose one token is the whole reply."""
    eos_token_ids = {0}

    def __init__(self, template=None):
        self.apply_chat_template, self.text = template, ""

    detokenizer = property(lambda self: Tokens())

    def add_token(self, token):
        self.text += token

    def finalize(self):
        pass


class Batch:
    """mlx-lm's batch: it gives every running reply one token a step, and the replies end after a different number of steps."""

    def __init__(self, test, max_tokens, stop_tokens, completion_batch_size, prefill_batch_size):
        test.assertEqual((max_tokens, stop_tokens, completion_batch_size, prefill_batch_size), (2048, [[0]], 8, 1))
        self.test, self.running, self.count = test, {}, 0

    def insert(self, prompts):
        prompt, = prompts
        self.count += 1
        self.running[self.count] = [prompt, 1 + self.count % 3]
        self.test.most["mlx-swift"] = max(len(self.running), self.test.most.get("mlx-swift", 0))
        return [self.count]

    def next_generated(self):
        out = []
        for uid, state in list(self.running.items()):
            state[1] -= 1
            if state[1]:
                out.append(SimpleNamespace(uid=uid, token="", finish_reason=None))
            elif len(state) == 2:
                text, cut = self.test.reply(state[0])
                out.append(SimpleNamespace(uid=uid, token=text, finish_reason="length" if cut else None))
                if cut:
                    del self.running[uid]
                else:
                    self.running[uid] = [state[0], 1, "said"]
            else:
                del self.running[uid]
                out.append(SimpleNamespace(uid=uid, token="<end>", finish_reason="stop"))
        return out

    def close(self):
        self.running.clear()


class Nvidia(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "the stand-in is a shell script")
    def test_nvidia_smi(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, PATH=folder):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            self.assertIsNone(maths.nvidia_card())
            tool = Path(folder) / "nvidia-smi"
            tool.write_text("""#!/bin/sh
test "$2" = --format=csv,noheader || exit 1
case "$1" in
    --query-gpu=name) echo 'NVIDIA L4'; echo 'Tesla T4' ;;
    --query-gpu=index,name) echo '0, NVIDIA L4'; echo '1, Tesla T4' ;;
    --query-gpu=uuid,name) echo 'GPU-abcdef12-1234-1234-1234-123456789abc, NVIDIA L4'
                           echo 'GPU-abcdef34-1234-1234-1234-123456789abc, Tesla T4' ;;
    *) exit 1 ;;
esac
""")
            tool.chmod(0o755)
            self.assertIsNone(maths.nvidia_card())
            for visible, name in (("1", None), ("GPU-abcdef34-1234-1234-1234-123456789abc", "Tesla T4"),
                                  ("GPU-abcdef1", "NVIDIA L4"), ("GPU-9999", None),
                                  ("GPU-abcdef", None), ("2", None), ("0,1", None), ("", None), ("-1", None)):
                with self.subTest(visible=visible), patch.dict(os.environ, CUDA_VISIBLE_DEVICES=visible):
                    self.assertEqual(maths.nvidia_card(), name)
            tool.write_text("#!/bin/sh\necho '0, NVIDIA L4'\necho '1, NVIDIA L4'\n")
            for visible, name in (("1", "NVIDIA L4"), ("2", None)):
                with self.subTest(visible=visible), patch.dict(os.environ, CUDA_VISIBLE_DEVICES=visible):
                    self.assertEqual(maths.nvidia_card(), name)
            for script, name in (("echo 'NVIDIA L4'", "NVIDIA L4"), ("echo 'NVIDIA L4'; exit 1", None),
                                 ("echo 'NVIDIA made up'", None), ("exit 0", None)):
                tool.write_text(f"#!/bin/sh\n{script}\n")
                self.assertEqual(maths.nvidia_card(), name)


class Answers(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.out = self.root / "work"
        self.results = self.root / "results/school-maths"
        self.pairs = maths.questions(300)
        self.gold = dict(self.pairs)
        self.prompts = []
        self.version = "1.0"
        self.stop = None
        self.clock = 0
        self.cost = 0
        self.kind = "qwen3"
        self.at_once, self.most, self.lock = 0, {}, threading.Lock()
        self.fewer, self.trained = 1, 40960
        self.files = [self.file(rt, "Small-1B", rt) for rt in check.ASK]
        self.lines = []
        self.smi = MagicMock(return_value="")
        stack.enter_context(patch.dict(os.environ))
        os.environ.pop("CUDA_VISIBLE_DEVICES", None)
        self.standins(stack)
        self.clear()
        self.addCleanup(self.clear)

    def standins(self, stack):
        for obj, name, value in (
            (maths, "RESULTS", self.results), (asked, "ROOT", str(self.root)),
            (maths, "computer", lambda: ("Linux x86_64", "Intel Xeon E5-2620 v3")), (maths, "room", lambda *a: 4096),
            (maths.subprocess, "check_output", self.smi),
            (answers.model_bits, "hub_files", MagicMock(side_effect=ConnectionError("no network here"))),
            (answers, "kind", lambda runtime, path: self.kind), (answers, "installed", lambda rt: "program"), (compare, "this_computer", lambda: compare.DEVICE),
            (answers.model_list, "compiled_ids", lambda: {}), (compare, "memory_bytes", lambda: 10**10),
            (compare, "source_of", lambda f: self.root), (answers, "page_lines", lambda results=None: self.lines),
            (answers.model_list, "load", lambda: {"models": [{"files": self.files}]}),
            (answers, "selected", lambda args: [dict(f) for f in self.files if not args.runtime or f["runtime"] in args.runtime]),
            (check.importlib.metadata, "version", lambda _: self.version), (check, "llama_version", lambda _: "version: 1.0 (build 1234, commit 1a2b3c4d5)"),
            (check, "reply_tokens", lambda c: 2048 if c.cut else 3),
            (check.socket, "socket", MagicMock()), (check.urllib.request, "urlopen", self.urlopen),
            (check.subprocess, "Popen", MagicMock()), (maths.time, "monotonic", lambda: self.clock),
        ):
            stack.enter_context(patch.object(obj, name, value))
        check.socket.socket.return_value.__enter__.return_value.getsockname.return_value = ("localhost", 1234)
        check.subprocess.Popen.return_value.poll.return_value = None
        mlx = SimpleNamespace(core=SimpleNamespace(cpu="cpu", gpu="gpu", set_default_device=lambda device: None))
        tok = Tokens(self.template)
        lm = SimpleNamespace(load=lambda *a, **kw: ("model", tok), stream_generate=self.generate)
        batches = SimpleNamespace(BatchGenerator=lambda model, **kw: Batch(self, **kw))
        lite = SimpleNamespace(Backend=SimpleNamespace(CPU=lambda: "cpu", GPU=lambda: "gpu"),
                               Engine=self.engine, SamplerConfig=dict, ThinkingConfig=dict)
        stack.enter_context(patch.dict(sys.modules, {"litert_lm": lite, "mlx_lm": lm, "mlx_lm.generate": batches,
                                                    "mlx": mlx, "mlx.core": mlx.core}))

    def clear(self):
        asked.counted.cache_clear()
        asked._load.cache_clear()
        asked.checked.cache_clear()

    def file(self, runtime, model, name):
        return dict(runtime=runtime, model=model, ref=("org/repo/" + name).rstrip("/"), repo="org/repo", file=name,
                    bytes=10**9, sha256=hashlib.sha256(name.encode()).hexdigest())

    def reply(self, prompt):
        if self.stop == len(self.prompts):
            raise KeyboardInterrupt
        self.prompts.append(prompt)
        self.clock += self.cost
        return "#### " + self.gold[prompt], prompt == self.pairs[0][0]

    def engine(self, path, backend, max_num_tokens, enable_benchmark):
        self.assertIn(max_num_tokens, (4096, 3072))
        self.assertTrue(enable_benchmark)
        return contextlib.nullcontext(SimpleNamespace(create_conversation=self.chat))

    def chat(self, sampler_config, thinking_config):
        self.assertEqual(sampler_config, dict(top_k=1, temperature=0))
        self.assertEqual(thinking_config, dict(enable_thinking=False))

        def stream(prompt, max_output_tokens):
            self.assertEqual(max_output_tokens, 2048)
            text, chat.cut = self.reply(prompt)
            yield dict(content=[dict(type="text", text=text)])

        chat = SimpleNamespace(send_message_stream=stream)
        return contextlib.nullcontext(chat)

    def template(self, messages, add_generation_prompt, enable_thinking):
        self.assertEqual((add_generation_prompt, enable_thinking), (True, False))
        return messages[0]["content"]

    def generate(self, model, tok, prompt, max_tokens):
        self.assertEqual(max_tokens, 2048)
        text, cut = self.reply(prompt)
        yield SimpleNamespace(text=text, finish_reason="length" if cut else "stop")

    def urlopen(self, req, timeout):
        if isinstance(req, str):
            said = {"props": self.props(), "models": dict(data=[dict(meta=dict(n_ctx_train=self.trained))])}.get(req.rpartition("/")[2])
            return io.StringIO(json.dumps(said)) if said else contextlib.nullcontext(SimpleNamespace(status=200))
        self.assertEqual(timeout, 1800 if self.rooms()[0] == 1 else 3600)
        body = json.loads(req.data)
        self.assertEqual((body["temperature"], body["max_tokens"], body["chat_template_kwargs"]["enable_thinking"]), (0, 2048, False))
        with self.lock:
            self.at_once += 1
            self.most["llama.cpp"] = max(self.at_once, self.most.get("llama.cpp", 0))
        threading.Event().wait(0.002 * (len(self.prompts) % 3))  # the replies end in another order
        with self.lock:
            text, cut = self.reply(body["messages"][0]["content"])
            self.at_once -= 1
        choice = dict(message=dict(content=text), finish_reason="length" if cut else "stop")
        return io.StringIO(json.dumps(dict(choices=[choice], usage=dict(completion_tokens=3))))

    def rooms(self):
        """What llama-server was started with: how many questions at a time, and the memory for all of them."""
        argv = list(map(str, check.subprocess.Popen.call_args.args[0]))
        return tuple(int(argv[argv.index(flag) + 1]) for flag in ("-np", "-c"))

    def props(self):
        rooms, context = self.rooms()
        return dict(total_slots=rooms, default_generation_settings=dict(n_ctx=min(context // rooms // self.fewer, self.trained)))

    def command(self, *args, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(output):
            result = answers.main([*args, "--out", str(self.out)])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def pin_mlx(self, *pins):
        listed = self.root / "tracked-models.json"
        listed.write_text(json.dumps({"models": [{"files": self.files}]}))
        table = self.root / "public-files.tsv"
        columns = answers.public_files.COLUMNS
        with table.open("w") as out:
            out.write("\t".join(columns) + "\n")
            for pin in pins:
                out.write("\t".join(pin.get(c, "-") for c in columns) + "\n")
        for module, name, path in ((answers.model_list, "LIST", listed), (answers.public_files, "TABLE", table)):
            change = patch.object(module, name, path)
            change.start()
            self.addCleanup(change.stop)

    def test_a_chat_template_without_the_switch_gets_a_closed_thought(self):
        """Qwen/Qwen3-1.7B-MLX-4bit drops enable_thinking=False without a word: 300 of 300 replies began with a thought."""
        prompts = []

        def generate(model, tok, prompt, max_tokens):
            prompts.append(prompt)
            yield SimpleNamespace(text="#### 7" if prompt.endswith(check.NO_THOUGHT) else "<think>\nOkay, let me see.", finish_reason="stop")

        tok = SimpleNamespace(apply_chat_template=self.template, encode=lambda text, add_special_tokens: text)
        lm = SimpleNamespace(load=lambda *a, **kw: ("model", tok), stream_generate=generate)
        with patch.dict(sys.modules, {"mlx_lm": lm}), contextlib.redirect_stderr(io.StringIO()) as words:
            _, out = check.ask_mlx(self.root, SimpleNamespace(trust_remote_code=False), [("one", 7), ("two", 7)])
        self.assertEqual([x["text"] for x in out], ["#### 7", "#### 7"])
        self.assertEqual(prompts, ["one", "one" + check.NO_THOUGHT, "two" + check.NO_THOUGHT])
        self.assertEqual(words.getvalue().count("no switch for the thought"), 1)

    def test_questions_asked_together_get_the_closed_thought_from_the_first_one(self):
        begun, asked_so = [], []

        def generate(model, tok, prompt, max_tokens):
            for text in ("<th", "ink>\nOkay", ", let me see."):
                begun.append((prompt, text))
                yield SimpleNamespace(text=text, finish_reason=None)

        def insert(prompts):
            asked_so.extend(prompts)
            return batch.insert([p.removesuffix(check.NO_THOUGHT) for p in prompts])

        tok, batch = Tokens(self.template), Batch(self, 2048, [[0]], 8, 1)
        tok.encode = lambda text, add_special_tokens: text
        modules = {"mlx_lm": SimpleNamespace(load=lambda *a, **kw: ("model", tok), stream_generate=generate),
                   "mlx_lm.generate": SimpleNamespace(BatchGenerator=lambda model, **kw: SimpleNamespace(
                       insert=insert, next_generated=batch.next_generated, close=batch.close))}
        with patch.dict(sys.modules, modules), contextlib.redirect_stderr(io.StringIO()) as words:
            _, out = check.ask_mlx(self.root, SimpleNamespace(trust_remote_code=False, together=8), iter(self.pairs[:9]))
        self.assertEqual(begun, [(self.pairs[0][0], "<th"), (self.pairs[0][0], "ink>\nOkay")])
        self.assertEqual(asked_so, [q + check.NO_THOUGHT for q, _ in self.pairs[:9]])
        self.assertEqual([reply["text"] for reply in out], ["#### " + v for _, v in self.pairs[:9]])
        self.assertEqual(words.getvalue().count("no switch for the thought"), 1)

    def test_later_thoughts_in_one_batch_are_each_asked_again_alone(self):
        lm = sys.modules["mlx_lm"]
        _, tok = lm.load()
        tok.encode = lambda text, add_special_tokens: text
        args = SimpleNamespace(trust_remote_code=False, together=8)
        questions = [("one", 1), ("two", 2), ("three", 3)]
        closed = check.NO_THOUGHT
        replies = {"one": ("1", False), "two": (" <think>9", True), "three": ("<think>8", False),
                   "two" + closed: ("2", False), "three" + closed: ("3", True)}
        saved = []
        with patch.object(self, "reply", side_effect=replies.__getitem__), \
                patch.object(lm, "stream_generate", wraps=lm.stream_generate) as alone, contextlib.redirect_stderr(io.StringIO()):
            _, out = check.ask_mlx(self.root, args, iter(questions), 2048, receive=saved.append)
        self.assertEqual([call.args[2] for call in alone.call_args_list], ["one", "two" + closed, "three" + closed])
        self.assertEqual(saved, [dict(text="1", full=False), dict(text="2", full=False), dict(text="3", full=True)])
        self.assertEqual(out, saved)

    def test_mlx_missing_asks_for_each_pinned_folder_once(self):
        rev, old = "a" * 40, "b" * 40
        folder = dict(self.file("mlx-swift", "Small-1B", ""), revision=rev)
        self.files = [folder]
        first, second, earlier = "1" * 64, "2" * 64, "3" * 64
        self.pin_mlx(*(dict(sha256=sha, repository=folder["repo"], revision=r, grade=grade, since="2026-12-01",
                            file=f"model-0000{i}-of-00002.safetensors")
                       for i, (sha, r, grade) in enumerate(((first, rev, "1"), (second, rev, "1"),
                                                         (first, old, "1"), (earlier, rev, "3")), 1)))
        self.lines = [self.line(dict(folder, sha256=sha, file=name))
                      for sha, name in ((first, rev), (second, ""), (first, old), (earlier, ""))]
        text = self.command("--missing", "--backend", "gpu", "--dry-run")
        self.assertIn("mlx-swift: 2 left out: no public download with a known size", text)
        self.assertEqual(text.count(folder["sha256"][:12]), 1)

    def test_linux_lists_mlx_only_with_mlx_lm(self):
        mlx = self.files[-1]
        self.lines = [self.line(mlx)]
        inventory = self.root / "inventory.json"
        plan = self.root / "plan.json"
        plan.write_text(json.dumps(mlx))
        with patch.object(compare, "this_computer", return_value="windows"):
            self.assertIn("MLX is not supported on Windows", self.command("--missing", "--dry-run"))
        with patch.object(compare, "this_computer", return_value="linux-cpu"):
            with patch.object(answers, "installed", return_value=None):
                why = "mlx-lm is missing (docs/right-answers.md)"
                self.assertIn("1 left out: " + why, self.command("--missing", "--dry-run"))
                self.command("--missing", "--inventory", str(inventory))
                self.assertEqual(json.loads(inventory.read_text()), [])
                self.assertIn(why, self.command("--missing", "--file-plan", str(plan), "--dry-run", code=2))
            self.assertIn(mlx["sha256"][:12], self.command("--missing", "--dry-run"))
            self.command("--missing", "--inventory", str(inventory))
            entry, = json.loads(inventory.read_text())
            self.assertEqual(entry["sha256"], mlx["sha256"])
            self.command("--missing", "--file-plan", str(plan), "--dry-run")
            self.command("small", "--runtime", "mlx-swift", "--backend", "cpu", "--questions", "3")
            self.smi.assert_not_called()
            self.smi.return_value = "NVIDIA L4\n"
            self.command("small", "--runtime", "mlx-swift")
            path, = self.results.glob("*/*.jsonl")
            record = maths.checked(path.read_bytes(), {mlx["sha256"]})
            self.assertEqual((record["backend"], record["machine"]), ("gpu", "NVIDIA L4"))

    def test_short_mlx_check_sets_its_device_before_loading(self):
        core = sys.modules["mlx.core"]
        mlx_lm = sys.modules["mlx_lm"]
        for backend in ("cpu", "gpu", None):
            with self.subTest(backend=backend), patch.object(core, "set_default_device") as set_device:
                args = SimpleNamespace(trust_remote_code=False)
                if backend:
                    args.backend = backend

                def load(*_args, **_kwargs):
                    if backend:
                        set_device.assert_called_once_with(getattr(core, backend))
                    else:
                        set_device.assert_not_called()
                    return None, None

                with patch.object(mlx_lm, "load", load):
                    check.ask_mlx(self.root, args, questions=())

    def test_mac_mlx_uses_a_publishable_hash(self):
        folder = self.root / "model"
        folder.mkdir()
        weight = folder / "model.safetensors"
        weight.write_bytes(b"weights")
        (folder / "config.json").write_text("{}")
        key = check.content_key(folder)
        # The local folder is already selected. Its published name has no file component.
        rev, older = "a" * 40, "b" * 40
        file = dict(self.file("mlx-swift", "Small-1B", ""), sha256=key, revision=rev)
        self.files = [file]
        digest = check.sha256(weight)
        self.pin_mlx(dict(sha256=digest, repository=file["repo"], revision=rev, grade="1",
                          since="2026-12-01", file=weight.name))
        known = {key, digest}
        for revision, expected in ((rev, digest), (older, key)):
            with self.subTest(revision=revision), patch.object(maths, "known_files", return_value=known), \
                    patch.object(answers, "selected", return_value=[dict(file, file=folder.name, revision=revision)]):
                self.command("small", "--backend", "gpu")
                path, = self.results.glob("*/*.jsonl")
                record = maths.checked(path.read_bytes(), known)
                self.assertEqual(record["sha256"], expected)
                self.assertEqual("sha256_of" in record, expected != key)
                path.unlink()

    def test_nightly_plan_names_the_actual_distribution_and_keeps_its_records_separate(self):
        plan = self.root / "plan.json"
        lite = self.files[0]
        self.assertEqual(lite["runtime"], "litert-lm")
        plan.write_text(json.dumps(dict(lite, source_directory=str(self.root))))
        nightly_results = self.root / "nightly"
        def version(package):
            if package == "litert-lm-api-nightly":
                return "0.22.0.dev1"
            raise check.importlib.metadata.PackageNotFoundError(package)

        with patch.object(check.importlib.metadata, "version", side_effect=version), \
                patch.object(compare, "verified_source", return_value=True):
            flags = ("--missing", "--file-plan", str(plan), "--results", str(nightly_results))
            self.command(*flags, "--nightly", "0.22.0.dev2", code=2)
            self.assertEqual(self.prompts, [])
            self.command(*flags, "--nightly", "0.22.0.dev1")
        path, = nightly_results.glob("*/*.jsonl")
        record = maths.checked(path.read_bytes(), {lite["sha256"]})
        self.assertEqual(record["engine"], "litert-lm-api-nightly 0.22.0.dev1")
        self.assertFalse(list(self.results.glob("*/*.jsonl")))

    def test_full_runs_and_cut(self):
        text = self.command("small")
        self.assertEqual(self.prompts, [p for p, _ in self.pairs] * 3)
        self.assertEqual(text.count("299 of 300 right, 1 reply cut"), 3)
        self.assertEqual(text.count("no difference was seen (95 % interval"), 3)
        self.assertEqual(set(asked.counted()), set(check.ASK))
        for runtime, entries in asked.counted().items():
            record = entries[0]["record"]
            self.assertEqual(record["right"], "0" + "1" * 299)
            self.assertEqual(record["cut_replies"], [0])
            self.assertEqual(record["questions"]["sha256"], maths.SHA)
            self.assertEqual(record["said"], [v for _, v in self.pairs])
            self.assertFalse({"reply", "replies", "text", "numbers"} & record.keys())
            self.assertEqual(len((self.root / record["path"]).read_bytes().splitlines()), 1)
            file = next(f for f in self.files if f["runtime"] == runtime)
            work = maths.progress_path(file, self.out)
            self.assertIn(str(work), text)
            _, *rows = map(json.loads, work.read_bytes().splitlines())
            self.assertEqual([row["text"] for row in rows], ["#### " + v for _, v in self.pairs])

    def test_eight_questions_at_a_time(self):
        text = self.command("small", "--together")
        begun_alone = self.pairs[0][0]
        self.assertEqual(sorted(self.prompts), sorted([begun_alone, *[p for p, _ in self.pairs] * 3]))
        self.assertEqual(self.most, {"llama.cpp": 8, "mlx-swift": 8})
        self.assertEqual(text.count("299 of 300 right, 1 reply cut"), 3)
        self.assertEqual(text.count("one question at a time"), 1)
        for runtime, entries in asked.counted().items():
            record, at_a_time = entries[0]["record"], 1 if runtime == "litert-lm" else 8
            self.assertEqual(record["how"], maths.HOW if at_a_time == 1 else maths.HOW + " 8 questions at a time.")
            self.assertEqual((record["right"], record["cut_replies"]), ("0" + "1" * 299, [0]))
            self.assertEqual(record["said"], [v for _, v in self.pairs])
            file = next(f for f in self.files if f["runtime"] == runtime)
            self.assertEqual("8-at-a-time" in record["path"], at_a_time == 8)
            _, *rows = map(json.loads, maths.progress_path(file, self.out, at_a_time).read_bytes().splitlines())
            self.assertEqual([row["text"] for row in rows], ["#### " + v for _, v in self.pairs])
            published = {k: v for k, v in record.items() if k != "path"}
            maths.checked(maths.line(published).encode(), {file["sha256"]})
            with self.assertRaises(ValueError):
                maths.checked(maths.line(dict(published, runtime="litert-lm", how=maths.HOW_TOGETHER)).encode(), {file["sha256"]})

    def test_llama_requires_text_but_accepts_an_empty_string(self):
        def ask(message):
            choice = dict(message=message, finish_reason="stop")
            response = io.StringIO(json.dumps(dict(choices=[choice], usage=dict(completion_tokens=1))))
            ready = contextlib.nullcontext(SimpleNamespace(status=200))
            args = SimpleNamespace(llama_server="server", threads=4, backend="cpu")
            with patch.object(check.urllib.request, "urlopen", side_effect=[ready, response]):
                return check.ask_llama(self.root, args, self.pairs[:1])[1]

        for message in ({}, None, {"content": None}, {"content": 0}, {"content": ["text"]}):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, "without text"):
                ask(message)
        self.assertEqual(ask({"content": ""})[0]["text"], "")

    def test_finished_llama_replies_before_an_error_are_saved_in_order(self):
        file = next(f for f in self.files if f["runtime"] == "llama.cpp")
        actual_reply = self.reply

        def reply(prompt):
            if prompt == self.pairs[2][0]:
                raise RuntimeError("third reply failed")
            return actual_reply(prompt)

        wait = check.concurrent.futures.wait
        with patch.object(self, "reply", side_effect=reply), \
                patch.object(check.concurrent.futures, "wait", side_effect=lambda running, **_: wait(running)):
            self.assertIn("third reply failed", self.command("small", "--runtime", "llama.cpp", "--together", code=2))
        path = maths.progress_path(file, self.out, maths.TOGETHER)
        self.assertTrue(path.is_file())
        self.assertEqual([json.loads(line)["text"] for line in path.read_text().splitlines()[1:]],
                         ["#### " + answer for _, answer in self.pairs[:2]])

    def test_finished_mlx_replies_before_an_error_are_delivered_in_order(self):
        class Text(Tokens):
            def add_token(self, token):
                if token == "broken":
                    raise RuntimeError("third reply failed")
                self.text = token

        class Tokenizer:
            detokenizer = property(lambda self: Text())

        ids = iter(range(3))
        parts = [SimpleNamespace(uid=n, token=value, finish_reason="length")
                 for n, value in ((1, "second"), (2, "broken"), (0, "first"))]
        batch = SimpleNamespace(insert=lambda prompts: [next(ids)], next_generated=lambda: parts, close=lambda: None)

        replies = []
        with self.assertRaisesRegex(RuntimeError, "third reply failed"):
            for reply in check.mlx_together(batch, Tokenizer(), str, self.pairs[:3], 8):
                replies.append(reply["text"])
        self.assertEqual(replies, ["first", "second"])

    def test_a_kind_not_asked_both_ways_is_asked_one_by_one(self):
        self.kind = "qwen3 experts"
        text = self.command("small", "--together")
        self.assertEqual(text.count("one question at a time"), 3)
        self.assertEqual(self.most, {"llama.cpp": 1})
        self.assertEqual({e["record"]["how"] for entries in asked.counted().values() for e in entries}, {maths.HOW})
        text = self.command("small", "--runtime", "mlx-swift", "--together", "--kinds", "lfm2,qwen3 experts")
        self.assertNotIn("one question at a time", text)
        self.assertEqual(self.most, {"llama.cpp": 1, "mlx-swift": 8})

    def test_a_file_whose_kind_cannot_be_read_does_not_end_the_run(self):
        here, asked_so = dict(self.files[1], source_directory=self.root), SimpleNamespace(together=True, kinds=None)
        self.assertEqual(answers.together(here, asked_so), 8)
        for error in (TypeError("no name"), AttributeError("a list"), struct.error("unpack requires a buffer of 8 bytes")):
            with patch.object(answers, "kind", side_effect=error):
                self.assertEqual(answers.together(here, asked_so), 1)
        with patch.object(answers, "kind", side_effect=error):
            self.assertEqual(self.command("small", "--together").count("one question at a time"), 3)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as said:
            answers.main(["small", "--kinds", "qwen3"])
        self.assertIn("--kinds goes with --together", said.getvalue())

    def test_eight_at_a_time_stop_and_continue(self):
        for runtime in ("llama.cpp", "mlx-swift"):
            with self.subTest(runtime=runtime):
                self.prompts, self.stop = [], 100
                file = next(f for f in self.files if f["runtime"] == runtime)
                args = ("small", "--runtime", runtime, "--together")
                self.command(*args, code=130)
                _, *rows = maths.progress_path(file, self.out, 8).read_bytes().splitlines()
                self.assertTrue(80 <= len(rows) <= 100, len(rows))
                self.assertEqual([json.loads(row)["text"] for row in rows], ["#### " + v for _, v in self.pairs[:len(rows)]])
                self.stop = None
                self.assertIn(f"{len(rows)} replies already saved", self.command(*args))
                self.assertEqual(asked.counted()[runtime][0]["record"]["right"], "0" + "1" * 299)

    def test_a_count_is_finished_the_way_it_was_begun(self):
        file = next(f for f in self.files if f["runtime"] == "llama.cpp")
        for first, then, at_a_time in ((["--together"], [], 1), ([], ["--together"], 8)):
            with self.subTest(first=first):
                self.prompts, self.stop = [], 100
                self.command("small", "--runtime", "llama.cpp", *first, code=130)
                begun = maths.progress_path(file, self.out, 9 - at_a_time)
                before = begun.read_bytes()
                self.prompts, self.stop = [], None
                self.command("small", "--runtime", "llama.cpp", *then)
                self.assertEqual(len(self.prompts), 300)
                self.assertEqual(begun.read_bytes(), before)
                self.assertEqual(len(maths.progress_path(file, self.out, at_a_time).read_bytes().splitlines()), 301)
                for path in self.out.glob("*.work"):
                    path.unlink()

    def test_a_count_begun_one_by_one_goes_on_before_the_kind_is_known(self):
        file = next(f for f in self.files if f["runtime"] == "llama.cpp")
        self.lines, self.kind, self.stop = [self.line(file)], "qwen3 experts", 100
        self.command("--missing", code=130)
        saved = len(maths.progress_path(file, self.out).read_bytes().splitlines()) - 1
        self.assertGreater(saved, 90)
        self.prompts, self.stop, self.cost, away = [], None, 10, iter([None])      # the file has left the disk since
        with patch.object(compare, "source_of", lambda f: next(away, self.root)), patch.object(compare, "fetch_missing"):
            self.assertIn(f"{saved} replies already saved", self.command("--missing", "--together", "--hours", "0.02"))
        self.assertEqual(self.prompts, [p for p, _ in self.pairs[saved:saved + 8]])

    def test_a_server_that_does_not_end_is_killed(self):
        server = check.subprocess.Popen.return_value
        server.wait.side_effect = [check.subprocess.TimeoutExpired("llama-server", 30), 0]
        self.command("small", "--runtime", "llama.cpp", "--together")
        server.kill.assert_called_once_with()

    def test_every_question_has_the_same_room(self):
        self.fewer = 8
        text = self.command("small", "--runtime", "llama.cpp", "--together", code=2)
        self.assertIn("8 rooms of 512 tokens, not 8 of 4096", text)
        self.assertFalse(self.prompts)
        self.fewer, self.trained = 1, 2048    # alone it has no more room either
        self.command("small", "--runtime", "llama.cpp", "--together")
        self.assertEqual(len(self.prompts), 300)

    def test_the_page_prefers_a_count_asked_one_by_one(self):
        self.command("small", "--runtime", "llama.cpp")
        later = MagicMock(wraps=datetime)
        later.date.today.return_value = datetime.date.today() + datetime.timedelta(days=1)
        with patch.object(maths, "datetime", later):
            self.command("small", "--runtime", "llama.cpp", "--together")
        file = next(f for f in self.files if f["runtime"] == "llama.cpp")
        self.assertEqual(len(asked.counted()["llama.cpp"]), 2)
        self.assertEqual(asked.count(self.line(file))["record"]["how"], maths.HOW)

    def test_the_time_of_questions_asked_together(self):
        rows = [dict(seconds=s) for s in (80, *[0] * 7, 8, 0, *[1] * 90)]
        file = self.files[0]
        self.assertEqual(maths.estimate(file, rows, 200), 100 * 8.8)
        self.assertEqual(maths.estimate(file, rows, 200, 8), 100 * 1.78)

    def test_the_kind_stands_in_the_file(self):
        def words(text):
            return struct.pack("<Q", len(text)) + text.encode()
        for experts in (0, 64):
            head = [words("general.architecture") + struct.pack("<I", 8) + words("qwen3moe" if experts else "qwen3"),
                    words("qwen3moe.expert_count" if experts else "qwen3.block_count") + struct.pack("<II", 4, experts or 28)]
            path = self.root / "model.gguf"
            path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(head)) + b"".join(head))
            self.assertEqual(KIND("llama.cpp", path), "qwen3moe experts" if experts else "qwen3")
            path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 7, 1) + words("tensors") + struct.pack("<II", 4, 9))
            with answers.model_bits.local_files([path]) as (named_so,):
                self.assertEqual(answers.model_bits.gguf_facts(answers.model_bits.Cursor(named_so)), (7, {"tensors": 9}))
            (self.root / "config.json").write_text(json.dumps(dict(model_type="gemma4", text_config=dict(num_experts=experts or None))))
            self.assertEqual(KIND("mlx-swift", self.root), "gemma4 experts" if experts else "gemma4")

    def test_only_the_number_used_to_judge_each_reply_is_published(self):
        replies = [("#### 6,000 - 3,000 = 3,000", False), ("#### -1.50 kg", False),
                   ("I don't know.", False), ("#### Step 2\nThe answer is 8.", True)]
        with patch.object(self, "reply", side_effect=replies):
            self.command("small", "--runtime", "litert-lm", "--questions", "4")
        record = json.loads(next(self.out.glob("*.jsonl")).read_bytes())
        self.assertEqual(record["said"], ["3000", "-1.5", "", "8"])
        self.assertEqual(record["no_number"], 1)
        self.assertEqual(record["cut_replies"], [3])

    def test_a_small_decimal_in_a_cut_reply_is_stored_in_plain_form(self):
        file = self.files[0]
        self.gold[self.pairs[0][0]] = "0.00001"
        self.command("small", "--runtime", file["runtime"])
        path, = self.results.glob("*/*.jsonl")
        record = maths.checked(path.read_bytes(), {file["sha256"]})
        self.assertEqual((record["said"][0], record["cut_replies"], record["right"]), ("0.00001", [0], "0" + "1" * 299))

    def test_refuse_an_extracted_answer_with_words(self):
        with patch.object(maths.gsm8k_answer, "extract", return_value="18 eggs"):
            text = self.command("small", "--runtime", "litert-lm", "--questions", "1", code=2)
        self.assertIn("question 1", text)
        self.assertFalse(list(self.out.glob("*.jsonl")))

    @unittest.skipUnless(hasattr(os, "fork"), "needs flock")
    def test_only_one_count_holds_a_work_file_until_publication(self):
        file = dict(self.files[0], source_directory=self.root, estimate=100)
        args = answers.arguments(["small", "--questions", "4", "--out", str(self.out)])
        setup = SimpleNamespace(engine="litert-lm 1.0", backend="cpu", out=self.out)
        pairs = self.pairs[:4]
        reached, release = threading.Event(), threading.Event()
        publish = maths.publish

        def paused_publish(*args):
            if not reached.is_set():
                reached.set()
                if not release.wait(60):
                    raise RuntimeError("test timed out waiting to publish")
            return publish(*args)

        history = MagicMock()
        history.blocked.return_value = False
        with contextlib.redirect_stdout(io.StringIO()), patch.object(maths, "publish", side_effect=paused_publish), \
                concurrent.futures.ThreadPoolExecutor(1) as pool:
            first = pool.submit(maths.measure, file, self.root, setup, pairs, float("inf"))
            try:
                self.assertTrue(reached.wait(60))
                progress = maths.progress_path(file, self.out)
                replies = progress.read_bytes()
                with contextlib.redirect_stderr(io.StringIO()) as errors, patch.object(maths, "previous", wraps=maths.previous) as read:
                    code = answers.run([file], args, float("inf"), self.root, history)
                self.assertEqual(code, 2)
                self.assertIn("Another run is counting this file", errors.getvalue())
                read.assert_not_called()
                history.failed.assert_not_called()
                self.assertEqual(progress.read_bytes(), replies)
                self.assertFalse(list(self.out.glob("*.jsonl")))
            finally:
                release.set()
            result = first.result(60)
        self.assertEqual(result["right"], "0111")
        self.assertEqual(list(self.out.glob("*.work")), [progress])
        path, = self.out.glob("*.jsonl")
        self.assertEqual(json.loads(path.read_text()), result)
        self.command("small", "--runtime", file["runtime"], "--questions", "4")
        with patch.object(maths, "fcntl", None):
            self.command("small", "--runtime", file["runtime"], "--questions", "4")
        self.assertEqual(self.prompts, [prompt for prompt, _ in pairs])
        for number, may in (errno.ENOLCK, True), (errno.EIO, False):
            with patch.object(maths.fcntl, "flock", side_effect=OSError(number, "no")):
                with contextlib.nullcontext() if may else self.assertRaises(OSError), maths.count_lock(progress):
                    pass

    def test_a_work_file_that_another_run_took_away_holds_no_replies(self):
        with patch.object(Path, "exists", return_value=True):     # another run took it away between two looks
            self.assertEqual(maths.previous(self.out / "gone.work", {}), [])

    def test_stop_and_changes(self):
        args = "small", "--runtime", "litert-lm", "--questions", "4"
        self.stop = 2
        self.command(*args, code=130)
        progress = next(self.out.glob("*.work"))
        self.assertEqual(len(progress.read_bytes().splitlines()), 3)
        with progress.open("ab") as out:
            out.write(b'{"text":')
        self.stop = None
        self.assertIn("short run", self.command(*args))
        self.assertEqual(self.prompts, [p for p, _ in self.pairs[:4]])
        first = self.files[0]["sha256"]
        for version, asked_by_now in ("a" * 64, 8), (first, 8):       # the replies of one version stay beside those of another
            self.files[0]["sha256"] = version
            self.assertNotIn("starting again", self.command(*args))
            self.assertEqual(len(self.prompts), asked_by_now)
        progress.rename(maths.progress_path(self.files[0], self.out).with_name(maths.name_of(self.files[0], 1) + ".work"))
        self.command(*args)                                           # and replies saved before the mark was in the name go on
        self.assertEqual(len(self.prompts), 8)
        locked = self.root / "locked"
        (locked / (maths.name_of(self.files[0], 1) + ".work")).mkdir(parents=True)
        with self.assertRaises(OSError):                              # what is there but cannot be read stops the count
            maths.progress_path(self.files[0], locked)
        self.version = "2.0"
        self.assertIn("engine changed", self.command(*args))
        self.assertIn("backend changed", self.command(*args, "--backend", "gpu"))
        with patch.object(maths, "room", return_value=3072):
            self.assertIn("context changed", self.command(*args, "--backend", "gpu"))
        with patch.object(maths, "PROMPT", "QUESTION"):
            self.gold.update(maths.questions(4))
            self.assertIn("prompt", self.command(*args, "--backend", "gpu"))
        self.assertEqual(len(self.prompts), 24)
        self.assertFalse(self.results.exists())

    def test_term_while_listing_files_stops_like_ctrl_c(self):
        def old_handler(*_):
            raise SystemExit("SIGTERM reached the previous handler")

        def during_listing(*_):
            signal.raise_signal(signal.SIGTERM)
            self.fail("planning continued after SIGTERM")

        old = signal.signal(signal.SIGTERM, old_handler)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with patch.object(answers, "page_lines", side_effect=during_listing):
            self.assertEqual(self.command("--missing", code=130), "answers: stopped. Run the same command to continue.\n")
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def test_term_stops_the_server_and_keeps_finished_replies(self):
        def default_term(*_):
            raise SystemExit("SIGTERM ended answers without its stop handler")

        old = signal.signal(signal.SIGTERM, default_term)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        reply = self.reply

        def term_during_reply(prompt):
            if len(self.prompts) == 2:
                signal.raise_signal(signal.SIGTERM)
            return reply(prompt)

        args = ("small", "--runtime", "llama.cpp", "--questions", "4")
        with patch.object(self, "reply", term_during_reply):
            self.assertIn("answers: stopped.", self.command(*args, code=130))
        process = check.subprocess.Popen.return_value
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(30)
        self.assertIs(signal.getsignal(signal.SIGTERM), default_term)
        self.assertIn("2 replies already saved", self.command(*args))
        self.assertEqual(self.prompts, [p for p, _ in self.pairs[:4]])

    def test_compare_files_and_download(self):
        model = dict(name="Small")
        file = self.files[1]
        args = "small", "--set", "w8", "--runtime", "llama.cpp", "--questions", "2"
        source = self.root / file["file"]

        def fetch(f):
            self.assertEqual(f["ref"], file["ref"])
            source.write_bytes(b"llama.cpp")

        with patch.object(answers, "selected", selected), patch.object(compare, "this_computer", return_value="linux-cpu"), \
                patch.object(compare, "resolve_model", return_value=({}, model, {})), \
                patch.object(compare, "select_files", return_value=self.files) as select, \
                patch.object(compare, "source_of", lambda f: self.root if source.exists() else None), \
                patch.object(compare, "fetch_published", fetch):
            self.assertIn("download needed", self.command(*args, "--dry-run"))
            self.assertFalse(source.exists())
            select.assert_called_once_with(model, {}, "w8", {}, "linux-cpu")
            self.assertIn("Downloading", self.command(*args))
            self.assertEqual(self.prompts, [p for p, _ in self.pairs[:2]])

    def test_difference_uses_only_disagreements(self):
        first = dict(ref="one", sha256="a" * 64, right="1" * 300, token_limit=2048)
        second = dict(ref="two", sha256="b" * 64, right="1" * 294 + "000000", token_limit=2048)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            answers.differences([first, second])
        self.assertIn("p = 0.03125", output.getvalue())
        self.assertIn(asked.GAP_WORDS[0], output.getvalue())

    def test_files_with_different_room_are_compared_and_the_line_says_so(self):
        first = dict(ref="one", sha256="a" * 64, right="1" * 300, room="2,048 tokens for the prompt and the reply together", cut_replies=[7, 9], cut=2)
        second = dict(ref="two", sha256="b" * 64, right="1" * 294 + "000000", token_limit=2048, cut_replies=[299], cut=1)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            answers.differences([first, second])
        self.assertIn("p = 0.03125", output.getvalue())
        self.assertTrue(output.getvalue().endswith(
            "; the files had different room for a reply (the first 2,048 tokens for the prompt and the reply together, 2 of 300 replies had not ended; "
            "the second 2,048 tokens for the reply, 1 of 300 replies had not ended), and each count is what the file did under its own condition\n"), output.getvalue())

    def test_empty_replies_count_as_wrong(self):
        replies = [("", False), ("", False), ("#### " + self.pairs[2][1], False), ("", False)]
        with patch.object(self, "reply", side_effect=replies):
            self.command("small", "--runtime", "litert-lm", "--questions", "4")
        record = json.loads(next(self.out.glob("*.jsonl")).read_bytes())
        self.assertEqual(record["right"], "0010")
        self.assertEqual(record["said"], ["", "", self.pairs[2][1], ""])
        _, *rows = map(json.loads, next(self.out.glob("*.work")).read_bytes().splitlines())
        self.assertEqual([row["text"] for row in rows], [reply[0] for reply in replies])

    def test_a_refused_count_retries_only_the_silent_end(self):
        args = "small", "--runtime", "litert-lm"
        good = [("#### " + answer, False) for _, answer in self.pairs[:100]]
        with patch.object(self, "reply", side_effect=good + [(" ", False)] * 200):
            self.assertIn("BrokenFile", self.command(*args, code=2))
        path, = self.out.glob("*.work")
        self.assertEqual(len(path.read_bytes().splitlines()), 101)
        self.assertFalse(list(self.results.glob("*/*.jsonl")))
        self.assertIn("300 of 300 right", self.command(*args))
        self.assertEqual(self.prompts, [q for q, _ in self.pairs[100:]])

    def test_cannot_answer(self):
        args = "small", "--runtime", "litert-lm", "--questions", "4"
        with patch.object(self, "reply", side_effect=[("", False)] * 3) as ask:
            self.assertIn("the program returned no answer", self.command(*args, code=2))
        self.assertEqual(ask.call_count, 3)
        self.assertFalse(list(self.out.glob("*.work")))
        self.assertFalse(list(self.out.glob("*.jsonl")))
        self.assertFalse(self.results.exists())
        with patch.object(self, "reply", side_effect=[("", False), ("", False), KeyboardInterrupt]):
            self.command(*args, code=130)
        with patch.object(self, "reply", return_value=("", False)) as ask:
            text = self.command(*args, code=2)
        self.assertIn("2 replies already saved", text)
        self.assertIn("the program returned no answer", text)
        self.assertEqual(ask.call_count, 1)
        self.assertFalse(list(self.out.glob("*.work")))
        self.command(*args)
        self.assertEqual(self.prompts, [p for p, _ in self.pairs[:4]])

    def line(self, file, speed=1):
        return dict(model=file["model"], arm=file["runtime"], repo=file["repo"], file=file["file"],
                    current=dict(sha256=file["sha256"], decode_tps=speed, arm=file["runtime"], engine="old"))

    def test_schedule_uses_the_mac_launch_agent(self):
        import plistlib
        from cloud_week import schedule
        with patch.object(schedule, "run", return_value=(0, "")), patch.object(Path, "home", return_value=self.root), \
                patch.object(sys, "platform", "darwin"):
            self.command("--missing", "--hours", "8", "--max-gb", "4", "--install-schedule")
            path = self.root / "Library/LaunchAgents/com.edge-llm-bench.answers.plist"
            agent = plistlib.loads(path.read_bytes())
            self.assertEqual(agent["ProgramArguments"][1:], ["answers", "--missing", "--out", str(self.out),
                                                           "--hours", "8.0", "--max-gb", "4.0"])
            self.assertEqual(agent["StartCalendarInterval"], dict(Hour=1, Minute=0))
            self.command("--missing", "--runtime", "mlx-swift", "--install-schedule")
            self.assertEqual(plistlib.loads(path.read_bytes())["ProgramArguments"][-2:], ["--runtime", "mlx-swift"])
            self.assertTrue(agent["StandardErrorPath"].endswith("/answers.log"))
            self.command("--missing", "--remove-schedule")
            self.assertFalse(path.exists())

    def test_a_fresh_file_can_fit_in_less_than_half_an_hour(self):
        file = dict(self.files[0], bytes=700000000)
        self.files, self.lines = [file], [self.line(file)]
        self.command("--missing", "--hours", "0.34")
        self.assertFalse(self.prompts)
        self.command("--missing", "--hours", "0.35")
        self.assertEqual(len(self.prompts), 300)

    def test_queue_keeps_replies_and_resumes_across_weeks(self):
        import linux_answers as linux
        file = self.files[0]
        self.lines = [self.line(file)]
        self.cost = 10
        with patch.object(answers, "page_lines", lambda results: self.lines), \
                patch.object(asked, "checked", return_value=dict.fromkeys(check.ASK)), \
                patch.object(maths, "known_files", return_value={file["sha256"]}), \
                patch.object(linux.History, "expect", autospec=True, side_effect=linux.History.expect) as expect, \
                patch.object(linux.History, "settle", autospec=True, side_effect=linux.History.settle) as settle, \
                contextlib.redirect_stdout(io.StringIO()):
            for name, hours in (("one", "0.76"), ("two", "2")):
                folder = self.root / "out" / (name + "-answers")
                linux.count(folder, ["--hours", hours, "--max-gb", "4"])
                report = linux.export(folder)
                if name == "one":
                    self.assertFalse(report["files"])
                    self.assertEqual(len(self.prompts), 184)
            self.assertEqual(len(self.prompts), 300)
            self.assertEqual((expect.call_count, settle.call_count), (2, 2))
            self.assertTrue(next((self.root / "answers").glob("*.work")).is_file())
            self.assertEqual(len(report["records"]), 1)
            path, = report["files"]
            self.assertEqual(json.loads(report["records"][path])["right"], "0" + "1" * 299)
            (folder / path).write_text('{"reply": "private text"}\n')
            self.assertFalse(linux.export(folder)["records"])

    def test_a_fetched_file_leaves_the_disk_with_its_count_and_no_other_file_does(self):
        import linux_answers as linux
        hub = self.root / "hub"
        file = dict(self.files[0], repo="org/small", revision="a" * 40, file="quants/small-00001-of-00002.gguf", shards=2, estimate=1)
        ours = hub / "models--org--small"
        first, second = (ours / "snapshots" / file["revision"] / name for name in compare.model_list.shards(file))
        here = dict(file, source_directory=str(first.parents[1]))
        beside = hub / "models--org--other/snapshots/b/other.gguf"
        beside.parent.mkdir(parents=True)
        beside.write_text("another count's")
        args = answers.arguments(["--missing", "--hours", "8"])

        def write(*paths):
            for path in paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("model")

        def row(outcome, *planned, killed=False):
            def fetched(f, *_):
                if "source_directory" not in f:     # as a real count does it, to the place that compare.py chooses
                    with patch.object(compare, "download", side_effect=lambda ref, repo, revision, dest, choose: write(*(dest / n for n in choose({})))), \
                            patch.object(compare, "verified_source", side_effect=[False, True]):
                        compare.fetch_published(f)
                write(compare.snapshot(f) / (f["file"] + "_17_4.xnnpack_cache"))
                if outcome:
                    raise outcome
                return dict(right="1")
            history = linux.History(self.root)
            history.expect(planned)
            with patch.object(answers, "measure", side_effect=fetched), patch.object(answers, "summary"), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                answers.run([dict(f) for f in planned], args, 9999, self.root, history)
            if not killed:
                history.settle()
            return history.notes

        with patch.dict(os.environ, HF_HUB_CACHE=str(hub)):
            row(maths.OutOfTime(), file)
            self.assertTrue(first.is_file() and second.is_file())       # the next row goes on with it
            row(None, here)                                             # finds it here, and it is still a count's own
            self.assertFalse(ours.exists())
            for times in (1, 2, 3):
                row(ValueError("broken"), file)
                self.assertEqual(ours.exists(), times < 3)
            write(first)                    # the row that gave up was killed before it removed the file
            (self.root / "fetched.json").write_text(json.dumps({linux.History(self.root).key(file): dict(repository=str(ours), files=[str(first)])}))
            row(None, here)
            self.assertFalse(ours.exists())
            self.version = "2.0"
            row(maths.OutOfTime(), file, killed=True)
            write(second.with_name(f".{second.name}.x1y2"))             # half of a download
            row(None)                                                   # counted elsewhere since
            self.assertFalse(ours.exists())
            row(maths.OutOfTime(), file)
            moved = dict(file, repo="org/renamed")                      # the same content in another place
            row(None, moved)
            self.assertEqual([p.name for p in hub.iterdir()], ["models--org--other"])
            with patch.object(Path, "unlink", side_effect=PermissionError("no")):
                self.assertEqual(row(None, file), [first.name + " could not be removed (PermissionError)."])
                row(maths.OutOfTime(), moved)
            self.assertTrue(first.is_file())
            row(None, moved)                # and the next row removes both
            self.assertEqual([p.name for p in hub.iterdir()], ["models--org--other"])
            write(first)                    # one part was here before any count asked for it
            row(None, file)
            self.assertEqual((first.is_file(), second.exists()), (True, False))
            write(second)
            row(None, here)                 # and now all of it
            self.assertTrue(first.is_file() and second.is_file())
            history = linux.History(self.root)      # a row that was killed before its download
            for path in (first, second):
                path.unlink()
            history.expect([file])
            for path in (first, second):            # then the Hub's own tools came
                path.symlink_to(beside)
            row(None, here)
            self.assertTrue(first.is_symlink() and second.is_symlink())
            (self.root / "fetched.json").write_text('{"cut')
            self.assertIn("unreadable", str(row(None)))
        self.assertEqual(beside.read_text(), "another count's")

    def test_a_slow_reply_does_not_give_a_file_up_while_its_replies_grow(self):
        import linux_answers as linux
        file, grows = dict(self.files[0], estimate=1), [True]
        args = answers.arguments(["--missing", "--hours", "8", "--out", str(self.root)])
        progress = maths.progress_path(file, self.root)

        def slow(*_):
            with progress.open("a") as out:
                out.write("{}\n" * grows[0])
            raise TimeoutError("timed out")
        with patch.object(answers, "measure", side_effect=slow) as measure, \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            def mornings():
                for _ in range(5):
                    answers.run([dict(file)], args, 9999, self.root, linux.History(self.root))
                return measure.call_count
            self.assertEqual(mornings(), 5)
            grows[0] = False
            self.assertEqual(mornings(), 7)     # the last of the five and two more without a new reply

    def test_three_failures_of_one_cause_skip_only_that_file_until_a_change(self):
        import linux_answers as linux
        file = self.files[0]
        args = answers.arguments(["--missing", "--hours", "8"])
        with patch.object(answers, "measure", side_effect=ValueError("private diagnostic")) as measure, \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            def run(f):
                history = linux.History(self.root)
                answers.run([dict(f, estimate=1)], args, 9999, self.root, history)
                return " ".join(history.notes)
            notes = [run(file) for _ in range(5)]
            self.assertEqual(measure.call_count, 3)
            self.assertNotIn("private diagnostic", str(notes))
            self.assertEqual(sum("three times" in note for note in notes), 1)
            self.assertEqual(notes[3:], ["", ""])
            run(dict(file, sha256="d" * 64))
            self.assertEqual(measure.call_count, 4)
            self.version = "2.0"
            run(file)
            self.assertEqual(measure.call_count, 5)

    def test_the_names_of_virtual_machines(self):
        for name, known in (("Apple M1 (Virtual)", True), ("Intel Xeon Processor (Skylake, IBRS)", True), ("Apple M4 Max", True), ("Apple M1 (Mine)", False), ("(Virtual)", False)):
            self.assertEqual(bool(re.fullmatch(maths.WORDS["machine"], name)), known, name)

    def test_only_a_gpu_count_on_linux_asks_for_a_card(self):
        args = SimpleNamespace(backend="cpu", engine="litert-lm 1.0")

        def machine():
            return maths.identity(self.files[0], args, 4096)["machine"]

        self.smi.return_value = "Tesla T4\n"
        self.assertEqual(machine(), "Intel Xeon E5-2620 v3")
        args.backend = "gpu"
        for where in (("macOS", "Apple M4 Max"), ("Windows", "Intel Core")):
            with patch.object(maths, "computer", return_value=where):
                self.assertEqual(machine(), where[1])
        self.smi.assert_not_called()
        self.assertEqual(machine(), "Tesla T4")
        self.assertLessEqual(self.smi.call_args.kwargs["timeout"], 5)
        self.smi.side_effect = check.subprocess.TimeoutExpired("nvidia-smi", 2)
        self.assertEqual(machine(), "Intel Xeon E5-2620 v3")

    def test_the_plan_counts_only_replies_from_the_same_card(self):
        args = "small", "--runtime", "mlx-swift"
        self.smi.return_value = "NVIDIA L4\n"
        self.stop, self.cost = 20, 6
        self.command(*args, code=130)
        self.assertIn("about 28 min", self.command(*args, "--dry-run"))
        self.smi.return_value = "Tesla T4\n"
        self.assertIn("about 30 min", self.command(*args, "--dry-run"))

    def test_a_card_name_starts_the_count_again_and_is_checked(self):
        args = "small", "--runtime", "litert-lm", "--backend", "gpu"
        self.command(*args, "--questions", "3")
        self.smi.return_value = "NVIDIA A100-SXM4-80GB\n"
        self.assertIn("machine changed", self.command(*args))
        self.assertEqual(len(self.prompts), 303)
        path, = self.results.glob("*/*.jsonl")
        known = {self.files[0]["sha256"]}
        record = maths.checked(path.read_bytes(), known)
        self.assertEqual(record["machine"], "NVIDIA A100-SXM4-80GB")
        for name in ("NVIDIA L4", "NVIDIA GeForce RTX 4080 SUPER", "NVIDIA RTX PRO 6000 Blackwell Server Edition",
                     "Tesla T4", "NVIDIA GeForce RTX 5080 Laptop GPU", "NVIDIA H100 80GB HBM3", "NVIDIA A10G",
                     "NVIDIA RTX 4000 SFF Ada Generation", "NVIDIA RTX 6000 Ada Generation", "NVIDIA GH200 480GB", "NVIDIA L40S"):
            with self.subTest(name=name):
                maths.checked(maths.line(dict(record, on="Windows", machine=name)).encode(), known)
        for changes in (dict(backend="cpu"), dict(on="macOS"), dict(machine="NVIDIA"), dict(machine="NVIDIA RTX"),
                        dict(machine="Intel NVIDIA L4"), dict(machine="NVIDIA L4 other"), dict(machine="Tesla T4\n"),
                        dict(machine="NVIDIA A10G other"), dict(machine="NVIDIA RTX 4000 SFF"),
                        dict(machine="NVIDIA L" + "4" * 180), dict(machine="NVIDIA RTX 6000 " + "PRO " * 12 + "Edition")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                maths.checked(maths.line(dict(record, **changes)).encode(), known)

    def test_recount_rejects_bad_scores_extra_fields_and_unknown_files(self):
        self.command("small")
        record = json.loads(next(self.results.glob("*/*.jsonl")).read_text())
        known = {record["sha256"]}
        line = maths.line(record).encode()
        maths.checked(line, known)
        for changes in (dict(right="1" * 300), dict(said=["1"] * 300), dict(sha256="0" * 64),
                        dict(machine=""), dict(engine=" "), dict(cut_replies=[1, 1], cut=2), dict(reply="secret"),
                        dict(said=record["said"][:-1]), dict(cut_replies=[False])):
            with self.subTest(field=next(iter(changes))), self.assertRaises(ValueError):
                maths.checked(maths.line(dict(record, **changes)).encode(), known)
        with self.assertRaises(ValueError):
            maths.checked(line + line, known)

    def test_recount_refuses_unbelievable_replies(self):
        file = self.files[0]
        self.command("small", "--runtime", file["runtime"])
        path, = self.results.glob("*/*.jsonl")
        original = json.loads(path.read_text())
        for said, score, why in (([""] * 300, "0" * 300, "no right answer"),
                                 (original["said"][:2] + [""] * 298, "01" + "0" * 298, "more than half")):
            with self.subTest(why=why), self.assertRaisesRegex(maths.BrokenFile, why):
                record = dict(original, said=said, right=score, no_number=said.count(""))
                maths.checked(maths.line(record).encode(), {file["sha256"]})

    def test_missing_starts_large_files_and_resumes_with_less_than_half_an_hour(self):
        file = dict(self.files[0], bytes=3 * 10**9)
        self.files, self.lines = [file], [self.line(file)]
        self.cost = 60
        self.command("--missing", "--hours", "0.49")
        self.assertEqual(self.prompts, [])
        text = self.command("--missing", "--hours", "0.5")
        self.assertEqual(len(self.prompts), 30, text)
        self.assertIn("Time limit reached.", text)
        text = self.command("--missing", "--hours", "0.02")
        self.assertIn("30 replies already saved", text)
        self.assertEqual(self.prompts, [p for p, _ in self.pairs[:32]])
        self.command("--missing", "--hours", "0")
        self.assertEqual(len(self.prompts), 32)

    def test_missing_with_no_eligible_file_is_a_success(self):
        self.lines = [self.line(self.files[0])]
        text = self.command("--missing", "--max-gb", "0.5")
        self.assertIn("1 left out: larger than --max-gb 0.5", text)
        self.assertIn("No missing count can run here.", text)
        self.assertEqual(self.prompts, [])
        with patch.object(answers, "installed", return_value=None):
            self.assertIn("no selected file can run here", self.command("small", code=2))

    def test_missing_reports_errors_even_when_another_file_finishes(self):
        self.lines = [self.line(file) for file in self.files]
        record = {"right": "1" * 300, "cut": 0, "engine": "stand-in 1.0", "runtime": "litert-lm", "backend": "cpu"}
        for outcomes, code in (((record, ValueError("broken file"), maths.OutOfTime()), 1),
                               ((maths.OutOfTime(), ValueError("broken file"), maths.OutOfTime()), 2),
                               ((maths.OutOfTime(),) * 3, 0)):
            with self.subTest(code=code), patch.object(answers, "measure", side_effect=outcomes) as measure:
                text = self.command("--missing", code=code)
                self.assertEqual(measure.call_count, 3)
                self.assertEqual("ValueError: broken file" in text, bool(code))
                self.assertIn("Left to ask:", text)

    def test_missing_retries_a_checksum_when_a_later_line_knows_its_size(self):
        file = self.file("llama.cpp", "Unknown model", "old.gguf")
        first, later = self.line(file), self.line(file)
        first["platform"] = "mac"
        first["current"].update(rows=[], model_id=file["model"], captured="2026-12-01")
        later["current"]["rows"] = [{"model_bytes": file["bytes"]}]
        pin = dict(grade="1", repository=file["repo"], file=file["file"], revision="a" * 40)
        with patch.object(answers, "stored_sizes", return_value={}), \
                patch.object(answers.public_files, "load", return_value=({file["sha256"]: pin}, None)), \
                patch.object(answers.bench_common, "size_by_sha256", return_value=None), \
                patch.object(answers.bench_common, "artifact_entry", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            files, any_missing = answers.missing([first, later, later], [], include_counted=True)
        self.assertTrue(any_missing)
        self.assertEqual([f["sha256"] for f in files], [file["sha256"]])
        self.assertEqual(out.getvalue(), "")

    def test_a_later_exact_size_replaces_an_estimate(self):
        file = self.file("llama.cpp", "Qwen 0.8B", "old.gguf")
        first, later = self.line(file), self.line(file)
        for line in (first, later):
            line["platform"] = "mac"
            line["current"].update(rows=[], model_id=file["model"], captured="2026-12-01")
        later["current"]["rows"] = [{"model_bytes": 500_000_000}]
        pin = dict(grade="1", repository=file["repo"], file=file["file"], revision="a" * 40)
        self.files, self.lines = [], [first, later, first]
        with patch.object(answers, "stored_sizes", return_value={}), \
                patch.object(answers.public_files, "load", return_value=({file["sha256"]: pin}, None)), \
                patch.object(answers.bench_common, "size_by_sha256", return_value=None), \
                patch.object(answers.bench_common, "artifact_entry", return_value=None):
            files, _ = answers.missing(self.lines, [], include_counted=True)
            selected, = files
            self.assertEqual((selected["bytes"], selected["approximate"]), (500_000_000, False))
            self.assertIn(file["sha256"][:12], self.command("--missing", "--dry-run", "--max-gb", "0.6"))

    def test_missing_and_hours(self):
        big = self.file("llama.cpp", "Large-2B", "large")
        counted = self.file("litert-lm", "Small-1B", "counted")
        no_speed = self.file("llama.cpp", "Large-2B", "slow")
        self.files = [big, self.files[0], counted, self.files[1], no_speed]
        # each small file fills three cells of the page and the large one two
        self.lines = [self.line(f) for f in self.files[:-1]] + [self.line(no_speed, 0), self.line(big)] + [self.line(self.files[n]) for n in (1, 3)] * 2
        self.lines[1]["current"].update(sha256="", rows=[dict(_opened=[self.files[1]["sha256"]])])
        maths.write(self.results / "day/a.jsonl", dict(counted, date="day", right="1" * 300,
                                                       engine="litert-lm 1.0", said=[v for _, v in self.pairs]))
        with patch.object(asked, "checked", return_value=dict.fromkeys(check.ASK)):
            text = self.command("--missing", "--dry-run")
            self.assertEqual([line.split(",")[0] for line in text.splitlines()], ["Small-1B", "Small-1B", "Large-2B"])
            self.assertFalse(self.out.exists())
            text = self.command("--missing", "--runtime", "llama.cpp", "--dry-run")
            self.assertEqual([line.split(":")[0] for line in text.splitlines()], ["Small-1B, llama.cpp", "Large-2B, llama.cpp"])
            self.assertIn("No counts missing", self.command("--missing", "--runtime", "mlx-swift"))
            self.command("--missing", "--hours", "0.1")
            self.assertFalse(self.prompts)
            self.cost = 10
            self.command("--missing", "--hours", "0.51")
            self.assertEqual(len(self.prompts), 184)
            self.command("--missing", "--hours", "0.51")
            self.assertEqual(len(self.prompts), 300)
            self.command("--missing", "--hours", "0.9")
            self.assertEqual(len(self.prompts), 600)
            self.assertEqual(len(asked.counted()["litert-lm"]), 2)
            self.lines = [self.line(self.files[1]), self.line(counted)]
            self.assertIn("No counts missing", self.command("--missing"))

    def test_files_that_their_repository_has_replaced_come_last(self):
        gone, new, hidden, kept, moved = (self.file("litert-lm", model, name) for model, name in (
            ("Small-1B", "gone"), ("Small-1B", "new"), ("Small-1B", "hidden"), ("Large-2B", "kept"), ("Large-2B", "moved")))
        hidden["repo"] = "org/asks-for-a-login"
        parts = {f"split-0000{i}-of-00002.gguf": str(i) * 64 for i in (1, 2)}
        split = dict(self.file("llama.cpp", "Large-2B", "split-00001-of-00002.gguf"), sha256=answers.model_bits.content_key(parts), shards=2)
        self.files = [gone, new, hidden, kept, moved, split]
        self.lines = [self.line(f) for f in self.files]
        hub = {"org/repo": {"new": "a" * 64, "kept": kept["sha256"], "another name": moved["sha256"], **parts},
               "org/asks-for-a-login": {"hidden": None}}

        def order():
            text = self.command("--missing", "--dry-run")
            return [f["file"] for f in sorted(self.files, key=lambda f: text.index(f["sha256"][:12]))], text

        self.assertNotIn("come last", order()[1])      # no answer from the Hub: the size alone
        with patch.object(answers.model_bits, "hub_files", lambda repo, **_: ("c", {name: dict(sha256=sha) for name, sha in hub[repo].items()})):
            self.assertEqual(answers.replaced(self.files), {gone["sha256"], new["sha256"]})
            found, text = order()
            self.assertEqual((found[0], set(found[-2:])), ("hidden", {"gone", "new"}))
            self.assertIn("2 files come last", text)
            del hub["org/repo"]["split-00002-of-00002.gguf"]
            self.assertIn(split["sha256"], answers.replaced(self.files))

    def test_files_that_wait_keep_their_place_among_those_of_today(self):
        gone, waits, other = (self.file("litert-lm", "Large-2B", name) for name in ("gone", "waits", "other"))
        self.files = [gone, waits, other]
        lines = [dict(self.line(gone), waits=maths.ALL), dict(self.line(waits), waits=True)] + [self.line(other)] * 3

        def order(**how):
            with contextlib.redirect_stdout(io.StringIO()):
                return [f["file"] for f in answers.missing(lines, [{"files": self.files}], **how)[0]]
        today = {f["file"]: dict(sha256=f["sha256"]) for f in (waits, other)}
        with patch.object(answers.model_bits, "hub_files", lambda repo, **_: ("c", today)):
            self.assertEqual(order(), ["waits", "other", "gone"], "nobody gets the first one today, so its count comes last although it waits")
            self.assertEqual(order(ask_hub=False), ["gone", "waits", "other"])

    def test_the_order_does_not_wait_for_the_hub(self):
        busy = urllib.error.HTTPError("", 429, "", {"Retry-After": "300"}, None)
        door = MagicMock()
        door.open.side_effect = busy
        with patch.object(answers.model_bits, "hub_files", HUB_FILES), patch.object(answers.model_bits, "opener", lambda: door), \
                patch.object(answers.model_bits.time, "sleep", side_effect=AssertionError("it waited")):
            self.assertEqual(answers.replaced(self.files), set())
        self.assertTrue(door.open.called)
        self.assertLess(door.open.call_args.kwargs["timeout"], answers.model_bits.WAIT)

    def test_split_file_in_a_subdirectory_uses_its_shards_basenames(self):
        parts = {f"split-0000{i}-of-00002.gguf": str(i) * 64 for i in (1, 2)}
        folder_parts = {"weights/" + name: sha for name, sha in parts.items()}
        file = self.file("llama.cpp", "Large-2B", next(iter(folder_parts)))
        file.update(sha256=answers.model_bits.content_key(parts), shards=2)
        with patch.object(answers, "on_main", return_value=folder_parts):
            self.assertEqual(answers.replaced([file]), set())
            folder_parts[next(iter(folder_parts))] = "3" * 64
            self.assertEqual(answers.replaced([file]), {file["sha256"]})

    def test_a_silent_hub_is_not_asked_for_every_repository(self):
        files = [dict(self.files[0], repo=f"org/{i}") for i in range(40)]
        for error, most in ((ConnectionError(), 4), (http.client.IncompleteRead(b""), 4), (urllib.error.HTTPError("", 503, "", {}, None), 4), (urllib.error.HTTPError("", 401, "", {}, None), 40)):
            with self.subTest(error=error), patch.object(answers.model_bits, "hub_files", side_effect=error) as asked_hub:
                self.assertEqual(answers.replaced(files), set())
                self.assertLessEqual(asked_hub.call_count, most)
        for answer in (None, ("c", None), ("c", {"a": None}), ("c", {"a": {}}), ("c", {self.files[0]["file"]: dict(sha256=7)})):
            with self.subTest(answer=answer), patch.object(answers.model_bits, "hub_files", return_value=answer):
                self.assertEqual(answers.replaced(files), set())

    def test_a_broken_file_gets_no_count_and_is_given_up(self):
        import linux_answers as linux
        args = answers.arguments(["--missing", "--hours", "8", "--max-gb", "4", "--out", str(self.out)])
        half = {prompt for prompt, _ in self.pairs[100:251]}
        kinds = dict(same=(lambda prompt: "Hello! How can I help?", 12), none=(lambda prompt: "Not sure" + "." * len(self.prompts), 300),
                     one=(lambda prompt: f"{prompt}\n#### " + ("5" if prompt in half else self.gold[prompt]), 300))
        for i, (kind, (text, questions)) in enumerate(kinds.items()):
            file, notes = dict(self.files[0], sha256=str(i) * 64, estimate=1), []
            self.prompts.clear()
            with self.subTest(kind=kind), patch.object(self, "reply", lambda prompt: (self.prompts.append(prompt), (text(prompt), False))[1]), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                for _ in range(5):
                    history = linux.History(self.root)
                    answers.run([file], args, 9999, self.root, history)
                    notes += history.notes
                self.assertEqual(len(self.prompts), questions)
                self.assertEqual(len(notes), 3)
                self.assertIn("(BrokenFile) three times", notes[-1])
        self.assertFalse(list(self.results.glob("*/*.jsonl")))

    def test_waiting_files_come_first_then_those_that_fill_the_most_cells(self):
        ours, theirs, mlx = (self.file(rt, "Large-2B", "large-" + rt) for rt in ("litert-lm", "llama.cpp", "mlx-swift"))
        alone, held = self.file("litert-lm", "Alone-0.5B", "alone"), self.file("llama.cpp", "Huge-9B", "held")
        self.files = [ours, dict(theirs, bytes=1), dict(mlx, bytes=2 * 10**9), alone, held]
        self.lines = [self.line(f) for f in (alone, theirs, ours, mlx, mlx, held)] + [dict(self.line(held), waits=True)]

        def order(*lines):
            with contextlib.redirect_stdout(io.StringIO()):
                return [f["file"] for f in answers.missing(lines, [{"files": self.files}])[0]]
        # MLX's file fills two cells. Of the others with one cell the smallest comes first, whatever its model and runtime.
        self.assertEqual(order(*self.lines), ["held", "large-mlx-swift", "large-llama.cpp", "alone", "large-litert-lm"])
        self.assertEqual(order(*self.lines, self.line(ours), self.line(ours), self.line(theirs, 0), self.line(theirs, 0), self.line(theirs, 0)),
                         ["held", "large-litert-lm", "large-mlx-swift", "large-llama.cpp", "alone"], "a cell without a speed does not count")
        # The MLX file that it is held against comes to the top with it, and a cell that waits fills none.
        self.assertEqual(order(*self.lines, dict(self.line(mlx), waits=True)), ["large-mlx-swift", "held", "large-llama.cpp", "alone", "large-litert-lm"])
        self.assertEqual(order(*[dict(self.line(held), waits=True)] * 9, *self.lines), ["held", "large-mlx-swift", "large-llama.cpp", "alone", "large-litert-lm"])
        # On Linux without mlx-lm the MLX file keeps its place and its reason.
        with patch.object(compare, "require_memory"), patch.object(compare, "this_computer", lambda: "linux-cpu"), \
                patch.object(answers, "installed", lambda rt: rt != "mlx-swift"):
            text = self.command("--missing", "--dry-run")
        self.assertIn("1 left out: mlx-lm is missing (docs/right-answers.md)", text)
        self.assertEqual([x.split(",")[0] for x in text.splitlines() if ", about " in x], ["Huge-9B", "Large-2B", "Alone-0.5B", "Large-2B"])

    def test_a_model_made_for_another_job_is_not_asked(self):
        other = self.file("litert-lm", "Large-2B", "large")
        self.files.append(other)
        self.lines = [self.line(f) for f in self.files]
        (self.root / "models").mkdir()
        (self.root / "models/tracked-models.json").write_text(json.dumps({"models": [{"id": "small", "name": "Small-1B"}, {"id": "large", "name": "Large-2B"}]}))
        (self.root / "models/not-asked.tsv").write_text("# what this is for\nmodel\tjob\tpage\twords\tread_on\n"
                                                        "small\ttranslation\thttps://example.org/small\tA \"small\" translator\t2026-12-26\n")
        why = "Small-1B: 3 left out: not asked: made for translation (models/not-asked.tsv)"
        for more in ((), ("--runtime", "litert-lm")):
            lines = self.command("--missing", "--dry-run", *more).splitlines()
            self.assertEqual([x.split(",")[0] for x in lines if ", about " in x], ["Large-2B"])
            self.assertIn(why if not more else why.replace("3", "1"), lines)
        out = self.root / "list.json"
        self.assertIn(why, self.command("--missing", "--include-counted", "--inventory", str(out)))
        self.assertEqual([f["model"] for f in json.loads(out.read_text())], ["Large-2B"])
        self.lines = self.lines[:3]
        self.assertEqual(self.command("--missing").splitlines(), [why, "No counts missing."])
        with patch.object(answers, "selected", selected), patch.object(compare, "resolve_model", return_value=("", {"name": "Small-1B"}, {})):
            said = self.command("Small-1B", code=2)
        for words in ("Small-1B is not asked: made for translation.", "“A \"small\" translator” (https://example.org/small)", "models/not-asked.tsv"):
            self.assertIn(words, said)
        plan = self.root / "file-plan.json"     # of the time before the table had the model
        plan.write_text(json.dumps(dict(self.files[0], source_directory=str(self.root))))
        self.assertIn("Small-1B: not asked: made for translation (models/not-asked.tsv)", self.command("--missing", "--file-plan", str(plan), code=2))
        self.assertFalse(self.prompts)

    def test_a_count_is_compared_with_the_earlier_ones_of_its_model(self):
        ours, theirs, mlx = (self.file(rt, "Large-2B", "large-" + rt) for rt in ("litert-lm", "llama.cpp", "mlx-swift"))
        other = self.file("mlx-swift", "Large-3B", "other")
        self.files = [ours, theirs, mlx, other]
        self.lines = [self.line(f) for f in self.files]
        with patch.object(asked, "checked", return_value=dict.fromkeys(check.ASK)):
            text = self.command("--missing", "--questions", "300", "--hours", "9")
        self.assertEqual(text.count(" vs "), 3, text)

    def test_a_file_of_the_list_can_need_all_questions(self):
        self.all_questions()
        light, mlx, front = self.file("llama.cpp", "Large-2B", "light"), self.file("mlx-swift", "Large-2B", "mlx"), self.file("litert-lm", "Large-2B", "front")
        self.files = [light, mlx, front]
        for f in (light, mlx):
            maths.write(self.results / f"day/{f['file']}.jsonl", dict(f, date="day", right="1" * 14 + "0" * 286, engine="x 1.0", said=[]))
        self.lines = [self.line(front), *(dict(self.line(f), waits=waits) for f in (light, mlx) for waits in (300, maths.ALL))]
        with patch.object(asked, "checked", return_value=dict.fromkeys(check.ASK)):
            text = self.command("--missing", "--dry-run")
            self.assertEqual(["all 1,319 questions" in x for x in text.splitlines()], [True, True, False], text)
            text = self.command("--missing", "--hours", "9")
            self.assertEqual(len(self.prompts), 2 * maths.ALL + 300, text)
            self.assertEqual(sorted(len(json.loads(p.read_text())["right"]) for p in self.results.glob("*/*.jsonl")), [300] * 3 + [maths.ALL] * 2)
            self.clear()
            self.assertIn("No counts missing", self.command("--missing"))

    def all_questions(self):
        pairs = maths.questions(maths.ALL)
        self.assertEqual(pairs[:300], self.pairs)
        self.assertEqual(len(pairs), 1319)
        self.gold.update(pairs)
        return [p for p, _ in pairs]

    def full_results(self):
        known = {f["sha256"] for f in self.files}
        return {p.name: maths.checked(p.read_bytes(), known) for p in self.results.glob("*/*.jsonl")}

    def test_all_questions_through_the_three_programs(self):
        prompts = self.all_questions()
        text = self.command("small", "--set", "w4", "--questions", "all")
        self.assertEqual(self.prompts, prompts * 3)
        self.assertEqual(text.count("1,318 of 1,319 right, 1 reply cut"), 3)
        self.assertEqual(text.count("of 1,319 questions, 0 right only"), 3)
        results = self.full_results()
        self.assertEqual(len(results), 3)
        for name, result in results.items():
            self.assertTrue(name.endswith("__gsm8k-1319.jsonl"))
            self.assertEqual(result["right"], "0" + "1" * 1318)
            self.assertEqual(result["questions"], maths.question_info(1319))
            self.assertEqual(result["said"], [self.gold[prompt] for prompt in prompts])

    def test_resumes_all_questions_at_the_four_boundaries(self):
        prompts = self.all_questions()
        for runtime in check.ASK:
            for stop in (299, 300, 301, 1318):
                with self.subTest(runtime=runtime, stop=stop), tempfile.TemporaryDirectory(dir=self.root) as scratch:
                    self.out, self.results = Path(scratch) / "work", Path(scratch) / "results"
                    self.prompts, self.stop = [], stop
                    args = ("small", "--runtime", runtime, "--questions", "1319")
                    with patch.object(maths, "RESULTS", self.results):
                        self.command(*args, code=130)
                        self.assertEqual(self.prompts, prompts[:stop])
                        progress, = self.out.glob("*.work")
                        self.assertEqual(len(progress.read_bytes().splitlines()) - 1, stop)
                        prefix = self.full_results()
                        self.assertEqual([len(r["right"]) for r in prefix.values()], [300] if stop >= 300 else [])
                        self.stop = None
                        self.assertIn(f"{stop} replies already saved", self.command(*args))
                        self.assertEqual(self.prompts, prompts)
                        finished = self.full_results()
                        self.assertEqual(sorted(len(r["right"]) for r in finished.values()), [300, 1319] if prefix else [1319])
                        self.assertEqual({name: finished[name] for name in prefix}, prefix)

    def test_all_questions_after_an_existing_300_record(self):
        prompts = self.all_questions()
        args = ("small", "--runtime", "litert-lm")
        self.command(*args)
        prefix = self.full_results()
        self.assertIn("300 replies already saved", self.command(*args, "--questions", "all"))
        self.assertEqual(self.prompts, prompts)
        self.assertEqual(sorted(len(r["right"]) for r in self.full_results().values()), [300, 1319])
        self.assertEqual({name: self.full_results()[name] for name in prefix}, prefix)
        self.out = self.root / "new-work"
        self.prompts.clear()
        self.assertIn("Starting at question 1.", self.command(*args, "--questions", "all"))
        self.assertEqual(self.prompts, prompts)
        self.assertEqual(len(self.full_results()), 2)

    def test_all_questions_restart_after_a_program_change(self):
        prompts = self.all_questions()
        args = ("small", "--runtime", "litert-lm", "--questions", "all")
        self.stop = 301
        self.command(*args, code=130)
        prefix = self.full_results()
        self.stop, self.version = None, "2.0"
        self.assertIn("starting again because engine changed", self.command(*args))
        self.assertEqual(self.prompts, prompts[:301] + prompts)
        records = self.full_results()
        self.assertEqual({name: records[name] for name in prefix}, prefix)
        full, = (r for r in records.values() if len(r["right"]) == 1319)
        self.assertEqual(full["engine"], "litert-lm 2.0")

    def test_all_questions_estimate_and_budget(self):
        prompts = self.all_questions()
        args = ("small", "--runtime", "litert-lm")
        self.assertIn("about 30 min", self.command(*args, "--dry-run"))
        args += ("--questions", "all")
        self.assertIn("about 132 min", self.command(*args, "--dry-run"))
        self.cost = 6
        self.assertIn("Left to ask", self.command(*args, "--hours", "0.502"))
        self.assertEqual(self.prompts, prompts[:301])
        self.assertEqual([len(r["right"]) for r in self.full_results().values()], [300])
        self.assertIn("about 102 min", self.command(*args, "--dry-run"))
        self.command(*args, "--hours", "2")
        self.assertEqual(self.prompts, prompts)
        for option in ("all", "1319"):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as exited:
                answers.arguments(["--missing", "--questions", option])
            self.assertEqual(exited.exception.code, 2)
            self.assertEqual(err.getvalue(), "--missing by itself asks 300 questions.\n")

    def test_check_full_record_bounds(self):
        self.all_questions()
        self.command("small", "--runtime", "litert-lm", "--questions", "all")
        record, = self.full_results().values()
        day = record["date"]
        known = {record["sha256"]}
        maths.checked(maths.line(dict(record, days={day: 1000, "2000-01-01": 319})).encode(), known)
        short = dict(record, questions=maths.question_info(301), right=record["right"][:301], said=record["said"][:301])
        for invalid in (short, dict(record, cut=1, cut_replies=[1319]), dict(record, days={day: 1318}),
                        dict(record, right=record["right"][:-1]), dict(record, questions=maths.question_info(300))):
            with self.assertRaises(ValueError):
                maths.checked(maths.line(invalid).encode(), known)

    def test_file_plan_uses_the_mlx_folder_hash(self):
        folder = self.root / "mlx-folder"
        folder.mkdir()
        for name in ("config.json", "tokenizer_config.json", "tokenizer.json", "model.safetensors"):
            (folder / name).write_text("{}")
        key = check.content_key(folder)
        file = dict(self.files[-1], file="", sha256=key, source_directory=str(folder))
        self.assertEqual(file["runtime"], "mlx-swift")
        plan = self.root / "file-plan.json"
        plan.write_text(json.dumps(file))
        self.command("--missing", "--backend", "gpu", "--file-plan", str(plan))
        path, = self.results.glob("*/*.jsonl")
        record = maths.checked(path.read_bytes(), {key})
        self.assertEqual(record["sha256"], key)
        self.assertNotIn("sha256_of", record)

    def test_file_plan_all_questions_resumes_after_hours_and_term(self):
        prompts = self.all_questions()
        file = dict(self.files[0], shards=1, source_directory=str(self.root))
        (self.root / file["file"]).write_text(file["file"])
        plan = self.root / "file-plan.json"
        plan.write_text(json.dumps(file))
        args = ("--missing", "--file-plan", str(plan), "--questions", "all")
        self.cost = 6
        self.assertIn("Left to ask", self.command(*args, "--hours", "0.502"))
        self.assertEqual(self.prompts, prompts[:301])
        self.assertEqual([len(r["right"]) for r in self.full_results().values()], [300])
        reply = self.reply

        def term_after_reply(prompt):
            said = reply(prompt)
            if len(self.prompts) == 318:
                signal.raise_signal(signal.SIGTERM)
            return said

        with patch.object(self, "reply", term_after_reply):
            self.assertIn("301 replies already saved", self.command(*args, code=130))
        self.assertEqual(self.prompts, prompts[:318])
        self.assertEqual([len(r["right"]) for r in self.full_results().values()], [300])
        self.assertIn("318 replies already saved", self.command(*args, "--hours", "2"))
        self.assertEqual(self.prompts, prompts)
        self.assertEqual(sorted(len(r["right"]) for r in self.full_results().values()), [300, 1319])

    def test_a_count_uses_half_of_the_processors_and_no_more_than_eight(self):
        with patch.object(answers, "installed", return_value="llama-server"), patch.object(maths, "engine", return_value="llama.cpp b1"):
            for processors, threads in ((2, 4), (12, 6), (32, 8), (None, 4)):
                with self.subTest(processors), patch.object(answers.os, "cpu_count", return_value=processors):
                    self.assertEqual(answers.program(dict(runtime="llama.cpp"), Path("."), "cpu").threads, threads)


class AnswerList(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", [str(maths.ROOT), *sys.path]):
            from next import answers_list
        self.renew = answers_list.main
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "answers.jsonl"
        self.old = (maths.ROOT / "next/lists/answers.jsonl").read_bytes().splitlines(keepends=True)

    def read(self):
        return {r["mark"]: r for r in map(json.loads, self.path.read_bytes().splitlines())}

    def test_check_does_not_write_and_new_counts_come_last(self):
        kept = [line for line in self.old if b"sha256:0a5bbc20" not in line]
        self.path.write_bytes(b"".join(kept))
        self.assertEqual(self.renew(["--check"], self.path), 1)
        self.assertEqual(self.path.read_bytes(), b"".join(kept))
        self.assertEqual(self.renew([], self.path), 0)
        data = self.path.read_bytes()
        lines = data.splitlines(keepends=True)
        for before, after in zip(kept, lines):
            mark = json.loads(before)["mark"]
            self.assertEqual(mark, json.loads(after)["mark"])
            if mark.startswith(("name:", "rev:")):
                self.assertEqual(before, after)
        marks = ["sha256:" + json.loads(p.read_bytes())["sha256"] for p in maths.RESULTS.glob("*/*.jsonl")]
        self.assertEqual(set(self.read()), set(marks) | {json.loads(line)["mark"] for line in kept})
        self.assertEqual(len(lines), len(self.read()))
        self.assertEqual(self.renew(["--check"], self.path), 0)
        self.assertEqual(self.renew([], self.path), 0)
        self.assertEqual(self.path.read_bytes(), data)

    def made_up(self, scores, bits=None, also=()):
        """{name: ok} of a list made from nothing but SCORES {name: how many of 300 right}, the oldest count first. The files have the bits a step of BITS. A
        name that begins with "mlx" is an MLX folder, "weights" the weights in one; ALSO {folder: weights} are the two marks of one file."""
        from next import answers_list
        bits, also = bits or self.bits, dict(also)
        sha = {name: hashlib.sha256(name.encode()).hexdigest() for name in {**bits, **scores}}
        widths = {sha[name]: dict(read_from=f"org/{name}", groups={group: dict(weights=10**9, bpw=bpw, width="mixed", widths={"4" if bpw < 8 else "8": 1.0})
                                                                 for group in ("body", "embedding")}) for name, bpw in bits.items()}
        folder = self.path.parent / "lists"
        folder.mkdir(exist_ok=True)
        lines = [dict(mark="sha256:" + sha[name], model="other-2b" if "other" in name else "small-1b",
                      **({"also": ["sha256:" + sha[also[name]]]} if name in also else {})) for name in bits]
        (folder / "files.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        record, counts = json.loads(min(maths.RESULTS.glob("*/llama.cpp*__cpu.jsonl")).read_bytes()), {}
        for day, (name, score) in enumerate(scores.items(), 1):
            runtime = "mlx-swift" if name.startswith(("mlx", "weights")) else "litert-lm"
            ref = f"org/{name}" + ("" if runtime == "mlx-swift" else f"/{name}.litertlm")
            one = dict(record, runtime=runtime, ref=ref, sha256=sha[name], right=("1" * score).ljust(300, "0"), cut=0, cut_replies=[],
                       path=name, date=f"2026-12-{day:02}")
            counts.setdefault(runtime, []).append(dict(sha256=sha[name], refs=[ref], record=one))
        self.path.write_bytes(b"")
        with patch.object(answers_list, "HERE", self.path.parent), patch.object(answers_list.board, "_known_bits", return_value=(widths, {})), \
                patch.object(answers_list.board, "mixture_of_experts", return_value=False), patch.object(answers.right_answers, "counted", return_value=counts):
            self.renew([], self.path)
        rows = self.read()
        self.shas = {name: sha[name] for name in scores}
        return {name: rows["sha256:" + sha[name]]["ok"] for name in scores}

    bits = {"light": 4.1, "heavy": 8.4, "mlx-w4e8": 5.0, "mlx-w4": 4.5, "mlx-w8": 8.6, "mlx-other": 4.2}

    def test_a_lighter_file_with_fewer_right_answers_is_not_ok(self):
        for light, ok in ((232, False), (265, True), (266, True), (290, True)):
            with self.subTest(light):
                self.assertEqual(self.made_up({"light": light, "mlx-w4e8": 266}), {"light": ok, "mlx-w4e8": True})
        self.assertIs(self.made_up({"heavy": 200, "mlx-w4e8": 266})["heavy"], True)     # it is not lighter
        self.assertIs(self.made_up({"heavy": 200, "mlx-w4e8": 266, "mlx-w8": 266})["heavy"], False)     # held against the one of its own size

    def test_a_table_goes_by_the_counts_and_not_by_an_older_list(self):
        """A list that was made before the last count still passes the files that fail by it. Neither the table nor its checker may believe it."""
        from next import read_lists
        from next.check import stand_in, table
        from next.choose import choose
        lists = read_lists.read()
        failed = {mark for mark, line in lists["answers"].items() if not line["ok"]}
        self.assertTrue(failed)
        for line in lists["answers"].values():
            line["ok"] = True
        model = {mark: file["model"] for file in lists["files"].values() for mark in (file["mark"], *file.get("also", ()))}
        timed = dict(n=1, counts=True, role="later", prompt_tokens=1024, reply_tokens=256, values={"decode_tps": dict(v=20, how="timed")})
        launches = [dict(id=mark, source=[f"{i}.json"], machine="SM-S942Q", processor="cpu", model=model[mark], task="native-benchmark-1024x256", unit="phone", system="16",
                         set="2026-12-31", start=f"2026-12-31T0{i}:00:00Z", day="2026-12-31", program="read", runtime="llama.cpp", release="b13368", order=[13368],
                         release_day=None, file=dict(mark=mark, name=mark[7:15], public=True, bits="4"), conditions=dict(bits="4", draft=False, context="usual", reply="later"),
                         settings={}, purpose="cell", context=2048, draft=None, passes=[timed], notes=[], broken=None, command="go") for i, mark in enumerate(sorted(failed), 1)]
        options = {"orders": False}
        view, pairs = choose(copy.deepcopy(launches), lists, options)[:2]
        inputs = stand_in.produce(copy.deepcopy(launches), lists, options)[2]
        faults = lambda: [text for f in table.faults(launches, lists, view, pairs, inputs, options, today=False) if re.search("checked|answers|well-formed", text := f["text"])]
        self.assertEqual({n["file"]["mark"]: n.get("checked") for n in view["numbers"].values()}, dict.fromkeys(failed, False))
        self.assertEqual(faults(), [])
        next(iter(view["numbers"].values()))["checked"] = True
        self.assertIn("checked", " ".join(faults()))

    def test_a_count_says_when_nothing_was_there_to_compare(self):
        alone = lambda *given: {name for name, sha in self.shas.items() if self.read()["sha256:" + sha].get("uncompared")} if self.made_up(*given) else None
        self.assertEqual(alone({"light": 232}), {"light"})
        self.assertEqual(alone({"light": 232, "mlx-other": 230}), {"light"})       # a file of another model
        self.assertEqual(alone({"light": 232, "mlx-w4": 230}), set())
        self.assertEqual(alone({"light": 232, "heavy": 240, "mlx-w8": 266}), {"light"})         # the 8-bit file of MLX is no match for a 4-bit file
        self.assertEqual(alone({"mlx-w4": 230}), set())        # the files of MLX are what the others are compared with

    def test_a_comparison_made_since_ends_the_wait(self):
        """An older list still says of every file that nothing was there to compare."""
        from next import answers_list, read_lists
        lists, now = read_lists.read(), {mark: json.loads(line) for mark, line in answers_list.counted_lines()}
        for line in lists["answers"].values():
            line["uncompared"] = True
        answers = read_lists.answers(lists)
        self.assertEqual({mark: answers[mark] for mark in now}, now)
        self.assertTrue(any("uncompared" not in line for line in now.values()))

    def test_a_users_own_line_lies_over_the_counts(self):
        from next import read_lists
        mark = next(mark for mark, line in read_lists.read()["answers"].items() if not line["ok"])
        with tempfile.TemporaryDirectory() as own:
            Path(own, "answers.jsonl").write_text(json.dumps(dict(mark=mark, ok=True, text="looked at by hand")) + "\n", encoding="utf-8")
            line = read_lists.answers(read_lists.read(*read_lists.layers(own)))[mark]
        self.assertEqual((line["ok"], line["text"]), (True, "looked at by hand"))

    def test_only_a_count_changes_a_verdict(self):
        """`bits` and the list of files have a lighter MLX file all the time. It decides nothing until its answers are counted."""
        scores = {"light": 232, "mlx-w4e8": 266}
        self.assertIs(self.made_up(scores)["light"], False)
        self.assertIs(self.made_up(scores, {k: v for k, v in self.bits.items() if k in scores})["light"], False)
        self.assertIs(self.made_up({**scores, "mlx-w4": 230})["light"], True)       # the lightest MLX file is counted now
        self.assertIs(self.made_up({**scores, "mlx-w4": 268})["light"], False)
        self.assertIs(self.made_up({**scores, "mlx-other": 230})["light"], False)       # a file of another model
        self.assertIs(self.made_up({"light": 232, "mlx-w8": 266})["light"], False)      # no count of its size: any size
        self.assertIs(self.made_up({"light": 232})["light"], True)      # nothing to hold it against

    def test_the_model_list_changes_no_verdict(self):
        """Its robot adds, renews and takes out files at any hour. Here every MLX file leaves it at once, a made-up lighter one joins every model, and every
        file gets another content."""
        from next import answers_list
        board = answers_list.board
        self.path.write_bytes(b"")
        self.renew([], self.path)
        fresh, models = self.path.read_bytes(), board._tracked_models()
        none = [dict(m, files=[f for f in m["files"] if f["runtime"] != "mlx-swift"]) for m in models]
        more = [dict(m, files=[*m["files"], dict(runtime="mlx-swift", repo="org/lighter", file="", sha256="0" * 64, revision="c")]) for m in models]
        new = [dict(m, files=[dict(f, sha256=hashlib.sha256(f["sha256"].encode()).hexdigest(), revision="d") for f in m["files"] if f.get("sha256")])
               for m in models]
        widths, by_name = board._known_bits()
        light = {"0" * 64: dict(read_from="org/lighter", groups={group: dict(weights=10**9, bpw=4.0, widths={"4": 1.0}) for group in ("body", "embedding")})}
        experts = [dict(m, experts=8) for m in models]
        caches = [board._mlx_files, board._listed_experts]
        for cache in caches:
            self.addCleanup(cache.cache_clear)
        for listed in (none, more, new, experts, []):
            for cache in caches:
                cache.cache_clear()
            self.path.write_bytes(b"")
            with patch.object(board, "_tracked_models", return_value=listed), patch.object(board, "_known_bits", return_value=({**widths, **light}, by_name)):
                self.renew([], self.path)
            self.assertEqual(self.path.read_bytes(), fresh)

    def test_a_folder_and_its_weights_share_their_newest_count(self):
        """Two marks of one MLX file by the list of files. A count of either holds for both."""
        for scores, text in (({"weights": 231, "mlx-w4e8": 266}, "266 of 300 right"), ({"mlx-w4e8": 231, "weights": 266}, "266 of 300 right")):
            with self.subTest(scores):
                self.assertIs(self.made_up({"light": 232, **scores}, also={"mlx-w4e8": "weights"})["light"], False)
                self.assertEqual([row["text"] for row in self.read().values()].count(text), 2)
        self.assertIs(self.made_up({"light": 232, "weights": 266}, also={"mlx-w4e8": "weights"})["light"], False)      # the folder itself is not counted,
        self.assertEqual([row["text"] for row in self.read().values()].count("266 of 300 right"), 2)      # but the table knows the file by it
        self.made_up({"weights": 231, "mlx-w4e8": 266})
        self.assertEqual({row["text"] for row in self.read().values()}, {"231 of 300 right", "266 of 300 right"})       # nothing says that they are one file

    def test_version_then_whole_set_then_one_at_a_time(self):
        record = json.loads(min(maths.RESULTS.glob("*/llama.cpp*__cpu.jsonl")).read_bytes())
        counts = []
        self.path.write_bytes(b"")
        with patch.object(answers.right_answers, "counted", return_value={"llama.cpp": counts}):
            for version, total, how, score, want in (
                    (1, 1319, maths.HOW, 123, 123), (2, 300, maths.HOW, 124, 124),
                    (2, 1319, maths.HOW_TOGETHER, 125, 125), (2, 1319, maths.HOW, 126, 126),
                    (3, 5, maths.HOW, 2, 126)):
                right = ("1" * score).ljust(min(300, total), "0").ljust(total, "1")
                one = dict(record, engine=f"llama.cpp (build {version})", how=how, right=right, cut=0, cut_replies=[], path=str(score))
                counts.append(dict(sha256=one["sha256"], refs=[one["ref"]], record=one))
                self.renew([], self.path)
                row, = self.read().values()
                self.assertEqual(row["text"], f"{want} of 300 right")

ET = "executorch"
ORT = "onnxruntime-genai"
VERSIONS = {ET: "1.5.1", ORT: "0.20.0"}


class CpuAnswers(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = self.root / "genai_config.json"
        self.config.write_text(json.dumps({"model": {"context_length": 9000, "eos_token_id": [7, 8]}}))
        (self.root / "generation_config.json").write_text('{"eos_token_id":[7,8]}')
        (self.root / "tokenizer_config.json").write_text('{"chat_template":"template"}')
        (self.root / "tokenizer.json").write_text("vocabulary")
        self.opts = SimpleNamespace(threads=6, tokenizer_directory=self.root, backend="cpu")
        self.et = Mock(method_names={"get_max_context_len", "get_max_seq_len", "get_eos_ids", "forward"})
        self.et.load_method.side_effect = self.method
        runtime = Mock()
        runtime.get.return_value.load_program.return_value = self.et
        self.lib = Mock()
        self.torch = SimpleNamespace(tensor=lambda xs: xs, set_num_threads=Mock())
        self.tok = Mock()
        self.tok.apply_chat_template.return_value = "question"
        self.tok.encode.return_value = [11, 12]
        self.tok.decode.side_effect = lambda ids: "".join(map(str, ids))
        self.og = Mock()
        self.og.Model.return_value.device_type = "CPU"
        self.og.Tokenizer.return_value = Mock(eos_token_ids=[7, 8], encode=self.tok.encode, decode=self.tok.decode)
        self.og.Tokenizer.return_value.apply_chat_template.return_value = "prompt"
        self.og.Generator.side_effect = self.generator
        self.steps = []
        stack.enter_context(patch.dict(sys.modules, {
            "onnxruntime_genai": self.og, "torch": self.torch,
            "executorch.runtime": SimpleNamespace(Runtime=runtime),
            "executorch.extension.pybindings": SimpleNamespace(portable_lib=self.lib),
            "transformers": SimpleNamespace(PreTrainedTokenizerFast=Mock(return_value=self.tok))}))
        stack.enter_context(patch.object(check.importlib.metadata, "version", side_effect=VERSIONS.__getitem__))
        stack.enter_context(patch.object(check.importlib.metadata, "distribution"))
        stack.enter_context(patch.object(check.ctypes, "CDLL"))

    export_stops = [7]
    stop_id = 8

    def method(self, name):
        if name != "forward":
            return Mock(execute=Mock(return_value={"get_max_context_len": [17], "get_max_seq_len": [19], "get_eos_ids": self.export_stops}[name]))
        tokens = iter([3, 5, self.stop_id])

        def argmax(axis):
            self.assertEqual(axis, -1)
            return SimpleNamespace(item=lambda: next(tokens))

        def execute(inputs):
            self.steps.append(inputs)
            return [SimpleNamespace(argmax=argmax)]

        return Mock(execute=execute)

    def generator(self, model, params):
        g = Mock()
        g.is_done.return_value = False
        g.get_next_tokens.side_effect = ([3], [5], [self.stop_id])
        return g

    def ask(self, runtime, limit=3, context=10):
        received = []
        engine, replies = maths.ASK[runtime](self.root, self.opts, iter([("one", ""), ("two", "")]),
                                             limit, context, received.append)
        self.assertEqual(engine, runtime + " " + VERSIONS[runtime])
        self.assertEqual(received, replies)
        return [(r["text"], r["full"]) for r in replies]

    def test_one_greedy_conversation_per_question(self):
        turns = [[dict(role="user", content=q)] for q in ("one", "two")]
        for runtime in VERSIONS:
            with self.subTest(runtime):
                self.tok.encode.reset_mock()
                self.assertEqual(self.ask(runtime), [("35", False)] * 2)
                if runtime == ET:
                    self.assertEqual(self.steps, [[[[11, 12]], [0]], [[[3]], [2]], [[[5]], [3]]] * 2)
                    self.assertEqual(self.tok.apply_chat_template.call_args_list, [
                        call(turn, add_generation_prompt=True, enable_thinking=False, tokenize=False) for turn in turns])
                    self.assertEqual(self.tok.encode.call_args_list, [call("question", add_special_tokens=False)] * 2)
                else:
                    self.assertEqual(self.og.Generator.call_count, 2)
                    template = self.og.Tokenizer.return_value.apply_chat_template
                    self.assertEqual([(json.loads(text), opts) for (text,), opts in template.call_args_list],
                                     [(turn, dict(add_generation_prompt=True)) for turn in turns])
                    self.assertEqual(self.tok.encode.call_args_list, [call("prompt" + check.NO_THOUGHT)] * 2)
                    self.og.GeneratorParams.return_value.set_search_options.assert_called_once_with(max_length=10, do_sample=False)
                self.assertEqual(self.ask(runtime, limit=2), [("35", True)] * 2)
                self.assertEqual(self.ask(runtime, context=3), [("3", True)] * 2)
                self.assertEqual(self.ask(runtime, context=2), [("", True)] * 2)

    def test_decoded_whitespace_survives_either_stop(self):
        self.tok.decode.side_effect = lambda ids: "  Café\t" + "".join(map(str, ids)) + "\n "
        for runtime in VERSIONS:
            for stop in (7, 8):
                with self.subTest(runtime=runtime, stop=stop):
                    self.stop_id = stop
                    self.assertEqual(self.ask(runtime), [("  Café\t35\n ", False)] * 2)

    def test_executorch_stops_at_either_end_token(self):
        for export, config in ((7, [6, 8]), ([7], 8), (8, 7), ([7, 8], [6]), ([[7, 8]], 6)):
            with self.subTest(export=export, config=config):
                self.export_stops = export
                (self.root / "generation_config.json").write_text(json.dumps(dict(eos_token_id=config)))
                self.assertEqual(self.ask(ET), [("35", False)] * 2)

    def test_ort_prompt_ends_with_one_empty_thought(self):
        prefix = "question about <think>\nassistant\n"
        for suffix in ("", "<think>\n", check.NO_THOUGHT, "<think> </think>\n", check.NO_THOUGHT * 2):
            with self.subTest(suffix=suffix):
                self.og.Tokenizer.return_value.apply_chat_template.return_value = prefix + suffix
                self.ask(ORT)
                self.tok.encode.assert_called_with(prefix + check.NO_THOUGHT)

    def test_ort_uses_both_sets_of_stops(self):
        tok = self.og.Tokenizer.return_value
        tok.eos_token_ids = [7]
        self.assertEqual(self.ask(ORT), [("35", False)] * 2)
        tok.eos_token_ids = [8]
        self.config.write_text('{"model":{"eos_token_id":7}}')
        self.assertEqual(self.ask(ORT), [("35", False)] * 2)
        del tok.eos_token_ids
        self.config.write_text('{"model":{"eos_token_id":8}}')
        self.assertEqual(self.ask(ORT), [("35", False)] * 2)

    def test_ort_early_end_is_not_an_answer(self):
        for done in ([True], [False, True]):
            gen = self.generator(None, None)
            gen.is_done.side_effect = done
            self.og.Generator.side_effect = [gen]
            save = Mock()
            with self.subTest(done=done), self.assertRaisesRegex(RuntimeError, "end token"):
                check.ask_ortgenai(self.root, self.opts, [("one", "")], 3, 10, save)
            save.assert_not_called()

    def test_room_comes_from_the_model(self):
        self.assertEqual(maths.room(dict(runtime=ET), self.root), 17)
        self.et.method_names.remove("get_max_context_len")
        self.assertEqual(maths.room(dict(runtime=ET), self.root), 19)
        self.assertEqual(maths.room(dict(runtime=ORT), self.root), 4096)
        self.config.write_text('{"model":{"context_length":37}}')
        self.assertEqual(maths.room(dict(runtime=ORT), self.root), 37)

    def cpu_record(self, file):
        base = json.loads(min(maths.RESULTS.glob("*/llama.cpp*__cpu.jsonl")).read_bytes())
        if file["runtime"] == ET:
            base["room"] = "2,048 tokens for the prompt and the reply together"
        return dict(base, ref=answers.model_list.ref_of(file), sha256=file["sha256"], runtime=file["runtime"],
                    engine=maths.engine(file["runtime"], None), how=maths.HOW, on="Linux x86_64", machine="Intel Xeon", backend="cpu")

    def test_both_readers_reject_disguised_cpu_exports_and_wrong_room(self):
        known = maths.known_files(maths.ROOT)
        paths = set()
        other = json.loads(next(maths.RESULTS.glob("*/litert-lm*")).read_bytes())
        for file in right_answers.cpu_files(maths.ROOT):
            r = self.cpu_record(file)
            disguised = dict(r, runtime="litert-lm", engine="litert-lm 0.21.0", backend="gpu")
            bad = [disguised, dict(disguised, sha256=other["sha256"]), dict(disguised, ref=other["ref"]),
                   dict(r, backend="gpu"), dict(r, engine="litert-lm 0.21.0"), dict(r, engine=r["engine"] + "rc1")]
            if file["runtime"] == ET:
                bad.extend([dict(r, room="9 tokens for the prompt and the reply together"),
                            {k: v for k, v in r.items() if k != "room"}])
            for record in bad:
                path = Path(right_answers.FOLDER) / r["date"] / f"bad-{len(paths)}.jsonl"
                paths.add(path.as_posix())
                maths.write(self.root / path, record)
                with self.subTest(path=path), self.assertRaises(ValueError):
                    maths.checked((self.root / path).read_bytes(), known)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            counts = right_answers.counted(self.root, refresh=True)
        self.assertEqual(counts.bad, paths)
        self.assertFalse(counts)
        for path in paths:
            self.assertEqual(err.getvalue().count(path), 1)

    def test_other_runtimes_cannot_claim_graphs_or_apple_files(self):
        known = right_answers.Known(maths.ROOT)
        sample = json.loads(next(maths.RESULTS.glob("*/litert-lm*")).read_bytes())
        self.assertEqual(maths.checked(maths.line(sample).encode(), known), sample)
        graphs = [f["graph"] for f in right_answers.cpu_files(maths.ROOT) if "graph" in f]
        listed = map(json.loads, (maths.ROOT / right_answers.PAGE_FILES).read_bytes().splitlines())
        apple = [mark[7:] for row in listed if row["kind"] in ("coreai", "mlx")
                 for mark in [row["mark"], *row.get("also", [])] if mark.startswith("sha256:")]
        for sha in graphs + apple:
            with self.subTest(sha=sha):
                self.assertIn(sha, known)
                with self.assertRaises(ValueError):
                    maths.checked(maths.line(dict(sample, sha256=sha)).encode(), known)

    def test_a_list_with_a_comment_and_a_room_without_a_number(self):
        known = right_answers.Known(maths.ROOT)
        sample = json.loads(next(maths.RESULTS.glob("*/litert-lm*")).read_bytes())
        with self.assertRaises(ValueError):
            maths.checked(maths.line(dict(sample, room=", tokens for the prompt and the reply together")).encode(), known)
        path = self.root / right_answers.PAGE_FILES
        path.parent.mkdir(parents=True)
        path.write_text('# files\n\n{"kind": "coreai", "mark": "sha256:' + "a" * 64 + '"}\n')
        self.assertEqual(maths.apple_runtimes(self.root), {"a" * 64: "core-ai"})

    def test_a_newer_cpu_release_comes_before_a_later_day(self):
        for runtime in VERSIONS:
            with self.subTest(runtime=runtime):
                counts = [dict(record=dict(runtime=runtime, engine=f"{runtime} {version}", date=day, path=day, how=maths.HOW, right="1" * 300))
                          for version, day in (("1.9.9", "2027-01-03"), ("1.10.0", "2027-01-01"), ("1.10.0", "2027-01-02"))]
                self.assertEqual(right_answers.newest(counts)["date"], "2027-01-02")

    def test_prereleases_stop_before_the_first_question(self):
        plan = self.root / "plan.json"
        for runtime, version in ((ET, "1.5.1rc1"), (ORT, "0.20.0.dev2")):
            f = next(f for f in right_answers.cpu_files(maths.ROOT) if f["runtime"] == runtime)
            plan.write_text(json.dumps(dict(f, ref=answers.model_list.ref_of(f), model="Qwen 3 0.6B", source_directory=str(self.root))))
            with self.subTest(version=version), patch.object(check.importlib.metadata, "version", return_value=version), \
                    patch.object(answers, "verify_plan", return_value=True), patch.object(answers, "installed", return_value=True), \
                    patch.object(compare, "this_computer", return_value="linux-cpu"), patch.object(compare, "require_memory"), \
                    patch.object(answers, "measure", side_effect=ValueError("asked")) as measure, contextlib.redirect_stderr(io.StringIO()) as err, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(answers.main(["--missing", "--file-plan", str(plan), "--out", str(self.root)]), 2)
                measure.assert_not_called()
                message, = err.getvalue().splitlines()
                self.assertIn(version, message)

    def test_count_rechecked_and_matched_to_a_speed(self):
        known = maths.known_files(maths.ROOT)
        names = maths.known_names(maths.ROOT)
        for runtime in VERSIONS:
            with self.subTest(runtime):
                f = next(f for f in right_answers.cpu_files(maths.ROOT) if f["runtime"] == runtime)
                ref = answers.model_list.ref_of(f)
                self.assertIn(ref, names)
                self.assertEqual(asked._model(ref), "Qwen 3 0.6B")
                r = self.cpu_record(f)
                self.assertEqual(maths.checked(maths.line(r).encode(), known), r)
                for bad in (dict(engine="litert-lm 1.0"), dict(engine=runtime+" invalid"), dict(backend="gpu"),
                            dict(sha256="0"*64), dict(ref="another/file"), dict(how=maths.HOW_TOGETHER)):
                    with self.assertRaises(ValueError):
                        maths.checked(maths.line(dict(r, **bad)).encode(), known)
                arm = runtime + ("-cpu" if runtime == ORT else "-xnnpack")
                point = dict(sha256=f.get("graph", f["sha256"]), engine=r["engine"], arm=arm)
                line = dict(arm=arm, model="Qwen3", current=point)
                with patch.object(asked, "counted", return_value={runtime: [dict(sha256=f["sha256"], record=dict(r, path="x"))]}):
                    self.assertEqual(asked.count(line)["right"], r["right"][:300].count("1"))
                    point.update(sha256="", rows=[dict(_opened=[f.get("graph", f["sha256"])])])
                    self.assertEqual(asked.count(line)["right"], r["right"][:300].count("1"))
                    point["sha256"] = "0"*64
                    self.assertIsNone(asked.count(line))

    def test_onnx_graph_needs_consistent_revision_and_opened_files(self):
        import records
        import render_leaderboard as board
        recipe = next(r for r in json.loads((maths.ROOT / "models/ortgenai-recipes.json").read_bytes())["recipes"]
                      if "model.onnx.data" in r["files"] and "/cpu-" in r["folder"])
        graph = recipe["model_onnx_sha256"]
        f = next(f for f in right_answers.cpu_files(maths.ROOT) if f.get("graph") == graph)
        mine = dict(self.cpu_record(f), path="onnx", right="1"*300)
        stored = {ORT: [dict(sha256=f["sha256"], record=mine)]}
        arm = ORT + "-cpu"
        line = dict(arm=arm, model="Qwen 3 4B", repo=f["repo"], file=f["file"])
        a = dict(model_id=f["repo"], model_file=f["file"] + "/model.onnx", date="2027-01-01", records=[("run", "")])
        folder = SimpleNamespace(results=self.root, raw=self.root)
        data = recipe["files"]["model.onnx.data"]["sha256"]
        for sha in (graph, ""):
            for rev, commit, digest, matches in (("", "", "", True), (f["revision"], "", data, True), ("a"*40, "", data, False),
                                                 ("other", f["revision"], data, False), ("", "b"*40, data, False),
                                                 (f["revision"], "", "b"*64, False), ("", "", graph, False)):
                opened = [dict(file="model.onnx", sha256=graph)]
                if digest:
                    opened.append(dict(file=f["file"] + "/model.onnx.data", sha256=digest))
                run = dict(modelRevision=commit, model=dict(file=f["file"], sha256=sha, hfRevision=rev), conditions=dict(openedFiles=opened))
                row = records._details(folder, self.root / "run", run, "")
                point = dict(arm=arm, engine=VERSIONS[ORT], sha256=sha, rows=[row])
                with self.subTest(sha=sha, rev=rev, commit=commit, digest=digest), patch.object(asked, "counted", return_value=stored), \
                        patch.object(right_answers, "counted", return_value=stored), patch.object(board, "_records", return_value=[run]), \
                        patch.object(board, "_first_runs", return_value={}), patch.object(board, "mlx_file", return_value=(8,)), \
                        patch.object(board, "mlx_count", return_value=dict(mine, path="mlx")):
                    self.assertEqual(bool(asked.count(dict(line, current=point))), matches)
                    self.assertEqual(board._lighter_file(arm, dict(a, model_sha256=sha), 4), "" if matches else board.NOT_COUNTED)
        rows = [dict(_opened=[graph, data]), dict(_opened=[graph])]
        line["current"] = dict(sha256="", rows=rows)
        self.assertIn(f["sha256"], asked.contents_of(line))
        rows[1]["_opened"].append("c"*64)
        self.assertNotIn(f["sha256"], asked.contents_of(line))

    def test_extra_files_inside_the_onnx_folder_break_the_match(self):
        for pin in right_answers.cpu_files(maths.ROOT):
            if "graph" not in pin:
                continue
            graph, folder = pin["graph"], pin["file"]
            model = dict(path="/cache/local/model.onnx", sha256=graph)
            for part in (dict(file="changed.dat"), dict(name="./extra.json"), dict(path="/cache/local/more.dat"),
                         dict(file=folder + "/changed.dat"), dict(path="/hub/" + folder + "/sub/config.json"),
                         dict(path=r"C:\cache\cpu-int4-kld-block-128\extra.dll")):
                with self.subTest(graph=graph, part=part):
                    opened = [dict(part, sha256="b" * 64), model]
                    self.assertEqual(right_answers.folder_of(graph, opened=opened), graph)
                    self.assertEqual(right_answers.folder_of(graph, opened=[model, part]), graph)
                    self.assertEqual(right_answers.folder_of(graph, opened=[part], file=model["path"]), graph)
            bare = [dict(file="model.onnx", sha256=graph)]
            self.assertEqual(right_answers.folder_of(graph, opened=[*bare, dict(file="sub/extra.json", sha256="b" * 64)]), graph)
            windows = [dict(path=r"C:\cache\local\model.onnx", sha256=graph), dict(path=r"C:\runtime\onnxruntime.dll", sha256="b" * 64)]
            for opened in (windows, [*bare, windows[1]]):
                self.assertEqual(right_answers.folder_of(graph, opened=opened), pin["sha256"])
            for path in ("/usr/lib/libonnxruntime.so", "runtime/onnxruntime.dll", "/cache/local2/config.json"):
                with self.subTest(graph=graph, path=path):
                    opened = [model, dict(path=path, sha256="b" * 64)]
                    self.assertEqual(right_answers.folder_of(graph, opened=opened), pin["sha256"])

    def test_the_plan_checks_the_tokenizer_and_the_whole_onnx_folder(self):
        files = list(right_answers.cpu_files(maths.ROOT))
        f = next(f for f in files if f["runtime"] == ET)
        self.assertTrue(f["tokenizer"]["repo"].startswith("Qwen/"))
        self.assertRegex(f["tokenizer"]["revision"], "^[a-f0-9]{40}$")
        f = dict(f, tokenizer_directory=str(self.root), source_directory=self.root)
        with self.assertRaisesRegex(ValueError, "tokenizer"):
            answers.verify_plan(f)
        ort = next(f for f in files if f["runtime"] == ORT)
        listed = [json.loads(row) for row in (maths.ROOT / "next/lists/files.jsonl").read_text().splitlines()]
        self.assertEqual({f["sha256"] for f in files if f["runtime"] == ORT},
                         {r["mark"][7:] for r in listed if r["kind"] == "onnx" and r["from"].endswith(ort["file"] + "/")})
        graph = self.root / "model.onnx"
        graph.write_bytes(b"graph")
        digest = check.content_key(self.root, ORT)
        self.assertEqual(digest, check.model_bits.content_key({p.name: check.sha256(p) for p in self.root.iterdir()}))
        graph.write_bytes(b"other graph")
        self.assertNotEqual(digest, check.content_key(self.root, ORT))
        graph.write_bytes(b"graph")
        (self.root / "chat_template.jinja").write_text("another template")
        self.assertNotEqual(digest, check.content_key(self.root, ORT))

    def test_thread_counts_and_load_errors(self):
        self.og.Model.side_effect = RuntimeError("engine could not read graph")
        with self.assertRaisesRegex(RuntimeError, "engine could not read graph"):
            self.ask(ORT)
        overlay = json.loads(self.og.Config.return_value.overlay.call_args.args[0])
        self.assertEqual(overlay["model"]["decoder"]["session_options"]["intra_op_num_threads"], 6)
        self.et.load_method.side_effect = RuntimeError("engine could not read method")
        with self.assertRaisesRegex(RuntimeError, "engine could not read method"):
            self.ask(ET)
        self.lib._unsafe_reset_threadpool.assert_called_with(6)
        self.torch.set_num_threads.assert_called_once_with(1)
        self.og.disable_telemetry_events.assert_called_once_with()

    def test_inventory_lists_six_pinned_cpu_exports_without_the_hub(self):
        path = self.root / "files.json"
        lines = []
        for f in right_answers.cpu_files(maths.ROOT):
            arm = f["runtime"] + ("-cpu" if f["runtime"] == ORT else "-xnnpack")
            model = f["repo"] if f["runtime"] == ORT else f["made_from"]["repo"]
            lines.append(dict(arm=arm, model=model, current=dict(sha256=f.get("graph", f["sha256"]), decode_tps=5)))
        with patch.object(answers, "installed", return_value=True), patch.object(answers, "page_lines", return_value=lines), \
                patch.object(answers.compare, "this_computer", return_value="linux-cpu"), patch.object(answers.compare, "require_memory"), \
                patch.object(answers, "on_main", side_effect=AssertionError):
            code = answers.main(["--missing", "--inventory", str(path), "--runtime", ET, "--runtime", ORT, "--include-counted"])
        self.assertEqual(code, 0)
        planned = json.loads(path.read_text())
        self.assertEqual(sorted(f["runtime"] for f in planned), [ET]*3 + [ORT]*3)
        known = maths.known_files(maths.ROOT)
        for f in planned:
            self.assertEqual(f["ref"], answers.model_list.ref_of(f))
            self.assertTrue(f["bytes"] > 0)
            self.assertIn(f["sha256"], known)
            if f["runtime"] == ET:
                self.assertIn("tokenizer_config.json", f["tokenizer"]["files"])

    def test_file_plans_publish_300_answers_and_reject_changed_content(self):
        for runtime in VERSIONS:
            with self.subTest(runtime), contextlib.ExitStack() as stack:
                root = self.root / runtime
                root.mkdir()
                path = root / ("model.pte" if runtime == ET else "onnx")
                if runtime == ORT:
                    path.mkdir()
                    (path / "genai_config.json").write_bytes(self.config.read_bytes())
                data = path if runtime == ET else path / "model.onnx"
                data.write_bytes(b"weights")
                f = dict(runtime=runtime, file=path.name, repo="org/Qwen3-0.6B", revision="a"*40, bytes=data.stat().st_size,
                         sha256=check.content_key(path, runtime), source_directory=str(root), model="Qwen 3 0.6B")
                f["ref"] = answers.model_list.ref_of(f)
                if runtime == ET:
                    files = {p.name: check.sha256(p) for p in self.root.glob("*.json")}
                    f.update(context=17, tokenizer_directory=str(self.root), tokenizer=dict(repo="Qwen/Qwen3-0.6B", revision="b"*40, files=files))
                stack.enter_context(patch.object(right_answers, "cpu_files", return_value=[f]))
                stack.enter_context(patch.object(check.importlib.metadata, "version", return_value=VERSIONS[runtime] + "+cpu"))
                stack.enter_context(patch.object(answers, "installed", return_value=True))
                stack.enter_context(patch.object(compare, "this_computer", return_value="linux-cpu"))
                stack.enter_context(patch.object(maths, "computer", return_value=("Linux x86_64", "Intel Xeon")))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                error = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
                self.tok.decode.side_effect = ("#### " + n for _, n in maths.questions(300))
                plan = root / "plan.json"
                plan.write_text(json.dumps(f))
                args = ["--missing", "--file-plan", str(plan), "--out", str(root / "work"), "--results", str(root / "results")]
                self.assertEqual(answers.main(args + ["--backend", "gpu"]), 2)
                self.assertEqual(answers.main(args), 0, error.getvalue())
                record, = (root / "results").glob("*/*.jsonl")
                r = maths.checked(record.read_bytes(), {f["sha256"]})
                self.assertEqual(r["engine"], runtime + " " + VERSIONS[runtime])
                self.assertTrue(maths.named_for(r, record.name))
                self.assertEqual((r["right"], "room" in r), ("1"*300, runtime == ET))
                data.write_bytes(b"changed")
                self.assertEqual(answers.main(args), 2)
                self.assertIn("model contents do not match", error.getvalue())


if __name__ == "__main__":
    unittest.main()

"""Ask stand-ins through the three chat paths. No program, network or model file is needed."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

import answer_check as check
import answers
from answers import asked, compare, maths, selected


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
        self.files = [self.file(rt, "Small-1B", rt) for rt in check.ASK]
        self.lines = []
        for obj, name, value in (
            (maths, "RESULTS", self.results), (asked, "ROOT", str(self.root)),
            (maths, "computer", lambda: ("Computer", "Chip")), (maths, "room", lambda *a: 4096),
            (answers, "installed", lambda rt: "program"), (compare, "this_computer", lambda: compare.DEVICE),
            (answers.model_list, "compiled_ids", lambda: {}), (compare, "memory_bytes", lambda: 10**10),
            (compare, "source_of", lambda f: self.root), (answers, "page_lines", lambda: self.lines),
            (answers.model_list, "load", lambda: {"models": [{"files": self.files}]}),
            (answers, "selected", lambda args: [dict(f) for f in self.files if not args.runtime or f["runtime"] in args.runtime]),
            (check.importlib.metadata, "version", lambda _: self.version), (check, "llama_version", lambda _: "version (build 1234)"),
            (check, "reply_tokens", lambda c: 2048 if c.cut else 3),
            (check.socket, "socket", MagicMock()), (check.urllib.request, "urlopen", self.urlopen),
            (check.subprocess, "Popen", MagicMock()), (maths.time, "monotonic", lambda: self.clock),
        ):
            stack.enter_context(patch.object(obj, name, value))
        check.socket.socket.return_value.__enter__.return_value.getsockname.return_value = ("localhost", 1234)
        check.subprocess.Popen.return_value.poll.return_value = None
        mlx = SimpleNamespace(core=SimpleNamespace(gpu="gpu", set_default_device=lambda device: None))
        tok = SimpleNamespace(apply_chat_template=self.template)
        lm = SimpleNamespace(load=lambda *a, **kw: ("model", tok), stream_generate=self.generate)
        lite = SimpleNamespace(Backend=SimpleNamespace(CPU=lambda: "cpu", GPU=lambda: "gpu"),
                               Engine=self.engine, SamplerConfig=dict, ThinkingConfig=dict)
        stack.enter_context(patch.dict(sys.modules, {"litert_lm": lite, "mlx_lm": lm, "mlx": mlx, "mlx.core": mlx.core}))
        self.clear()
        self.addCleanup(self.clear)

    def clear(self):
        asked.counted.cache_clear()
        asked._load.cache_clear()
        asked.checked.cache_clear()

    def file(self, runtime, model, name):
        return dict(runtime=runtime, model=model, ref="org/repo/" + name, repo="org/repo", file=name,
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
            return contextlib.nullcontext(SimpleNamespace(status=200))
        body = json.loads(req.data)
        self.assertEqual((body["temperature"], body["max_tokens"], body["chat_template_kwargs"]["enable_thinking"]), (0, 2048, False))
        text, cut = self.reply(body["messages"][0]["content"])
        choice = dict(message=dict(content=text), finish_reason="length" if cut else "stop")
        return io.StringIO(json.dumps(dict(choices=[choice], usage=dict(completion_tokens=3))))

    def command(self, *args, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(output):
            result = answers.main([*args, "--out", str(self.out)])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def test_full_runs_and_cut(self):
        text = self.command("small")
        self.assertEqual(self.prompts, [p for p, _ in self.pairs] * 3)
        self.assertEqual(text.count("299 of 300 right, 1 reply cut"), 3)
        self.assertEqual(text.count(asked.GAP_WORDS[1]), 3)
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

    def test_only_the_number_used_to_judge_each_reply_is_published(self):
        replies = [("#### 6,000 - 3,000 = 3,000", False), ("#### -1.50 kg", False),
                   ("I don't know.", False), ("#### Step 2\nThe answer is 8.", True)]
        with patch.object(self, "reply", side_effect=replies):
            self.command("small", "--runtime", "litert-lm", "--questions", "4")
        record = json.loads(next(self.out.glob("*.jsonl")).read_bytes())
        self.assertEqual(record["said"], ["3000", "-1.5", "", "8"])
        self.assertEqual(record["no_number"], 1)
        self.assertEqual(record["cut_replies"], [3])

    def test_refuse_an_extracted_answer_with_words(self):
        with patch.object(maths.gsm8k_answer, "extract", return_value="18 eggs"):
            text = self.command("small", "--runtime", "litert-lm", "--questions", "1", code=2)
        self.assertIn("question 1", text)
        self.assertFalse(list(self.out.glob("*.jsonl")))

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
        self.files[0]["sha256"] = "a" * 64
        self.assertIn("sha256 changed", self.command(*args))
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
        first = dict(ref="one", sha256="a" * 64, right="1" * 300)
        second = dict(ref="two", sha256="b" * 64, right="1" * 294 + "000000")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            answers.differences([first, second])
        self.assertIn("p = 0.03125", output.getvalue())
        self.assertIn(asked.GAP_WORDS[0], output.getvalue())

    def test_cannot_answer(self):
        with patch.object(self, "reply", return_value=("", False)):
            self.command("small", code=2)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.results.exists())

    def line(self, file, speed=1):
        return dict(model=file["model"], arm=file["runtime"], current=dict(sha256=file["sha256"], decode_tps=speed,
                    arm=file["runtime"], engine="old"))

    def test_missing_and_hours(self):
        big = self.file("llama.cpp", "Large-2B", "large")
        counted = self.file("litert-lm", "Small-1B", "counted")
        no_speed = self.file("llama.cpp", "Large-2B", "slow")
        self.files = [big, self.files[0], counted, self.files[1], no_speed]
        self.lines = [self.line(f) for f in self.files[:-1]] + [self.line(no_speed, 0), self.line(big)]
        self.lines[1]["current"].update(sha256="", rows=[dict(_opened=[self.files[1]["sha256"]])])
        maths.write(self.results / "day/a.jsonl", dict(counted, date="day", right="1" * 300,
                                                       engine="litert-lm 1.0", said=[v for _, v in self.pairs]))
        with patch.object(asked, "checked", return_value=dict.fromkeys(check.ASK)):
            text = self.command("--missing", "--dry-run")
            self.assertEqual([line.split(",")[0] for line in text.splitlines()], ["Small-1B", "Small-1B", "Large-2B"])
            self.assertFalse(self.out.exists())
            self.command("--missing", "--max-gb", "0.5", code=2)
            self.command("--missing", "--hours", "0.1")
            self.assertFalse(self.prompts)
            self.cost = 10
            self.command("--missing", "--hours", "0.51")
            self.assertEqual(len(self.prompts), 10)
            self.command("--missing", "--hours", "0.51")
            self.assertEqual(len(self.prompts), 20)
            self.command("--missing", "--hours", "0.9")
            self.assertEqual(len(self.prompts), 310)
            self.assertEqual(len(asked.counted()["litert-lm"]), 2)
            self.lines = [self.line(self.files[1]), self.line(counted)]
            self.assertIn("No counts missing", self.command("--missing"))


if __name__ == "__main__":
    unittest.main()

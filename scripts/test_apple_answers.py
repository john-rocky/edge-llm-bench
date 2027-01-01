"""Local plans and school maths through the stand-ins used by the Mac speed tests."""
import ast
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import answer_check as check
import answers
from answers import asked, compare, maths, model_files
from test_answers import Tokens

ROOT = maths.ROOT
CORE = "core-ai 1.0.0-10-gbd3c539"
VLM = "mlx-vlm 0.8.6 (mlx 0.33.0)"
KINDS = ("k2_horizon", "inkling2_loop", "lfm3_vl", "lfm3")
FILES = [json.loads(line) for line in (ROOT / "next/lists/files.jsonl").read_bytes().splitlines()]


def standin(path, name):
    # Importing the speed tests would also install their mocks of the public tables.
    tree = ast.parse((ROOT / path).read_text())
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))


class Local(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.folder = self.root / "local folder"
        self.folder.mkdir()
        self.plan = self.root / "plan.json"
        self.results = self.root / "results"
        self.out = self.root / "work"
        self.options = ["--missing", "--file-plan", str(self.plan), "--out", str(self.out), "--results", str(self.results)]
        self.device = stack.enter_context(patch.object(compare, "this_computer", return_value=compare.DEVICE))
        stack.enter_context(patch.object(maths, "computer", return_value=("macOS", "Apple M4 Max")))
        stack.enter_context(patch.object(compare, "require_memory"))
        stack.enter_context(patch.object(check.model_bits, "open_hub", side_effect=AssertionError("unexpected download")))
        stack.enter_context(patch.dict(os.environ))
        os.environ.pop("CORE_AI_PROGRAM", None)
        self.stack = stack

    def command(self, *args, code=0):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            result = answers.main(list(args))
        self.assertEqual(result, code, err.getvalue() + out.getvalue())
        return err.getvalue() if code else out.getvalue()

    def make_plan(self, mark):
        data = self.command("--plan-for", mark, str(self.folder))
        self.plan.write_text(data)
        return json.loads(data)

    def publish(self, args, key):
        self.command(*args)
        path, = self.results.glob("*/*.jsonl")
        record = maths.checked(path.read_bytes(), {key})
        self.assertTrue(maths.named_for(record, path.name))
        self.assertEqual((record["how"], record["token_limit"], record["questions"]), (maths.HOW, 2048, maths.question_info(300)))
        return record


class CoreAI(Local):
    def setUp(self):
        super().setUp()
        self.program = self.root / "replies"
        self.program.write_text(f"#!{sys.executable} -B\nversion = {CORE.split()[1]!r}\n" + standin("next/test_coreai.py", "PROGRAM"))
        self.program.chmod(0o755)
        self.version = subprocess.CompletedProcess([], 0, (CORE + "\n").encode(), b"")
        self.graph = self.folder / "assets" / "test.aimodel" / "main.mlirb"
        self.graph.parent.mkdir(parents=True)
        self.graph.write_bytes(b"graph")
        self.sha = check.sha256(self.graph)
        self.meta = self.folder / "metadata.json"
        self.meta.write_text(json.dumps(dict(assets=dict(main="assets/test.aimodel"), engine="CoreAIPipelinedEngine")))
        self.args = SimpleNamespace(backend="gpu", core_ai_program=self.program)
        self.pairs = maths.questions(2)

    def test_graph_mark_comes_from_the_manifest(self):
        self.assertEqual(check.graph_key(self.folder), self.sha)
        (self.folder / "tokenizer.json").write_text("another tokenizer")
        decoy = self.folder / "other.aimodel"
        decoy.mkdir()
        (decoy / "main.mlirb").write_bytes(b"unused")
        self.assertEqual(check.graph_key(self.folder), self.sha)
        self.graph.write_bytes(b"other")
        self.assertNotEqual(check.graph_key(self.folder), self.sha)
        self.meta.write_text('{"assets":{"main":"../outside.aimodel"}}')
        with self.assertRaises(ValueError):
            check.graph_key(self.folder)

    def test_a_bundle_has_one_mark_here_and_on_the_hub(self):
        """Every file counts in the mark that ./bench compare and the published lists use. The list of next/ names the graph."""
        data = {"export/" + p.relative_to(self.folder).as_posix(): p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        files = {k: {"size": len(v), "sha256": self.sha if k.endswith("mlirb") else None} for k, v in data.items()}
        with patch.object(check.model_bits, "hub_files", return_value=("rev", files)), \
                patch.object(check.model_bits, "open_hub", side_effect=lambda url: io.BytesIO(data[url.split("/rev/")[1]])):
            got = model_files.coreai_bundle("org/repo", "export", None)
        self.assertEqual(got["sha256"], check.content_key(self.folder, "core-ai"))
        self.assertEqual(got["sha256"], check.folder_key(self.folder))
        self.assertNotEqual(got["sha256"], check.graph_key(self.folder))

    def test_program_keeps_the_reply_and_only_the_reply(self):
        os.environ["CORE_AI_PROGRAM"] = str(self.program)
        saved = []
        engine, out = check.ask_core_ai(self.folder, SimpleNamespace(backend="gpu"), iter(self.pairs), 41, 4096, saved.append)
        text = 'On-device AI works offline.\n{"context_tokens": 8192}\n{"prompt_tokens": 2}\nCafé 1'
        self.assertEqual((engine, saved), (CORE, out))
        self.assertEqual([(x["text"], x["full"]) for x in saved], [(text, False)] * 2)

    def test_version_before_any_question(self):
        for result, why in ((subprocess.CompletedProcess([], 0, b"core-ai 9.9.9\n", b""), "core-ai 9.9.9"),
                            (subprocess.CompletedProcess([], 0, b"", b""), "no output"),
                            (subprocess.CompletedProcess([], 0, self.version.stdout + b"more\n", b""), "more"),
                            (subprocess.CompletedProcess([], 3, self.version.stdout, b"bad\nengine"), "exited with 3"),
                            (OSError("cannot start"), "cannot start")):
            def version(argv, **kwargs):
                self.assertEqual(argv, [str(self.program), "--version"])
                if isinstance(result, OSError):
                    raise result
                return result

            saved = []
            with self.subTest(why=why), patch.object(subprocess, "run", version):
                with self.assertRaises((ValueError, RuntimeError)) as caught:
                    check.ask_core_ai(self.folder, self.args, self.pairs, receive=saved.append)
                message, = str(caught.exception).splitlines()
                self.assertIn(CORE, message)
                self.assertIn(why, message)
                self.assertFalse(saved)

    def ask_once(self, result):
        self.program.write_text(f"""#!{sys.executable} -B
import sys
if sys.argv[1:] == ["--version"]:
    print({CORE!r})
else:
    sys.stdout.buffer.write({result.stdout!r})
    sys.stderr.buffer.write({result.stderr!r})
""")
        saved = []
        check.ask_core_ai(self.folder, self.args, self.pairs[:1], receive=saved.append)
        return saved

    def test_reply_keeps_carriage_returns(self):
        text = "x\r\ny\rz\r"
        result = self.response(text, dict(prompt_tokens=2, reply_tokens=4, prefill_tps=20, ttft_ms=100))
        self.assertEqual(self.ask_once(result), [dict(text=text, full=False)])

    def test_reply_needs_the_first_header_and_final_timings(self):
        facts = dict(prompt_tokens=2, reply_tokens=4, prefill_tps=20, ttft_ms=100)
        for header in ("", "<<< reply 2 >>>\n", " <<< reply 1 >>>\n", "noise\n<<< reply 1 >>>\n"):
            result = self.response("42", facts)
            result.stdout = header.encode() + result.stdout.partition(b"\n")[2]
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "header"):
                self.ask_once(result)
        for missing in facts:
            result = self.response("42", {k: v for k, v in facts.items() if k != missing})
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, "JSON"):
                self.ask_once(result)

    def test_limit_counts_the_hidden_stop_and_fixed_prompt(self):
        os.environ["CORE_AI_PROGRAM"] = "unused"
        text = "  text\n<<< reply 1 >>>\nmore text\n"
        for backend, size, count, reason, full in (
                ("gpu", None, 9, None, False), ("gpu", None, 10, None, True),
                ("npu", 26, 5, None, False), ("npu", 26, 6, None, True),
                ("npu", 26, 6, "eos", False), ("gpu", None, 3, "length", True)):
            with self.subTest(backend=backend, count=count, reason=reason):
                self.args.backend = backend
                facts = dict(prompt_tokens=20, reply_tokens=count, context_tokens=size, prefill_tps=200, ttft_ms=100)
                if reason:
                    facts["stop_reason"] = reason
                result = self.response(text, facts, backend)
                with patch.object(subprocess, "run", side_effect=[self.version, result]) as run:
                    _, (reply,) = check.ask_core_ai(self.folder, self.args, self.pairs[:1], 10, 4096)
                self.assertEqual((reply["text"], reply["full"]), (text, full))
                self.assertEqual(str(run.call_args.args[0][0]), str(self.program))

    def response(self, text, facts, backend="gpu"):
        device = "StaticShapeEngine" if backend == "npu" else "CoreAIPipelinedEngine"
        stdout = f"<<< reply 1 >>>\n{text}\n{json.dumps(facts)}\n"
        return subprocess.CompletedProcess([], 0, stdout.encode(), f"noise\ndevice: {device}\n".encode())

    def test_diagnostics_and_bad_output(self):
        with self.assertRaisesRegex((ValueError, RuntimeError), "CORE_AI_PROGRAM"):
            check.ask_core_ai(self.folder, SimpleNamespace(backend="gpu"), self.pairs)
        wrong = self.response("text", dict(prompt_tokens=2, reply_tokens=3, context_tokens=10, prefill_tps=20, ttft_ms=100), "npu")
        for result, why in ((subprocess.CompletedProcess([], 1, b"", b"bad engine"), "bad engine"),
                            (subprocess.CompletedProcess([], 0, b"<<< reply 1 >>>\n42\n", b""), "JSON"),
                            (self.response("42", {}), "JSON"), (wrong, "gpu")):
            saved = []
            with self.subTest(why=why), patch.object(subprocess, "run", side_effect=[self.version, result]), self.assertRaisesRegex(
                    (RuntimeError, ValueError), why):
                check.ask_core_ai(self.folder, self.args, self.pairs, receive=saved.append)
            self.assertFalse(saved)

    def test_all_five_pins_and_public_checks(self):
        known = maths.known_files(ROOT)
        names = maths.known_names(ROOT)
        self.assertEqual(maths.engine("core-ai", None), CORE)
        for prefix in ("9752caf7", "4125adce", "61e2cc9d", "03b3a18b", "fb5c352a"):
            row, = [f for f in FILES if f["mark"].startswith("sha256:" + prefix)]
            sha = row["mark"][7:]
            backend = "npu" if prefix == "fb5c352a" else "gpu"
            with self.subTest(prefix=prefix), patch.object(check, "sha256", return_value=sha):
                f = self.make_plan(prefix)
                self.assertEqual((f["runtime"], f["sha256"], f["backend"]), ("core-ai", sha, backend))
                self.assertEqual(Path(f["source_directory"]) / f["file"], self.folder)
                self.assertIn(f["ref"], names)
                base = json.loads(next(maths.RESULTS.glob("*/*.jsonl")).read_text())
                r = dict(base, ref=f["ref"], runtime="core-ai", engine=CORE, how=maths.HOW, backend=backend,
                         sha256=sha, bundle_sha256="b" * 64, on="macOS", machine="Apple M4")
                r.pop("sha256_of", None)
                self.assertEqual(maths.checked(maths.line(r).encode(), known), r)
                for bad in (dict(backend="gpu" if backend == "npu" else "npu"), dict(backend="cpu"), dict(on="Windows"),
                            dict(runtime="mlx-swift"), dict(how=maths.HOW_TOGETHER), dict(ref="other/thing"), dict(engine=VLM), dict(bundle_sha256="b")):
                    with self.assertRaises(ValueError):
                        maths.checked(maths.line(dict(r, **bad)).encode(), known)
                arm = "core-ai-ane" if backend == "npu" else "core-ai"
                point = dict(arm=arm, engine=CORE, sha256=sha)
                with patch.object(asked, "counted", return_value={"core-ai": [dict(sha256=sha, record=dict(r, path="x"))]}):
                    self.assertIsNotNone(asked.count(dict(arm=arm, model=f["model"], current=point)))

    def test_engine_keeps_the_distance_from_the_release(self):
        self.assertEqual(asked.version(dict(engine=CORE)), ("core-ai", "1.0.0-10-gbd3c539"))

    def test_plan_refuses_wrong_hash_computer_program_and_processor(self):
        self.assertIn("match", self.command("--plan-for", "9752caf7", str(self.folder), code=2))
        with patch.object(check, "sha256", return_value=next(f["mark"][7:] for f in FILES if f["mark"].startswith("sha256:9752caf7"))):
            f = self.make_plan("9752caf7")
        self.device.return_value = "linux-cpu"
        self.assertIn("Mac", self.command(*self.options, "--backend", "gpu", code=2))
        self.device.return_value = compare.DEVICE
        self.assertIn("CORE_AI_PROGRAM", self.command(*self.options, "--backend", "gpu", code=2))
        os.environ["CORE_AI_PROGRAM"] = str(self.program)
        for backend in ("npu", "cpu"):
            self.assertIn("gpu", self.command(*self.options, "--backend", backend, code=2))
        self.assertIn("match", self.command(*self.options, "--backend", "gpu", code=2))
        with patch.object(check, "sha256", return_value=f["sha256"]):
            self.assertTrue(answers.verify_plan(dict(f, source_directory=self.folder)))
            self.plan.write_text(json.dumps(dict(f, backend="npu")))
            self.assertIn("match", self.command(*self.options, "--backend", "npu", code=2))

    def local_export(self):
        row = next(f for f in FILES if f["mark"].startswith("sha256:fb5c352a"))
        self.meta.write_text(json.dumps(dict(assets=dict(main="assets/test.aimodel"), language=dict(max_context_length=2048))))
        catalog = self.root / "next/lists/files.jsonl"
        catalog.parent.mkdir(parents=True)
        catalog.write_text(json.dumps(dict(row, mark="sha256:" + self.sha)) + "\n")
        self.stack.enter_context(patch.object(maths, "ROOT", self.root))
        return [*self.options, "--backend", "npu", "--core-ai-program", str(self.program)]

    def test_plan_checks_nested_paths_and_contents(self):
        self.local_export()
        weights = self.graph.with_name("weights.bin")
        weights.write_bytes(b"one")
        plan = dict(self.make_plan(self.sha), source_directory=self.folder)
        self.assertTrue(answers.verify_plan(plan))
        weights.write_bytes(b"two")
        self.assertFalse(answers.verify_plan(plan))
        weights.write_bytes(b"one")
        weights.rename(self.folder / weights.name)
        self.assertFalse(answers.verify_plan(plan))
        (self.folder / "linked").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            check.folder_key(self.folder)

    def test_new_tokenizer_starts_at_question_one(self):
        args = self.local_export()
        tokenizer = self.folder / "tokenizer.json"
        prompts = []

        def interrupt(path, setup, pairs, limit, context, receive):
            prompts.append(next(pairs)[0])
            receive(dict(text="42", full=False))
            raise RuntimeError("interrupted")

        with patch.dict(maths.ASK, {"core-ai": interrupt}):
            tokenizer.write_text("one")
            self.make_plan(self.sha)
            self.assertIn("interrupted", self.command(*args, code=2))
            tokenizer.write_text("two")
            plan = self.make_plan(self.sha)
            self.assertIn("interrupted", self.command(*args, code=2))
        self.assertEqual(prompts, [self.pairs[0][0]] * 2)
        work, = self.out.glob("*.work")
        header, _ = map(json.loads, work.read_bytes().splitlines())
        self.assertEqual(header["bundle_sha256"], plan["bundle_sha256"])
        self.assertEqual(header["sha256"], self.sha)

    def test_failure_then_resume_and_publish(self):
        args = self.local_export()
        self.make_plan("sha256:" + self.sha)
        pairs = maths.questions(300)
        prompts = []

        def run(argv, **kwargs):
            command = list(map(str, argv))
            if command == [str(self.program), "--version"]:
                return self.version
            self.assertEqual(command[:3], [str(self.program), str(self.folder), "--prompt-file"])
            self.assertEqual(command[4:], ["--thinking", "false", "--tokens", "2048", "--replies", "1"])
            q = Path(argv[3]).read_text()
            prompts.append(q)
            if len(prompts) == 3:
                return subprocess.CompletedProcess(argv, 3, b"", b"failed here")
            if len(prompts) == 4:
                return subprocess.CompletedProcess(argv, 0, b"<<< reply 1 >>>\nunfinished", b"noise")
            facts = dict(prompt_tokens=30, reply_tokens=2018 if q == pairs[0][0] else 5, context_tokens=2048, prefill_tps=300, ttft_ms=100)
            return self.response("#### " + dict(pairs)[q], facts, "npu")

        with patch.object(subprocess, "run", run):
            self.assertIn("failed here", self.command(*args, code=2))
            self.assertIn("JSON", self.command(*args, code=2))
            self.assertFalse(list(self.results.glob("*/*.jsonl")))
            record = self.publish(args, self.sha)
        self.assertEqual(prompts, [q for q, _ in pairs[:2] + [pairs[2]] * 2 + pairs[2:]])
        self.assertEqual((record["right"], record["cut_replies"], record["engine"]), ("0" + "1" * 299, [0], CORE))
        self.assertEqual(record["room"], "2,048 tokens for the prompt and the reply together")
        self.assertEqual(record["bundle_sha256"], check.folder_key(self.folder))


class MLX(Local):
    def setUp(self):
        super().setUp()
        self.calls = self.root / "calls"
        os.environ["VLM_CALLS"] = str(self.calls)
        self.vlm = ModuleType("mlx_vlm")
        exec(standin("scripts/test_mlxlm_mac.py", "VLM_STUB"), vars(self.vlm))
        self.mx = SimpleNamespace(gpu="gpu", cpu="cpu", set_default_device=Mock())
        modules = {"mlx": SimpleNamespace(core=self.mx), "mlx.core": self.mx, "mlx_vlm": self.vlm, "mlx_lm": Mock()}
        self.stack.enter_context(patch.dict(sys.modules, modules))
        self.pins = {"mlx-vlm": "0.8.6", "mlx": "0.33.0", "mlx-lm": "0.32.2"}
        self.stack.enter_context(patch.object(check.importlib.metadata, "version", side_effect=self.pins.__getitem__))
        self.installed = self.stack.enter_context(patch.object(answers, "installed", return_value=True))
        self.args = SimpleNamespace(backend="gpu", trust_remote_code=False, together=1)
        for name in ("model.safetensors", "tokenizer.json", "tokenizer_config.json"):
            (self.folder / name).write_text("{}")
        self.config = self.folder / "config.json"
        self.config.write_text(json.dumps(dict(model_type="inkling2_loop")))

    def test_mlx_program_by_model_type(self):
        for kind in (*KINDS, "qwen3"):
            with self.subTest(kind=kind):
                self.config.write_text(json.dumps(dict(model_type=kind)))
                if kind == "lfm3_vl":
                    os.environ["VLM_TOKENIZER_ONLY"] = "1"
                pairs = maths.questions(2)
                lm = sys.modules["mlx_lm"]
                lm.load.return_value = (None, Tokens(lambda *args, **kwargs: "known"))
                lm.stream_generate.return_value = [SimpleNamespace(text="known", finish_reason="stop")]
                engine, out = check.ask_mlx(self.folder, self.args, pairs, 256)
                if kind == "qwen3":
                    self.assertEqual((engine, out[0]["text"]), ("mlx-lm 0.32.2", "known"))
                    continue
                self.assertEqual(engine, VLM)
                self.mx.set_default_device.assert_called_with("gpu")
                expected = [["load", str(self.folder)]]
                for q, _ in pairs:
                    expected += [["template", q], ["generate", []]]
                self.assertEqual(list(map(json.loads, self.calls.read_text().splitlines())), expected)
                self.calls.unlink()
                self.assertEqual([(x["text"], x["full"]) for x in out],
                                 [("A Library class can lend every book to one member and record its due date.", False)] * 2)
                lm.load.assert_not_called()

    def test_vlm_is_gpu_only_and_version_checked(self):
        with self.assertRaisesRegex(ValueError, "gpu"):
            check.ask_mlx(self.folder, SimpleNamespace(backend="cpu", trust_remote_code=False), [], 256)
        self.pins["mlx-vlm"] = "0.8.5"
        with self.assertRaisesRegex(ValueError, "0.8.6"):
            check.ask_mlx(self.folder, self.args, [], 256)
        self.assertFalse(self.calls.exists())

    def test_inventory_without_a_type_resumes_with_the_right_engine(self):
        key = check.content_key(self.folder)
        plan = dict(runtime="mlx-swift", repo="org/model", ref="org/model", sha256=key, model="K2 Horizon 7B",
                    file="", source_directory=str(self.folder), bytes=8)
        self.plan.write_text(json.dumps(plan))
        pairs = maths.questions(300)
        seen, interrupt = [], True

        def generate(model, processor, prompt, **kwargs):
            nonlocal interrupt
            if len(seen) == 1 and interrupt:
                interrupt = False
                raise RuntimeError("interrupted")
            q, answer = pairs[len(seen)]
            self.assertEqual(prompt, "user: " + q + "\nassistant:")
            seen.append(q)
            yield SimpleNamespace(text="#### " + answer, finish_reason="stop")

        self.vlm.stream_generate = generate
        self.assertIn("interrupted", self.command(*self.options, code=2))
        work, = self.out.glob("*.work")
        self.assertEqual(json.loads(work.read_text().splitlines()[0])["engine"], VLM)
        r = self.publish(self.options, key)
        self.assertEqual((r["right"], r["engine"]), ("1" * 300, VLM))
        self.assertEqual(seen, [q for q, _ in pairs])

    def test_vlm_end_reason_and_count(self):
        def generate(*args, **kwargs):
            yield SimpleNamespace(text="a", finish_reason=None, generation_tokens=1)
            yield SimpleNamespace(text="b", finish_reason=next(reasons), generation_tokens=2)
        reasons = iter(["length", "stop", None])
        self.vlm.stream_generate = generate
        saved = []
        _, out = check.ask_mlx(self.folder, self.args, maths.questions(3), 2, 4096, saved.append)
        self.assertEqual(saved, out)
        self.assertEqual([(x["text"], x["full"]) for x in saved], [("ab", True), ("ab", False), ("ab", True)])

    def test_listed_mlx_plans_check_the_folder(self):
        for prefix, kind in (("535845d7", "k2_horizon"), ("913f2627", "lfm3_vl")):
            row, = [f for f in FILES if f["mark"].startswith("sha256:" + prefix)]
            self.config.write_text(json.dumps(dict(model_type=kind)))
            with self.subTest(kind=kind), patch.object(check, "content_key", return_value=row["mark"][7:]):
                f = self.make_plan(prefix)
                self.assertEqual((f["runtime"], f["ref"]), ("mlx-swift", row["from"][3:-1]))
                self.assertTrue(answers.verify_plan(dict(f, source_directory=self.folder)))
            self.assertIn("match", self.command("--plan-for", prefix, str(self.folder), code=2))

    def test_local_inkling_pins_hash_and_asks_one_at_a_time(self):
        ref, key = "mlx-community/Inkling-2-Mini-4bit", check.content_key(self.folder)
        self.assertIn("mark", self.command("--plan-for", ref, str(self.folder), code=2))      # the list gives no digest for it, so nobody could check the folder
        row = dict(sha256=key, ref=ref, repo=ref, revision="", model="inkling-2-mini", runtime="mlx-swift")
        with patch.object(answers.answer_plans, "listed", return_value=[row]):
            f = self.make_plan(key[:8])
        self.assertEqual(f["sha256"], key)
        pairs = maths.questions(300)
        prompts = []

        def generate(model, processor, prompt, *, max_tokens, temperature):
            self.assertEqual((max_tokens, temperature), (2048, 0))
            q, answer = pairs[len(prompts)]
            self.assertEqual(prompt, "user: " + q + "\nassistant:")
            prompts.append(q)
            yield SimpleNamespace(text="#### " + answer, finish_reason="stop")

        self.vlm.stream_generate = generate
        args = [*self.options, "--together", "--kinds", "inkling2_loop"]
        for backend in ("cpu", "npu"):
            self.assertIn("gpu", self.command(*args, "--backend", backend, code=2))
        self.installed.side_effect = lambda name: name == "mlx-vlm"
        r = self.publish([*args, "--backend", "gpu"], key)
        self.assertEqual((r["runtime"], r["engine"], r["backend"], r["right"]), ("mlx-swift", VLM, "gpu", "1" * 300))
        self.assertEqual(prompts, [q for q, _ in pairs])
        self.assertEqual(asked.version(r), ("the Python package mlx-vlm", "0.8.6"))
        for bad in (dict(runtime="litert-lm"), dict(backend="cpu"), dict(backend="npu"), dict(how=maths.HOW_TOGETHER)):
            with self.assertRaises(ValueError):
                maths.checked(maths.line(dict(r, **bad)).encode(), {key})
        (self.folder / "model.safetensors").write_text("different")
        self.assertIn("match", self.command(*args, "--backend", "gpu", code=2))

    def test_mlx_count_matches_the_speed_and_names_the_program(self):
        repo = "mlx-community/K2-Horizon-7B-4bit"
        row = next(f for f in FILES if f["mark"].startswith("sha256:535845d7"))
        sha = row["mark"][7:]
        r = dict(runtime="mlx-swift", engine=VLM, right="1"*300, date="2027-01-01", path="x", cut=0)
        counts = {"mlx-swift": [dict(sha256=sha, refs=[repo], record=r)]}
        for arm in ("mlx-vlm", "mlx-swift", "mlx-lm"):
            point = dict(arm=arm, engine="0.8.6", sha256=sha)
            with self.subTest(arm=arm), patch.object(asked, "counted", return_value=counts):
                line = dict(arm=arm, repo=repo, model="K2 Horizon 7B", current=point)
                result = asked.count(line)
                self.assertEqual(result["right"], 300)
                self.assertEqual(bool(result["notes"]), arm != "mlx-vlm")
                self.assertIsNotNone(asked.count(dict(line, file=row["revision"])))
                self.assertIsNone(asked.count(dict(line, repo="other/K2-Horizon-7B-4bit")))
                self.assertIsNone(asked.count(dict(line, file="a" * 40)))


if __name__ == "__main__":
    unittest.main()

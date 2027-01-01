"""Offline GenAI releases, official folder identities, desktop launches and Android console."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import venv
import zipfile

import engines
import fetch
import places
import read_lists
import releases
import run
from next import read
from programs import ortgenai_android

HERE = Path(__file__).resolve().parent
BASE = "onnxruntime-genai"
MAC = "mac-arm64"
ANDROID = "android-arm64"
CONSOLE, = (p.read_bytes() for p in (HERE.parent / "android/bench/testdata/ortgenai").glob("*two-pass*.console.txt"))
MATCHING = CONSOLE.replace(b"1.30.0", b"1.32.0")
SINGLE = b"".join(line for line in MATCHING.split(b"ORTGENAI_PASS pass=2")[0].splitlines(True)
                  if not line.startswith(b"ORTGENAI_PASS "))
STANDIN = HERE / "testdata/ortgenai"
QUESTION = 'Explain "on-device AI".\r\nIn French, s’il vous plaît.'
GPU = {BASE + "-cuda": "linux-x64", BASE + "-directml": "windows-x64", BASE + "-ep-webgpu": MAC}
DISTRIBUTIONS = {
    BASE: (BASE, "onnxruntime"),
    BASE + "-ep-webgpu": (BASE, "onnxruntime", "onnxruntime-ep-webgpu"),
    BASE + "-cuda": (BASE + "-cuda", "onnxruntime-gpu"),
    BASE + "-directml": (BASE + "-directml", "onnxruntime-directml"),
}


def done(out, err=b"", peak=None):
    return places.Done(0, out, err, 0, [(len(out), 1.)], 2., False, peak)


class GenAI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = read_lists.read(HERE / "lists")
        cls.entries = cls.book["runtimes"]

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.mine = self.root / "lists"
        self.mine.mkdir()
        self.model = self.root / "model folder"
        self.model.mkdir()
        (self.model / "genai_config.json").write_text('{"model":{"eos_token_id":[5, 6]}}')
        (self.model / "model.onnx").write_bytes(b"model")
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_bytes(QUESTION.encode())
        stack.enter_context(patch.dict(os.environ, BENCH_MINE=str(self.mine), BENCH_CACHE=str(self.root / "cache"),
                                      QUESTION=QUESTION, FAKE_DEVICE="", HF_HOME=str(self.root / "hub")))
        stack.enter_context(patch.object(places, "LOCKS", self.root / "locks"))
        stack.enter_context(patch.object(fetch, "look", side_effect=AssertionError("unexpected download")))
        stack.enter_context(patch.object(releases, "urlopen", side_effect=AssertionError("unexpected request")))

    def test_inventory(self):
        recipes = json.loads((HERE.parent / "models/ortgenai-recipes.json").read_bytes())["recipes"]
        files = self.book.files_for(BASE)
        self.assertEqual(len(recipes), len(files))
        for r in recipes:
            source = f"hf:{r['model_id']}/{r['folder']}/"
            f, = [f for f in files if f["from"] == source]
            names = r["files"]
            self.assertEqual(r["revision"], f["revision"])
            self.assertEqual("sha256:" + fetch.model_bits.content_key({k: v["sha256"] for k, v in names.items()}), f["mark"])
            self.assertEqual(sum(v["bytes"] for k, v in names.items() if k.startswith("model.onnx")), f["bytes"])
            self.assertIs(f, self.book.file_of("sha256:" + r["model_onnx_sha256"]))
            for name in names:
                self.assertIs(f, self.book.file_of("name:" + source[3:] + name))
            processor = "gpu" if "/webgpu/" in source else "cpu"
            self.assertEqual({f["id"]}, run.first_of_each(self.book.files_for(BASE, f["model"]), "", "Mac", processor))
        self.assertEqual([], self.book.files_for(BASE, "gemma-4-e2b-it"))
        self.assertEqual({BASE+"-cpu": "cpu", BASE+"-webgpu": "gpu"}, self.entries[BASE]["also"])

    def test_no_file(self):
        err = io.StringIO()
        with patch.object(places.Here, "facts", return_value={}), redirect_stderr(err):
            code = run.main(["--runtime", BASE, "--model", "gemma-4-e2b-it", "--task", "short-chat", "--processor", "cpu"])
        self.assertEqual(2, code)
        self.assertIn("no file for gemma-4-e2b-it", err.getvalue())

    def launch(self, name, platform, tokens=9, replies=2, context=2048):
        entry = engines.on(self.entries[name], platform)
        processor, = entry["processors"]
        argv, env = engines.command(entry, ".", dict(program=sys.executable, file=self.model, prompt_file=self.prompt,
                                                    tokens=tokens, replies=replies), {"context": context}, processor)
        (self.root / "onnxruntime_ep_webgpu.py").write_text('get_ep_name = lambda: "webgpu"\nget_library_path = lambda: "plugin"\n')
        p = subprocess.run(argv, env=dict(os.environ, **env, PYTHONPATH=os.pathsep.join(map(str, (STANDIN, self.root)))),
                           capture_output=True, timeout=15)
        return entry, p

    def test_desktops(self):
        for name, platform in [(BASE, p) for p in ("linux-x64", "linux-arm64", MAC, "windows-x64", "windows-arm64")] + list(GPU.items()):
            with self.subTest(name=name, platform=platform):
                entry, p = self.launch(name, platform)
                self.assertEqual(0, p.returncode, p.stderr)
                record = run.measure(entry, "cpu" if name == BASE else "gpu", done(p.stdout, p.stderr, 123), 9, [], False, replies=2)
                self.assertIsNone(record["broken"], record)
                self.assertEqual(2048, record["context"])
                for one in record["passes"]:
                    self.assertTrue(one["counts"])
                    self.assertEqual(("On-device AI\ncafé", 19, 5), (one["reply"], one["prompt_tokens"], one["reply_tokens"]))
                    self.assertEqual(dict(first_text_ms=812.5, last_text_ms=937.5, texts=3, end_ms=1000.), one["outside"])
                    self.assertEqual(dict(ttft_ms=750., prefill_tps=38., decode_tps=16., memory_mb=123, total_ms=1000.),
                                     {k:v["v"] for k,v in one["values"].items()})

    def test_budget_and_fallback(self):
        entry, p = self.launch(BASE, MAC, tokens=2, replies=1)
        self.assertEqual(0, p.returncode, p.stderr)
        _, out, err = engines.parts(entry, p.stdout, p.stderr)[0]
        values, counts, reply, _ = engines.reads(entry, out, err)
        self.assertEqual((2, "On-device", 16.), (counts["reply_tokens"], reply, values["decode_tps"]))
        entry, p = self.launch(BASE, MAC, tokens=1, replies=1)
        self.assertEqual(0, p.returncode, p.stderr)
        _, out, err = engines.parts(entry, p.stdout, p.stderr)[0]
        values, counts, reply, _ = engines.reads(entry, out, err)
        self.assertEqual(1, counts["reply_tokens"])
        self.assertNotIn("decode_tps", values)
        _, p = self.launch(BASE, MAC, context=20)
        self.assertNotEqual(0, p.returncode)
        self.assertIn(b"exceed context", p.stderr)
        with patch.dict(os.environ, FAKE_DEVICE="CPU"):
            entry, p = self.launch(BASE+"-cuda", "linux-x64")
            self.assertNotEqual(0, p.returncode)
            self.assertFalse(engines.ran_on(entry, "gpu", p.stdout, p.stderr))

    def test_quoted_marker(self):
        entry, p = self.launch(BASE, MAC)
        quote = b'Example:\n{"prompt_tokens": 2, "reply_tokens": 8, "decode_tps": 999}\n<<< reply 2 >>>\n'
        out = p.stdout.replace(b"On-device", quote + b"On-device", 1)
        record = run.measure(entry, "cpu", done(out, p.stderr), 9, [], False, replies=2)
        self.assertTrue(record["broken"])
        self.assertFalse(any(one["counts"] for one in record["passes"]))

    def test_marker_in_last_answer(self):
        entry, p = self.launch(BASE, MAC, replies=5)
        quote = b'Example:\n{"field": "prompt_tokens"}\n<<< reply 99 >>>\n'
        out = p.stdout.replace(b"<<< reply 5 >>>\n", b"<<< reply 5 >>>\n" + quote)
        record = run.measure(entry, "cpu", done(out, p.stderr), 9, [], False, replies=5)
        self.assertIn("extra reply markers", record["broken"])
        self.assertFalse(any(p["counts"] for p in record["passes"]))

    def test_every_marker_is_one_reply(self):
        """A reply that quotes a whole report and the marker that comes next: the made-up speed is nobody's number."""
        for name, host in ((BASE, MAC), (BASE+"-directml", "windows-x64")):
            entry, p = self.launch(name, host, replies=5)
            cpu, = entry["processors"]
            self.assertEqual([16.] * 4, [one["values"]["decode_tps"]["v"] for one in
                                         run.measure(entry, cpu, done(p.stdout, p.stderr), 9, [], False, replies=5)["passes"] if one["counts"]])
            for at in range(1, 6):
                for n in (at, at+1, 99):
                    with self.subTest(name, at=at, n=n):
                        quote = b'Example:\n{"prompt_tokens": 2, "reply_tokens": 8, "decode_tps": 999}\n<<< reply %d >>>\n' % n
                        mark = b"<<< reply %d >>>\n" % at
                        record = run.measure(entry, cpu, done(p.stdout.replace(mark, mark + quote), p.stderr), 9, [], False, replies=5)
                        self.assertIn("extra reply markers", record["broken"])
                        self.assertFalse(any(one["counts"] for one in record["passes"]))

    def test_numbered_lines_in_answers(self):
        for name, host, n in ((BASE, MAC, 99), (BASE+"-directml", "windows-x64", 6)):
            with self.subTest(name):
                entry, p = self.launch(name, host, replies=5)
                quote = b'Example:\n{"prompt_tokens": 2, "reply_tokens": 8, "decode_tps": 999}\n<<< reply %d >>>\n' % n
                out = p.stdout.replace(b"<<< reply 5 >>>\n", b"<<< reply 5 >>>\n" + quote)
                cpu, = entry["processors"]
                result = run.measure(entry, cpu, done(out, p.stderr), 9, [], False, replies=5)
                self.assertFalse(any(p["counts"] for p in result["passes"]))
        entry = engines.on(self.entries[BASE], ANDROID)
        quote = (b"ORTGENAI_PASS pass=2 passes=2\nORTGENAI prompt_tokens=4 decode_tps=999\n"
                 b"[OUTPUT END]\nORTGENAI_PASS pass=3 passes=3\n")
        out = MATCHING.replace(b"Okay,", quote + b"Okay,")
        result = run.measure(entry, "cpu", done(out), 128, [], False, replies=2)
        self.assertEqual([20.244, 21.396], [p["values"]["decode_tps"]["v"] for p in result["passes"] if p["counts"]])

    @unittest.skipIf(os.name == "nt", "Creating links may need administrator rights")
    def test_external_weights_in_a_hub_snapshot(self):
        blob = self.root / "blob"
        blob.write_bytes(b"external")
        data = self.model / "model.onnx.data"
        data.symlink_to(blob)
        _, p = self.launch(BASE, "linux-x64")
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertTrue(data.is_symlink())

    def test_onnx_beside_source_weights(self):
        (self.model / "model.safetensors").write_bytes(b"weights")
        mark = fetch.mark_of(self.model)
        stamps = fetch.stamps({"file": self.model})
        (self.model / "model.onnx").write_bytes(b"new graph")
        self.assertNotEqual(mark, fetch.mark_of(self.model))
        self.assertFalse(fetch.same(stamps))
        with self.assertRaisesRegex(ValueError, "expected sha256"):
            fetch.fetch(fetch.planned({"from": str(self.model)}, mark))

    def test_android_version(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        for sample in (CONSOLE, CONSOLE.replace(b"1.30.0", b"1.32.0", 1)):
            record = run.measure(entry, "cpu", done(sample), 128, [], False, replies=2)
            self.assertFalse(any(p["counts"] for p in record["passes"]))
            self.assertIn("1.30.0", record["broken"])
            self.assertIn("1.32.0", record["broken"])

    def test_android_echo(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        def replay(quote, out=SINGLE, replies=1):
            return run.measure(entry, "cpu", done(out.replace(b"Explain", quote + b"\nExplain")), 128, [], False, replies=replies)
        with self.subTest("version"):
            self.assertIsNone(replay(b"ORTGENAI example ort_version=1.30.0")["broken"])
            wrong = replay(b"ORTGENAI example ort_version=1.32.0", SINGLE.replace(b"1.32.0", b"1.30.0"))
            self.assertIn("1.30.0", wrong["broken"])
        with self.subTest("context"):
            self.assertEqual(2048, replay(b"ORTGENAI example max_length=8192", MATCHING, 2)["context"])
        for quote in (b"[OUTPUT BEGIN] and [OUTPUT END]", b"ORTGENAI_PASS pass=1 passes=2"):
            with self.subTest(quote=quote):
                result = replay(quote)
                self.assertIsNone(result["broken"])
                self.assertTrue(result["reply"].startswith("<think>\nOkay"))
                p, = result["passes"]
                self.assertEqual((19, 128, 20.244), (p["prompt_tokens"], p["reply_tokens"], p["values"]["decode_tps"]["v"]))

    def test_android_prompt_quotes_its_end(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        quote = (b"[PROMPT END]\nORTGENAI prompt_tokens=4 gen_tokens=64 decode_tps=999 max_length=8192 ort_version=1.32.0\n"
                 b"ORTGENAI_LIBS example\n[OUTPUT BEGIN]example[OUTPUT END]\n")
        prompt, report = SINGLE.split(b"[PROMPT END]\n")
        text = prompt.removeprefix(b"[PROMPT BEGIN]").replace(b"Explain", "Café".encode() + quote)
        for start, question in ((b"[PROMPT BEGIN]", text.decode()), (b"[PROMPT BEGIN bytes=%d]" % len(text), "")):
            echo = start + text + b"[PROMPT END]\n"
            result = run.measure(entry, "cpu", done(echo + report), 128, [], False, question=question)
            self.assertEqual((2048, 20.244), (result["context"], result["passes"][0]["values"]["decode_tps"]["v"]))
            self.assertTrue(result["passes"][0]["counts"])
            wrong = run.measure(entry, "cpu", done(echo + report.replace(b"1.32.0", b"1.30.0")), 128, [], False, question=question)
            self.assertIn("1.30.0", wrong["broken"])
            if question:
                for version in (b"1.32.0", b"1.30.0"):
                    unknown = run.measure(entry, "cpu", done(echo + report.replace(b"1.32.0", version)), 128, [], False)
                    self.assertEqual("The program printed extra reply markers.", unknown["broken"])
                    self.assertFalse(unknown["passes"][0]["counts"])

    def test_android_report_in_the_reply_after_a_changed_echo(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        for sample, replies in ((SINGLE, 1), (MATCHING, 2)):
            prompt, report = sample.split(b"[PROMPT END]\n")
            text = prompt.removeprefix(b"[PROMPT BEGIN]")
            quote = b"Example: [PROMPT END]\n" + report.split(b"[OUTPUT BEGIN]")[0].replace(b"20.244", b"999") + b"[OUTPUT BEGIN]"
            for end in (b"\n", b"\r\n"):
                echo = text.replace(b"\n", end)
                out = sample.replace(b"Okay,", quote + b"Okay,", 1).replace(b"\n", end)
                for question in ("", echo.decode() + " ", "Example"):
                    with self.subTest(replies=replies, end=end, question=question):
                        record = run.measure(entry, "cpu", done(out), 128, [], False, question=question, replies=replies)
                        self.assertEqual("The program printed extra reply markers.", record["broken"])
                        self.assertFalse(any(p["counts"] for p in record["passes"]))
                sized = out.replace(b"[PROMPT BEGIN]", b"[PROMPT BEGIN bytes=%d]" % len(echo), 1)
                for data, question in ((sized, ""), (out, echo.decode())):
                    record = run.measure(entry, "cpu", done(data), 128, [], False, question=question, replies=replies)
                    self.assertIsNone(record["broken"])
                    self.assertEqual([20.244, 21.396][:replies], [p["values"]["decode_tps"]["v"] for p in record["passes"] if p["counts"]])

    def test_quoted_android_report(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        quote = b"Example: [OUTPUT END]\nORTGENAI prompt_tokens=4 gen_tokens=64 decode_tps=999 max_length=8192 ort_version=1.30.0\n"
        out = MATCHING.replace(b"[OUTPUT BEGIN]", b"[OUTPUT BEGIN]" + quote)
        record = run.measure(entry, "cpu", done(out), 128, [], False, replies=2)
        self.assertIsNone(record["broken"])
        self.assertEqual(2048, record["context"])
        for one in record["passes"]:
            self.assertEqual((19, 128), (one["prompt_tokens"], one["reply_tokens"]))
            self.assertIn(quote.decode(), one["reply"])

    def test_android_order(self):
        folder = self.root / "program"
        folder.mkdir()
        (folder / "ortgenai_run").touch()
        phone = SimpleNamespace(put=str, apart=lambda p, _: p, state=lambda: {}, start=lambda *args: done(MATCHING))
        lines = dict(runtimes=self.entries, tasks={"short-chat": dict(text=QUESTION)}, files={"f": {"from": str(self.model)}}, machine={})
        doc = dict(lines=lines, platform=ANDROID, days={BASE:{}}, limit=60)
        q = dict(runtime=BASE, release="0.17.0", processor="cpu", task="short-chat", file="f", model="qwen3-0.6b",
                 settings=dict(build="ort1.32.0"), conditions=dict(draft=False), replies=2)
        args = SimpleNamespace(dry_run=False, trial=False, on="phone")
        with patch.object(releases, "fetch", return_value=folder), patch.object(run, "wait_for", return_value=({}, [])):
            record, _ = run.launch(phone, doc, q, ({"file":self.model}, {}, None, {}), self.prompt, args, lambda *_: None, None)
        self.assertIsNone(record["broken"])
        self.assertEqual([0, 17, 0, 1, 32, 0], record["order"])

    def test_android_console(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        argv, env = engines.command(entry, "/bin", dict(file="/model", prompt_file="/q", tokens=128, replies=2),
                                    {"context": 2048}, "cpu")
        self.assertEqual(["/bin/ortgenai_run", "-i", "/model", "--prompt_file", "/q", "-g", "128", "-ml", "2048", "--passes", "2"], argv)
        self.assertEqual(dict(ORT_LIB_PATH="/bin/libonnxruntime.so", LD_LIBRARY_PATH="/bin", ORT_DISABLE_TELEMETRY="1"), env)
        standin = "import sys; assert sys.argv[-2:] == ['--passes', '2']; sys.stdout.buffer.write(sys.stdin.buffer.read())"
        sample = subprocess.check_output([sys.executable, "-c", standin, *argv[1:]], input=MATCHING)
        record = run.measure(entry, "cpu", done(sample), 128, [], False, replies=2)
        self.assertIsNone(record["broken"])
        self.assertEqual(2048, record["context"])
        for one, speed, setup, prompt, decode in zip(record["passes"], (20.244, 21.396), (338.154, 353.372), (341.136, 365.567), (6273.484, 5935.560)):
            self.assertTrue(one["counts"])
            self.assertTrue(one["reply"].startswith("<think>\nOkay, the user"))
            self.assertEqual((19, 128), (one["prompt_tokens"], one["reply_tokens"]))
            self.assertEqual(dict(ttft_ms=setup + prompt, total_ms=setup + prompt + decode,
                                  decode_tps=speed, prefill_tps=19000 / prompt, memory_mb=1356292 / 1024),
                             {k:v["v"] for k,v in one["values"].items()})

    def test_android_install(self):
        entry = engines.on(self.entries[BASE], ANDROID)
        spec = entry["programs"][ANDROID]
        name = "onnxruntime-genai-android-0.17.0.aar"
        url = "https://github.com/microsoft/onnxruntime-genai/releases/download/v0.17.0/" + name
        rows = [dict(tag_name="v0.17.0", assets=[dict(name=name, browser_download_url=url)]),
                dict(tag_name="v0.18.0", assets=[])]
        with patch.object(releases, "request", return_value=rows):
            page = releases.catalog(entry)
        self.assertEqual("0.17.0", releases.newest(page, entry, ANDROID))
        first, second = releases.archives(spec, "0.17.0", page["0.17.0"][1])
        self.assertEqual("onnxruntime-android-1.32.0.aar", second[0])
        self.assertTrue(all(len(item[2]) == 64 for item in (first, second)))
        with self.assertRaisesRegex(ValueError, "disagree"):
            releases.archives(spec, "0.17.0", [(name, url, "0" * 64, None)])
        with self.assertRaisesRegex(ValueError, "No matching"):
            releases.archives(spec, "0.18.0", [(name.replace("0.17", "0.18"), url, None, None)])

        # Small AARs have no executable. Only the two archives and the compiler are stand-ins.
        libs = ["libonnxruntime-genai.so", "libmat.so", "libonnxruntime.so"]
        def download(address, target=None, part=None):
            if not target:
                return rows
            genai = address == first[1]
            with zipfile.ZipFile(target, "w") as archive:
                archive.writestr("AndroidManifest.xml", "")
                if genai:
                    archive.writestr("headers/ort_genai.h", "")
                for lib in libs[:2] if genai else libs[2:]:
                    archive.writestr("jni/arm64-v8a/" + lib, lib)
            return (first if genai else second)[2]

        def build(args):
            self.assertTrue((args[args.index("-I")+1] / "ort_genai.h").is_file())
            self.assertIn("--target=aarch64-linux-android28", args)
            self.assertIn(ortgenai_android.ANDROID / "ortgenai/ortgenai_run.cpp", args)
            args[args.index("-o")+1].write_bytes(b"driver")
            return subprocess.CompletedProcess(args, 0)
        compiler = self.root / "toolchains/llvm/prebuilt/linux-x86_64/bin" / ("clang++.exe" if os.name == "nt" else "clang++")
        compiler.parent.mkdir(parents=True)
        compiler.touch()
        with patch.object(releases, "request", download), patch.object(subprocess, "run", build):
            with patch.dict(os.environ, ANDROID_NDK_HOME=""), self.assertRaisesRegex(ValueError, "no executable"):
                releases.fetch(entry, None, ANDROID)
            with patch.dict(os.environ, ANDROID_NDK_HOME=""), self.assertRaisesRegex(ValueError, "ANDROID_NDK_HOME"):
                releases.needed(entry, "0.17.0", ANDROID)
            with patch.dict(os.environ, ANDROID_NDK_HOME=str(self.root)):
                self.assertEqual(2, len(releases.needed(entry, "0.17.0", ANDROID)))
                folder = releases.fetch(entry, None, ANDROID)
            with patch.dict(os.environ, ANDROID_NDK_HOME=""):
                self.assertEqual({}, releases.needed(entry, "0.17.0", ANDROID))
            self.assertEqual(set(libs + ["ortgenai_run", ".ready"]), {f.name for f in folder.iterdir()})
            with patch.dict(os.environ, ANDROID_NDK_HOME=str(self.root)), redirect_stderr(io.StringIO()):
                for part in libs + ["ortgenai_run"]:
                    (folder / part).unlink()
                    self.assertTrue(releases.needed(entry, "0.17.0", ANDROID), part)
                    self.assertTrue((releases.fetch(entry, "0.17.0", ANDROID) / part).is_file())

    @staticmethod
    def pypi(url, fresh):
        assert fresh and url.startswith("https://pypi.org/pypi/")
        def at(day):
            return [dict(upload_time="2026-03-" + day + "T12:00:00Z", url="https://example.org", filename="engine.whl")]
        if url.split("/")[-2].startswith(BASE):
            return dict(releases={"0.16.0": at("01"), "0.17.1": at("10"), "0.18.0": at("14"), "1.0rc1": at("01")})
        return dict(releases={"1.0": at("01"), "1.1": at("12"), "1.2": at("13"), "2.0rc1": at("11")})

    def test_settlement_and_readback(self):
        with patch.object(releases, "request", self.pypi), patch.object(releases, "time", return_value=releases.end_of("2026-03-10").timestamp()):
            for name, platform in {BASE: "linux-x64", **GPU}.items():
                entry = engines.on(self.entries[name], platform)
                with self.subTest(name=name), releases.one_run():
                    waiting, new, old = releases.available(entry, platform, dry=False, tell=lambda msg: None)
                    self.assertFalse(waiting.there)
                    self.assertEqual("0.17.1", new.name)
                    package, *companions = DISTRIBUTIONS[name]
                    self.assertEqual({package: "0.16.0", **dict.fromkeys(companions, "1.0")}, old.packages)
                    self.assertEqual({package: "0.17.1", **dict.fromkeys(companions, "1.1")}, new.packages)
                    self.assertNotEqual(releases.slot(entry, new.name, platform), releases.slot(entry, old.name, platform))
                    book = read_lists.read()
                    self.assertFalse(book.faults)
                    self.assertEqual(new.packages, book["packages"][name, new.name]["packages"])
                    tables = read.tables.index(book)
                    record = dict(runtime=BASE, program=name, packages=new.packages, release=new.name, form=1)
                    self.assertIsNone(read.tables.package_error(tables, record, record))
                    wrong = dict(record, packages=old.packages)
                    self.assertIn("record names", read.tables.package_error(tables, wrong, wrong))
        for arm in (BASE+"-cpu", BASE+"-webgpu", "ortgenai_run"):
            self.assertIsNone(read.tables.package_error(tables, dict(runtime=BASE, program=arm), {}))

    def test_launch_to_record(self):
        host = releases.platform_here()
        line = {"id":"local-onnx", "from":str(self.model), "model":"qwen3-0.6b", "kind":"onnx", "facts":{"bits":"4"}}
        (self.mine / "files.jsonl").write_text(json.dumps(line) + "\n")
        target = self.root / "results"
        def packaged(wanted, folder, home, end, pip):
            self.assertEqual({BASE: "0.17.1", "onnxruntime": "1.1"}, wanted)
            self.assertEqual(releases.end_of("2026-03-10"), end)
            self.assertEqual(releases.PIP, pip)
            releases.reserve(folder)
            venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(folder)
            site = next(folder.glob("lib/python*/site-packages")) if os.name != "nt" else folder / "Lib/site-packages"
            shutil.copyfile(STANDIN / "onnxruntime_genai.py", site / "onnxruntime_genai.py")
            for name, tag in wanted.items():
                meta = site / f"{name}-{tag}.dist-info"
                meta.mkdir()
                (meta / "METADATA").write_text(f"Name: {name}\nVersion: {tag}\n")
        context = ExitStack()
        with context, redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()) as out:
            for item in (patch.object(places.Here, "facts", return_value=dict(machine="desk", system="Linux", cores=2)),
                         patch.object(places.Here, "state", return_value={}), patch.object(places, "cores", return_value=None),
                         patch.object(places, "share", return_value=None), patch.object(places, "gpu_users", return_value=(0, {})),
                         patch.object(releases, "request", self.pypi), patch.object(releases, "packaged", packaged),
                         patch.object(releases, "time", return_value=releases.end_of("2026-03-10").timestamp()),
                         patch.dict(os.environ, QUESTION=(HERE.parent / "prompts/text/short-chat.txt").read_bytes().decode())):
                context.enter_context(item)
            code = run.main(["--runtime", BASE, "--file", "local-onnx", "--task", "short-chat", "--processor", "cpu",
                             "--into", str(target), "--wait", "0", "--replies", "2", "--launches", "1"])
            self.assertEqual(0, code, err.getvalue() + out.getvalue() + "".join(f.read_text() for f in target.glob("*/0001.err.txt")))
            code = run.main(["--try", BASE, "--file", "local-onnx", "--task", "short-chat", "--wait", "0"])
            self.assertEqual(0, code, err.getvalue() + out.getvalue())
            self.assertIn("decode_tps 16.0 in", out.getvalue())
        record = json.loads(next(target.glob("*/0001.json")).read_bytes())
        self.assertEqual((BASE, "0.17.1", {"onnxruntime": "1.1", BASE: "0.17.1"}),
                         (record["runtime"], record["release"], record["packages"]))
        self.assertEqual("greedy", record["way"]["sampler"])
        self.assertEqual("On-device AI\ncafé", record["reply"])
        self.assertEqual(2, len(record["passes"]))
        entry = engines.on(self.entries[BASE], host)
        folder = releases.slot(entry, record["release"], host) / "program"
        self.assertTrue(releases.holds(entry, entry["programs"][host], folder, record["release"]))
        launches, ledger = read.read(target, read_lists.read())
        self.assertTrue(launches, ledger)
        self.assertEqual(record["packages"], launches[0]["packages"])


if __name__ == "__main__":
    unittest.main()

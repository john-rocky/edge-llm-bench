"""Offline GenAI releases, official folder identities, desktop launches and Android console."""
from collections import defaultdict
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
from email.utils import formatdate
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import venv
import zipfile

import engines
import fetch
import find_files
import nights
import places
import read_lists
import releases
import run
import week
from next import for_page, read
from programs import ortgenai_android

HERE = Path(__file__).resolve().parent
BASE = "onnxruntime-genai"
WEB, CUDA, DML = (BASE + suffix for suffix in ("-ep-webgpu", "-cuda", "-directml"))
NO_DML = "No listed file can be read with ONNX Runtime DML: the published ones keep the word table in a form that DirectML cannot run."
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


def android_trial(book):
    """The trial rule of Android phones with every runtime; the list leaves ONNX Runtime GenAI out for now."""
    rule = book["nights"]["android-trial"]
    return dict(rule, when={k:v for k,v in rule["when"].items() if k != "runtime"})


def done(out, err=b"", peak=None, seconds=2.):
    return places.Done(0, out, err, 0, [(len(out), 1.)], seconds, False, peak)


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
        readings = json.loads((HERE.parent / "models/file-bits.json").read_bytes())
        files = self.book.files_for(BASE)
        self.assertEqual(len(recipes), len([f for f in files if "/cuda/" not in f["from"]]))
        for r in recipes:
            source = f"hf:{r['model_id']}/{r['folder']}/"
            f, = [f for f in files if f["from"] == source]
            names = r["files"]
            self.assertEqual(r["revision"], f["revision"])
            self.assertEqual("sha256:" + fetch.model_bits.content_key({k: v["sha256"] for k, v in names.items()}), f["mark"])
            self.assertEqual(sum(v["bytes"] for k, v in names.items() if k.startswith("model.onnx")), f["bytes"])
            self.assertEqual((f["facts"]["bits"], f["make_up"]), find_files.bits_of(readings[r["model_onnx_sha256"]], "onnx"))
            self.assertIs(f, self.book.file_of("sha256:" + r["model_onnx_sha256"]))
            for name in names:
                self.assertIs(f, self.book.file_of("name:" + source[3:] + name))
            processor = "gpu" if "/webgpu/" in source else "cpu"
            program = WEB if processor == "gpu" else BASE
            self.assertEqual([dict(processor=processor, runtime=program)], f["made_for"])
            self.assertEqual({f["id"]}, run.first_of_each(self.book.files_for(BASE, f["model"]), "", "Mac", processor, program))
        self.assertEqual([], self.book.files_for(BASE, "gemma-4-e2b-it"))
        arms = read.tables.index(self.book)["arms"]
        self.assertEqual([(BASE, "cpu"), (BASE, "gpu")], [arms[BASE + s] for s in ("-cpu", "-webgpu")])

    def test_program_files(self):
        here = "desk", "Windows", "gpu"
        for model in ("qwen3-0.6b", "qwen3-1.7b", "qwen3-4b"):
            files = self.book.files_for(BASE, model)
            web, = [f for f in files if "/webgpu/" in f["from"]]
            cuda, = [f for f in files if "/cuda/" in f["from"]]
            for order in (files, files[::-1]):
                self.assertEqual([{web["id"]}, {cuda["id"]}, set()], [run.first_of_each(order, *here, p) for p in (WEB, CUDA, DML)])
            # Only a place that names the program lets it take a file made for another one.
            for places, taken in (([dict(processor="gpu", runtime=DML)], True), ([dict(runtime=[DML, CUDA])], True),
                                  ([], False), ([dict(processor="gpu")], False), ([dict(machine="kind:Mac", runtime=DML)], False)):
                self.assertEqual({web["id"]} if taken else set(), run.first_of_each([dict(web, first_on=places)], *here, DML))

    def test_file_words_and_release(self):
        cpu, web = [f for f in self.book.files_for(BASE, "qwen3-0.6b") if "/cuda/" not in f["from"]]
        for program, processor, file, target in ((DML, "gpu", web, "ONNX Runtime WebGPU"), (BASE, "cpu", web, "the GPU"),
                (WEB, "gpu", web, ""), (BASE+"-webgpu", "gpu", web, ""), (BASE+"-cpu", "cpu", cpu, ""), ("ortgenai_run", "cpu", cpu, "")):
            x = dict(processor=processor, runtime=BASE, program=program, asides=[])
            read.tables.say_made_for(x, file, self.book)
            self.assertEqual(["ran with the file made for " + target] if target else [], x["asides"])
            for word in x["asides"]:
                rule = read_lists.aside_of(self.book, word)
                self.assertEqual((True, []), (rule["compare"], rule["views"]))
        for program, suffix in ((WEB, "WebGPU"), (CUDA, "CUDA"), (DML, "DirectML")):
            number = dict(runtime=BASE, program=program, release="0.20.0")
            self.assertEqual("0.20.0 " + suffix, for_page._listed_name(number, self.book["short_names"].values()))

    def test_new_provider_night(self):
        import add
        model = "local"
        for program, host in ((DML, "windows-x64"), (WEB, "windows-x64"), (CUDA, "linux-x64")):
            book = read_lists.read(HERE / "lists")
            book["models"][model] = dict(id=model, label=model)
            f = dict(book.files_for(BASE)[0], id="local", model=model, made_for=[dict(processor="gpu", runtime=program)])
            place = "kind:" + run.KINDS[host.split("-")[0]]
            rules = [r for _, r in add.new_nights(book, [("files", f)]) if r["machine"] == place]
            book["files"][model] = f
            book._locations["files", model] = "files.jsonl:1"
            with self.subTest(lookup=program):
                self.assertEqual([program], list(nights.programs(book, rules, host)))
                # The shipped rules try WebGPU on Windows, and nothing tries the other two.
                self.assertEqual(program != WEB, any(r.get("trial") for r in rules))
            with self.subTest(trial=program):
                # The rule of the new model tries a release only where no other rule does.
                both = rules + [r for r in book["nights"].values() if place in nights.engines.choices(r["machine"])]
                tags = {name: {"0.20.0": None, "0.21.0": None} for name in nights.programs(book, both, host) if name == program}
                rows = nights.table(book, {}, host, both, tags, [])
                self.assertTrue(rows)
                self.assertTrue(any(program in r.trials for r in rows.values()))

    def test_missing_night_program(self):
        host = "windows-x64"
        for model, bits in (("gemma-4-e2b-it", "4"), ("qwen3-0.6b", "8")):
            when = dict(model=model, processor="gpu", task="short-chat", bits=bits, runtime=["llama.cpp", WEB])
            rule = dict(id="test", when=when, days=7, trial=True)
            said = []
            tags = {r: {"0.20.0": None} for r in nights.programs(self.book, [rule], host, say=said)}
            self.assertTrue(nights.table(self.book, {}, host, [rule], tags, said))
            why, = [s for s in said if WEB in s]
            self.assertIn(model, why)
            self.assertIn(bits + " bits", why)

    def test_bad_personal_place(self):
        """An id that no list has fits no program. It is told, and the other rows are still planned."""
        f = next(f for f in self.book.files_for(BASE, "qwen3-0.6b") if "/cpu" in f["from"])
        for field in ("made_for", "first_on"):
            bad = dict(f, **{field: [dict(processor="cpu", runtime=[BASE, "oops"])]})
            (self.mine / "files.jsonl").write_text(json.dumps(bad) + "\n")
            book = read_lists.read()
            self.assertRegex(" ".join(book.faults), "files.jsonl:1: " + field + " .*oops")
            files = book.files_for(BASE, f["model"])
            for program, cpu in ((BASE, "cpu"), (CUDA, "gpu"), (WEB, "gpu")):
                self.assertEqual(program == BASE, f["id"] in run.first_of_each(files, "desk", "Windows", cpu, program))
            asked = []
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    patch.object(nights, "versions", side_effect=lambda book, host, name, *rest: asked.append(name) or {}):
                self.assertEqual(1, week.main(["--dry-run", "--results", str(self.root / "results")]))
            self.assertIn("oops", out.getvalue() + err.getvalue())
            self.assertIn("llama.cpp", asked)

    def test_a_slip_ends_no_night(self):
        """The file waits by itself on each machine of the lists, the rows of every other program are planned as before."""
        good = read_lists.read(HERE / "lists")
        f = next(f for f in good.files_for(BASE, "qwen3-0.6b") if "/cpu" in f["from"])
        (self.mine / "files.jsonl").write_text(json.dumps(dict(f, made_for=[dict(processor="cpu", runtime="oops")])) + "\n")
        slip, hosts = read_lists.read(), {"Mac": "mac-arm64", "Windows": "windows-x64", "Linux": "linux-x64", "Android": "android-arm64"}
        for machine in good["machines"].values():
            if not (host := hosts.get(machine.get("kind"))): continue
            cells = []
            for book in (good, slip):
                _, rules = nights.here(book, dict(machine=machine["id"]), host)
                tags = {name: {"0.20.0": None} for name in nights.programs(book, rules, host, dict(machine=machine["id"]))}
                rows = nights.table(book, dict(machine=machine["id"]), host, rules, tags, [])
                cells.append({(k, c) for k, row in rows.items() for c in row.cells if c[0] != BASE})
            with self.subTest(machine=machine["id"]):
                self.assertEqual(*cells)

    def test_no_file_reason(self):
        book = read_lists.read(HERE / "lists")
        model = "qwen3-0.6b"
        def plan(**kw):
            return run.make_plan(run.preview(runtime=[DML], task=["short-chat"], **kw), {}, "windows-x64", book)
        with self.assertRaisesRegex(run.SelectionError, NO_DML):
            plan(file=[book.files_for("llama.cpp", model)[0]["id"]])
        other = "gemma-4-e2b-it"
        book["files"]["local"] = dict(book.files_for(BASE)[0], id="local", model=other, made_for=[dict(processor="cpu")])
        book._locations["files", "local"] = "files.jsonl:1"
        with self.assertRaisesRegex(run.SelectionError, NO_DML):
            plan(model=[other])
        book["files"]["local"]["made_for"] = [dict(runtime=DML)]
        with redirect_stderr(io.StringIO()) as err:
            _, doc = plan(model=[model, other])
        self.assertEqual(["local"], [r["asked"]["file"] for r in doc["rows"]])
        self.assertEqual([model + ": " + NO_DML], err.getvalue().splitlines())

    def test_no_fallback_without_a_line(self):
        book = read_lists.read(HERE / "lists")
        for f in book.files_for(BASE):
            f.pop("first_on", None)
        for program, model in ((DML, "qwen3-0.6b"), (WEB, "gemma-4-e2b-it")):
            when = dict(model=model, processor="gpu", task="short-chat", runtime=program)
            rule = dict(id="test", when=when, days=7, trial=True)
            said = []
            self.assertEqual({}, nights.table(book, {}, "windows-x64", [rule], {program: {"0.20.0": None}}, said))
            self.assertEqual(1, len(said))
            self.assertIn(NO_DML if program == DML else program + ": no file for " + model, said[0])
            self.assertNotIn("--file", said[0])

        # A rule can still measure WebGPU while reporting the missing DirectML file.
        when = dict(model="qwen3-0.6b", processor="gpu", task="short-chat", runtime=[WEB, DML])
        rule = dict(id="test", when=when, days=7, trial=True)
        said = []
        rows = nights.table(book, {}, "windows-x64", [rule], {r: {"0.20.0": None} for r in (WEB, DML)}, said)
        self.assertEqual([WEB], [r for row in rows.values() for r, _, _ in row.cells])
        self.assertEqual([NO_DML], said)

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
        (self.root / "onnxruntime.py").write_text('preload_dlls = lambda: print("NVIDIA libraries loaded")\n')
        (self.root / "onnxruntime_ep_webgpu.py").write_text('get_ep_name = lambda: "webgpu"\nget_library_path = lambda: "plugin"\n')
        p = subprocess.run(argv, env=dict(os.environ, **env, PYTHONPATH=os.pathsep.join(map(str, (STANDIN, self.root)))),
                           capture_output=True, timeout=120)
        return entry, p

    def test_desktops(self):
        for name, platform in [(BASE, p) for p in ("linux-x64", "linux-arm64", MAC, "windows-x64", "windows-arm64")] + list(GPU.items()):
            with self.subTest(name=name, platform=platform):
                entry, p = self.launch(name, platform)
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertEqual(name == BASE + "-cuda", b"NVIDIA libraries loaded" in p.stderr)
                self.assertNotIn(b"NVIDIA", p.stdout)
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

    def test_several_providers(self):
        for program, other, wanted in ((CUDA, "webgpu", "cuda"), (WEB, "cuda", "webgpu"), (BASE, "cuda", "cpu")):
            decoder = dict(session_options=dict(provider_options=[{other: {}}, {wanted: {}}]))
            model = dict(eos_token_id=5, decoder=decoder)
            (self.model / "genai_config.json").write_text(json.dumps(dict(model=model)))
            _, p = self.launch(program, GPU.get(program, MAC))
            self.assertEqual(0, p.returncode, p.stderr)

    def test_published_options(self):
        with patch.dict(os.environ, KEEP_OPTIONS="1"):
            _, p = self.launch(BASE, MAC)
            self.assertEqual(0, p.returncode, p.stderr)
        for name, provider in ((CUDA, "cuda"), (WEB, "webgpu"), (DML, "dml")):
            options = [{provider: {"enable_cuda_graph": "0"}}]
            model = dict(eos_token_id=5, decoder=dict(session_options=dict(provider_options=options)))
            (self.model / "genai_config.json").write_text(json.dumps(dict(model=model)))
            with patch.dict(os.environ, KEEP_OPTIONS="1"):
                _, p = self.launch(name, GPU[name])
                self.assertEqual(0, p.returncode, p.stderr)
            if name == WEB:
                _, p = self.launch(DML, GPU[DML])
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertIn(b"model.device_type = DirectML", p.stderr)
                _, p = self.launch(BASE, MAC)
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertIn(b"model.device_type = CPU", p.stderr)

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
        data = self.model / "weights-001.bin"
        data.symlink_to(blob)
        _, p = self.launch(BASE, "linux-x64")
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertTrue(data.is_symlink())

    def test_link_to_a_file_is_no_change(self):
        # The program links to the files of a Hub snapshot, which moves their change time. Other bytes under the old time are a change.
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, BENCH_CACHE=folder):
            path = Path(folder) / "model.onnx.data"
            path.write_bytes(b"weights")
            fetch.mark_of(path)
            stamps = fetch.stamps({"file": path})
            for _ in range(2):
                time.sleep(.02)
                link = path.with_suffix(".link")
                os.link(path, link)
                link.unlink()
                self.assertTrue(fetch.same(stamps))
            before = path.stat()
            time.sleep(.02)
            path.write_bytes(b"Weights")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertFalse(fetch.same(stamps))

    def test_onnx_beside_source_weights(self):
        (self.model / "model.safetensors").write_bytes(b"weights")
        mark = fetch.mark_of(self.model)
        stamps = fetch.stamps({"file": self.model})
        (self.model / "model.onnx").write_bytes(b"new graph")
        self.assertNotEqual(mark, fetch.mark_of(self.model))
        self.assertFalse(fetch.same(stamps))
        with self.assertRaisesRegex(ValueError, "expected sha256"):
            fetch.fetch(fetch.planned({"from": str(self.model)}, mark))

    def test_android_unknown_version(self):
        entry = engines.on(self.entries[BASE], ANDROID, "ort1.32.0")
        for value in (b"ort_version=-", b""):
            sample = MATCHING.replace(b"ort_version=1.32.0", value, 1)
            record = run.measure(entry, "cpu", done(sample), 128, [], False, replies=2)
            self.assertTrue(record["reply"])
            self.assertFalse(any(p["counts"] for p in record["passes"]))
            self.assertIn("ONNX Runtime", record["broken"])
            self.assertIn(record["broken"], record["notes"])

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
        phone = SimpleNamespace(put=str, apart=lambda p, *_: p, state=lambda: {}, start=lambda *args: done(MATCHING))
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
        def download(address, target=None, part=None, fresh=False):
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

    def android(self):
        """Real requests and downloads up to the HTTP boundary."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.rows, self.files, self.dates, self.calls = [], {}, {}, []
        self.artifact = ortgenai_android.ORT
        self.now = releases.end_of("2026-12-01").timestamp()
        def aar(tag, genai):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("AndroidManifest.xml", "")
                if genai: archive.writestr("headers/ort_genai.h", tag)
                for lib in ortgenai_android.LIBRARIES[:2] if genai else ortgenai_android.LIBRARIES[2:]:
                    archive.writestr("jni/arm64-v8a/" + lib, tag)
            return data.getvalue()
        for tag, day in (("0.20.0","11-14"), ("0.21.0","12-01")):
            name = f"onnxruntime-genai-android-{tag}.aar"
            url = "https://github.com/" + name
            data = self.files[url] = aar(tag, True)
            asset = dict(name=name, browser_download_url=url, size=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest())
            self.rows.append(dict(tag_name="v"+tag, published_at=f"2026-{day}T22:00:00Z", assets=[asset]))
        for tag, offset in (("1.34.0",1), ("1.9.0",-10000000), ("1.32.0",-21*86400), ("1.33.0",0)):
            self.dates[tag] = formatdate(self.now + offset, usegmt=True)
            url = ortgenai_android.maven(tag)
            data = self.files[url] = aar(tag, False)
            self.files[url+".sha1"] = (hashlib.sha1(data).hexdigest() + "\n").encode()
        def answer(req, timeout):
            url = req.full_url
            self.calls.append((req.get_method(), url))
            headers = {}
            if url.startswith("https://api.github.com/repos/microsoft/onnxruntime-genai/releases?"):
                data = json.dumps(self.rows).encode()
            elif url == ortgenai_android.MAVEN + "maven-metadata.xml":
                items = "".join(f"<version>{v}</version>" for v in [*self.dates, "1.40.0-rc1", "2.0.0-SNAPSHOT"])
                data = (f"<metadata><groupId>com.microsoft.onnxruntime</groupId><artifactId>{self.artifact}</artifactId>"
                        f"<versioning><versions>{items}</versions></versioning></metadata>").encode()
            elif req.get_method() == "HEAD":
                headers["Last-Modified"] = self.dates[url.split("/")[-2]]
                data = b""
            else: data = self.files[url]
            stream = io.BytesIO(data)
            stream.headers = headers
            return stream
        def compile(args):
            header = args[args.index("-I")+1] / "ort_genai.h"
            args[args.index("-o")+1].write_bytes(header.read_bytes())
            return subprocess.CompletedProcess(args, 0)
        stack.enter_context(patch.object(releases, "urlopen", answer))
        stack.enter_context(patch.object(releases, "time", lambda: self.now))
        compiler = self.root / "toolchains/llvm/prebuilt/linux-x86_64/bin" / ("clang++.exe" if os.name == "nt" else "clang++")
        compiler.parent.mkdir(parents=True)
        compiler.touch()
        stack.enter_context(patch.dict(os.environ, ANDROID_NDK_HOME=str(self.root)))
        self.compile = stack.enter_context(patch.object(subprocess, "run", side_effect=compile))
        return engines.on(self.entries[BASE], ANDROID)

    def test_android_comparison(self):
        import selection, standard, test_watch, watch
        from check.evidence import Evidence
        from check.rank import compatible
        from check.tests.test_table import catalog, launch
        view = test_watch.fixture([(i, 100, dict(day=d, guest=i == 1)) for d in (1, 2) for i in (1, 2)], spread=None)
        row, = view["rows"]
        row["cells"][BASE] = row["cells"].pop("rt")
        orders = []
        for i, n in view["numbers"].items():
            old = int(i) % 2
            tag, ort = (17, 32) if old else (21, 33)
            n.update(runtime=BASE, program="ortgenai_run", release=f"0.{tag}.0",
                     settings=dict(build=f"ort1.{ort}.0"), values=dict(decode_tps=dict(v=100)))
            n["watch"]["order"] = [0,tag,0,1,ort,0]
            if old:
                q = dict(model=row["model"], task=row["task"], processor=row["processor"], file="model.onnx",
                         file_mark="X", settings=n["settings"], release=n["release"])
                wanted = dict(machine="box", platform=ANDROID, base=[], rows=[dict(id="r", group="g", asked=q)])
                orders.append(dict(wanted=wanted, cause=dict(runtime=BASE, old="0.17.0", new="0.21.0", rank=[0,21,0]),
                                   debt=dict(g=dict(state="done", by=n["session"]))))
        report = watch.watch(view, self.book)
        line = dict(runtime=BASE, machine="box", release="0.17.0")
        scores = {n["session"]:dict(start=datetime.fromisoformat(n["watch"]["launches"][0]["start"])) for n in view["numbers"].values()}
        winner, why = standard.judge(self.book, line, orders, scores, view, report)
        self.assertEqual("0.21.0", winner, why)
        a, b = view["numbers"]["1"], view["numbers"]["2"]
        self.assertTrue(selection.same_variant(a, b))
        xs = [launch(i, rel=i, program=n["program"], settings=n["settings"]) for i,n in enumerate((a,b),1)]
        self.assertTrue(compatible(*Evidence(xs, catalog()).numbers))
        self.assertEqual("ort1.32.0", a["settings"]["build"])
        self.assertFalse(selection.same_variant(dict(a, program="local"), dict(b, program="local")))

    def test_android_lookup_scope(self):
        entry = self.android()
        today = date(2026,12,4)
        def tags(old=None):
            return list(nights.versions(read_lists.read(), ANDROID, BASE, {None}, old, [], today, False, [], [], {}))
        self.assertEqual(["0.21.0"], tags())
        self.assertNotIn(("HEAD", ortgenai_android.maven("1.32.0")), self.calls)
        self.assertNotIn((ortgenai_android.SETS,"0.20.0"), read_lists.read()["packages"])
        self.assertEqual(["0.20.0", "0.21.0"], tags("0.20.0"))

    def test_android_partial_lookup(self):
        entry = self.android()
        answer = releases.urlopen
        def unreachable(req, timeout):
            if req.full_url == ortgenai_android.maven("1.32.0"):
                self.assertTrue((self.mine / "packages.jsonl").exists())
                self.assertIn("0.21.0", (self.mine / "packages.jsonl").read_text())
                raise OSError("offline")
            return answer(req, timeout)
        with patch.object(releases, "urlopen", unreachable):
            new, old = releases.available(entry, ANDROID, dry=False)
        self.assertTrue(new.there)
        self.assertFalse(old.there)
        self.assertIn((ortgenai_android.SETS, new.name), read_lists.read()["packages"])
        self.assertNotIn((ortgenai_android.SETS, old.name), read_lists.read()["packages"])

    def test_android_historical(self):
        entry = self.android()
        for row in self.rows: row["published_at"] = "2020-01-01T22:00:00Z"
        self.dates["1.34.0"] = ""
        failed = releases.available(entry, ANDROID, dry=False)
        self.assertTrue(all("Last-Modified" in r.why for r in failed))
        self.assertEqual(1, self.calls.count(("HEAD",ortgenai_android.maven("1.34.0"))))
        self.dates["1.34.0"] = formatdate(self.now, usegmt=True)
        for _ in range(2):
            self.calls.clear()
            missed = releases.available(entry, ANDROID, dry=False)
            self.assertTrue(all(not r.there and "no final version" in r.why for r in missed))
        self.assertFalse(any("maven" in url for _,url in self.calls))

    def test_android_night(self):
        entry = self.android()
        book, say, waiting, cache = read_lists.read(), [], [], {}
        rule = android_trial(book)
        builds = {build for _, build in nights.programs(book, [rule], ANDROID)[BASE]}
        today = date(2026,12,4)
        tags = nights.versions(book, ANDROID, BASE, builds, "0.20.0", [], today, False, say, waiting, cache)
        self.assertEqual(["0.20.0","0.21.0"], list(tags), waiting)
        self.assertFalse(read_lists.read().faults)
        self.assertIn((BASE, "0.20.0"), book["packages"])
        self.assertIn((ortgenai_android.SETS, "0.20.0"), book["packages"])
        rows = nights.table(book, dict(machine="phone"), ANDROID, [rule], {BASE:tags}, say, catalogs={name:known for (name, _), known in cache.items()})
        key, = rows
        jobs, _, _ = nights.due(rows, [], None, {}, {key:today}, today, None, [], waiting)
        self.assertEqual([("trial",key,BASE,None)], jobs, waiting)
        doc = rows[key].plan(BASE)
        week.order(dict(runtime=BASE, new="0.21.0", old="0.20.0", rank=[0,21,0], row=key), "trial", doc, [])
        asks = {r["asked"]["release"]:r["asked"] for r in doc["rows"]}
        self.assertEqual({"0.20.0":"ort1.32.0", "0.21.0":"ort1.33.0"}, {k:q["settings"]["build"] for k,q in asks.items()})
        phone = SimpleNamespace(put=str, apart=lambda p, *_: p, state=lambda:{}, start=lambda *args:done(sample, seconds=130.))
        args = SimpleNamespace(dry_run=False, trial=False, on="phone")
        for tag, q in asks.items():
            spec = engines.on(entry, ANDROID, q["settings"]["build"])
            self.assertEqual(2, len(releases.needed(spec, tag, ANDROID)))
            sample = MATCHING.replace(b"1.32.0", q["settings"]["build"][3:].encode())
            with patch.object(run, "wait_for", return_value=({}, [])):
                record, _ = run.launch(phone, doc, q, ({"file":self.model}, dict(bytes=1), None, {}), self.prompt, args, lambda *_:None, None)
            self.assertIsNone(record["broken"])
            self.assertEqual(("ortgenai_run", tag, q["settings"]["build"]), (record["program"],record["release"],record["settings"]["build"]))
            self.assertEqual([0,20,0,1,32,0] if tag=="0.20.0" else [0,21,0,1,33,0], record["order"])
            self.assertIsNone(read.tables.package_error(read.tables.index(book), record, record))
            folder = releases.slot(entry, tag, ANDROID) / "program"
            self.assertEqual(tag, (folder / "ortgenai_run").read_text())
            self.assertEqual(q["settings"]["build"][3:], (folder / "libonnxruntime.so").read_text())
        self.assertEqual(2, self.compile.call_count)
        self.assertIn("1.33.0", run.measure(spec, "cpu", done(MATCHING), 128, [], False, replies=2)["broken"])
        self.calls.clear()
        self.dates["1.34.0"] = self.dates["1.33.0"]
        self.assertEqual("1.33.0", week.published(entry, ANDROID, builds, read_lists.read(), False, say.append)[0].packages["onnxruntime-android"])
        self.assertFalse(any("maven" in url for _,url in self.calls))
        with patch.object(releases, "request", self.pypi):
            releases.available(engines.on(self.entries[BASE], MAC), MAC, dry=False)
        self.assertIn((BASE, "0.17.1"), read_lists.read()["packages"])
        # A weekly repeat must not force the newer library on the older engine.
        numbers = {tag:dict(q, file=dict(mark=q["file_mark"])) for tag,q in asks.items()}
        row = dict(id="r", machine="phone", model="qwen3-0.6b", task="short-chat", processor="cpu")
        (self.root / "view.json").write_text(json.dumps(dict(rows=[row], numbers=numbers)))
        again = dict(row="r", runtime=BASE, new="0.21.0", olds=dict(decode="0.20.0"))
        (self.root / "watch.json").write_text(json.dumps(dict(again=[again])))
        args = run.preview(page=self.root)
        with patch.object(week, "planned", return_value=(doc, [], [])) as plan:
            order = week.wished(BASE, entry, dict(wanted=doc), [], 0, args, [], book, say, say, waiting)
        self.assertTrue(order, say)
        self.assertNotIn("build=ort1.33.0", plan.call_args.args[0])
        with patch.object(releases, "urlopen", side_effect=OSError("offline")), redirect_stderr(io.StringIO()), \
                patch.object(ortgenai_android, "compiler", side_effect=AssertionError):
            self.assertEqual(folder, releases.fetch(entry, None, ANDROID))
            self.assertEqual({}, releases.needed(entry, "0.21.0", ANDROID))
            self.assertEqual(folder, releases.fetch(entry, "0.21.0", ANDROID))

    def test_android_week(self):
        entry = self.android()
        args = run.preview(runtime=[BASE], processor=["cpu"], model=["qwen3-0.6b"], task=["short-chat"],
                           on="phone", dry_run=False, plan_only=True)
        def plan(*cmd, **options):
            self.assertEqual(("--release","0.20.0","0.21.0","--plan-only"), cmd[-4:])
            args.release = list(cmd[-3:-1])
            _, doc = run.make_plan(args, dict(machine="phone"), ANDROID, read_lists.read())
            return json.dumps(doc), ""
        waiting = []
        with patch.object(week, "call", plan), patch.object(fetch, "fetch"), redirect_stderr(io.StringIO()):
            order = week.discover(BASE, entry, None, [], 0, [], read_lists.read(), [], args, ANDROID,
                                  waiting, {None}, None, [], baseline="0.20.0")
        self.assertEqual([], waiting)
        rows = order["wanted"]["rows"]
        self.assertEqual(["ort1.32.0","ort1.33.0"], [r["asked"]["settings"]["build"] for r in rows])
        self.assertEqual("0.21.0", order["cause"]["new"])
        self.assertEqual("0.21.0", (releases.slot(entry, "0.21.0", ANDROID) / "program/ortgenai_run").read_text())

    def test_android_neighbours(self):
        import standard
        entry = self.android()
        book, now = read_lists.read(), week.now()
        args = run.preview(on="phone", dry_run=False, start=now, end=now+timedelta(hours=4))
        published, needed = week.published, releases.needed
        def sources(e, *args):
            if e["id"] == "llama.cpp": return [releases.describe("b12345")]
            return published(e, *args)
        def size(e, *args):
            if e["id"] == "llama.cpp": return {}
            if tag is None: self.rows[:] = [{}]
            return needed(e, *args)
        self.rows[0]["assets"][0]["name"] = "withdrawn.aar"
        with self.subTest("desktop packages"), self.assertRaisesRegex(ValueError, "0.20.0"):
            standard.check_release(book, dict(runtime=BASE, machine="kind:Android", release="0.20.0"), entry)
        for tag in ("0.21.0", "0.19.0", "0.20.0", None):
            self.now = releases.end_of("2026-12-01").timestamp() - int(tag == "0.21.0")
            if tag == "0.21.0": self.rows[0]["assets"][0]["name"] = "onnxruntime-genai-android-0.20.0.aar"
            if tag == "0.20.0": self.rows[0]["assets"][0]["name"] = "withdrawn.aar"
            jobs = [(BASE, [], dict(release=tag) if tag else None, ["cpu"]), ("llama.cpp", [], None, ["cpu"])]
            started, ans = [], dict(waiting=[], given_up=[])
            with self.subTest(tag=tag), patch.object(week, "published", sources), patch.object(week, "machine"), \
                    patch.object(fetch, "needed", return_value={}), patch.object(releases, "needed", size), \
                    patch.object(nights, "prepare", lambda w:w):
                nights.follow(args, book, dict(machine="phone"), ANDROID, [android_trial(book)], jobs,
                              {BASE:[], "llama.cpp":[]}, None, {}, {}, {}, self.root/"next",
                              lambda o,opened: started.extend(r["asked"]["runtime"] for r in o["wanted"]["rows"]), ans, [])
                self.assertEqual(["llama.cpp"], started, ans)
                self.assertIn(tag or "GitHub", ans["waiting"][0]["why"])

    def test_android_nights_in_a_row(self):
        """The library that comes with a release changes. The program stays one, so each night goes on from the last."""
        import standard
        self.android()
        newest, orders, dates, latest, at, jobs = self.rows[-1], [], {}, {}, week.now(), [(BASE, [], None, ["cpu"])]
        def night(rows):
            nonlocal compared
            self.rows[:], ans = rows, dict(waiting=[], given_up=[])
            args = run.preview(on="phone", dry_run=False, start=at, end=at+timedelta(hours=4), page=self.root/"page")
            with patch.object(nights, "room"), patch.object(nights, "prepare", lambda w:w):
                compared = nights.follow(args, read_lists.read(), dict(machine="phone"), ANDROID, [android_trial(self.book)],
                                         [(BASE, orders, *job[2:]) for job in jobs], {BASE:orders}, lambda o:"done", dates, latest, {}, self.root/"next",
                                         lambda o,opened: orders.append(o) or True, ans, [])
            o, day = orders[-1], standard.night(at)
            dates[o["id"]] = day
            latest.update({(nights.key(self.book, o["wanted"]["machine"], r["asked"]), BASE, None): day for r in o["wanted"]["rows"]})
            return len(orders), (o["cause"]["old"], o["cause"]["new"]), {r["asked"]["settings"]["build"] for r in o["wanted"]["rows"]}, ans
        older, compared = [r for r in self.rows if r is not newest], []
        both = [newest, *older]
        for n, rows, pair, builds in ((1, older, (None, "0.20.0"), {"ort1.32.0"}),
                                      (2, both, ("0.20.0", "0.21.0"), {"ort1.32.0", "ort1.33.0"}),
                                      (3, both, ("0.20.0", "0.21.0"), {"ort1.32.0", "ort1.33.0"})):
            with self.subTest(night=n):
                count, cause, found, ans = night(rows)
                self.assertEqual((n, builds), (count, found), ans)
                self.assertEqual(pair, (None if n == 1 else cause[0], cause[1]))
                # A standard waits for the program, not for the library of each release.
                self.assertEqual([{("cpu", None)}] * (n > 1), [required for *_, (required, *_) in compared], ans)
            at, self.now = at+timedelta(days=1), self.now+86400
        # The newer one becomes the first standard of this phone. The next nights find that line and go on from it.
        (_, _, line, _), = compared
        standard.add(read_lists.read(), dict(line, release="0.21.0"))
        errors, machine = [], orders[-1]["wanted"]["machine"]
        jobs = [job for job in week.work(read_lists.read(), ANDROID, run.preview(on="phone", facts=dict(machine="phone")),
                                         defaultdict(list, {BASE:orders}), errors, machine) if job[0] == BASE]
        self.assertEqual(([], ["0.21.0"]), (errors, [job[2] and job[2]["release"] for job in jobs]), line)
        at, self.now = at+timedelta(days=60), self.now+60*86400
        count, _, _, ans = night(both)
        self.assertEqual((4, {"0.21.0"}), (count, {r["asked"]["release"] for r in orders[-1]["wanted"]["rows"]}), ans)

    def test_android_owed_release(self):
        """A release that overtakes an unfinished comparison waits for its second night."""
        self.android()
        newer = json.loads(json.dumps(self.rows[-1]).replace("0.21.0", "0.22.0").replace("2026-12-01", "2026-12-02"))
        book, now, asked = read_lists.read(), week.now(), []
        self.rows.append(newer)
        self.now += 2*86400
        def names(repeat):
            return nights.versions(book, ANDROID, BASE, {None}, "0.20.0", [], now.date()+timedelta(days=3), True, asked, [], {}, repeat=repeat)
        self.assertIn("0.21.0", names("0.21.0"), asked)

    def test_android_standards_of_one_night(self):
        """A lookup for one standard leaves out a release that another one still owes."""
        self.android()
        self.rows.append(json.loads(json.dumps(self.rows[-1]).replace("0.21.0", "0.22.0").replace("2026-12-01", "2026-12-02")))
        self.now += 2*86400
        book, cache, today = read_lists.read(), {}, week.now().date()+timedelta(days=3)
        def names(old, repeat):
            return list(nights.versions(book, ANDROID, BASE, {None}, old, [], today, True, [], [], cache, repeat=repeat))
        self.assertEqual(["0.22.0"], names(None, None))
        self.assertEqual(["0.20.0", "0.21.0"], names("0.20.0", "0.21.0"))

    def test_android_installed_beside_a_broken_decision(self):
        entry = self.android()
        releases.fetch(entry, "0.20.0", ANDROID)
        with (self.mine / "packages.jsonl").open("a") as out: print(json.dumps(dict(runtime=BASE+"-android", release="0.19.0", pip="bad")), file=out)
        self.assertEqual({}, releases.needed(engines.on(entry, ANDROID, "ort1.32.0"), "0.20.0", ANDROID))

    def test_android_installed_without_its_archive(self):
        entry = self.android()
        releases.fetch(entry, "0.20.0", ANDROID)
        self.rows[0]["assets"] = []
        waiting = []
        tags = nights.versions(read_lists.read(), ANDROID, BASE, {None}, "0.20.0", [], week.now().date()+timedelta(days=3), False, [], waiting, {})
        self.assertIn("0.20.0", tags, waiting)

    def test_android_preview_without_a_release(self):
        """The rows of the other programs still run."""
        self.android()
        self.rows.clear()
        args = run.preview(runtime=[BASE, "llama.cpp"], processor=["cpu"], model=["qwen3-0.6b"], task=["short-chat"], plan_only=True, on="phone")
        facts, reached = dict(machine="phone"), []
        _, doc = run.make_plan(args, facts, ANDROID, read_lists.read())
        args.plan = self.root / "preview.json"
        args.plan.write_text(json.dumps(run.for_others(doc)))
        vars(args).update(again=None, plan_only=False, dry_run=False, download=0, into=self.root/"results")
        class Stop(Exception): pass
        def prepare(lines, todo, files, *_):
            reached.extend(files)
            raise Stop
        with patch.object(releases, "needed", return_value={}), patch.object(fetch, "needed", return_value={}), \
                patch.object(run, "prepare", prepare), patch.object(run.plan, "make"), patch.object(run.plan, "append"), self.assertRaises(Stop):
            run.execute(args, SimpleNamespace(platform=ANDROID, facts=lambda: facts))
        self.assertTrue(reached and all("/gguf/" in name for name in reached), reached)

    def test_android_other_rows(self):
        self.android()
        book, now, started = read_lists.read(), week.now(), []
        args = run.preview(on="phone", dry_run=False, start=now, end=now+timedelta(hours=4))
        jobs = [(name, [], None, ["cpu"]) for name in (BASE, "llama.cpp")]
        ans = dict(waiting=[], given_up=[])
        published = week.published
        def sources(entry, *options):
            if entry["id"] == "llama.cpp": return [releases.describe("b12345")]
            return published(entry, *options)
        with patch.dict(os.environ, ANDROID_NDK_HOME=""), patch.object(week, "published", sources), \
                patch.object(nights, "room"), patch.object(nights, "prepare", lambda w:w):
            nights.follow(args, book, dict(machine="phone"), ANDROID, [android_trial(book)], jobs,
                          {BASE:[],"llama.cpp":[]}, None, {}, {}, {}, self.root/"next",
                          lambda o,opened: started.append(o["cause"]["runtime"]), ans, [])
        self.assertEqual(["llama.cpp"], started, ans)
        wait, = ans["waiting"]
        self.assertRegex(wait["why"], "0.21.0.*ANDROID_NDK_HOME")
        self.compile.assert_not_called()

    def test_android_choose_build(self):
        entry = self.android()
        build = "ort1.32.0"
        args = run.preview(runtime=[BASE], processor=["cpu"], model=["qwen3-0.6b"], task=["short-chat"],
                           fact=["build="+build], dry_run=False, plan_only=True)
        with self.subTest("plan"):
            _, doc = run.make_plan(args, dict(machine="phone"), ANDROID, read_lists.read())
            q = doc["rows"][0]["asked"]
            self.assertEqual(("0.20.0", build), (q["release"], q["settings"]["build"]))
        for i in range(2):
            with self.subTest(fetch=i):
                folder = releases.fetch(engines.on(entry, ANDROID, build), None, ANDROID)
                self.assertEqual("0.20.0", (folder/"ortgenai_run").read_text())

    def test_android_saved_preview(self):
        self.android()
        args = run.preview(runtime=[BASE], processor=["cpu"], model=["qwen3-0.6b"], task=["short-chat"],
                           release=["v0.17.0", "0.21.0"], plan_only=True)
        _, doc = run.make_plan(args, dict(machine="phone"), ANDROID, read_lists.read())
        old, new = (row["asked"] for row in doc["rows"])
        with self.subTest("pin"):
            self.assertEqual("ort1.32.0", old["settings"].get("build"))
            self.assertEqual("rc918a39433", nights.key(self.book, "phone", old))
        self.assertFalse(self.calls)
        args = SimpleNamespace(dry_run=False, trial=False, on="phone")
        sample = MATCHING.replace(b"1.32.0", b"1.33.0")
        phone = SimpleNamespace(put=str, apart=lambda p, *_: p, state=lambda:{}, start=lambda *args:done(sample, seconds=130.))
        with patch.object(run, "wait_for", return_value=({}, [])):
            record, _ = run.launch(phone, doc, new, ({"file":self.model}, dict(bytes=1), None, {}), self.prompt,
                                   args, lambda *_:None, None)
        self.assertIsNone(record["broken"])
        self.assertEqual("ort1.33.0", record["settings"]["build"])
        self.assertEqual([0,21,0,1,33,0], record["order"])

    def test_android_plan_and_ndk(self):
        entry = self.android()
        args = run.preview(runtime=[BASE], processor=["cpu"], model=["qwen3-0.6b"], task=["short-chat"],
                           release=["0.20.0","0.21.0"], dry_run=False, plan_only=True)
        with redirect_stderr(io.StringIO()):
            _, doc = run.make_plan(args, dict(machine="phone"), ANDROID, read_lists.read())
        self.assertEqual(["ort1.32.0","ort1.33.0"], [r["asked"]["settings"]["build"] for r in doc["rows"]])
        self.assertFalse((self.mine / "packages.jsonl").exists())
        self.compile.assert_not_called()
        folder = releases.fetch(entry, "0.20.0", ANDROID)
        with patch.dict(os.environ, ANDROID_NDK_HOME=""):
            waiting = []
            tags = nights.versions(read_lists.read(), ANDROID, BASE, {None}, None, [], date(2026,12,4), False, [], waiting, {})
            self.assertEqual(["0.20.0"], list(tags))
            self.assertEqual(1, len(waiting))
            self.assertRegex(waiting[0]["why"], "0.21.0.*ANDROID_NDK_HOME")
            self.assertEqual(folder, releases.fetch(entry, "0.20.0", ANDROID))
            with self.assertRaisesRegex(ValueError, "0.21.0.*ANDROID_NDK_HOME"):
                releases.fetch(entry, "0.21.0", ANDROID)
            self.assertEqual(b"", (releases.slot(entry, "0.21.0", ANDROID) / "tries").read_bytes())

    def test_android_publication(self):
        entry = self.android()
        row = self.rows[1]
        row["created_at"] = row.pop("published_at")
        for day in (None, "2026-12-01garbage"):
            row["published_at"] = day
            with self.subTest(day=day):
                r, = releases.available(entry, ANDROID, names=["0.21.0"], dry=False)
                self.assertFalse(r.there)
                self.assertIn("date", r.why)
        row["published_at"] = row["created_at"]
        self.artifact = "another-library"
        r, = releases.available(entry, ANDROID, names=["0.21.0"], dry=False)
        self.assertFalse(r.there)
        self.assertIn("metadata", r.why)
        self.assertFalse((self.mine / "packages.jsonl").exists())

    def test_android_cutoff(self):
        entry = self.android()
        self.rows.append(dict(self.rows[1], tag_name="v0.22.0", prerelease=True))
        self.now -= 1
        new, old = releases.known(entry, None, ANDROID, dry=False)
        self.assertFalse(new.there)
        self.assertIn("2026-12-04 00:00 UTC", new.why)
        self.assertTrue(old.there)
        self.assertNotIn((ortgenai_android.SETS,new.name), read_lists.read()["packages"])
        self.assertEqual(1, self.calls.count(("HEAD",ortgenai_android.maven("1.34.0"))))
        self.now += 1
        self.assertEqual("0.21.0", releases.newest(releases.catalog(entry), entry, ANDROID))
        self.dates["1.34.0"] = ""
        with self.assertRaisesRegex(ValueError, "Last-Modified"):
            releases.fetch(entry, new.name, ANDROID)
        self.compile.assert_not_called()

    def test_android_cache_identity(self):
        entry = self.android()
        tag = "0.21.0"
        folder = releases.fetch(entry, tag, ANDROID)
        for part in ("ortgenai_run", *ortgenai_android.LIBRARIES):
            path = folder / part
            original = path.read_bytes()
            path.write_bytes(b"other release")
            self.assertTrue(releases.needed(entry, tag, ANDROID))
            releases.fetch(entry, tag, ANDROID)
            self.assertEqual(original, path.read_bytes())
        pin = folder.parent / "sha256"
        checks = pin.read_text().splitlines()
        for i in range(2):
            changed = checks.copy()
            changed[i] = "0"*64
            pin.write_text("\n".join(changed))
            self.assertTrue(releases.needed(entry, tag, ANDROID))
            with self.assertRaisesRegex(ValueError, "changed|different"):
                releases.fetch(entry, tag, ANDROID)
            pin.write_text("\n".join(checks))
        other = self.root / "other"
        other.mkdir()
        with patch.dict(os.environ, BENCH_MINE=str(other)):
            self.rows[1]["assets"][0]["digest"] = "sha256:" + "0"*64
            releases.available(entry, ANDROID, names=[tag], dry=False)
            self.assertTrue(releases.needed(entry, tag, ANDROID))
            with self.assertRaisesRegex(ValueError, "changed|different"):
                releases.fetch(entry, tag, ANDROID)
        self.assertEqual({}, releases.needed(entry, tag, ANDROID))

    def test_android_rest(self):
        """A phone slows down as it gets warm. Every program that gives several replies rests as long between them on the CPU."""
        machine, asked = self.book["machines"]["Pixel 8a"], dict(platform=ANDROID, program="p", file="f", prompt_file="t", tokens=128)
        for name, tag in (("llama.cpp", "b14000"), ("litert-lm", "v0.21.0"), (BASE, "0.20.0")):
            entry = engines.on(self.entries[name], ANDROID)
            self.assertEqual(120, engines.defaults(entry, machine, "cpu", None, "qwen3-0.6b", tag).get("rest"), name)
        self.android()
        def words(**more):
            args = run.preview(runtime=[BASE], processor=["cpu"], model=["qwen3-0.6b"], task=["short-chat"], release=["0.20.0"], plan_only=True, **more)
            q = run.make_plan(args, dict(machine="Pixel 8a"), ANDROID, read_lists.read())[1]["rows"][0]["asked"]
            return q["settings"].get("rest"), engines.command(entry, "", dict(asked, replies=q.get("replies", 1)), {"rest": q["settings"].get("rest")}, "cpu")[0]
        rest, command = words()
        self.assertEqual((120, ["--rest", "120", "--passes", "2"]), (rest, command[-4:]))
        rest, command = words(replies=1)        # ortgenai_run refuses a rest without a second reply
        self.assertIsNone(rest)
        self.assertNotIn("--rest", command)
        self.assertIn('Usage(argv[0], "--rest and --first-prompt-file need --passes 2 or more")',
                      (ortgenai_android.ANDROID / "ortgenai/ortgenai_run.cpp").read_text())
        for name in (BASE, BASE+"-cuda", BASE+"-ep-webgpu"):
            self.assertNotIn("rest", engines.defaults(engines.on(self.entries[name], "windows-x64"), {}, "cpu", None, "qwen3-0.6b", "0.20.0"))
        record = lambda seconds: run.measure(entry, "cpu", done(MATCHING, seconds=seconds), 128, [], False, replies=2, rests=120)["broken"]
        self.assertIn("did not rest", record(100.))
        self.assertIsNone(record(130.))

    def test_android_older_installation(self):
        """Without a receipt the digests of the archives speak for it. A file of somebody else beside it is left alone."""
        entry = self.android()
        tag = "0.20.0"
        home = releases.slot(engines.on(entry, ANDROID, "ort1.32.0"), tag, ANDROID)
        home.mkdir(parents=True)
        (home / "files").write_text("mine")
        folder = releases.fetch(entry, tag, ANDROID)
        self.assertEqual("mine", (home / "files").read_text())
        (home / ".files").unlink()
        self.calls.clear()
        with patch.dict(os.environ, ANDROID_NDK_HOME=""), patch.object(releases, "request", side_effect=OSError("offline")):
            self.assertEqual({}, releases.needed(entry, tag, ANDROID))
            self.assertEqual(folder, releases.fetch(entry, tag, ANDROID))
        self.assertEqual(1, self.compile.call_count)

    def test_android_refused(self):
        """A release that does not build here is tried in three starts, once in each. The release before it goes on."""
        entry = self.android()
        tag = "0.21.0"
        build = self.compile.side_effect
        def compile(args):
            if "-I" not in args: return subprocess.CompletedProcess(args, 0)
            return subprocess.CompletedProcess(args, 1) if tag in (args[args.index("-I")+1] / "ort_genai.h").read_text() else build(args)
        self.compile.side_effect = compile
        for night in range(3):
            releases.NOT_BUILT.clear()
            self.calls.clear()
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, r"^(Cannot build ortgenai_run\. [^.]*(\. )?)?(Stopped after three.*)?$"): releases.fetch(entry, tag, ANDROID)
            self.assertEqual(2, sum(url.endswith(".aar") for how,url in self.calls if how == "GET"))
        releases.NOT_BUILT.clear()
        self.assertFalse(next(r for r in releases.available(entry, ANDROID) if r.name == tag).there)
        self.assertEqual("0.20.0", releases.fetch(entry, None, ANDROID).parent.name[4:])
        tags = nights.versions(read_lists.read(), ANDROID, BASE, {None}, "0.20.0", [], date(2026,12,4), False, [], [], {})
        self.assertEqual(["0.20.0"], list(tags))

    def test_android_no_fault_of_the_release(self):
        """A compiler that is ended from outside or builds nothing at all is tried again in every start."""
        entry = self.android()
        tag = "0.21.0"
        build = self.compile.side_effect
        tries = releases.slot(engines.on(entry, ANDROID, "ort1.33.0"), tag, ANDROID) / "tries"
        for compile, why in ((lambda args: subprocess.CompletedProcess(args, -9 if "-I" in args else 0), "Signal 9 ended"),
                             (lambda args: subprocess.CompletedProcess(args, 1), "Cannot build")):
            self.compile.side_effect = compile
            for _ in range(4):
                with self.assertRaisesRegex(ValueError, why): releases.fetch(entry, tag, ANDROID)
                self.assertEqual(b"", tries.read_bytes())
        self.compile.side_effect = build
        self.assertEqual(tag, releases.fetch(entry, tag, ANDROID).parent.name[4:])

    def test_android_missing_library(self):
        entry = self.android()
        url, = (u for u in self.files if "genai-android-0.21.0" in u)
        data = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.files[url])) as whole, zipfile.ZipFile(data, "w") as part:
            for name in whole.namelist():
                if not name.endswith("libmat.so"): part.writestr(name, whole.read(name))
        self.files[url] = data.getvalue()
        self.rows[1]["assets"][0].update(size=len(data.getvalue()), digest="sha256:" + hashlib.sha256(data.getvalue()).hexdigest())
        for _ in range(3):
            releases.NOT_BUILT.clear()
            with self.assertRaisesRegex(releases.BadRelease, "no libmat.so"): releases.fetch(entry, "0.21.0", ANDROID)
        self.assertEqual("0.20.0", releases.fetch(entry, None, ANDROID).parent.name[4:])
        self.compile.assert_called_once()

    def test_android_shared_row(self):
        """The other programs of a row are measured in the night in which this one does not build."""
        entry = self.android()
        build = self.compile.side_effect
        self.compile.side_effect = lambda args: subprocess.CompletedProcess(args, 1) if "-I" in args else build(["-I", self.root, *args])
        book = read_lists.read()
        q = dict(runtime=BASE, release="0.21.0", settings=dict(build="ort1.33.0"))
        doc = dict(platform=ANDROID, lines=dict(runtimes=self.entries), rows=[dict(asked=q), dict(asked=dict(runtime="llama.cpp", release="b1", settings={}))])
        releases.available(entry, ANDROID, dry=False)
        releases.NOT_BUILT.clear()
        (self.root / "ort_genai.h").write_text("")
        with patch.object(week, "machine") as held, self.assertRaises(nights.Unavailable) as no:
            nights.build_here(doc, SimpleNamespace(on="phone"))
        self.assertEqual(BASE, no.exception.runtime)
        held.assert_called_once()
        self.compile.side_effect = build
        releases.NOT_BUILT.clear()
        with patch.object(week, "machine") as held:
            for _ in range(2): nights.build_here(doc, SimpleNamespace(on="phone"))
        held.assert_called_once()      # the second time it is here

    def test_android_shared_lookup(self):
        """A release that is only installed does not become the choice of the next row."""
        entry = self.android()
        for tag in ("0.20.0", "0.21.0"): releases.fetch(entry, tag, ANDROID)
        self.rows[1]["assets"] = []
        book, cache, catalogs = read_lists.read(), {}, {}
        def select(old, cache):
            return list(nights.versions(book, ANDROID, BASE, {None}, old, [], date(2026,12,4), False, [], [], cache, catalogs=catalogs))
        self.assertEqual(["0.21.0"], select("0.21.0", cache))
        self.assertEqual(select(None, {}), select(None, cache))
        self.assertEqual({"0.20.0":"1.32.0", "0.21.0":"1.33.0"}, {r.name:r.packages["onnxruntime-android"] for r in catalogs[BASE] if r.there})

    def test_android_day(self):
        entry = self.android()
        day = "2026-10-10"
        name = "onnxruntime-genai-android-0.17.0.aar"
        pin = ortgenai_android.pins()["0.17.0"][1]["source_aar"]
        self.rows.append(dict(tag_name="v0.17.0", published_at=day+"T18:00:00Z",
                              assets=[dict(name=name, browser_download_url=pin["url"], digest="sha256:"+pin["sha256"])]))
        with patch.object(releases, "holds", return_value=True):
            own = engines.on(entry, ANDROID, "ort1.32.0")
            folder = releases.slot(own, "0.17.0", ANDROID) / "program"
            folder.mkdir(parents=True)
            (folder / ".ready").touch()
            one, = releases.available(entry, ANDROID, names=["0.17.0"])
            self.assertEqual(day, one.day)
            self.rows.pop()
            self.now += 86400       # an older answer is read again
            gone, = releases.available(entry, ANDROID, names=["0.17.0"])
        self.assertTrue(gone.there)

    def test_android_failed_compile(self):
        entry = self.android()
        tag = "0.21.0"
        compiler = self.compile.side_effect
        self.compile.side_effect = lambda args: subprocess.CompletedProcess(args, 1)
        with self.assertRaisesRegex(ValueError, "Cannot build"):
            releases.fetch(entry, tag, ANDROID)
        self.compile.side_effect = compiler
        url = ortgenai_android.maven("1.33.0")
        self.files[url] = self.files[ortgenai_android.maven("1.32.0")]
        self.files[url+".sha1"] = hashlib.sha1(self.files[url]).hexdigest().encode()
        with self.assertRaisesRegex(ValueError, "changed|SHA-256"):
            releases.fetch(entry, tag, ANDROID)
        self.assertEqual(1, sum("-I" in c.args[0] for c in self.compile.call_args_list))

    def test_android_checks(self):
        entry = self.android()
        asset, = self.rows[1]["assets"]
        tag, url = "0.21.0", ortgenai_android.maven("1.33.0")
        digest = asset.pop("digest")
        with self.assertRaisesRegex(ValueError, "SHA-256.*GitHub"):
            releases.fetch(entry, tag, ANDROID)
        asset["digest"] = digest
        sha1 = self.files[url+".sha1"]
        self.files[url+".sha1"] = b"0"*40
        with self.assertRaisesRegex(ValueError, "SHA-1"):
            releases.fetch(entry, tag, ANDROID)
        self.compile.assert_not_called()
        self.files[url+".sha1"] = sha1
        folder = releases.fetch(entry, None, ANDROID)
        checks = [hashlib.sha256(self.files[u]).hexdigest() for u in (asset["browser_download_url"],url)]
        self.assertEqual(checks, (folder.parent / "sha256").read_text().splitlines())
        releases.set_aside(folder)
        self.files[url] += b"changed"
        self.files[url+".sha1"] = hashlib.sha1(self.files[url]).hexdigest().encode()
        with self.assertRaisesRegex(ValueError, "changed"):
            releases.fetch(entry, tag, ANDROID)
        asset["digest"] = "sha256:" + "0"*64
        with self.assertRaisesRegex(ValueError, "changed"):
            releases.fetch(entry, tag, ANDROID)
        self.assertFalse(folder.exists())
        self.compile.assert_called_once()

    def test_android_hint(self):
        self.android()
        cmd = ["releases.py", "fetch", BASE, "0.99.0", "--platform", ANDROID]
        with patch.object(sys, "argv", cmd), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(1, releases.main())
        self.assertIn(f"list {BASE} --platform {ANDROID}", err.getvalue())
        text = (HERE / "lists/README.md").read_text(encoding="utf-8")
        self.assertNotIn("needs AVX2", text)
        self.assertIn("0.3 to 1.1 tokens", text)

    def test_android_cli(self):
        self.android()
        self.rows[1]["assets"][0].pop("digest")
        args = ["releases.py", "fetch", BASE, "--platform", ANDROID]
        with patch.object(sys, "argv", args), redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, releases.main(), err.getvalue())
        self.assertIn("SHA-256 digest from GitHub", err.getvalue())
        folder = Path(out.getvalue().strip()).parent
        self.assertEqual("tag-0.20.0", folder.parent.name)
        self.assertEqual("android-arm64+ort1.32.0", folder.parent.parent.name)
        self.assertNotIn((ortgenai_android.SETS,"0.21.0"), read_lists.read()["packages"])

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

    def test_cuda_upgrade(self):
        host, tag = "linux-x64", "0.17.1"
        entry = engines.on(self.entries[BASE + "-cuda"], host)
        spec = entry["programs"][host]
        folder = releases.slot(entry, tag, host) / "program"
        folder.mkdir(parents=True)
        (folder/".ready").write_text(str(folder.stat().st_ino))
        wanted = {BASE + "-cuda":tag, "onnxruntime-gpu":"1.1"}
        (folder/".packages").write_text(json.dumps(wanted))
        versions = "".join(f"{p}=={v}\n" for p,v in wanted.items())
        (folder.parent/"requirements.txt").write_text(versions)
        def pip(args, **kw):
            if "venv" in args:
                tool = releases.script(folder, "python")
                tool.parent.mkdir()
                tool.touch(0o755)
        with patch.object(releases, "request", self.pypi), patch.object(releases, "platform_here", return_value=host), \
                patch.object(releases, "versions", return_value=versions), patch.object(subprocess, "run", side_effect=pip) as proc:
            releases.available(entry, host, dry=False)
            self.assertTrue(releases.needed(entry, tag, host))
            self.assertEqual(folder, releases.fetch(entry, tag, host))
            cmd = proc.call_args.args[0]
            self.assertIn("onnxruntime-gpu[cuda,cudnn]==1.1", cmd)
            self.assertIn(releases.end_of("2026-03-10").isoformat(), cmd)
            self.assertTrue(releases.holds(entry, spec, folder, tag))
            self.assertFalse(releases.needed(entry, tag, host))

    def test_extras_of_a_package(self):
        """pip gets NVIDIA's packages by the extras, and the settled set keeps the plain names."""
        entry = engines.on(self.entries[BASE + "-cuda"], "linux-x64")
        spec, asked = entry["programs"]["linux-x64"], []
        self.assertEqual({"onnxruntime-gpu": ["cuda", "cudnn"]}, spec["extras"])
        wanted = {BASE + "-cuda": "0.20.0", "onnxruntime-gpu": "1.32.0"}
        home = self.root / "home"
        home.mkdir()
        with patch.object(releases, "pythons", return_value=[["python"]]), redirect_stderr(io.StringIO()), \
                patch.object(subprocess, "run", lambda args, **kw: asked.append(list(map(str, args)))):
            releases.packaged(wanted, home / "program", home, releases.end_of("2026-11-14"), releases.PIP, spec["extras"])
        self.assertIn("onnxruntime-gpu[cuda,cudnn]==1.32.0", asked[-1])
        self.assertIn(BASE + "-cuda==0.20.0", asked[-1])
        self.assertEqual(list(wanted), engines.packages(spec))
        for wrong in ({"other": ["cuda"]}, {"onnxruntime-gpu": []}, {"onnxruntime-gpu": "cuda"}, {"onnxruntime-gpu": ["cuda]"]}):
            bad = json.loads((HERE / "lists/runtimes" / (BASE + "-cuda.json")).read_bytes())
            bad["programs"]["linux-x64"]["extras"] = wrong
            with self.subTest(wrong=wrong):
                self.assertIn("extras", " ".join(engines.faults_of(bad, "here")))

    def test_launch_to_record(self):
        host = releases.platform_here()
        line = {"id":"local-onnx", "from":str(self.model), "model":"qwen3-0.6b", "kind":"onnx", "facts":{"bits":"4"}}
        (self.mine / "files.jsonl").write_text(json.dumps(line) + "\n")
        target = self.root / "results"
        def packaged(wanted, folder, home, end, pip, extras):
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

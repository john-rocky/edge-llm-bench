"""Run the command and guide in a small offline repository."""
import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

import engines
import fetch
import find_files
import places
import read_lists
from test_find_files import BASE, REPO, Hub, genai, gguf, measured, tensor

HERE = Path(__file__).resolve().parent
MODEL = {"id": "example", "label": "Example 2B", "base": "example/Example-2B"}
ENGINE = {"id": "example-engine", "label": "Example engine", "kinds": ["gguf"], "runner": "matrix"}


def file(name, kind="gguf"):
    return {"id": "example/" + name, "model": "example", "kind": kind, "from": name,
            "facts": {"bits": "4"}}

# as a command needs it: a shell of Unix looks for files where a bare star stands
EVERY_GPU = re.escape("*/gpu" if os.name == "nt" else "'*/gpu'")


class Add(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        self.here = self.root / "next"
        self.shared = self.here / "lists"
        self.shared.mkdir(parents=True)
        self.mine = self.root / "mine/lists"
        self.script = self.here / "add.py"
        shutil.copyfile(Path(__file__).with_name("add.py"), self.script)
        shutil.copyfile(read_lists.__file__, self.here / "read_lists.py")
        spec = importlib.util.spec_from_file_location("read_lists", self.here / "read_lists.py")
        self.reader = importlib.util.module_from_spec(spec)
        self.found = SimpleNamespace(model_entry=MODEL, taken=[file("one"), file("two", "mlx")],
                                     others=[file("three"), file("four")], left_out=["missing weights"])
        self.find = Mock(return_value=self.found)
        self.describe = Mock(return_value=(file("one"), "Read the weights"))
        finder = SimpleNamespace(**dict(vars(find_files), describe=self.describe, find=self.find))
        modules = patch.dict(sys.modules, read_lists=self.reader, find_files=finder)
        modules.start()
        self.addCleanup(modules.stop)
        spec.loader.exec_module(self.reader)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BENCH_MINE", None)

    def put(self, name, *rows):
        for row in rows:
            self.reader.add_line(self.shared, name, row)

    def call(self, *args, stdin="", error=None, ends=2):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", [str(self.script), *map(str, args)]), patch.object(sys, "stdin", io.StringIO(stdin)):
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    runpy.run_path(str(self.script), run_name="__main__")
                except SystemExit as exc:
                    said = err.getvalue().rstrip()
                    if not error:
                        self.fail(said)
                    # What went wrong stands in the last two lines, below the faults that the lists have anyway.
                    last = said if args[0] == "runtime" else "\n".join(said.splitlines()[-2:])
                    self.assertEqual((ends, True), (exc.code, error in last), said)
                    self.assertNotIn("Traceback", said)
                    return said
        self.assertIsNone(error, out.getvalue())
        self.err = err.getvalue()
        return out.getvalue().strip()

    def test_nights(self):
        self.put("models", MODEL)
        self.put("processors", dict(id="cpu", label="CPU"), dict(id="gpu", label="GPU"))
        self.put("tasks", dict(id="short-chat", label="Ask"))
        self.put("runtimes", json.loads((HERE / "lists/runtimes/llama.cpp.json").read_bytes()))
        self.put("files", file("one"))
        own = dict(id="own", machine=["kind:Mac"], days=3,
                   when=dict(model=["example"], processor="gpu", task="short-chat", bits="4"))
        self.put("nights", own)
        cmd = "nights", "example"
        before = (self.shared / "nights.jsonl").read_bytes()
        said = self.call(*cmd, "--dry-run")
        self.assertIn("new-example-linux", said)
        self.assertNotIn("new-example-mac", said)
        self.assertFalse(self.mine.exists())
        self.call(*cmd)
        book = self.reader.read()
        # No rule here tries new releases of this program, so one is added beside each refresh.
        self.assertEqual({"own", *(f"new-example-{k}{t}" for k in ("linux", "windows") for t in ("", "-trial"))}, set(book["nights"]))
        self.assertEqual([None, True], [book["nights"]["new-example-linux" + t].get("trial") for t in ("", "-trial")])
        import add
        for bits in ("4", "8"):     # a trial counts where it has a file of its width
            rule = dict(own, machine="kind:Linux", trial=True, when=dict(own["when"], processor="cpu", bits=bits))
            self.assertEqual(bits == "4", add.tried(book, [rule], "llama.cpp", "Linux", "cpu"))
        self.assertEqual(own, book["nights"]["own"])
        self.assertEqual("Already listed. Nothing added.", self.call(*cmd))
        self.assertEqual(before, (self.shared / "nights.jsonl").read_bytes())
        self.call(*cmd, "--shared")
        self.assertTrue((self.shared / "nights.jsonl").read_bytes().startswith(before))
        self.assertEqual(book["nights"], self.reader.read(self.shared)["nights"])
        self.find.assert_not_called()
        self.describe.assert_not_called()

    def test_no_nights(self):
        self.put("models", MODEL)
        self.put("files", dict(file("wide"), facts=dict(bits="16")))
        self.call("nights", "example", error="no 4 or 8 bit file", ends=1)
        self.put("runtimes", ENGINE)
        self.put("files", file("one"))
        self.call("nights", "example", error="No machine", ends=1)
        self.assertFalse(self.mine.exists())

    def test_missing_onnx(self):
        for _ in range(2):
            self.assertIn("No ONNX", self.call("model", BASE, "--only", "onnx"))
        hub = Hub()
        hub.add(REPO, {"raw/model.onnx": b"graph"})
        self.describe.side_effect = lambda name: find_files.describe(name, look=hub)
        self.call("file", "hf:" + REPO + "/raw", error="genai_config.json")

    def test_provider_refresh_and_command(self):
        self.questions()
        self.put("processors", dict(id="cpu", label="CPU"), dict(id="gpu", label="GPU"))
        base = "onnxruntime-genai"
        for suffix in ("", "-ep-webgpu", "-cuda", "-directml"):
            self.put("runtimes", json.loads((HERE / "lists/runtimes" / (base + suffix + ".json")).read_bytes()))
        path = self.root / "folder"
        path.mkdir()
        (path / "model.onnx").write_bytes(b"graph")
        (path / "config.json").write_bytes(b"{}")
        self.describe.side_effect = find_files.describe
        with patch.object(find_files.mb, "read_onnx", measured), \
                patch.object(places.Here, "__init__", lambda here: setattr(here, "platform", "windows-x64")), \
                patch.object(places.Here, "facts", return_value={}):
            for provider in ("webgpu", "cuda", None):
                (path / "genai_config.json").write_bytes(genai(provider))
                out = self.call("file", path, "--model", "example")
                row, = self.reader.read()["files"].values()
                with self.subTest(provider=provider):
                    if provider == "webgpu":
                        self.assertIn("--runtime " + base + "-ep-webgpu", out.splitlines()[-1])
                    elif provider:
                        self.assertEqual([dict(processor="gpu", runtime=base + "-cuda")], row["made_for"])
                    else:
                        self.assertNotIn("made_for", row)

    def test_only_onnx(self):
        hub = Hub()
        pieces = {"onnx/embed_tokens_q4.onnx": b"x", "onnx/audio_encoder_q4.onnx": b"y"}
        hub.add(REPO, pieces)
        self.find.side_effect = lambda *args, **kw: find_files.find(*args, look=hub, **kw)
        self.describe.side_effect = lambda name: find_files.describe(name, look=hub)
        args = "model", BASE, "--only", "onnx"
        out = self.call(*args, "--dry-run")
        self.assertIn("Left out: ONNX files not named by a genai_config.json (2)", out)
        self.assertNotIn(".onnx", out)
        self.assertNotIn("files ", out.split("Name them with --all.")[-1])
        self.call("file", "hf:" + REPO + "/onnx/embed_tokens_q4.onnx", error="folder containing genai_config.json")
        self.assertFalse(self.mine.exists())

        self.put("tasks", dict(id="short-chat", label="Ask"))
        self.put("processors", dict(id="cpu", label="CPU"), dict(id="gpu", label="GPU"))
        base = "onnxruntime-genai"
        for suffix in ("", "-ep-webgpu", "-cuda", "-directml"):
            self.put("runtimes", json.loads((HERE / "lists/runtimes" / (base + suffix + ".json")).read_bytes()))
        hub = Hub()
        hub.add(REPO, {**pieces, "web/model.onnx": b"graph", "web/config.json": b"{}",
                       "web/genai_config.json": genai("webgpu")})
        with patch.object(find_files.mb, "read_onnx", measured):
            self.call(*args)
        book = self.reader.read()
        f, = book["files"].values()
        self.assertEqual("hf:" + REPO + "/web/", f["from"])
        self.assertEqual([dict(processor="gpu", runtime=base + "-ep-webgpu")], f["made_for"])
        self.assertEqual({"kind:Mac", "kind:Windows"}, {r["machine"] for r in book["nights"].values()})

    def test_two_ids_for_one_content(self):
        self.describe.side_effect = find_files.describe
        Path("one.gguf").write_bytes(gguf())
        add = "file", "one.gguf", "--model", "example"
        self.call(*add, "--id", "one")
        self.call(*add, "--id", "two")
        self.assertEqual(["one", "two"], list(self.reader.read()["files"]))
        self.call(*add, "--id", "two", "--fact", "cache=8bit")
        files = self.reader.read()["files"]
        self.assertNotIn("cache", files["one"]["facts"])
        self.assertEqual("8bit", files["two"]["facts"]["cache"])
        self.assertEqual("one", self.reader.read().file_of(files["two"]["mark"])["id"])
        Path("copy.gguf").write_bytes(gguf())
        self.call("file", "copy.gguf", "--id", "three")
        self.assertEqual(["one", "two", "three"], list(self.reader.read()["files"]))

    def test_companions_and_copies(self):
        self.describe.side_effect = find_files.describe
        for name in ("one", "copy", "small", "tiny"):
            Path(name + ".gguf").write_bytes(gguf())
        self.call("file", "one.gguf", "--model", "example", "--id", "single")
        for draft in ("small", "tiny"):
            self.call("file", "one.gguf", "--with", f"draft={draft}.gguf")
        self.call("file", "copy.gguf", "--with", "draft=tiny.gguf", "--fact", "cache=8bit")
        files = self.reader.read()["files"]
        self.assertEqual(3, len(files))
        self.assertEqual(["tiny.gguf"], [f["with"]["draft"] for f in files.values() if "cache" in f["facts"]])
        self.call("file", "one.gguf", "--id", "single", "--with", "draft=small.gguf")
        files = self.reader.read()["files"]
        self.assertNotIn("with", files["single"])       # the file alone stays a choice of its own
        self.assertEqual("small.gguf", files["single+draft"]["with"]["draft"])

    def test_move_personal_file(self):
        self.describe.side_effect = lambda name: (file(name), "")
        self.call("file", "one")
        self.call("file", "two")
        add = "file", "two", "--first", "--fact", "cache=8bit"
        self.assertIn("would come first", self.call(*add, "--dry-run"))
        self.assertEqual(["example/one", "example/two"], list(self.reader.read()["files"]))
        self.assertIn("comes first now", self.call(*add))
        files = self.reader.read()["files"]
        self.assertEqual(["example/two", "example/one"], list(files))
        self.assertEqual("8bit", files["example/two"]["facts"]["cache"])
        self.assertIn("comes first now", self.call("file", "one", "--first"))
        self.assertEqual(["example/one", "example/two"], list(self.reader.read()["files"]))

    def test_a_file_that_was_moved(self):
        """The same content under another name, and nothing where it was: the line follows. A copy beside the first one changes nothing."""
        self.describe.side_effect = find_files.describe
        self.questions()
        Path("one.gguf").write_bytes(gguf())
        self.call("file", "one.gguf", "--model", "example", "--id", "x")
        shutil.copyfile("one.gguf", "copy.gguf")
        self.assertIn("Already listed. Nothing added.", self.call("file", "copy.gguf", "--model", "example"))
        Path("one.gguf").replace("my new.gguf")
        self.assertIn("Changed from", self.call("file", "my new.gguf", "--model", "example"))
        self.assertEqual({"x": "my new.gguf"}, {k: f["from"] for k, f in self.reader.read()["files"].items()})

    def test_the_same_two_commands_again(self):
        """Adding the file with and without a draft under the same base id repeatedly should leave two entries."""
        self.describe.side_effect = find_files.describe
        for name, code in (("b", 8), ("small", 2)):
            Path(name + ".gguf").write_bytes(gguf(code))
        for _ in range(3):
            self.call("file", "b.gguf", "--model", "example", "--id", "b", "--with", "draft=small.gguf")
            self.call("file", "b.gguf", "--model", "example", "--id", "b")
            self.assertEqual({"b": None, "b+draft": "small.gguf"}, {k: f.get("with", {}).get("draft") for k, f in self.reader.read()["files"].items()})

    def test_another_draft_for_a_listed_file(self):
        """The file alone and the file with a draft are two lines, whatever is added first, again, or from another place: the one with the draft has
        the id with "+draft". Where that id stands for another file nothing is written."""
        self.describe.side_effect = find_files.describe
        for name, code in (("x", 8), ("y", 2), ("d", 3), ("z", 7)):
            Path(name + ".gguf").write_bytes(gguf(code))
        def told():
            return {k: (f["from"][0], (f.get("with", {}).get("draft") or " ").rpartition("/")[2][0].strip() or None) for k, f in self.reader.read()["files"].items()}
        for source, extra in (("x", ["--with", "draft=y.gguf"]), ("z", []), ("z", ["--with", "draft=d.gguf"])):
            self.call("file", "x.gguf", "--model", "example", "--id", "b")
            self.call("file", source + ".gguf", "--model", "example", "--id", "b+draft", *extra)
            before = told()
            self.call("file", "x.gguf", "--model", "example", "--id", "b", "--with", "draft=d.gguf", **({} if source == "x" else dict(error="b+draft is z.gguf, another file.")))
            self.assertEqual({"b": ("x", None), "b+draft": ("x", "d")} if source == "x" else before, told())
            for key in told(): self.call("remove", "files", key)
        alone, pair = [["file", "x.gguf", "--model", "example", "--id", "b", *more] for more in ([], ["--with", "draft=d.gguf"])]
        for some in ([alone, pair], [pair, alone, [*pair[:-1], "draft=./d.gguf"]], [pair, pair, alone, alone]):
            for one in some: self.call(*one)
            self.assertEqual({"b": ("x", None), "b+draft": ("x", "d")}, told())
            if some[-1] != alone:
                for key in told(): self.call("remove", "files", key)
        Path("x.gguf").replace("moved.gguf")        # the same content in another place, told for one line after the other
        for one in (alone, pair): self.call("file", "moved.gguf", *one[2:])
        self.assertEqual({"b": ("m", None), "b+draft": ("m", "d")}, told())

    def test_the_model_of_a_listed_file(self):
        """New weights under the same name and id, for another model: nobody can mean both, so nothing is written."""
        self.describe.side_effect = find_files.describe
        self.call("model", "other", "--label", "Other")
        Path("x.gguf").write_bytes(gguf(2))
        self.call("file", "x.gguf", "--model", "example", "--id", "x")
        before = self.reader.read()["files"]["x"]
        Path("x.gguf").write_bytes(gguf(8))
        for args in (("--id", "x"), ()):
            self.call("file", "x.gguf", "--model", "other", *args, error="x belongs to example, not to other. Leave out --model\n")
        self.assertEqual(before, self.reader.read()["files"]["x"])
        self.call("file", "x.gguf", "--model", "example", "--id", "x")
        self.assertEqual("8", self.reader.read()["files"]["x"]["facts"]["bits"])

    def test_empty_lists(self):
        for name in ("together", "allowances", "swings", "today_names", "watched", "ways"):
            with self.subTest(name=name):
                row = (HERE / "lists" / (name + ".jsonl")).read_text(encoding="utf-8").splitlines()[0]
                self.call("line", name, row)
                self.assertEqual([json.loads(row)], list(self.reader.read()[name].values()))
        for name in ("programs", "builds", "way"):
            self.call("line", name, '{"id":"x"}', error="There is no list")
        self.reader._LISTS["extra"] = self.reader._BY_ID
        self.call("line", "extra", '{"id":"x"}')
        self.assertIn("x", self.reader.read()["extra"])

    def test_check_names_files(self):
        self.put("models", MODEL)
        self.put("facts", dict(id="bits", label="Bits", apart=True))
        self.put("files", file("known"), *(dict(file(str(i)), facts={}) for i in range(12)))
        out = self.call("check")
        self.assertIn("12 of 13 files", out)
        self.assertNotIn("example/known", out)
        self.assertEqual([str(i) for i in range(10)], re.findall(r"example/(\d+)", out))
        self.assertIn("2 more", out)
        self.assertIn("python3 next/add.py list files", out)
        self.assertEqual(12, self.call("list", "files").count("missing bits"))
        self.call("remove", "files", "example/known")
        self.assertIn("12 of 12 files", self.call("check"))

    def test_take_unread(self):
        hub = Hub()
        hub.add(REPO, {"good.gguf": gguf(), "bad file.gguf": b"broken"})
        self.find.side_effect = lambda *args, **kw: find_files.find(*args, look=hub, **kw)
        self.describe.side_effect = lambda name: find_files.describe(name, look=hub)
        add = "model", BASE, "--only", "gguf", "--take", "1"
        for flags, code in ((("--shared",), 2), (("--shared", "--dry-run"), 2), (("--dry-run",), 3), ((), 3)):
            said = self.call(*add, *flags, error="bad file.gguf", ends=code)
            self.assertIn("not a GGUF file", said)
            retry = shlex.split(said.splitlines()[-1])
            if "--shared" in flags:
                self.assertEqual(["python3", "next/add.py", *add, "--shared"], retry)
            else:
                self.assertEqual(["python3", "next/add.py", "file", f"hf:{REPO}/bad file.gguf", "--model", "example-2b"], retry)
            self.assertFalse(list(self.shared.glob("*.jsonl")))
            if flags:
                self.assertFalse(self.mine.exists())
        self.assertEqual(2, len(self.reader.read()["files"]))
        hub.add(REPO, {"good.gguf": gguf(), "bad file.gguf": gguf(8)})
        self.call(*retry[2:])
        self.assertEqual(["4", "8"], [f["facts"]["bits"] for f in self.reader.read()["files"].values()])

    def test_unread_selection(self):
        self.found.taken.append(dict(file("bad.gguf"), facts={}, note="short header"))
        self.call("model", MODEL["base"], "--only", "mlx", "--shared", "--dry-run")
        self.call("model", MODEL["base"], "--shared", error="short header")
        self.assertFalse(list(self.shared.glob("*.jsonl")))
        self.call("model", MODEL["base"], error="bad.gguf", ends=3)
        self.found.taken[-1] = file("bad.gguf")
        self.call("model", MODEL["base"], error="python3 next/add.py file bad.gguf --id example/bad.gguf")

    def test_program_names(self):
        row = dict(runtime=ENGINE["id"], release="*", label="Any")
        self.put("short_names", row)
        self.call("line", "short_names", json.dumps(dict(row, program="two", label="Two")))
        self.assertFalse(self.reader.read().notes)
        self.call("line", "short_names", json.dumps(dict(row, program="one", label="One")), "--shared")
        lists = self.reader.read()
        self.assertEqual(["Any", "One", "Two"], [r["label"] for r in lists["short_names"].values()])
        self.assertFalse(lists.notes)
        self.call("line", "short_names", json.dumps(dict(row, program="two", label="Again")), error="already used")

    def test_file_thinking_hint(self):
        self.describe.side_effect = find_files.describe
        self.put("models", MODEL)
        switch = "{% if enable_thinking %}...{% endif %}"
        Path("one.gguf").write_bytes(gguf(**{"tokenizer.chat_template": switch}))
        Path("plain.gguf").write_bytes(gguf(**{"tokenizer.chat_template": "reenable_thinking <think>"}))
        self.assertNotIn("--thinks", self.call("file", "plain.gguf", "--model", "example"))
        for name in ("tokenizer_config.json", "chat_template.jinja", "one.gguf"):
            with self.subTest(name=name):
                if name == "one.gguf":
                    source = name
                else:
                    source = Path(name).stem
                    folder = Path(source)
                    folder.mkdir()
                    (folder / "a.safetensors").write_bytes(tensor(4))
                    (folder / "config.json").write_text('{"quantization":{"bits":4,"group_size":64}}', encoding="utf-8")
                    (folder / name).write_text(switch if name.endswith("jinja") else json.dumps(dict(chat_template=switch)), encoding="utf-8")
                out = self.call("file", source, "--model", "example")
                self.assertEqual(1, out.count("python3 next/add.py model example --label"))
                self.assertIn("--thinks on", out)
                self.assertIn("off", out)
        self.assertNotIn("thinking", self.reader.read()["models"]["example"])
        self.call("model", "example", "--label", "Example 2B", "--thinks", "off")
        self.assertNotIn("--thinks", self.call("file", "one.gguf"))
        self.assertNotIn("enable_thinking", (self.mine / "files.jsonl").read_text(encoding="utf-8"))

    def test_model_thinking_hint(self):
        hub = Hub()
        hub.add(REPO, {f"{code}.gguf": gguf(code, **{"tokenizer.chat_template": "{{ enable_thinking }}"}) for code in (2, 8)})
        self.find.side_effect = lambda *args, **kw: find_files.find(*args, look=hub, **kw)
        add = "model", BASE, "--id", "example", "--label", "Example 2B", "--shared"
        out = self.call(*add, "--dry-run")
        self.assertEqual(1, out.count("python3 next/add.py model example --label"))
        self.assertIn("--thinks on", out)
        self.assertIn("--shared", out)
        self.assertNotIn("--thinks", self.call(*add, "--thinks", "off"))
        self.assertNotIn("enable_thinking", (self.shared / "files.jsonl").read_text(encoding="utf-8"))

    def test_template_requests(self):
        hub = Hub()
        entry = hub.add(REPO, {"a.safetensors": tensor(4), "config.json": b'{"quantization":{"bits":4,"group_size":64}}',
                               "chat_template.jinja": b"{{ enable_thinking }}"})
        self.find.side_effect = lambda *args, **kw: find_files.find(*args, look=hub, **kw)
        self.assertNotIn("--thinks", self.call("model", BASE, "--dry-run"))
        self.assertFalse(any("jinja" in path for path, _, _ in hub.calls))
        del entry["siblings"][-1]["lfs"]
        self.assertIn("--thinks", self.call("model", BASE, "--dry-run"))
        self.assertEqual(1, sum("jinja" in path for path, _, _ in hub.calls))

    def test_missing_personal_folder(self):
        os.environ["BENCH_MINE"] = str(self.root / "personal")
        for args in (("list",), ("check",), ("runtime", "--example"), ("machine", "desk", "--dry-run")):
            with self.subTest(args=args):
                self.call(*args, error=os.environ["BENCH_MINE"])
                self.assertFalse(Path(os.environ["BENCH_MINE"]).exists())
        self.call("machine", "desk")
        self.assertIn("desk", self.call("list", "--mine"))

    def test_a_file_that_goes_first_somewhere(self):
        """--first-on: a new file, one that is listed already, and places that nobody has."""
        self.put("models", MODEL)
        self.put("runtimes", ENGINE)
        self.put("processors", {"id": "cpu", "label": "CPU"}, {"id": "gpu", "label": "GPU"})
        self.describe.side_effect = lambda name: (dict(file("one"), **{"from": name, "mark": "sha256:" + "1" * 64}), "")
        def line():
            return json.loads((self.shared / "files.jsonl").read_text(encoding="utf-8"))
        ask = ("file", "hf:example/m/one", "--shared", "--first-on")
        self.call(*ask, "kind:Mac/gpu", "--model", "example")
        self.assertEqual([{"machine": "kind:Mac", "processor": "gpu"}], line()["first_on"])
        self.assertIn("Changed first_on.", self.call(*ask, "kind:Mac/gpu", "*/cpu"))
        self.assertEqual([{"machine": "kind:Mac", "processor": "gpu"}, {"processor": "cpu"}], line()["first_on"])
        before = line()
        for wrong, says in (("kind:mac/gpu", "kind:mac"), ("desk", "desk"), ("kind:Mac/gpus", "gpus"), ("/", "names no place")):
            self.call(*ask, wrong, error=says)
        self.call(*ask, "kind:Mac/gpu", "--first", error="not both")
        self.assertEqual(before, line())
        # In one's own list a shared file is not changed. The command says what to do.
        said = self.call("file", "hf:example/m/one", "--first-on", "kind:Mac/gpu", error="line files")
        self.assertIn("stands in the shared list", said)
        # A line with a wrong place stands without it, and the same command mends it.
        path = self.shared / "files.jsonl"
        path.write_text(json.dumps(dict(before, first_on="kind:Mac")) + "\n", encoding="utf-8")
        self.call(*ask, "kind:Mac/gpu")
        self.assertEqual([{"machine": "kind:Mac", "processor": "gpu"}], line()["first_on"])
        self.call(*ask, "*")
        self.assertEqual([{"machine": "*"}], line()["first_on"])
        self.call(*ask[:-1], "--beside-on", "kind:Mac/gpu")
        self.assertEqual([[{"machine": "*"}], [{"machine": "kind:Mac", "processor": "gpu"}]], [line()[k] for k in ("first_on", "beside_on")])

    def test_a_file_made_for_some_places(self):
        """--made-for: what the file's own page says. Its name alone is a hint and decides nothing."""
        self.put("models", MODEL)
        self.put("runtimes", ENGINE)
        self.put("processors", *({"id": k, "label": k.upper()} for k in ("gpu", "cpu", "npu")))
        self.describe.side_effect = lambda name: (dict(file("one"), id=None, **{"from": name, "mark": "sha256:" + hashlib.sha256(name.encode()).hexdigest()}), "")
        def places(name):
            return next(f for f in self.reader.read()["files"].values() if f["from"].endswith("/" + name)).get("made_for")
        def add(name, *more, **kwargs):
            return self.call("file", "hf:example/m/" + name, "--shared", "--model", "example", *more, **kwargs)
        self.assertRegex(add("one_int4_gpu.gguf"), r"The name says GPU\. If its page names it for the GPU alone, add --made-for " + EVERY_GPU + r"\.")
        self.assertIsNone(places("one_int4_gpu.gguf"))
        for name in ("two.gguf", "input.gguf", "cpu_gpu.gguf"):
            self.assertNotIn("The name says", add(name))
        said = add("one_int4_gpu.gguf", "--made-for", "kind:Android/gpu", "kind:Windows/cpu")
        self.assertIn("Changed made_for.", said)
        self.assertNotIn("The name says", said + add("three_npu.gguf", "--made-for", "/npu"))
        self.assertEqual([{"machine": "kind:Android", "processor": "gpu"}, {"machine": "kind:Windows", "processor": "cpu"}], places("one_int4_gpu.gguf"))
        self.assertEqual([{"processor": "npu"}], places("three_npu.gguf"))
        for wrong, says in (("kind:Phone/gpu", "kind:Phone"), ("*/graphics", "graphics"), ("/", "--made-for '/' names no place")):
            add("two.gguf", "--made-for", wrong, error=says)
        # Beside --first both are done.
        said = add("three_npu.gguf", "--made-for", "/gpu", "--first")
        self.assertIn("Changed made_for.", said)
        self.assertIn("comes first now.", said)
        self.assertEqual("three_npu.gguf", next(f for f in self.reader.read()["files"].values() if f["model"] == "example")["from"].split("/")[-1])
        # In one's own list a shared file is not changed. The command that it proposes gives it a line of one's own.
        said = self.call("file", "hf:example/m/two.gguf", "--made-for", "*/gpu", error="line files")
        # A copy on this computer has the content of a listed file: no line is added, and what was wished for it is not lost without a word.
        there = self.describe.side_effect
        self.describe.side_effect = lambda name: there("hf:example/m/two.gguf")[:0] or (dict(there("hf:example/m/two.gguf")[0], **{"from": name}), "")
        said = self.call("file", "copy.gguf", "--model", "example", "--made-for", "*/gpu", error="line files")
        self.assertIn("Already listed", self.call("file", "copy.gguf", "--model", "example"))
        self.describe.side_effect = there
        row = next(f for f in self.reader.read()["files"].values() if f["from"].endswith("/two.gguf"))
        self.assertIn('"made_for": [{"processor": "gpu"}]', said.replace('\\"', '"'))
        self.call("line", "files", json.dumps(dict(row, made_for=[{"processor": "gpu"}])))
        self.assertEqual([{"processor": "gpu"}], places("two.gguf"))

    def test_the_names_of_a_model_that_tell_a_processor(self):
        """One hint for all of them, with a command that can be typed as it stands."""
        self.put("processors", {"id": "gpu", "label": "GPU"})
        self.found.taken = [dict(file("m_gpu"), **{"from": "hf:example/m/m_gpu.gguf"}), dict(file("m2_gpu"), **{"from": "hf:example/m/m2_gpu.gguf"}), file("plain")]
        said = self.call("model", "example/Example-2B")
        self.assertRegex(said, r"The name of example/m_gpu says GPU, and 1 more\. Where its page names it for the GPU alone:\npython3 next/add.py file hf:example/m/m_gpu\.gguf --made-for " + EVERY_GPU)

    def test_what_a_listed_model_is_told_about_thinking(self):
        """One's own line over the shared one keeps all that the shared one says. The shared list is changed in place."""
        shared = dict(MODEL, also=["old/name"], thinking={"itself": True})
        self.put("models", shared)
        self.put("runtimes", ENGINE, dict(ENGINE, id="other"))
        def line(folder):
            return json.loads((folder / "models.jsonl").read_text(encoding="utf-8"))
        def say(*more, **kwargs):
            return self.call("model", "example", "--label", "Mine", *more, **kwargs)
        self.assertIn("already listed. Nothing written.", say())
        self.assertFalse(self.mine.exists())
        say("--say", "on")
        self.assertEqual({**shared, "label": "Mine", "thinking": {"itself": True, "say": True}}, line(self.mine))
        self.assertIn("Until now every runtime was told on. Now only other is told something.", say("--say", "other=off"))
        say("--say", "example-engine=on", "--thinks", "off")
        self.assertEqual({"itself": False, "say": {"other": False, "example-engine": True}}, line(self.mine)["thinking"])
        say("--say", "othr=off", error="No runtime othr. Did you mean other?")
        self.assertEqual(shared, line(self.shared))
        self.assertIn("Changed thinking.", self.call("model", "example", "--label", "Mine", "--shared", "--say", "off"))
        self.assertEqual({**shared, "thinking": {"itself": True, "say": False}}, line(self.shared))
        # With a repository of the Hub it is said of a new model alone.
        said = self.call("model", "example/Example-2B", "--thinks", "off", error="--thinks off")
        self.assertIn("model example --label Mine --thinks off", said)

    def test_a_line_from_powershell(self):
        self.call("line", "machines", '{\\"id\\":\\"far\\",\\"label\\":\\"Far away\\"}')      # as PowerShell 7 hands it on
        self.assertEqual({"id": "far", "label": "Far away"}, json.loads((self.mine / "machines.jsonl").read_text(encoding="utf-8")))
        self.call("line", "machines", "{id:near}", error='In PowerShell, write \\" for each quote')       # as PowerShell 5 does
        self.call("line", "machines", '{"id":near}', error="Expecting value: line 1 column 7 (char 6)\n")

    def test_guide(self):
        guide = (HERE / "ADDING.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(guide.splitlines()), 190)
        for prompt in ("prompts/text/short-chat.txt", "question.txt"):
            path = self.root / prompt
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("What is a token?", encoding="utf-8")
        for name in ("columns.jsonl", "facts.jsonl"):
            shutil.copyfile(HERE / "lists" / name, self.shared / name)
        self.put("runtimes", json.loads((HERE / "lists/runtimes/llama.cpp.json").read_text(encoding="utf-8")))
        self.found.model_entry = dict(id="qwen3-0.6b", label="Qwen3 0.6B", base="Qwen/Qwen3-0.6B")
        self.found.taken = [file("one.gguf")]
        engine = self.here / "engine.py"
        shutil.copyfile(HERE / "standin/engine.py", engine)
        shutil.copyfile(HERE / "run.py", self.here / "run.py")
        spec = importlib.util.spec_from_file_location("run", self.here / "run.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        os.environ.update(BENCH_CACHE=str(self.root / "cache"), STANDIN_TROUBLE="")

        def describe(name):
            bits = {"wide.gguf": "8", "small.gguf": "4"}[name]
            subprocess.run([sys.executable, "-B", engine, "--make-model", name, "--bits", bits], check=True)
            return dict(file(name), facts={"bits": bits}, mark=fetch.mark_of(Path(name))), ""

        self.describe.side_effect = describe
        table = argparse.ArgumentParser(allow_abbrev=False)
        table.add_argument("--records", required=True, type=Path)
        table.add_argument("--out", required=True, type=Path)
        computer = places.Here()
        computer.platform = "linux-x64"
        log = []
        with patch.object(computer, "state", return_value={}), patch.object(computer, "facts", return_value={"unit": "1", "cores": 2}), \
                patch.object(fetch, "look", side_effect=AssertionError("unexpected network")), \
                patch.object(places, "LOCKS", self.root / "locks"):       # not in the way of a real run on this machine
            for language, block in re.findall(r"^```(\w+)\n(.*?)^```", guide, re.M | re.S):
                if language == "json":
                    entry = json.loads(block)
                    entry["programs"]["linux-x64"]["program"] = str(engine)
                    entry["run"][:0] = [sys.executable, "-B"]
                    (self.root / "engine.json").write_text(json.dumps(entry), encoding="utf-8")
                    continue
                self.assertEqual(language, "sh")
                for line in block.strip().splitlines():
                    python, script, *args = shlex.split(line, comments=True)
                    self.assertEqual(python, "python3")
                    if script == "next/add.py":
                        log.append(self.call(*args))
                    elif script == "next/make.py":
                        page = table.parse_args(args)
                        self.assertEqual((page.records, page.out), (Path("mine/results"), Path("mine/page")))
                        book = self.reader.read()
                        headings = []
                        for record in page.records.glob("*/[0-9]*.json"):
                            r = json.loads(record.read_bytes())
                            col = self.reader.column_of(book, r["conditions"], r["runtime"], r["machine"])
                            self.assertTrue(col.listed)
                            headings.append(col.label)
                        page.out.mkdir(parents=True, exist_ok=True)
                        (page.out / "index.html").write_text("\n".join(headings), encoding="utf-8")
                    else:
                        self.assertEqual(script, "next/run.py")
                        out = io.StringIO()
                        with redirect_stdout(out), redirect_stderr(out), patch.object(runner, "Here", return_value=computer), \
                                patch.object(places, "busy_beside", return_value=0):       # whatever else this computer does
                            if line.endswith("# network"):
                                with patch.object(runner, "execute", return_value=0):
                                    code = runner.main(args)
                            else:
                                code = runner.main(args)
                        self.assertEqual(code, 0, line + out.getvalue())
                        log.append(out.getvalue())
        self.find.assert_called_once_with("Qwen/Qwen3-0.6B", publishers=(), known=ANY)
        text = "\n".join(log)
        for phrase in ("column: 4 bit, first reply", "column: 8 bit, first reply, cache 8bit",
                       "decode_tps ", "prefill_tps ", "reply_tokens 16", "prompt_tokens 4", "3 of 3 replies good", "1 of 1 replies good"):
            self.assertIn(phrase, text)
        self.assertNotIn("No list has it", text)
        records = [json.loads(p.read_bytes()) for p in page.records.glob("*/[0-9]*.json")]
        self.assertEqual(4, len(records))
        self.assertIn("8 bit, first reply, cache 8bit", (page.out / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(3, sum("--cache" in r["command"] for r in records))
        self.assertEqual([2], [r["settings"]["threads"] for r in records if r["machine"] == "desk"])
        self.assertNotIn("desk", self.reader.read()["machines"])

    def test_help(self):
        for command in ["", "model", "file", "column", "runtime", "list", "remove", "fact", "machine", "task", "line", "check"]:
            args = [self.script, *command.split(), "--help"]
            with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as stop:
                runpy.run_path(str(self.script), run_name="__main__")
            self.assertEqual(stop.exception.code, 0)
            self.assertIn("Example: python3 next/add.py", out.getvalue())
            if command == "task":
                self.assertIn("reply budget in tokens (default: 128)", out.getvalue())

    def test_local_model(self):
        out = self.call("model", "example-2b", "--label", "Example 2B")
        self.assertIn("python3 next/add.py file PATH --model example-2b", out)
        self.assertNotIn("files", self.reader.read())
        self.assertIn("Changed label.", self.call("model", "example-2b", "--label", "Example"))
        self.assertEqual("Example", self.reader.read()["models"]["example-2b"]["label"])
        self.assertIn("python3 next/add.py model new --label", self.call("file", "one", "--model", "new"))
        self.find.assert_not_called()

    def test_refresh(self):
        args = ("file", "one", "--model", "example", "--id", "old")
        self.call(*args, "--fact", "extra=yes")
        path = self.mine / "files.jsonl"
        extras = dict(label="Mine", public=False, told_by="source", custom=1)
        row = dict(json.loads(path.read_bytes()), **extras)
        path.write_bytes(b"# first\r\n" + json.dumps(row).encode() + b"\r\n# last")
        self.describe.return_value = (dict(file("one"), mark="sha256:" + "a" * 64, public=True, facts={"bits": "8"}), "")
        self.assertIn("Would change", self.call(*args, "--dry-run"))
        self.assertEqual(row, self.reader.read()["files"]["old"])
        out = self.call("file", "one")
        self.assertIn("files.jsonl:2: Changed facts.bits, mark.", out)
        new = self.reader.read()["files"]["old"]
        self.assertEqual({k: new[k] for k in extras}, extras)
        self.assertEqual(new["facts"], {"bits": "8", "extra": "yes"})
        self.assertTrue(path.read_bytes().endswith(b"\r\n# last"))
        self.assertIn("Nothing changed.", self.call(*args))

    def test_unread(self):
        self.describe.side_effect = find_files.describe
        for path in ["missing.gguf", "empty"]:
            Path("empty").mkdir(exist_ok=True)
            self.call("file", path, "--model", "example", error="file or folder not found")
        self.assertFalse(self.mine.exists())
        source = "hf:example/Example-2B/test.gguf"
        with patch.object(fetch, "page", side_effect=OSError("offline")):
            self.put("models", MODEL)
            before = (self.shared / "models.jsonl").read_bytes()
            self.assertIn("offline", self.call("file", source, "--model", "example", "--shared", error="Nothing was written to the shared list."))
            self.assertEqual([before], [path.read_bytes() for path in self.shared.glob("*.jsonl")])
            said = self.call("file", source, "--model", "example", error="Saved without width and digest: ", ends=3)
        self.assertIn("offline", said)
        self.assertIn(". The same command reads it again.", said)
        old, = self.reader.read()["files"].values()
        self.assertFalse(old["mark"].startswith("sha256:"))
        self.assertNotIn("bits", old["facts"])
        self.describe.side_effect = None
        self.describe.return_value = (dict(file(source), mark="sha256:" + "a" * 64), "")
        self.assertIn("Changed", self.call("file", source, "--model", "example"))
        self.assertEqual("4", self.reader.read()["files"][old["id"]]["facts"]["bits"])

    def test_a_file_that_the_hub_does_not_have(self):
        self.describe.side_effect = find_files.describe
        with patch.object(fetch, "page", return_value=json.dumps({"id": "example/Example-2B", "siblings": []}).encode()):
            self.call("file", "hf:example/Example-2B/test.gguf", "--model", "example", error="file or folder not found")
        self.assertFalse(self.mine.exists())

    def test_a_part_that_could_not_be_read(self):
        """What was read is saved. The end tells a program with nobody beside it that something is missing."""
        self.found.left_out = ["three/Example-2B: 2 projector", "https://hub/api/models/three/x:1: timed out. Check Hub access and retry."]
        said = self.call("model", "example/Example-2B", error="Not read: https://hub/api/models/three/x:1: timed out", ends=3)
        self.assertIn(". The same command reads it again.", said)
        self.assertNotIn("projector", said)
        self.assertEqual(2, len(self.reader.read()["files"]))
        self.call("model", "example/Example-2B", "--shared", error="Not read: https://hub/api/models/three/x:1: timed out")
        self.assertFalse(list(self.shared.glob("*.jsonl")))
        self.found.left_out = []
        self.assertIn("Already listed. Nothing added.", self.call("model", "example/Example-2B"))

    def test_first(self):
        """A run that names no file takes the first of its kind and width, so a file can be put before the others."""
        self.put("models", MODEL, dict(MODEL, id="another", base="a/b"))
        names = ["old", "wide", "other", "theirs"]
        self.put("files", file("old"), file("wide"), file("other", "mlx"), dict(file("theirs"), id="theirs", model="another"))
        def order():
            return [Path(row["from"]).name for row in self.reader.read()["files"].values()]
        source = "hf:example/Example-2B/new.gguf"
        def read(name):     # what the Hub says of a file: its digest is that of the content
            mark = "sha256:" + hashlib.sha256(name.encode()).hexdigest()
            return dict(file(name), id="example/gguf/" + Path(name).stem, mark=mark), ""
        self.describe.side_effect = read
        for row in list(self.reader.read()["files"].values()):
            self.reader.remove_line(self.shared, "files", row["id"])
            self.put("files", dict(row, mark=read(row["from"])[0]["mark"]))
        add = "file", source, "--model", "example", "--shared"
        self.assertIn("files.jsonl:1 ", self.call(*add, "--first"))
        self.assertEqual(["new.gguf", *names], order())
        text = (self.shared / "files.jsonl").read_bytes()
        self.assertIn("Already listed as example/gguf/new. Nothing written.", self.call(*add, "--first"))
        self.assertEqual(text, (self.shared / "files.jsonl").read_bytes())
        self.assertIn("files.jsonl:1: example/wide comes first now.", self.call("file", "wide", "--shared", "--first"))
        self.assertEqual(["wide", "new.gguf", "old", "other", "theirs"], order())
        self.assertIn("Nothing written.", self.call("file", "old", "--shared"))
        self.assertIn("would come first. Nothing written.", self.call("file", "old", "--shared", "--first", "--dry-run"))
        self.assertEqual(["wide", "new.gguf", "old", "other", "theirs"], order())

    def test_new_content_under_a_listed_name(self):
        """The old line stays, since results name it. A record that knows only the name was measured before the change."""
        source = "hf:example/Example-2B/one.gguf"
        name = "name:example/Example-2B/one.gguf"
        old = dict(file(source), id="example/gguf/one", mark="sha256:" + "a" * 64, also=[name], revision="1", facts={"bits": "4", "cache": "8bit"},
                   first_on=[{"machine": "kind:Mac"}], beside_on=[{"machine": "kind:Linux"}])
        self.put("models", MODEL)
        self.put("facts", {"id": "cache", "label": "Cache", "apart": True})
        self.put("files", old)
        self.describe.return_value = (dict(file(source), id="example/gguf/one", mark="sha256:" + "b" * 64, facts={"bits": "8"},
                                           also=[name, "rev:example/Example-2B@2/one.gguf"], revision="2"), "")
        add = "file", source, "--shared", "--first"
        self.assertIn("files.jsonl:1 ", self.call(*add))
        new, kept = self.reader.read()["files"].values()
        self.assertEqual(old, kept)
        self.assertEqual(old["beside_on"], new["beside_on"])
        self.assertEqual(("example/gguf/one-example", "2", {"bits": "8", "cache": "8bit"}, ["rev:example/Example-2B@2/one.gguf"], old["first_on"]),
                         (new["id"], new["revision"], new["facts"], new["also"], new["first_on"]))
        self.assertEqual("example/gguf/one", self.reader.read().file_of(name)["id"])
        before = (self.shared / "files.jsonl").read_bytes()
        for args in (add, add[:-1]):
            self.assertIn("Already listed as example/gguf/one-example. Nothing written.", self.call(*args))
        self.assertEqual(before, (self.shared / "files.jsonl").read_bytes())

    def test_listed_content_under_a_new_name(self):
        self.put("models", MODEL)
        one, two = (dict(file(f"hf:example/Example-2B/{n}.gguf"), id="example/gguf/" + n, mark="sha256:" + m * 64) for n, m in (("one", "a"), ("two", "b")))
        self.put("files", one, two)
        self.describe.side_effect = lambda source: (dict(two, id="example/gguf/copy", **{"from": source}), "")
        add = "file", "hf:other/copy/copy.gguf", "--model", "example", "--shared"
        self.assertIn("Already listed as example/gguf/two. Nothing written.", self.call(*add))
        self.assertIn("files.jsonl:1: example/gguf/two comes first now.", self.call(*add, "--first"))
        self.call(*add, "--with", "draft=small.gguf")
        self.assertEqual(["example/gguf/two", "example/gguf/one", "example/gguf/copy+draft"], list(self.reader.read()["files"]))

    def test_first_in_the_own_list(self):
        self.put("models", MODEL, dict(MODEL, id="another", base="a/b"))
        self.put("files", file("old"))
        self.describe.return_value = (dict(file("mine.gguf"), id="example/gguf/mine"), "")
        self.call("file", "mine.gguf", "--model", "example", "--first",
                  error="The shared files of example come before your own. Leave out --first and name yours with --file")
        self.assertFalse(self.mine.exists())
        self.describe.return_value = (dict(file("a.gguf"), id="another/gguf/a", model="another"), "")
        self.call("file", "a.gguf", "--model", "another")
        self.describe.return_value = (dict(file("b.gguf"), id="another/gguf/b", model="another"), "")
        self.call("file", "b.gguf", "--model", "another", "--first")
        self.assertEqual(["b.gguf", "a.gguf"], [row["from"] for row in self.reader.read()["files"].values() if row["model"] == "another"])

    def test_prompt_paths(self):
        with TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "prompt"
            path.write_bytes(b"text\n\xff")
            self.call("task", "chat", "--prompt", path, error=f"{path}:2: Save the question as UTF-8")
            self.assertFalse(self.mine.exists())
            path.write_text("Hello", encoding="utf-8")
            self.call("task", "chat", "--prompt", path)
            row = self.reader.read()["tasks"]["chat"]
            self.assertEqual((str(path), 128), (row["prompt"], row["tokens"]))
            local = self.root / "prompt"
            local.write_bytes(path.read_bytes())
            self.call("task", "local", "--prompt", local)
            self.assertEqual("prompt", self.reader.read()["tasks"]["local"]["prompt"])

    def test_notes(self):
        self.mine.mkdir(parents=True)
        path = self.mine / "machines.jsonl"
        path.write_text(json.dumps(dict(id="desk", label="Desk", threds=2)), encoding="utf-8")
        note = f"{path}:1: machines has no field 'threds'. It is kept. Did you mean 'threads'?"
        self.call("list")
        self.assertEqual([note], self.err.splitlines())
        self.call("runtime", "-", stdin=json.dumps(dict(ENGINE, settngs={})))
        self.assertEqual(1, self.err.count(note))
        self.assertIn("It is kept. Did you mean 'settings'?", self.err)
        self.assertIn("settngs", self.reader.read()["runtimes"][ENGINE["id"]])

    def test_select(self):
        self.put("publishers", {"id": "example"})
        self.questions()
        args = ("model", MODEL["base"], "--label", "Example", "--id", "custom", "--only", "gguf", "--take", 2)
        out = self.call(*args, "--dry-run")
        self.assertFalse(self.mine.exists())
        self.assertIn("1  gguf  three", out)
        self.assertIn("python3 next/add.py model example/Example-2B --id custom --only gguf --take 1\n", out)
        self.assertNotIn("next/run.py", out)
        self.assertIn("missing weights", out)
        self.assertIn('"id":"custom/four"', out)
        self.assertNotIn("custom/two", out)
        self.assertIn("Dry run", out)
        self.find.assert_called_once_with(MODEL["base"], publishers=("example",), known=ANY)
        self.assertIn("python3 next/add.py model example/Example-2B --id custom --only gguf --take 1 --shared\n", self.call(*args, "--shared", "--dry-run"))
        out = self.call(*args)
        self.assertTrue(out.endswith("python3 next/run.py --model custom --task short"))
        data = self.reader.read()
        self.assertEqual("Example", data["models"]["custom"]["label"])
        self.assertEqual(["custom/one", "custom/four"], list(data["files"]))
        for row in data["files"].values():
            self.assertEqual("custom", row["model"])
            self.assertIn(json.dumps(row, separators=(",", ":")), out)

    def test_extend(self):
        self.put("models", dict(MODEL, id="mine"))
        self.call("model", MODEL["base"])
        self.found.taken[0]["bytes"] = 1024
        self.found.taken.append(file("new"))
        self.call("model", MODEL["base"])
        self.assertIn("Already listed", self.call("model", MODEL["base"]))
        self.assertFalse((self.mine / "models.jsonl").exists())
        self.assertEqual(["mine/one", "mine/two", "mine/new"], list(self.reader.read()["files"]))
        self.assertFalse(self.reader.read().faults)

    def test_marks(self):
        mark = "sha256:" + "f" * 64
        self.put("models", MODEL)
        self.put("files", dict(file("one"), also=[mark]))
        self.questions()
        self.describe.return_value = (dict(file("copy"), mark=mark), "")
        out = self.call("file", "copy")
        self.assertIn("Already listed", out)
        self.assertIn("--file example/one", out)
        self.call("file", "copy", "--fact", "cache=8bit")
        self.assertIn("example/copy", self.reader.read()["files"])
        self.found.taken = [dict(file("other"), mark="name:one"), dict(file("another"), mark="name:one")]
        self.call("model", MODEL["base"], error="duplicate mark 'name:one'")
        self.assertEqual(2, len(self.reader.read()["files"]))

    def test_batch(self):
        self.found.taken = [file("one"), file("one")]
        self.call("model", MODEL["base"])
        self.assertEqual(["example/one"], list(self.reader.read()["files"]))
        self.put("models", dict(MODEL, id="other", base="example/other"))
        self.call("model", MODEL["base"], "--id", "other", error="--id other belongs to example/other")

    def test_base_model(self):
        self.put("models", dict(MODEL, id="mine"))
        self.call("model", "example/Example-2B-GGUF")
        self.assertEqual(["mine"], list(self.reader.read()["models"]))

    def test_hint(self):
        self.questions()
        out = self.call("file", "one", "--id", "my file")
        self.assertEqual(["python3", "next/run.py", "--file", "my file", "--task", "short"], shlex.split(out.splitlines()[-1]))
        self.call("fact", "cache", error="Say what they are with --usual VALUE, or show it next to the number with --beside")
        self.assertNotIn("next/run.py", self.call("fact", "cache", "--beside"))
        self.assertIs(False, self.reader.read()["facts"]["cache"]["apart"])
        self.call("remove", "facts", "cache")
        self.call("fact", "cache", "--usual", "auto")
        out = self.call("column", "Cache", "--fact", "cache=*")
        self.assertNotIn("next/run.py", out)

    def test_bad_selection(self):
        self.call("model", "example", error="model needs ORG/NAME")
        self.call("model", MODEL["base"], "--take", 0, error="--take needs a number")
        self.call("model", MODEL["base"], "--take", 3, error="--take needs a number")
        self.assertFalse(self.mine.exists())

    def test_file(self):
        draft = "hf:example/Example-2B/small.gguf"
        self.questions()
        out = self.call("file", "one", "--id", "local", "--model", "new", "--fact", "size=2",
                        "--fact", "other=x=y", "--with", "draft=" + draft, "tokenizer=words")
        data = self.reader.read()
        self.assertIn("new", data["models"])
        self.assertIn("local+draft", data["files"])
        row = data["files"]["local+draft"]
        self.assertEqual("new", row["model"])
        self.assertEqual({"draft": draft, "tokenizer": "words"}, row.get("with"))
        self.assertEqual(dict(bits="4", size="2", draft=True, draft_kind="model", other="x=y"), row["facts"])
        self.assertIs(row["facts"]["draft"], True)
        self.assertEqual(["one", draft], [c.args[0] for c in self.describe.call_args_list])
        self.assertIn("Read the weights", out)
        self.assertTrue(out.endswith("python3 next/run.py --file local+draft --task short"))

    def test_draft(self):
        self.describe.return_value = ({"kind": "gguf", "from": "my.gguf", "facts": {"bits": "16"}}, "")
        out = self.call("file", "my.gguf", "--model", "x", "--with", "draft=small.gguf")
        self.assertIn("x/gguf/my+draft", out)
        row = self.reader.read()["files"]["x/gguf/my+draft"]
        self.assertEqual({"draft": "small.gguf"}, row["with"])
        self.assertEqual({"draft": True, "draft_kind": "model", "bits": "16"}, row["facts"])
        self.call("file", "my.gguf", "--model", "x", "--fact", "bits=8", error="Bits come from the main file")
        self.call("file", "my.gguf", "--model", "x", "--fact", "draft=true", error="Use --with draft=")

    def test_a_draft_for_a_listed_file(self):
        """The shared lists have the file. With a draft it is another thing to measure: a line of one's own, and one more for another draft."""
        self.put("models", MODEL)
        self.questions()
        source = "hf:example/Example-2B/one.gguf"
        shared = dict(file(source), id="example/gguf/one", mark="sha256:" + "a" * 64)
        self.put("files", shared)
        self.describe.side_effect = lambda what: (dict(shared, id="example/gguf/one") if what == source else dict(file(what), id="d"), "")
        add = "file", source, "--with"
        self.assertTrue(self.call(*add, "draft=small.gguf").endswith("python3 next/run.py --file example/gguf/one+draft --task short"))
        self.assertIn("Nothing changed.", self.call(*add, "draft=small.gguf"))
        self.call(*add, "draft=tiny.gguf")
        files = self.reader.read()["files"]
        self.assertEqual({"example/gguf/one": None, "example/gguf/one+draft": "small.gguf", "example/gguf/one+draft-example": "tiny.gguf"},
                         {k: f.get("with", {}).get("draft") for k, f in files.items()})
        self.assertEqual(shared, files["example/gguf/one"])

    def test_kind_of_draft(self):
        """The file of the drafts tells it: an ordinary smaller model, or layers that were made for one model. A person's word stands."""
        for n, (beside, args, kind) in enumerate([
                (({"kind": "gguf", "facts": {"bits": "4"}}, ""), [], "model"),
                (({"kind": "gguf", "facts": {}}, "draft model beside the main file"), [], "heads"),
                (({"kind": "gguf", "facts": {}}, "draft model inside"), [], "heads"),
                (({"kind": "gguf", "facts": {"bits": "4"}}, "draft model of another kind"), [], None),
                (({"kind": "gguf", "facts": {"bits": "4"}}, "Possible draft model alongside: draft.gguf"), [], "model"),
                (({"kind": "mlx", "facts": {"bits": "4"}}, ""), [], None),
                (({"kind": "gguf", "facts": {"bits": "4"}}, ""), ["--fact", "draft_kind=heads"], "heads")]):
            with self.subTest(n):
                main = {"kind": "gguf", "from": f"my{n}.gguf", "facts": {"bits": "8"}}
                self.describe.side_effect = lambda source: beside if source == "small.gguf" else (main, "")
                self.call("file", f"my{n}.gguf", "--id", f"f{n}", "--model", "x", "--with", "draft=small.gguf", *args)
                self.assertEqual(kind, self.reader.read()["files"][f"f{n}+draft"]["facts"].get("draft_kind"))

    def test_a_kind_that_a_person_said(self):
        """It stands when another part of the line is changed."""
        main = {"kind": "gguf", "from": "my.gguf", "facts": {"bits": "8"}}
        self.describe.side_effect = lambda source: (main, "") if source == "my.gguf" else ({"kind": "gguf", "facts": {"bits": "4"}}, "")
        add = "file", "my.gguf", "--model", "x", "--with"
        self.call(*add, "draft=small.gguf", "--fact", "draft_kind=heads")
        kind = lambda: self.reader.read()["files"]["x/gguf/my+draft"]["facts"]["draft_kind"]
        self.call(*add, "draft=small.gguf", "--fact", "cache=8bit")
        self.assertEqual("heads", kind())
        self.call(*add, "draft=small.gguf", "--fact", "draft_kind=model")
        self.assertEqual("model", kind())

    def test_another_draft_in_its_place(self):
        """What was said of the old draft says nothing of the new one."""
        main, other = {"kind": "gguf", "from": "my.gguf", "facts": {"bits": "8"}}, {"kind": "gguf", "facts": {"bits": "4"}}
        self.describe.side_effect = lambda source: (main, "") if source == "my.gguf" else (other, "draft model of another kind" if source == "layers.gguf" else "")
        add = "file", "my.gguf", "--model", "x", "--id", "pair", "--with"
        for draft, more, kind in (("small.gguf", (), "model"), ("layers.gguf", (), None), ("small.gguf", ("--fact", "draft_kind=heads"), "heads"),
                                  ("layers.gguf", (), None), ("layers.gguf", ("--fact", "draft_kind=heads"), "heads"), ("small.gguf", (), "model")):
            with self.subTest(draft, more=more):
                self.call(*add, "draft=" + draft, *more)
                line, = self.reader.read()["files"].values()
                self.assertEqual((draft, kind), (Path(line["with"]["draft"]).name, line["facts"].get("draft_kind")))

    def test_what_spares_the_reading(self):
        """A shared line does. One of a person's own may name a draft that was listed like a model."""
        shared, mine = dict(file("one"), mark="sha256:" + "a" * 64), dict(file("two"), id="y", mark="sha256:" + "b" * 64)
        self.put("models", MODEL)
        self.put("files", shared)
        self.call("line", "files", json.dumps(mine))
        self.call("model", BASE)
        known = self.find.call_args.kwargs["known"]
        self.assertEqual((shared["id"], None, None), (known(shared["mark"])["id"], known(mine["mark"]), known("sha256:0")))

    def test_a_draft_that_is_not_there(self):
        """Nothing is written, whoever says what kind of draft it is."""
        main = {"kind": "gguf", "from": "my.gguf", "facts": {"bits": "8"}}
        self.describe.side_effect = lambda source: (main, "") if source == "my.gguf" else ({"kind": "gguf", "facts": {}}, f"{source}:1: file or folder not found.")
        for more in ((), ("--fact", "draft_kind=model")):
            for name in ("no such.gguf", "draft model of another kind.gguf", "draft model inside.gguf"):
                self.call("file", "my.gguf", "--model", "x", "--with", "draft=" + name, *more, error=name + ":1: file or folder not found")
        self.assertEqual({}, dict(self.reader.read().get("files", {})))

    def test_which_line_a_file_means(self):
        """A file that is listed under one name, alone and beside a draft: each command means the line that it names, or none."""
        self.put("models", MODEL)
        self.put("runtimes", ENGINE)
        one, other = dict(file("one"), id="x"), dict(file("other"), id="y", mark="sha256:" + "b" * 64)
        self.call("line", "files", json.dumps(one))
        self.call("line", "files", json.dumps(other))
        read = {k: v for k, v in one.items() if k not in ("id", "model")}      # nothing in the file says whose it is
        self.describe.side_effect = lambda what: (dict(read) if what == one["from"] else dict(kind="gguf", facts={"bits": "4"}, **{"from": what}), "")
        def files():
            return {k: (f["from"], f.get("with", {}).get("draft"), f["facts"].get("thinking")) for k, f in self.reader.read()["files"].items()}
        before = files()
        self.call("file", one["from"], "--id", "y", "--fact", "thinking=false", error="y already used")
        self.assertEqual(before, files())
        self.call("file", one["from"], "--id", "z", "--fact", "thinking=true")
        self.assertEqual({**before, "z": ("one", None, True)}, files())
        self.call("file", one["from"], "--with", "draft=small.gguf")            # its model is the one of the line that has the file
        self.call("file", one["from"], "--with", "draft=tiny.gguf", "--id", "duo")
        lines = files()
        self.assertEqual({"small.gguf", "tiny.gguf"}, {draft for _, draft, _ in lines.values() if draft})
        self.assertEqual("tiny.gguf", lines["duo+draft"][1])
        self.assertIn("Nothing changed.", self.call("file", one["from"], "--with", "draft=tiny.gguf", "--id", "duo"))
        self.call("file", one["from"], "--fact", "thinking=false")
        self.assertEqual([("x", False), ("z", True)], [(k, f[2]) for k, f in files().items() if f[2] is not None])
        # Listed beside a draft alone, a file is not listed yet as it is.
        self.describe.side_effect = lambda what: (dict(kind="gguf", facts={"bits": "4"}, **{"from": what}), "")
        self.call("file", "late", "--model", "example", "--with", "draft=small.gguf")
        self.call("file", "late")
        self.assertEqual({None, "small.gguf"}, {draft for source, draft, _ in files().values() if source == "late"})

    def test_the_next_command_goes_to_the_same_lists(self):
        self.put("runtimes", ENGINE)
        self.describe.return_value = ({"kind": "gguf", "from": "my.gguf", "facts": {"bits": "4"}, "mark": "sha256:" + "a" * 64}, "")
        said = self.call("file", "my.gguf", "--id", "mine", "--with", "draft=a small.gguf", "tokenizer=t", "--fact", "cache=8bit", "--first", "--dry-run",
                         error="No model in my.gguf")
        self.assertRegex(said, r"add.py file my.gguf --model \S+ --id mine\+draft --with ['\"]draft=a small.gguf['\"] tokenizer=t --fact cache=8bit --first --dry-run")
        said = self.call("file", "my.gguf", "--shared", error="No model in my.gguf")
        self.assertIn("--shared", said.splitlines()[-1])
        said = self.call("model", "mine", "--label", "Mine", "--shared", error=None)
        self.assertIn("--shared", said)

    def test_a_line_keeps_its_own_key(self):
        """A line that was written by hand stands under its own id, or not at all."""
        self.put("models", MODEL)
        self.call("line", "files", json.dumps(dict(file("one"), id="x")))
        self.call("line", "files", json.dumps(dict(file("third"), id="x", mark="sha256:" + "c" * 64)), error="x already used")
        self.assertEqual(["x"], list(self.reader.read()["files"]))
        # The line that the command proposes for a shared file, with a place of one's own.
        shared = dict(file("two"), id="two", mark="sha256:" + "d" * 64)
        self.put("files", shared)
        self.put("processors", {"id": "cpu", "label": "CPU"})
        self.call("line", "files", json.dumps(dict(shared, first_on=[{"machine": "kind:Linux", "processor": "cpu"}])))
        self.assertEqual([{"machine": "kind:Linux", "processor": "cpu"}], self.reader.read()["files"]["two"]["first_on"])
        self.call("line", "releases", json.dumps(dict(runtime=ENGINE["id"], release="v1.2.3", order=[1, 2, 3])), "--shared")
        self.call("line", "releases", json.dumps(dict(runtime=ENGINE["id"], release="1.2.3", order=[9])), error="already used")

    def test_unknown_kind(self):
        self.describe.return_value = ({"kind": "new", "from": "my.new"}, "")
        out = self.call("file", "my.new", "--model", "x")
        self.assertIn("x/new/my", out)
        row = self.reader.read()["files"]["x/new/my"]
        self.assertEqual("new", row["kind"])
        self.assertNotIn("bits", row.get("facts", {}))
        self.assertIn("Add it to kinds", out)
        self.assertIn("new: no engine in the lists reads this kind yet", out)
        self.assertIn("python3 next/add.py runtime --example", out)
        self.assertNotIn("next/run.py", out)
        self.call("file", "my.new", "--model", "x", "--fact", "bits=4", error="Bits come from the main file")
        self.call("runtime", "-", stdin=json.dumps(dict(ENGINE, kinds=["new"])))
        self.assertIn("example-engine", self.call("list", "files"))

    def test_inferred(self):
        out = self.call("file", "one", "--fact", "bits=4")
        self.assertNotIn("overrides", out)
        self.assertIn("example/one", self.reader.read()["files"])
        self.assertIn("Nothing changed.", self.call("file", "one"))

    def test_suggest(self):
        self.put("models", dict(MODEL, id="unrelated"), MODEL)
        self.describe.return_value = ({"kind": "gguf", "from": "example.gguf"}, "")
        msg = self.call("file", "example.gguf", error="No model")
        self.assertIn("python3 next/add.py file example.gguf --model example", msg)
        self.assertFalse(self.mine.exists())
        self.call("file", "example.gguf", "--model", "example")
        self.assertIn("example/gguf/example", self.reader.read()["files"])

    def test_pairs(self):
        for bad in ("bits", "bits=", "=8", "bits= "):
            self.call("file", "one", "--fact", bad, error="--fact")
        self.call("file", "one", "--with", "draft", error="--with")
        self.call("column", "Example", "--fact", "bits=4", "bits=8", error="unique name")
        self.assertFalse(self.mine.exists())

    def test_network(self):
        self.describe.side_effect = OSError("network down")
        self.call("file", "one", error="network down")
        self.found.model_entry = None
        self.call("model", MODEL["base"], error="missing weights")
        self.assertFalse(self.mine.exists())

    def test_interrupted(self):
        self.mine.mkdir(parents=True)
        original = self.mine / "models.jsonl"
        original.write_bytes(b"# keep this comment\r\n")
        replace, done = self.reader._replace, []

        def interrupted(path, data):
            if path.name == "files.jsonl":      # the model has its line already
                self.assertIn(b"example/Example-2B", original.read_bytes())
                raise KeyboardInterrupt
            replace(path, data)
            done.append(path.name)

        with patch.object(self.reader, "_replace", interrupted):
            self.call("model", MODEL["base"], error="Interrupted.", ends=130)
        self.assertEqual(["models.jsonl"] * 2, done)
        self.assertEqual(b"# keep this comment\r\n", original.read_bytes())
        self.assertFalse((self.mine / "files.jsonl").exists())

    def test_two_at_once(self):
        """Who adds in the middle of an interrupted command waits, and its line stays."""
        import threading
        replace, locked, entered = self.reader._replace, self.reader._locked, []
        trying = threading.Event()

        def counted(*args):
            if threading.current_thread() is threading.main_thread():
                entered.append(args)
            else:
                trying.set()
            return locked(*args)

        late = threading.Thread(target=self.reader.add_line, args=(self.mine, "models", dict(id="second", label="Second")))

        def interrupted(path, data):
            if path.name == "files.jsonl" and threading.current_thread() is threading.main_thread():
                late.start()
                self.addCleanup(late.join, 30)
                self.assertTrue(trying.wait(30), "the second writer never reached the lock")
                late.join(.3)
                self.assertTrue(late.is_alive(), "nobody else may write now")
                raise KeyboardInterrupt
            replace(path, data)

        with patch.object(self.reader, "_replace", interrupted), patch.object(self.reader, "_locked", counted):
            self.call("model", MODEL["base"], error="Interrupted.", ends=130)
        self.assertEqual(1, len(entered), "the lock is held from the first line to the last")
        late.join(30)
        self.assertFalse(late.is_alive(), "the second writer is still waiting")
        self.assertEqual(["second"], list(self.reader.read()["models"]))

    def test_names_of_repositories(self):
        """A repository stands for the model that the lists have it under, and a new model gets a short id."""
        self.put("models", dict(MODEL, id="mine", also=["publisher/Example-2B-GGUF"]))
        for repository in ("example/Example-2B", "publisher/Example-2B-GGUF"):
            self.describe.return_value = (dict(file("of " + repository), id=repository + "/gguf/Q8_0", model=repository), "")
            self.call("file", "of " + repository)
        self.assertEqual({"mine"}, {f["model"] for f in self.reader.read()["files"].values()})
        self.describe.return_value = (dict(file("new"), id="Maker/New-4B/gguf/Q8_0", model="Maker/New-4B"), "")
        self.call("file", "new")
        self.assertEqual(dict(id="new-4b", label="New-4B", base="Maker/New-4B"), self.reader.read()["models"]["new-4b"])
        self.assertIn("new-4b/gguf/Q8_0", self.reader.read()["files"])

    def test_same_name_other_content(self):
        """Two publishers name their files alike. The second one keeps its own content and gets another id."""
        def found(org, digit):
            return dict(file("x"), id="example/gguf/Q8_0", mark="sha256:" + digit * 64, **{"from": f"hf:{org}/Example-2B-GGUF/Q8_0.gguf"})
        self.put("models", MODEL)
        self.questions()
        for org, digit, key in (("One", "a", "Q8_0"), ("Two", "b", "Q8_0-two"), ("Two", "c", "Q8_0-two-2")):
            self.describe.return_value = found(org, digit), ""
            source = found(org, digit)["from"] + ("" if digit != "c" else "?")
            out = self.call("file", source)
            self.assertEqual("sha256:" + digit * 64, self.reader.read()["files"]["example/gguf/" + key]["mark"])
            self.assertTrue(out.endswith("--file example/gguf/" + key + " --task short"), out)
        self.describe.return_value = found("Two", "b"), ""
        self.assertIn("Nothing added", self.call("file", "hf:Two/Example-2B-GGUF/Q8_0.gguf#"))
        self.assertEqual(3, len(self.reader.read()["files"]))

    def test_taken_file_is_read(self):
        """The search leaves a file unread. Taken by its number, it is read before it is listed."""
        unread = dict(file("hf:three/Example-2B/Q4.gguf"), id="example/gguf/Q4", facts={}, mark="name:three/Example-2B/Q4.gguf")
        self.found.taken, self.found.others = [], [unread, dict(unread, **{"from": "hf:four/x/y.gguf"}, mark="name:four/x/y.gguf")]
        self.describe.return_value = (dict(unread, facts={"bits": "4"}, mark="sha256:" + "d" * 64), "")
        out = self.call("model", MODEL["base"], "--take", 1)
        self.describe.assert_called_once_with("hf:three/Example-2B/Q4.gguf")
        row, = self.reader.read()["files"].values()
        self.assertEqual(("sha256:" + "d" * 64, {"bits": "4"}), (row["mark"], row["facts"]))
        self.assertIn("--take 2", out)
        # Next time it is shown under the name that it has now.
        out = self.call("model", MODEL["base"])
        self.assertIn("Listed as example/gguf/Q4", out)
        self.assertNotIn("--take 1", out)

    def test_many_other_files(self):
        """A well known model has hundreds of copies. A screen shows the first of each kind and says how to see the rest."""
        def other(n, kind):
            return dict(file(f"hf:o{n}/Example-2B/{n}.{kind}"), id=f"example/{kind}/{n}", kind=kind, mark=f"name:o{n}")
        self.found.others = [other(n, "mlx" if n % 5 == 4 else "gguf") for n in range(40)]
        self.found.left_out = [f"o{n}/x: different base model (y/{n})" for n in range(30)] + ["o30/x: finetune", "o31/x: finetune (z)", "o32/x: 19 chip-specific file",
                                                                                                         "o33/x: 1 chip-specific file", "o34/x:1: no answer. Check it."]
        out = self.call("model", MODEL["base"])
        self.assertEqual(["1  gguf", "2  gguf", "3  gguf", "1  mlx", "2  mlx", "3  mlx"], re.findall(r"^\d+  \w+", out, re.M))
        self.assertIn("34 more files (29 gguf, 5 mlx). Show them with --all.", out)
        self.assertIn("Left out: different base model (30), chip-specific file (20), finetune (2). Name them with --all.", out)
        self.assertIn("Left out o34/x:1: no answer. Check it.\n", out)
        self.assertLess(len(out.splitlines()), 25)
        out = self.call("model", MODEL["base"], "--only", "mlx", "--dry-run")
        self.assertEqual(["1", "2", "3"], re.findall(r"^(\d+)  mlx", out, re.M))
        self.assertIn("5 more files. Show them with --all.", out)
        out = self.call("model", MODEL["base"], "--all", "--dry-run")
        self.assertEqual(40, len(re.findall(r"^\d+  \w+", out, re.M)))
        self.assertIn("Left out o29/x: different base model (y/29)", out)
        self.assertNotIn("--all", out)

    def test_check(self):
        self.assertEqual("The lists are in order.", self.call("check").splitlines()[-1])
        self.put("facts", dict(id="bits", label="Bits", apart=True), dict(id="cache", label="Cache", apart=True, usual="auto"))
        self.put("models", MODEL)
        self.put("files", file("one"), dict(file("two"), facts={}, mark="name:two"))
        self.assertIn("facts.jsonl:1: bits has no usual value. 1 of 2 files do not tell it and are compared with nothing.", self.call("check"))
        with (self.shared / "facts.jsonl").open("a", encoding="utf-8") as out:
            out.write('{"id":"room","label":"Room","apart":true}\n')
        self.assertIn("facts.jsonl:3: room has no usual value. What does not tell it is compared with nothing.", self.call("check"))
        table = self.root / "results/summary/device-runs.csv"
        table.parent.mkdir(parents=True)
        table.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
        text = self.call("check")
        self.assertIn("facts.jsonl:3: room has no usual value. 2 published results do not tell it and are compared with nothing.", text)
        self.assertNotIn("cache has", text)
        self.mine.mkdir(parents=True)
        (self.mine / "runtimes.jsonl").write_text(json.dumps(dict(id="x", label="X", kinds=["gguf"], run=["x"], reads={"rate": "("}, programs={})), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out), patch.object(sys, "argv", [str(self.script), "check"]), self.assertRaises(SystemExit) as end:
            runpy.run_path(str(self.script), run_name="__main__")
        self.assertEqual(1, end.exception.code)
        self.assertIn("runtimes.jsonl:1: reads.rate: invalid expression", out.getvalue())

    def test_line(self):
        width = dict(machine="*", processor="cpu", measure="decode_tps", task="*", percent=5)
        self.assertIn("widths.jsonl:1", self.call("line", "widths", json.dumps(width)))
        self.assertEqual([width], list(self.reader.read()["widths"].values()))
        self.assertIn("Nothing added", self.call("line", "widths", json.dumps(width)))
        self.call("line", "widths", json.dumps(dict(width, percent=6)), error="already used")
        self.call("line", "widths", '{"machine":"*"}', error="missing processor")
        self.call("line", "widhts", "{}", error="There is no list widhts. Try widths")
        self.call("line", "widths", "{", error="next/add.py:1")

    def test_reader_refusal(self):
        self.found.taken.append(dict(file("last"), kind=""))
        self.call("model", MODEL["base"], error="invalid kind")
        self.assertFalse(list(self.mine.glob("*.jsonl")))

    def test_runtime(self):
        text = self.call("runtime", "--example")
        self.assertTrue(text.endswith("}"))
        entry = json.loads(text)
        for field in entry:
            self.assertIn(field, self.err)
        self.assertFalse(self.mine.exists())
        self.assertIn("single top folder", self.err)
        self.assertIn("full path", self.err)
        self.assertIn("warm_up", self.err)
        self.assertNotIn("warm_up", entry)
        self.assertTrue(entry["programs"]["linux-x64"].get("archive"))
        self.assertTrue(entry["programs"]["mac-arm64"]["program"].startswith("/"))
        self.assertTrue(engines.ran_on(entry, "gpu", b"", b"on GPU"))
        self.assertFalse(engines.ran_on(entry, "gpu", b"", b"on CPU"))
        path = self.root / "example.json"
        path.write_text(text, encoding="utf-8")
        with patch.object(sys, "argv", ["next/engines.py", "check", str(path)]):
            self.assertEqual(0, engines.main())
        with patch.object(engines, "faults_of", wraps=engines.faults_of) as check:
            out = self.call("runtime", path)
            check.assert_called_once_with(entry, str(path), text)
        self.assertTrue(out.endswith("python3 next/run.py --try example-engine"))
        target = self.mine / "runtimes/example-engine.json"
        self.assertIn(str(target), out)
        self.assertEqual(entry, json.loads(target.read_text(encoding="utf-8")))
        self.assertIn("Already listed", self.call("runtime", "-", stdin=text))
        self.assertEqual(entry, self.reader.read()["runtimes"]["example-engine"])
        self.call("remove", "runtimes", "example-engine")
        self.assertFalse(target.exists())

    def test_runtime_errors(self):
        path = self.root / "engine.json"
        path.write_text("{}", encoding="utf-8")
        msg = self.call("runtime", path, error="id: missing or empty")
        self.assertIn("reads: missing", msg)
        self.assertIn("run: missing command", msg)
        self.assertEqual(engines.faults_of({}, path), msg.splitlines()[:-1])
        self.assertIn("python3 next/add.py runtime --example", msg)
        self.call("runtime", "-", stdin="[]", error="expected an object")
        path = self.root / "bad.json"
        path.write_text("{\n?", encoding="utf-8")
        msg = self.call("runtime", "--dry-run", path, error="bad.json:2")
        self.assertTrue(msg.endswith("python3 next/add.py runtime --help"))
        self.assertFalse(self.mine.exists())

    def test_fact(self):
        self.call("fact", "unit", "--label", "Unit", "--beside", "--usual", "one", "--words", "unit {value}")
        self.assertEqual(dict(id="unit", label="Unit", apart=False, usual="one", words="unit {value}"),
                         self.reader.read()["facts"]["unit"])
        out = self.call("fact", "cache", "--usual", "auto", "--words", "with cache")
        self.assertTrue(out.endswith("python3 next/run.py --fact cache=auto"))
        self.assertEqual("with cache", self.reader.read()["facts"]["cache"]["words"])
        self.call("column", "Unit", "--fact", "unit=two", error='"apart":false')
        # The general command asks the same as the short one.
        line = dict(id="temperature", label="Temperature", apart=True)
        self.call("line", "facts", json.dumps(line), error='"usual": VALUE, or show it next to the number with "apart": false')
        self.assertNotIn("temperature", self.reader.read()["facts"])
        for said in (dict(usual=0), dict(id="top_p", apart=False)):
            self.call("line", "facts", json.dumps(line | said))
            self.assertEqual(line | said, self.reader.read()["facts"][said.get("id", "temperature")])

    def test_column(self):
        self.put("facts", dict(id="bits", label="Bits", apart=True))
        args = ("column", "With cache", "--fact", "bits=4", "--fact", "cache=8bit", "--id", "cached")
        self.call(*args, error="python3 next/add.py fact cache --usual VALUE")
        self.call("fact", "cache", "--usual", "auto")
        before = self.reader.read()
        self.assertTrue(before["facts"]["cache"]["apart"])
        results = self.root / "mine/results/example"
        results.mkdir(parents=True)
        (results / "broken.json").write_text("?", encoding="utf-8")
        old = []
        for number, bits in enumerate(["4", "4", "8"]):
            conditions = dict(bits=bits, cache="8bit")
            old.append(self.reader.column_of(before, conditions, "example-engine", "desk").id)
            record = dict(conditions=conditions, runtime="example-engine", machine="desk")
            (results / f"{number}.json").write_text(json.dumps(record), encoding="utf-8")
        out = self.call(*args)
        self.assertEqual(1, out.count(old[0] + " -> cached"))
        self.assertNotIn(old[-1], out)
        self.assertEqual({"bits": "4", "cache": "8bit"}, self.reader.read()["columns"]["cached"]["when"])
        self.call("column", "Duplicate", "--fact", "cache=8bit", "bits=4", error='same "when"')

    def test_column_context(self):
        self.call("fact", "cache", "--usual", "auto")
        results = self.root / "mine/results/example"
        results.mkdir(parents=True)
        record = dict(conditions=dict(cache="8bit"), runtime="example-engine", machine="desk")
        (results / "1.json").write_text(json.dumps(record), encoding="utf-8")
        original = self.reader.column_of
        calls = []

        def column_of(lists, conditions, engine, device):
            calls.append((engine, device))
            return original(lists, conditions, engine, device)

        with patch.object(self.reader, "column_of", column_of):
            out = self.call("column", "Cache on", "--fact", "cache=*", "--dry-run")
        self.assertIn(" -> cache-on", out)
        self.assertEqual([("example-engine", "desk")] * 2, calls)
        self.assertFalse((self.mine / "columns.jsonl").exists())

    def test_replies_per_start(self):
        self.call("machine", "desk", "--replies", "0", error="--replies must be positive")
        self.call("machine", "desk", "--replies", "2")
        self.assertEqual(2, self.reader.read()["machines"]["desk"]["replies"])

    def test_machine_and_task(self):
        prompt = self.root / "question.txt"
        prompt.write_text("Hello", encoding="utf-8")
        out = self.call("task", "short", "--tokens", 4, "--prompt", prompt.name, "--label", "Short")
        self.assertIn("python3 next/run.py --task short", out)
        self.assertEqual(dict(id="short", label="Short", tokens=4, prompt=prompt.name),
                         self.reader.read()["tasks"]["short"])
        self.call("machine", "desk", "--before", "taskset", "f0", "--dry-run")
        self.assertFalse((self.mine / "machines.jsonl").exists())
        out = self.call("machine", "desk", "--launches", 3, "--threads", 6, "--before", "taskset", "f0")
        self.assertIn("python3 next/run.py --machine desk", out)
        self.assertEqual(dict(id="desk", label="desk", launches=3, threads=6, before=["taskset", "f0"]),
                         self.reader.read()["machines"]["desk"])

    def test_arguments(self):
        msg = self.call("machine", "desk", "--before", error="--before")
        self.assertTrue(msg.endswith("python3 next/add.py machine --help"))
        self.call("machine", "desk", "--threads", 0, error="--threads must be positive")
        self.call("machine", "desk", "--launches", "x", error="--launches")
        self.call("task", "short", "--prompt", "missing", "--tokens", 4, error="--prompt file missing")
        self.call("task", "short", "--prompt", "question", error="--prompt file question")
        self.call("column", "Example", error="--fact")
        self.call("column", "Example", "--when", "bits=4", error="--fact")
        self.call("unknown", error="invalid choice")
        self.assertFalse(self.mine.exists())

    def test_list(self):
        self.put("models", MODEL)
        self.put("runtimes", ENGINE, dict(ENGINE, id="second"), dict(ENGINE, id="third", kinds=["mlx"]))
        self.put("files", file("one"), file("two", "other"))
        os.environ["BENCH_MINE"] = str(self.root / "personal")
        out = self.call("file", "one", "--id", "local")
        self.assertIn(f"{self.shared / 'files.jsonl'}:1: Already listed", out)
        self.assertFalse(Path(os.environ["BENCH_MINE"]).exists())
        self.describe.return_value = (file("new"), "")
        self.call("file", "new", "--id", "local")
        out = self.call("list")
        self.assertIn("shared\tfiles\texample/one\tone  example-engine, second\n", out)
        self.assertIn("two  no engines", out)
        out = self.call("list", "files", "--mine")
        self.assertIn("mine\tfiles\tlocal", out)
        self.assertNotIn("shared", out)
        self.assertNotIn("models", out)
        self.assertFalse(self.mine.exists())
        self.call("list", "bad", error="Unknown list")

    def test_shared_remove(self):
        self.call("machine", "desk", "--shared")
        path = self.shared / "machines.jsonl"
        self.assertTrue(path.is_file())
        original = path.read_bytes()
        self.call("remove", "machines", "desk")
        self.assertEqual(original, path.read_bytes())
        self.assertEqual({"id": "desk", "out": True},
                         json.loads((self.mine / "machines.jsonl").read_text(encoding="utf-8")))
        self.assertNotIn("desk", self.reader.read()["machines"])
        self.call("machine", "other")
        self.call("remove", "machines", "other")
        self.assertNotIn("other", self.reader.read()["machines"])
        self.call("remove", "machines", "missing", error="Missing id")

    def test_broken_list(self):
        (self.shared / "models.jsonl").write_text("# models\n?", encoding="utf-8")
        self.call("machine", "desk", error="models.jsonl:2")
        self.assertFalse(self.mine.exists())

    def test_repair(self):
        self.mine.mkdir(parents=True)
        path = self.mine / "models.jsonl"
        good = json.dumps(MODEL).encode("utf-8") + b"\r\n"
        path.write_bytes(good + b"?\n" + good)
        msg = self.call("machine", "desk", error="models.jsonl:2: column 1 has invalid JSON")
        self.assertIn("models.jsonl:3: duplicate key 'example'", msg)
        self.assertEqual(2, len(msg.splitlines()))
        self.assertIn("Example 2B", self.call("list", "models"))
        self.assertIn(msg, self.err)
        self.call("remove", "models", "--line", 1, error="no faulty line here")
        self.call("remove", "models", "--line", 3, "--dry-run")
        self.assertEqual(good + b"?\n" + good, path.read_bytes())
        self.call("remove", "models", "--line", 3)
        self.assertIn("duplicate key", self.err)
        self.call("remove", "models", "--line", 2)
        self.assertEqual(good, path.read_bytes())
        self.assertEqual(MODEL, self.reader.read()["models"]["example"])

    def test_other_faults(self):
        self.mine.mkdir(parents=True)
        path = self.mine / "machines.jsonl"
        path.write_text('{"id":"other"}\n{}\n', encoding="utf-8")
        out = self.call("machine", "desk")
        self.assertIn(f"{path}:1: missing label", self.err)
        self.assertIn(f"{path}:2: missing id", self.err)
        self.assertNotIn("missing", out)
        self.assertIn("desk", self.reader.read()["machines"])
        self.call("remove", "machines", "--line", 1)
        self.assertIn("desk", self.reader.read()["machines"])

    def test_filtered_numbers(self):
        self.found.others = [file("first", "mlx"), file("second"), file("third", "mlx"), file("fourth")]
        args = "model", BASE, "--only"
        self.call(*args, "onnx", "--take", 1, error="0 other files")
        self.call(*args, "gguf", "--take", 1, 3, error="2 other files")
        self.assertFalse(self.mine.exists())
        shown = self.call(*args, "mlx", "gguf", "--all", "--dry-run")
        command = next(line for line in shown.splitlines() if "--take 4" in line)
        self.call(*shlex.split(command)[2:])
        self.assertIn("example/fourth", self.reader.read()["files"])
        self.call(*args, "gguf", "--take", 2, 1)
        self.assertEqual(["one", "two", "fourth", "second"], [f["from"] for f in self.reader.read()["files"].values()])

    def test_every_number(self):
        self.found.others = [file("first", "mlx"), file("second"), file("third", "mlx"), file("fourth")]
        shown = self.call("model", BASE, "--all", "--dry-run")
        for kind in ("mlx", "gguf"):
            for n in (1, 2):
                self.assertRegex(shown, rf"(?m)^{n}  {kind}  .*\n.*--only {kind} --take {n}$")
        self.call("model", BASE, "--take", 2, error="--only mlx --take 2")

    def questions(self):
        Path("short.txt").write_text("What is a token?", encoding="utf-8")
        Path("one").write_bytes(gguf())
        os.environ["BENCH_CACHE"] = str(self.root / "cache")
        task = dict(id="short", label="Short", prompt=str(self.root / "short.txt"), tokens=16, prompt_tokens=4)
        self.put("tasks", dict(task, id="long", prompt_tokens=100), task)
        self.put("runtimes", dict(id="example-engine", label="Example engine", kinds=["gguf"],
                                  programs={places.Here().platform: dict(program=sys.executable)},
                                  run=["{program}", "{file}", "{prompt}"], settings={"draft": ["--draft", "{draft}"]},
                                  reads=dict(reply="stdout", decode_tps="speed (.*)")))
        return task

    def test_one_question(self):
        task = self.questions()
        self.put("measures", dict(id="prefill_tps", label="Prompt speed", digits=0))
        self.put("tasks", dict(task, id="silent", prompt_tokens=1, answer=False),
                 dict(task, id="other", prompt_tokens=1, numbers=["prefill_tps"]),
                 dict(task, id="missing", prompt_tokens=2, prompt="gone.txt"),
                 dict(task, id="native", prompt_tokens=1, family="native"))
        out = self.call("model", BASE)
        self.assertIn("python3 next/run.py --model example --task short", out)
        self.assertIn("Without --task it asks all 3 questions", out)       # of six: one has no file, one is for another program, one wants a number that is not told here
        for key in ("first", "last", "long"):
            self.reader.add_line(self.mine, "tasks", dict(task, id=key))
            out = self.call("file", "one", "--id", key)
            self.assertIn(f"python3 next/run.py --file {key} --task {key}", out)

    def test_no_question_for_this_file(self):
        self.questions()
        self.put("runtimes", dict(ENGINE, id="other", kinds=["mlx"]))
        self.describe.return_value = (file("two", "mlx"), "")
        self.assertNotIn("next/run.py", self.call("file", "two"))
        Path("short.txt").unlink()
        self.describe.return_value = (file("one"), "")
        self.assertNotIn("next/run.py", self.call("file", "one", "--id", "three"))

    def test_more_names(self):
        with patch.object(places.Here, "facts", return_value={"machine": "Tower"}):
            self.call("machine", "desk", "--threads", 2, "--label", "My desk")
            self.assertIn("Tower", self.call("machine", "desk"))
            words = "machine", "desk", "--also", "Tower", "Old desk", "--also", "Tower"
            self.assertIn("Would change also", self.call(*words, "--dry-run"))
            self.assertNotIn("--also", self.call(*words))
            self.call("machine", "desk", "--also", "New desk")
            self.assertNotIn("--also", self.call("machine", "desk"))
            self.assertEqual(dict(id="desk", label="My desk", threads=2, also=["Tower", "Old desk", "New desk"]),
                             self.reader.read()["machines"]["desk"])
            self.call("machine", "other", "--also", "Tower", error="desk")
            self.call("machine", "desk", "--threads", 3, "--also", "Third", error="keep the settings")
            self.assertEqual(2, self.reader.read()["machines"]["desk"]["threads"])

    def test_maker_already_listed(self):
        self.put("machines", dict(id="desk", label="Desk", also=["Tower"]))
        for name in ("desk", "Tower"):
            with patch.object(places.Here, "facts", return_value={"machine": name}):
                out = self.call("machine", "other")
                self.assertIn("machines.jsonl:1", out)
                self.assertIn("desk", out)
                self.assertNotIn("--also", out)

    def test_windows_command(self):
        for sign in "&|<>^()":
            path = "C:\\files\\odd" + sign + "label.gguf"
            self.assertEqual(f'file "{path}" --model example', engines.windows(["file", path, "--model", "example"]))
        self.assertEqual('"C:\\a & b\\\\" "C:\\a&b\\\\"', engines.windows(["C:\\a & b\\", "C:\\a&b\\"]))

    def test_cpu_guide(self):
        text = (HERE / "ADDING.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"llama\.cpp reserves context .*256.*672.*768")
        self.assertIn("python3 next/run.py --fact threads=N", text)

    def test_multi_take(self):
        self.call("model", MODEL["base"], "--only", "gguf", "mlx", "--take", 2, 1)
        self.assertEqual(4, len(self.reader.read()["files"]))

    def test_conflict(self):
        self.call("machine", "desk", "--threads", 2)
        self.call("machine", "desk", "--threads", 3, error="machines.jsonl:1 id desk already used")
        self.assertEqual(2, self.reader.read()["machines"]["desk"]["threads"])


if __name__ == "__main__":
    unittest.main()

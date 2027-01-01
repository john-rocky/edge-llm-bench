"""Check the first-run examples in next/ADDING.md and next/README.md. Run with python3 -B next/test_first_user.py."""
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

TREE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TREE / "next"))
import find_files
import places
import releases
import test_add
from test_find_files import Hub, gguf, tensor

OF = "/api/models?filter=base_model:quantized:%s&limit=100&full=true"
ENGINE = {"id": "example-engine", "label": "Example engine", "kinds": ["gguf"], "runner": "matrix"}


class FirstUser(unittest.TestCase):
    setUp, put, call = test_add.Add.setUp, test_add.Add.put, test_add.Add.call

    def test_a_model_that_was_trained_further(self):
        """The Hub calls a repository "quantized" as soon as one converted file lies beside the original weights. Its name has a word that its base has
        not, and it holds weights of its own: it is a model of its own, and its files are not those of its base."""
        hub = Hub()
        told = "example/Example-2B-Instruct"
        weights = tensor(16)[:8] + b'{"layer.weight":{"dtype":"BF16","shape":[256,16]}}'
        hub.add(told, {"model.safetensors": weights, "config.json": b"{}", "onnx/model_q4.onnx": b"x"},
                safetensors={"parameters": {"BF16": 4096}, "total": 4096})
        hub.add("example-a/Example-2B-GGUF", {"Example-2B-Q4_0.gguf": gguf(2)})
        ours = dict(id="example-a/Example-2B-Instruct-GGUF", sha="a" * 40, tags=["base_model:quantized:" + told], downloads=5,
                    siblings=[dict(rfilename="Example-2B-Instruct-Q4_0.gguf", size=len(gguf(2)), lfs={"sha256": "1" * 64})])
        hub.pages[OF % told] = [ours]
        hub.pages["/api/models/example-a/Example-2B-Instruct-GGUF?blobs=true"] = ours
        hub.files["example-a/Example-2B-Instruct-GGUF", "Example-2B-Instruct-Q4_0.gguf"] = gguf(2)
        found = find_files.find(told, look=hub)
        self.assertEqual(told, found.model_entry["base"])
        self.assertEqual(["hf:example-a/Example-2B-Instruct-GGUF/Example-2B-Instruct-Q4_0.gguf"], [f["from"] for f in found.taken if f["kind"] == "gguf"])

    def test_a_conversion_stays_one(self):
        """An unknown word in the name of a repository that holds converted files alone names no other model."""
        hub = Hub()
        hub.add("example-a/Example-2B-Fancy-GGUF", {"Example-2B-Q4_0.gguf": gguf(2)})
        self.assertEqual("example/Example-2B", find_files.find("example-a/Example-2B-Fancy-GGUF", look=hub).model_entry["base"])

    def others(self, engine=ENGINE):
        self.put("models", test_add.MODEL)
        self.put("runtimes", engine)
        self.found.taken = [test_add.file("one")]
        self.found.others = [test_add.file(f"hf:example/a/{n}.onnx", "onnx") for n in range(3)] + \
                            [dict(test_add.file(f"hf:example/b/{n}.gguf"), id=f"example/gguf/{n}") for n in range(2)]

    def test_numbers_start_at_one(self):
        """The first alternative shown is number 1, and the command under it takes this file and no other."""
        self.others()
        said = self.call("model", "example/Example-2B", "--only", "gguf")
        shown = re.findall(r"^(\d+)  (\w+)  (\S+)\n(python3 next/add\.py .+)", said, re.M)
        self.assertEqual([("1", "gguf", "hf:example/b/0.gguf"), ("2", "gguf", "hf:example/b/1.gguf")], [s[:3] for s in shown])
        self.call(*shlex.split(shown[1][3])[2:])
        files = [json.loads(line)["from"] for line in (self.mine / "files.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIn("hf:example/b/1.gguf", files)
        self.assertNotIn("hf:example/b/0.gguf", files)
        self.assertFalse([f for f in files if "/a/" in f])

    def test_a_number_without_its_kind(self):
        """Where alternatives of several kinds exist, a bare number could mean two files."""
        self.others()
        self.call("model", "example/Example-2B", "--take", "1", error="--only")

    def test_the_proposal_is_small(self):
        """The suggested command selects one question, preferring a personal task."""
        self.others(dict(id="example-engine", label="Example engine", kinds=["gguf"], run=["{program}", "{file}", "{prompt}"],
                         programs={places.Here().platform: {"program": sys.executable}}, reads=dict(reply="stdout", decode_tps="speed (.*)")))
        for name in ("long", "short"):
            (self.root / f"{name}.txt").write_text("What is a token?", encoding="utf-8")
        for name in ("one", "one.gguf"):
            (self.root / name).write_bytes(gguf(2))
        self.put("tasks", {"id": "long", "label": "Long", "prompt": str(self.root / "long.txt"), "tokens": 256, "prompt_tokens": 9000},
                 {"id": "short", "label": "Short", "prompt": str(self.root / "short.txt"), "tokens": 128, "prompt_tokens": 500})
        last = self.call("model", "example/Example-2B", "--only", "gguf").rstrip().splitlines()
        command = next(line for line in reversed(last) if line.startswith("python3 next/run.py"))
        self.assertRegex(command, r"--task short\b")
        with tempfile.TemporaryDirectory() as elsewhere:
            (Path(elsewhere) / "mine.txt").write_text("What is a token?", encoding="utf-8")
            self.call("task", "question", "--prompt", str(Path(elsewhere) / "mine.txt"))
            said = self.call("file", "one.gguf", "--model", "example", "--id", "second")
        self.assertRegex(said, r"python3 next/run\.py .*--task question\b")

    def test_one_computer_has_one_name(self):
        """A computer that gets a name stood in the table under its maker's name before. The command says so, and how both become one."""
        with patch.object(places.Here, "facts", return_value={"machine": "Example Tower 3", "unit": "1"}):
            said = self.call("machine", "desk", "--label", "My desk")
            self.assertIn("Example Tower 3", said)
            command = next(line for line in said.splitlines() if "--also" in line)
            self.call(*shlex.split(command[command.index("next/add.py"):])[1:])
        row, = [json.loads(line) for line in (self.mine / "machines.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((["Example Tower 3"], "My desk"), (row["also"], row["label"]))

    def two_files(self):
        self.put("models", test_add.MODEL)
        self.put("runtimes", ENGINE)
        self.put("facts", {"id": "cache", "label": "cache", "apart": True, "usual": "auto"})
        self.describe.side_effect = find_files.describe
        for name, code in (("one", 2), ("two", 8)):
            (self.root / f"{name}.gguf").write_bytes(gguf(code))
            self.call("file", f"{name}.gguf", "--model", "example", "--id", name)

    def lines(self):
        return [json.loads(line) for line in (self.mine / "files.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_a_refresh_keeps_to_its_line(self):
        """New content under a path that is listed changes the line of this path, also where another line has the same content."""
        self.two_files()
        before = self.lines()
        (self.root / "one.gguf").write_bytes((self.root / "two.gguf").read_bytes())
        self.call("file", "one.gguf", "--fact", "cache=8bit")
        one, two = self.lines()
        self.assertEqual(before[1], two)
        self.assertEqual((before[1]["mark"], "8", "8bit"), (one["mark"], one["facts"]["bits"], one["facts"].get("cache")))

    def test_a_copy_that_was_moved(self):
        """The same content under a new path and the id of its line: the line gets the new path."""
        self.two_files()
        (self.root / "one.gguf").rename(self.root / "new name.gguf")
        self.call("file", "new name.gguf", "--model", "example", "--id", "one")
        self.assertIn("new name.gguf", self.lines()[0]["from"])

    def tool(self, name, *args):
        with tempfile.TemporaryDirectory() as cache:
            env = dict(os.environ, BENCH_CACHE=cache, BENCH_MINE=cache + "/lists", PYTHONDONTWRITEBYTECODE="1")
            done = subprocess.run([sys.executable, "-B", str(TREE / "next" / name), *args], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
            return done.returncode, done.stdout + done.stderr, cache

    def test_an_empty_cache_says_so(self):
        code, said, cache = self.tool("fetch.py", "list")
        self.assertEqual(0, code, said)
        self.assertIn(cache, said)

    def test_the_cleaning_can_be_tried(self):
        code, said, cache = self.tool("fetch.py", "clean", "--dry-run")
        self.assertEqual(0, code, said)
        code, said, _ = self.tool("fetch.py", "clean", "--help")
        for word in ("list", "clean", "--dry-run", "GB"):
            self.assertIn(word, said)

    def test_preview_while_measuring(self):
        import fetch
        self.put("models", test_add.MODEL)
        self.put("files", test_add.file("one"))
        with patch.dict(os.environ, BENCH_CACHE=str(self.root / "cache")), patch.object(places, "LOCKS", self.root / "locks"):
            path = fetch._slot("one", "main") / "one.gguf"
            path.parent.mkdir(parents=True)
            path.write_bytes(gguf())
            fetch._remember(path, fetch._stamp(path))
            args = ["fetch.py", "clean", "--keep-gb", "0"]
            with places.hold("here"), redirect_stdout(io.StringIO()) as out, patch.object(sys, "argv", args):
                with self.assertRaisesRegex(SystemExit, "another run"):
                    fetch.main()
                args.append("--dry-run")
                fetch.main()
                self.assertIn("would remove", out.getvalue().lower())
                self.assertEqual(gguf(), path.read_bytes())

    def test_the_words_of_the_release_check(self):
        """The release check should name the alternative command or explain which platform lacks a program."""
        lines = []
        entries = {"with": {"id": "with", "releases": "github:example/one", "programs": {"linux-x64": {"archive": "one.zip", "program": "one"}}},
                   "without": {"id": "without", "releases": "github:example/two", "programs": {"mac-arm64": {"archive": "two.zip", "program": "two"}}},
                   "older": {"id": "older", "runner": "matrix"}}
        book = type("Book", (dict,), {"faults": [], "where": lambda self, *a: "runtimes.jsonl:1"})(runtimes=entries)
        page = {"1.2.0": [None, {}]}
        with patch.object(releases, "catalog", return_value=page), patch.object(releases, "newest", return_value="1.2.0"), \
                patch.object(releases, "archives", return_value=[("one.zip",)]), patch.object(releases.read_lists, "read", return_value=book), \
                patch.object(sys, "argv", ["releases.py", "check", "--platform", "linux-x64"]), \
                patch("builtins.print", side_effect=lambda *a, **k: lines.append(" ".join(map(str, a)))):
            releases.main()
        said = {line.split()[0]: line for line in lines if line.strip()}
        self.assertRegex(said["without"], r"no program .*linux-x64")
        self.assertNotRegex(said["older"], r"older matrix$")
        self.assertRegex(said["older"], r"\./bench|older program")

    def test_page_with_omissions(self):
        text = " ".join((TREE / "next/README.md").read_text(encoding="utf-8").split())
        self.assertIn("Without Node the drawn page is not checked, and the screen says so.", text)
        self.assertIn("which can take another hour", text)
        self.assertIn("mine/page.left-out.json", text)
        self.assertRegex(text, r"\| 0 \| [^|]*left out")
        self.assertRegex(text, r"\| 1 \| [^|]*more than half")
        self.assertIn("in place of", text)

    def test_a_new_release_has_a_section(self):
        """The README shows how to check for releases manually and on a weekly schedule."""
        text = (TREE / "next/README.md").read_text(encoding="utf-8")
        section = re.search(r"^## [^\n]*new release[^\n]*\n(.*?)(?=^## )", text, re.M | re.S | re.I)
        self.assertTrue(section, "no such section")
        commands = [line for block in re.findall(r"^```sh\n(.*?)^```", section[1], re.M | re.S) for line in block.splitlines()]
        self.assertTrue(any(c.startswith("python3 next/week.py") and "--runtime" in c for c in commands), commands)
        self.assertTrue(any("--clock" in c for c in commands), commands)
        self.assertRegex(section[1], r"\b10\b")


if __name__ == "__main__":
    unittest.main()
